"""Experiment: kill real processes mid-checkout, many times, and count what breaks.

Each round starts fresh API and worker processes and kills one of them with
SIGKILL at a chosen point:

- api_before_commit:  the API dies inside the checkout transaction.
- api_after_commit:   the API dies after saving the order, before answering.
- worker_after_charge: the worker dies after the money is taken, before the
                       order is marked paid.

After each kill the buyer retries with the same idempotency key, a new worker
finishes the job, and `verify` judges the database. Correctness only, not speed.

Usage: uv run python bench/crash.py
"""

import argparse
import json
import time
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import psycopg
from run import ROOT, environment

from drop import config
from drop.procs import start_api, start_worker, stop, wait_for_exit
from drop.verify import verify_drop

SCENARIOS = {
    "api_before_commit": "checkout.before_commit",
    "api_after_commit": "checkout.after_commit",
    "worker_after_charge": "worker.after_charge",
}


def run_round(scenario: str, base_url: str) -> dict:
    database_url, redis_url = config.database_url(), config.redis_url()
    drop = httpx.post(
        f"{base_url}/drops", json={"name": "crash", "total_units": 1, "strategy": "unit_rows"}
    ).json()
    buyer = {"X-User-Id": str(uuid4()), "Idempotency-Key": str(uuid4())}
    hold = httpx.post(f"{base_url}/drops/{drop['id']}/reservations", headers=buyer).json()
    checkout_path = f"/reservations/{hold['hold_id']}/checkout"
    started, killed = [], False
    try:
        if scenario.startswith("api"):
            doomed, doomed_url = start_api(
                database_url, redis_url, DROP_FAILPOINTS=SCENARIOS[scenario]
            )
            started.append(doomed)
            try:
                httpx.post(f"{doomed_url}{checkout_path}", headers=buyer, timeout=10)
            except httpx.HTTPError:
                pass
            killed = wait_for_exit(doomed) == -9
        retry = httpx.post(f"{base_url}{checkout_path}", headers=buyer)
        retry.raise_for_status()
        order_id = retry.json()["id"]

        if scenario == "worker_after_charge":
            doomed = start_worker(
                database_url,
                redis_url,
                quiet=True,
                DROP_FAILPOINTS=SCENARIOS[scenario],
                JOB_LOCK_SECONDS="1",
            )
            started.append(doomed)
            killed = wait_for_exit(doomed) == -9

        worker = start_worker(database_url, redis_url, quiet=True, JOB_LOCK_SECONDS="1")
        started.append(worker)
        deadline = time.monotonic() + 20
        status = "pending"
        while time.monotonic() < deadline and status == "pending":
            status = httpx.get(f"{base_url}/orders/{order_id}").json()["status"]
            time.sleep(0.05)
    finally:
        for process in started:
            stop(process)

    with psycopg.connect(database_url) as conn:
        report = verify_drop(conn, drop["id"])
        orders, charges = conn.execute(
            """
            SELECT count(*), (SELECT count(*) FROM payment_charges c
                              JOIN orders o2 ON o2.id = c.order_id WHERE o2.drop_id = %s)
            FROM orders WHERE drop_id = %s
            """,
            (drop["id"], drop["id"]),
        ).fetchone()
    return {
        "scenario": scenario,
        "process_killed": killed,
        "final_order_status": status,
        "orders": orders,
        "charges": charges,
        "violations": report.violations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=20, help="kills per scenario")
    args = parser.parse_args()

    env = environment()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "bench" / "results" / f"{stamp}-{env['git_commit']}"
    out_dir.mkdir(parents=True, exist_ok=True)

    api, base_url = start_api(config.database_url(), config.redis_url())
    runs = []
    try:
        for scenario in SCENARIOS:
            for number in range(1, args.rounds + 1):
                result = run_round(scenario, base_url)
                runs.append({"repeat": number, **result})
            done = [r for r in runs if r["scenario"] == scenario]
            print(
                f"{scenario:<20} kills {sum(r['process_killed'] for r in done):>3}  "
                f"paid {sum(r['final_order_status'] == 'paid' for r in done):>3}  "
                f"orders {sum(r['orders'] for r in done):>3}  "
                f"charges {sum(r['charges'] for r in done):>3}  "
                f"rounds breaking a rule {sum(bool(r['violations']) for r in done)}"
            )
    finally:
        stop(api)

    out_file = out_dir / "crash.json"
    out_file.write_text(
        json.dumps(
            {
                "experiment": "crash",
                "variants": [{"rounds": args.rounds}],
                "repeats": args.rounds,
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
    main()
