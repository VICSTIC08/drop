"""Experiment: what does a waiting room change about who gets a unit, and at what cost?

Every run sells one drop to far more buyers than there are units, three ways:

    none     no waiting room: every buyer goes straight for the reservation endpoint.
    fifo     waiting room, served in the order buyers arrived.
    lottery  waiting room, every buyer gets a random place in line.

In the two waiting-room runs all buyers line up BEFORE the sale opens, in a known
order (buyer 1 arrives first). When the doors open, each buyer waits for their
turn and then tries to reserve.

It records who won (by arrival number), how many reservation requests were in
flight at the same moment, how long the stock took to sell out, and `verify`'s
verdict on the final database state.

The app runs inside this process, so this measures behaviour (order, crowding,
correctness), not speed. "In flight at once" is counted here in the client.

Usage: uv run python bench/waitroom.py
"""

import argparse
import asyncio
import json
import random
import statistics
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
from httpx import ASGITransport, AsyncClient
from run import ROOT, environment

from drop import config
from drop.main import create_app
from drop.verify import verify_drop

MODES = ("none", "fifo", "lottery")


class Gauge:
    """Counts how many reservation requests are being handled at the same moment."""

    def __init__(self) -> None:
        self.now = 0
        self.peak = 0

    def __enter__(self) -> None:
        self.now += 1
        self.peak = max(self.peak, self.now)

    def __exit__(self, *_) -> None:
        self.now -= 1


async def run_once(mode: str, units: int, buyers: int, rate: int, seed: int) -> dict:
    url = config.database_url()
    app = create_app(url, sweep_interval=0, worker_interval=0)
    gauge = Gauge()
    won_at: dict[int, float] = {}
    polls = 0
    dice = random.Random(seed)

    def jitter() -> float:
        return dice.uniform(0.8, 1.2)

    async with app.router.lifespan_context(app):
        app.state.waiting_room.random.seed(seed)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://app", timeout=300) as client:
            body = {"name": f"waitroom {mode}", "total_units": units, "strategy": "unit_rows"}
            # Long enough for every buyer to line up before the doors open.
            line_up_seconds = 2 + buyers / 400
            opens = datetime.now(UTC) + timedelta(seconds=line_up_seconds)
            if mode != "none":
                body |= {"admit_per_second": rate, "queue_mode": mode}
                body["starts_at"] = opens.isoformat()
            drop = await client.post("/drops", json=body)
            drop.raise_for_status()
            drop_id = drop.json()["id"]
            people = [{"X-User-Id": str(uuid4())} for _ in range(buyers)]

            async def reserve(number: int, started: float) -> None:
                with gauge:
                    response = await client.post(
                        f"/drops/{drop_id}/reservations", headers=people[number]
                    )
                if response.status_code == 201:
                    won_at[number] = time.perf_counter() - started
                elif response.status_code != 409:
                    raise RuntimeError(f"unexpected answer {response.status_code}")

            async def wait_then_reserve(number: int, place: dict, started: float) -> None:
                nonlocal polls
                while place["status"] != "admitted":
                    # Like a real page: the further back you are, the less often you ask,
                    # and not everyone asks at the same instant.
                    expected_wait = place["position"] / rate
                    await asyncio.sleep(min(max(expected_wait * 0.6, 0.05), 3.0) * jitter())
                    answer = await client.post(f"/drops/{drop_id}/queue", headers=people[number])
                    answer.raise_for_status()
                    place = answer.json()
                    polls += 1
                await reserve(number, started)

            if mode == "none":
                started = time.perf_counter()
                await asyncio.gather(*(reserve(number, started) for number in range(buyers)))
            else:
                places = []
                for number in range(buyers):
                    answer = await client.post(f"/drops/{drop_id}/queue", headers=people[number])
                    answer.raise_for_status()
                    places.append(answer.json())
                late = (datetime.now(UTC) - opens).total_seconds()
                if late > 0:
                    raise RuntimeError("buyers were still lining up when the doors opened")
                await asyncio.sleep(-late)
                started = time.perf_counter()
                await asyncio.gather(
                    *(
                        wait_then_reserve(number, places[number], started)
                        for number in range(buyers)
                    )
                )

    with psycopg.connect(url) as conn:
        report = verify_drop(conn, drop_id)
    winners = sorted(won_at)
    early = sum(1 for number in winners if number < units)
    median = statistics.median(number + 1 for number in winners)
    return {
        "drop_id": drop_id,
        "mode": mode,
        "units": units,
        "buyers": buyers,
        "admit_per_second": None if mode == "none" else rate,
        "sold": len(winners),
        # Without a line the server never records an arrival order, so these would
        # only describe the order this script happened to start its requests in.
        "units_to_first_arrivals": None if mode == "none" else early,
        "median_winner_arrival": None if mode == "none" else median,
        "last_winner_arrival": None if mode == "none" else winners[-1] + 1,
        "peak_reservations_in_flight": gauge.peak,
        "seconds_to_sell_out": round(max(won_at.values()), 3),
        "queue_polls": polls,
        "violations": report.violations,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--units", type=int, default=100)
    parser.add_argument("--buyers", type=int, default=1000)
    parser.add_argument("--rate", type=int, default=100, help="buyers let in per second")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    env = environment()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "bench" / "results" / f"{stamp}-{env['git_commit']}"
    out_dir.mkdir(parents=True, exist_ok=True)

    runs = []
    for mode in MODES:
        for repeat in range(1, args.repeats + 1):
            result = await run_once(mode, args.units, args.buyers, args.rate, seed=repeat)
            runs.append({"repeat": repeat, **result})
            print(
                f"{mode:>7}, run {repeat}: sold {result['sold']:>4}  "
                f"to the first {args.units} in line {result['units_to_first_arrivals'] or '-':>4}  "
                f"peak in flight {result['peak_reservations_in_flight']:>5}  "
                f"sold out in {result['seconds_to_sell_out']:>6.2f} s  "
                f"{'OK' if not result['violations'] else result['violations']}"
            )

    out_file = out_dir / "waitroom.json"
    out_file.write_text(
        json.dumps(
            {
                "experiment": "waitroom",
                "variants": [
                    {"units": args.units, "buyers": args.buyers, "admit_per_second": args.rate}
                ],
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
