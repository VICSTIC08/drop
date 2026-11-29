"""Experiment: the flash-sale burst against a deployed copy, over the real internet.

The other experiments run everything on one laptop. This one sends the buyers
from this machine to a server somewhere else, so the requests cross a real
network and go through HTTPS and the proxy in front of the API.

It can only judge what is visible from outside: how many buyers got a unit,
whether any hold was handed out twice, and what the server says is left. The
database rules that `verify` checks cannot be read through the public API.

Usage:
    LIVE_URL=https://your-server ADMIN_TOKEN=... uv run python bench/live.py
"""

import argparse
import asyncio
import json
import os
import platform
import statistics
import time
from collections import Counter
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from run import ROOT, sh


async def run_once(
    base_url: str, token: str | None, units: int, buyers: int, at_a_time: int, number: int
) -> dict:
    limits = httpx.Limits(max_connections=at_a_time, max_keepalive_connections=at_a_time)
    async with httpx.AsyncClient(base_url=base_url, timeout=60, limits=limits) as client:
        drop = await client.post(
            "/drops",
            json={"name": f"Stampede test {number}", "total_units": units, "strategy": "unit_rows"},
            headers={"X-Admin-Token": token} if token else {},
        )
        drop.raise_for_status()
        drop_id = drop.json()["id"]

        # Open the connections first, so the timings below measure the purchase
        # and not 200 HTTPS handshakes.
        await asyncio.gather(*(client.get("/healthz") for _ in range(at_a_time)))

        gate = asyncio.Semaphore(at_a_time)
        latencies: list[float] = []

        async def buy() -> tuple[int, str]:
            async with gate:
                began = time.perf_counter()
                answer = await client.post(
                    f"/drops/{drop_id}/reservations", headers={"X-User-Id": str(uuid4())}
                )
                latencies.append((time.perf_counter() - began) * 1000)
            body = (
                answer.json()
                if answer.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            if answer.status_code == 201:
                return 201, body["hold_id"]
            return answer.status_code, str(body.get("detail", ""))

        started = time.perf_counter()
        answers = await asyncio.gather(*(buy() for _ in range(buyers)))
        seconds = time.perf_counter() - started

        left = (await client.get(f"/drops/{drop_id}")).json()["available"]

    holds = [detail for status, detail in answers if status == 201]
    sold_out = sum(1 for status, detail in answers if status == 409 and detail == "sold_out")
    other = Counter(
        f"{status} {detail}".strip()
        for status, detail in answers
        if status != 201 and not (status == 409 and detail == "sold_out")
    )
    latencies.sort()
    problems = []
    if len(holds) != units:
        problems.append(f"sold {len(holds)}, expected {units}")
    if len(set(holds)) != len(holds):
        problems.append("the same hold was handed out twice")
    if left != 0:
        problems.append(f"server says {left} left")
    if other:
        problems.append(f"unexpected answers: {dict(other)}")
    return {
        "drop_id": drop_id,
        "sold": len(holds),
        "distinct_holds": len(set(holds)),
        "told_sold_out": sold_out,
        "other_answers": dict(other),
        "left_afterwards": left,
        "seconds": round(seconds, 3),
        "requests_per_second": round(buyers / seconds, 1),
        "p50_ms": round(statistics.median(latencies), 1),
        "p99_ms": round(latencies[int(len(latencies) * 0.99) - 1], 1),
        "problems": problems,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", default=os.environ.get("LIVE_URL"))
    parser.add_argument("--units", type=int, default=100)
    parser.add_argument("--buyers", type=int, default=1000)
    parser.add_argument("--at-a-time", type=int, default=200)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if not args.url:
        raise SystemExit("stop: give the server's address, as an argument or in LIVE_URL")
    base_url = args.url.rstrip("/")
    token = os.environ.get("ADMIN_TOKEN")

    commit = sh("git", "rev-parse", "--short", "HEAD") or "unknown"
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "bench" / "results" / f"{stamp}-{commit}"

    runs = []
    for number in range(1, args.repeats + 1):
        result = await run_once(base_url, token, args.units, args.buyers, args.at_a_time, number)
        runs.append({"repeat": number, **result})
        print(
            f"run {number}: sold {result['sold']:>4}  told sold out {result['told_sold_out']:>4}  "
            f"left {result['left_afterwards']}  {result['seconds']:>6.2f} s  "
            f"p50 {result['p50_ms']:>6.1f} ms  p99 {result['p99_ms']:>6.1f} ms  "
            f"{'OK' if not result['problems'] else result['problems']}"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "live.json"
    out_file.write_text(
        json.dumps(
            {
                "experiment": "live",
                "variants": [
                    {"units": args.units, "buyers": args.buyers, "at_a_time": args.at_a_time}
                ],
                "repeats": args.repeats,
                "started_at_utc": stamp,
                "environment": {
                    "target": base_url,
                    "client": f"{platform.system()} {platform.release()} {platform.machine()}",
                    "git_commit": commit,
                    "note": "buyers sent from the client machine over the internet; "
                    "timings include the network and are not comparable with the laptop runs",
                },
                "runs": runs,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"\nsaved {out_file.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
