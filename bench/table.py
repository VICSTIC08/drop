"""Turn saved benchmark results into Markdown tables. Every number comes from the JSON.

Usage:
    uv run python bench/table.py            (print the newest result of each experiment)
    uv run python bench/table.py --readme   (also write them into README.md)
"""

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "bench" / "results"
README = ROOT / "README.md"
START, END = "<!-- results:start -->", "<!-- results:end -->"
ORDER = ["burst", "throughput", "sweep", "pool", "pipeline", "crash", "waitroom", "live"]


def newest(experiment: str) -> dict | None:
    """The most recent saved run of an experiment that used the current file format."""
    for path in sorted(RESULTS.glob(f"*/{experiment}.json"), reverse=True):
        data = json.loads(path.read_text())
        if "variants" in data:
            data["path"] = str(path.relative_to(ROOT))
            return data
    return None


def med(runs: list[dict], *keys: str) -> float:
    values = []
    for run in runs:
        value = run
        for key in keys:
            value = value[key]
        values.append(value)
    return statistics.median(values)


def setup_line(data: dict) -> str:
    env = data["environment"]
    dirty = ", uncommitted changes present" if env["git_dirty"] else ""
    return (
        f"{data['repeats']} runs per row, median shown. Commit `{env['git_commit']}`{dirty}, "
        f"{env['system']} {env['machine']}, {env['cpu_count']} CPUs, "
        f"PostgreSQL {env['postgres']}. Raw data: `{data['path']}`."
    )


