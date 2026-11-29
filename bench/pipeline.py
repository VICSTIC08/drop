"""Experiment: does every order end up correctly paid when the payment provider misbehaves?

For each failure rate it sells out a drop, checks every buyer out, then lets
several workers process the payment jobs while the mock provider fails a set
fraction of calls. Half of the injected failures are the dangerous kind: the
money was taken but the worker was told the call failed.

Afterwards `verify` judges the database: every order must be paid exactly once
or failed with its unit returned. The app runs inside this process, so this
experiment measures correctness, not speed.

Usage: uv run python bench/pipeline.py
"""

import argparse
import asyncio
import json
import random
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
from httpx import ASGITransport, AsyncClient
from run import ROOT, environment

from drop import config
from drop.main import create_app
from drop.verify import verify_drop
from drop.worker import run_one_job

FAILURE_RATES = (0.0, 0.1, 0.3)


async def sell_out(client: AsyncClient, orders: int) -> str:
    drop = await client.post(
        "/drops", json={"name": "pipeline", "total_units": orders, "strategy": "unit_rows"}
    )
    drop.raise_for_status()
    drop_id = drop.json()["id"]

    async def buy() -> None:
        buyer = {"X-User-Id": str(uuid4()), "Idempotency-Key": str(uuid4())}
        hold = await client.post(f"/drops/{drop_id}/reservations", headers=buyer)
        hold.raise_for_status()
        order = await client.post(f"/reservations/{hold.json()['hold_id']}/checkout", headers=buyer)
        order.raise_for_status()

    for start in range(0, orders, 50):
        await asyncio.gather(*(buy() for _ in range(min(50, orders - start))))
    return drop_id


async def run_once(orders: int, rate: float, workers: int, seed: int) -> dict:
    url = config.database_url()
    app = create_app(url, sweep_interval=0, worker_interval=0)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://app", timeout=120) as client:
            drop_id = await sell_out(client, orders)
        state = app.state
        state.payments.rates = {"unavailable": rate / 2, "timeout_after_charge": rate / 2}
        state.payments.random = random.Random(seed)

        async def worker() -> None:
            idle = 0
            while idle < 20:
                if await run_one_job(
                    state.pool, state.strategies, state.payments, backoff_base=0.01
                ):
                    idle = 0
                else:
                    idle += 1
                    await asyncio.sleep(0.01)

        await asyncio.gather(*(worker() for _ in range(workers)))
        calls, replays = state.payments.calls, state.payments.replays

    with psycopg.connect(url) as conn:
        report = verify_drop(conn, drop_id)
        paid, failed, pending = (
            conn.execute(
                "SELECT count(*) FROM orders WHERE drop_id = %s AND status = %s", (drop_id, status)
            ).fetchone()[0]
            for status in ("paid", "failed", "pending")
        )
        charges = conn.execute(
            """
            SELECT count(*) FROM payment_charges c
            JOIN orders o ON o.id = c.order_id WHERE o.drop_id = %s
            """,
            (drop_id,),
        ).fetchone()[0]
        attempts, dead = conn.execute(
            """
            SELECT coalesce(sum(j.attempts), 0), count(*) FILTER (WHERE j.status = 'dead')
            FROM jobs j JOIN orders o ON o.id::text = j.payload ->> 'order_id'
            WHERE o.drop_id = %s
            """,
            (drop_id,),
        ).fetchone()
    return {
        "drop_id": drop_id,
        "orders": orders,
        "failure_rate": rate,
        "paid": paid,
        "failed": failed,
        "still_pending": pending,
        "charges": charges,
        "job_attempts": int(attempts),
        "dead_lettered": dead,
        "provider_calls": calls,
        "repeat_charges_absorbed": replays,
        "units_available_after": report.available,
        "violations": report.violations,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders", type=int, default=500)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    env = environment()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "bench" / "results" / f"{stamp}-{env['git_commit']}"
    out_dir.mkdir(parents=True, exist_ok=True)

    runs = []
    for rate in FAILURE_RATES:
        for repeat in range(1, args.repeats + 1):
            result = await run_once(args.orders, rate, args.workers, seed=repeat)
            runs.append({"repeat": repeat, **result})
            print(
                f"{rate:>4.0%} of payment calls failing, run {repeat}: "
                f"paid {result['paid']:>4}  failed {result['failed']:>3}  "
                f"charges {result['charges']:>4}  attempts {result['job_attempts']:>5}  "
                f"{'OK' if not result['violations'] else result['violations']}"
            )

    out_file = out_dir / "pipeline.json"
    out_file.write_text(
        json.dumps(
            {
                "experiment": "pipeline",
                "variants": [{"orders": args.orders, "workers": args.workers}],
                "repeats": args.repeats,
                "started_at_utc": stamp,
                "environment": env,
                "runs": runs,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"\nsaved {out_file.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