def render_single(data: dict, title: str) -> str:
    variant = data["variants"][0]
    by_strategy = defaultdict(list)
    for run in data["runs"]:
        by_strategy[run["strategy"]].append(run)
    lines = [
        f"**{title}**: {variant['units']} units, {variant['buyers']} buyers, "
        f"{variant['vus']} at a time, pool of {variant['pool']} connections.",
        "",
        "| Strategy | Sold (min–max) | Oversold (min–max) | Runs breaking a rule "
        "| Requests/s | p50 ms | p99 ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for strategy, runs in by_strategy.items():
        sold = [r["sold"] for r in runs]
        over = [r["oversold"] for r in runs]
        bad = sum(1 for r in runs if r["violations"])
        lines.append(
            f"| `{strategy}` | {min(sold)}–{max(sold)} | {min(over)}–{max(over)} "
            f"| {bad} of {len(runs)} | {med(runs, 'requests_per_second'):.0f} "
            f"| {med(runs, 'latency_ms', 'p50'):.1f} | {med(runs, 'latency_ms', 'p99'):.1f} |"
        )
    return "\n".join([*lines, "", setup_line(data)])


def render_grid(data: dict, title: str, axis: str, axis_label: str) -> str:
    levels = sorted({run[axis] for run in data["runs"]})
    cells = defaultdict(list)
    for run in data["runs"]:
        cells[(run["strategy"], run[axis])].append(run)
    strategies = list(dict.fromkeys(run["strategy"] for run in data["runs"]))
    lines = [
        f"**{title}** Each cell: requests/s, then p99 in ms.",
        "",
        "| Strategy | " + " | ".join(f"{axis_label} {level}" for level in levels) + " |",
        "|---|" + "---|" * len(levels),
    ]
    for strategy in strategies:
        row = [
            f"{med(cells[(strategy, level)], 'requests_per_second'):.0f} / "
            f"{med(cells[(strategy, level)], 'latency_ms', 'p99'):.1f}"
            for level in levels
        ]
        lines.append(f"| `{strategy}` | " + " | ".join(row) + " |")
    return "\n".join([*lines, "", setup_line(data)])


def render_pipeline(data: dict) -> str:
    variant = data["variants"][0]
    by_rate = defaultdict(list)
    for run in data["runs"]:
        by_rate[run["failure_rate"]].append(run)
    lines = [
        f"**Payment failures**: {variant['orders']} orders per run, {variant['workers']} "
        "workers. Half of the injected failures take the money and then report an error.",
        "",
        "| Payment calls failing | Orders | Paid | Failed, unit returned | Left unresolved "
        "| Charges | Double charges | Repeat charges absorbed | Runs breaking a rule |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for rate, runs in by_rate.items():
        keys = ("orders", "paid", "failed", "still_pending", "charges", "repeat_charges_absorbed")
        total = {key: sum(run[key] for run in runs) for key in keys}
        bad = sum(1 for run in runs if run["violations"])
        lines.append(
            f"| {rate:.0%} | {total['orders']} | {total['paid']} | {total['failed']} "
            f"| {total['still_pending']} | {total['charges']} "
            f"| {total['charges'] - total['paid']} | {total['repeat_charges_absorbed']} "
            f"| {bad} of {len(runs)} |"
        )
    env = data["environment"]
    dirty = ", uncommitted changes present" if env["git_dirty"] else ""
    return "\n".join(
        [
            *lines,
            "",
            f"Totals over {data['repeats']} runs per row. Commit `{env['git_commit']}`{dirty}. "
            f"Raw data: `{data['path']}`.",
        ]
    )


CRASH_LABELS = {
    "api_before_commit": "API, inside the checkout transaction",
    "api_after_commit": "API, after saving the order, before answering",
    "worker_after_charge": "Worker, after the charge, before marking the order paid",
}


def render_crash(data: dict) -> str:
    by_scenario = defaultdict(list)
    for run in data["runs"]:
        by_scenario[run["scenario"]].append(run)
    lines = [
        "**Process kills**: a real process is killed with SIGKILL, the buyer retries with "
        "the same idempotency key, and a new worker finishes the job.",
        "",
        "| Process killed, and when | Kills | Orders created | Ended paid | Charges "
        "| Double charges | Rounds breaking a rule |",
        "|---|---|---|---|---|---|---|",
    ]
    for scenario, runs in by_scenario.items():
        kills = sum(run["process_killed"] for run in runs)
        orders = sum(run["orders"] for run in runs)
        paid = sum(run["final_order_status"] == "paid" for run in runs)
        charges = sum(run["charges"] for run in runs)
        bad = sum(1 for run in runs if run["violations"])
        lines.append(
            f"| {CRASH_LABELS.get(scenario, scenario)} | {kills} | {orders} | {paid} "
            f"| {charges} | {charges - paid} | {bad} of {len(runs)} |"
        )
    env = data["environment"]
    dirty = ", uncommitted changes present" if env["git_dirty"] else ""
    return "\n".join(
        [*lines, "", f"Commit `{env['git_commit']}`{dirty}. Raw data: `{data['path']}`."]
    )


WAITROOM_LABELS = {
    "none": "No waiting room",
    "fifo": "Waiting room, first come first served",
    "lottery": "Waiting room, lottery",
}


def spread(values: list) -> str:
    low, high = min(values), max(values)
    return f"{low}" if low == high else f"{low}–{high}"


def render_waitroom(data: dict) -> str:
    variant = data["variants"][0]
    units = variant["units"]
    by_mode = defaultdict(list)
    for run in data["runs"]:
        by_mode[run["mode"]].append(run)
    lines = [
        f"**Waiting room**: {units} units, {variant['buyers']} buyers. With a waiting room, "
        f"every buyer lines up before the sale opens and {variant['admit_per_second']} are "
        "let in per second.",
        "",
        f"| Setup | Units sold | Units that went to the first {units} in line "
        "| Reservation requests in flight at once (peak) | Seconds to sell out "
        "| Runs breaking a rule |",
        "|---|---|---|---|---|---|",
    ]
    for mode, runs in by_mode.items():
        early = [run["units_to_first_arrivals"] for run in runs]
        bad = sum(1 for run in runs if run["violations"])
        lines.append(
            f"| {WAITROOM_LABELS.get(mode, mode)} | {spread([run['sold'] for run in runs])} "
            f"| {'no line' if early[0] is None else spread(early)} "
            f"| {spread([run['peak_reservations_in_flight'] for run in runs])} "
            f"| {spread([run['seconds_to_sell_out'] for run in runs])} "
            f"| {bad} of {len(runs)} |"
        )
    env = data["environment"]
    dirty = ", uncommitted changes present" if env["git_dirty"] else ""
    return "\n".join(
        [
            *lines,
            "",
            f"Lowest to highest over {data['repeats']} runs per row. The app ran inside the "
            "test process, so this shows order and crowding, not speed. "
            f"Commit `{env['git_commit']}`{dirty}. Raw data: `{data['path']}`.",
        ]
    )


def render_live(data: dict) -> str:
    variant, env, runs = data["variants"][0], data["environment"], data["runs"]
    broken = sum(1 for run in runs if run["problems"])
    lines = [
        f"**On the deployed server, over the internet**: {variant['units']} units, "
        f"{variant['buyers']} buyers, {variant['at_a_time']} at a time, per-unit rows.",
        "",
        "| Run | Units sold | Buyers told sold out | Left afterwards | Seconds | p50 ms | p99 ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for run in runs:
        lines.append(
            f"| {run['repeat']} | {run['sold']} | {run['told_sold_out']} | "
            f"{run['left_afterwards']} | {run['seconds']} | {run['p50_ms']} | {run['p99_ms']} |"
        )
    lines += [
        "",
        f"{broken} of {len(runs)} runs had a problem. Judged from outside through the public "
        "API (units sold, duplicate holds, stock left); the database rules cannot be read "
        "from outside. Timings include the internet between the client and the server "
        f"(`{env['target']}`, client {env['client']}), so they are not comparable with the "
        f"laptop tables. Commit `{env['git_commit']}`. Raw data: `{data['path']}`.",
    ]
    return "\n".join(lines)


def render(data: dict) -> str:
    name = data["experiment"]
    if name == "waitroom":
        return render_waitroom(data)
    if name == "live":
        return render_live(data)
    if name == "crash":
        return render_crash(data)
    if name == "pipeline":
        return render_pipeline(data)
    if name == "burst":
        return render_single(data, "Burst (the flash-sale moment)")
    if name == "throughput":
        return render_single(data, "Throughput (a unit for every buyer)")
    if name == "sweep":
        variant = data["variants"][0]
        title = (
            f"Rising concurrency: {variant['units']} units, {variant['buyers']} buyers, "
            f"pool of {variant['pool']}."
        )
        return render_grid(data, title, "vus", "at a time:")
    variant = data["variants"][0]
    title = (
        f"Connection pool size: {variant['units']} units, {variant['buyers']} buyers, "
        f"{variant['vus']} at a time."
    )
    return render_grid(data, title, "pool", "pool of")


def main() -> None:
    found = [data for data in (newest(name) for name in ORDER) if data]
    if not found:
        raise SystemExit("no results yet: run bench/run.py first")
    text = "\n\n".join(render(data) for data in found)
    print(text)
    if "--readme" in sys.argv:
        readme = README.read_text()
        if START not in readme or END not in readme:
            raise SystemExit("README.md is missing the results markers")
        before, rest = readme.split(START, 1)
        after = rest.split(END, 1)[1]
        README.write_text(f"{before}{START}\n{text}\n{END}{after}")
        print("\nwrote the tables into README.md")


if __name__ == "__main__":
    main()
