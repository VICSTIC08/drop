# drop

[![CI](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml/badge.svg)](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml)

A flash-sale backend that does not oversell.

100 units, 1,000 buyers at once. Exactly 100 get sold, one per buyer, even if
the server crashes mid-purchase.

Live demo: https://52-14-9-145.sslip.io

On the demo you pick a strategy and run a whole sale on the server: 1,000
buyers, checkout, payment (with failures, or a worker stopping, if you want),
then the same six checks the tests use. Hover any unit to see what happened
to it.

## Results

I built the reserve step five ways and timed each on my laptop.

<!-- summary:start -->
| Strategy | How | Sold (of 100) | Requests/s | p99 ms |
|---|---|---|---|---|
| `naive` | read the stock, then write it back | 986–996 | 1607 | 88.9 |
| `row_lock` | lock the stock row | 100 | 1529 | 117.1 |
| `atomic_update` | one `UPDATE` | 100 | 1978 | 40.6 |
| `redis_counter` | count in Redis | 100 | 3538 | 25.2 |
| `unit_rows` | one row per unit, `SKIP LOCKED` | 100 | 3142 | 29.0 |
<!-- summary:end -->

- 4,500 orders with up to 30% of payments failing: 0 double charges.
- 60 crashes in the middle of checkout: 0 orders lost.
- Live server, 1,000 buyers: exactly 100 sold, 5 runs out of 5.

![p99 latency against concurrency for each strategy](figures/p99_vs_concurrency.png)

More in [EXPERIMENTS.md](EXPERIMENTS.md) and [DESIGN.md](DESIGN.md).

## How it works

1. **Reserve.** Hold one unit for two minutes.
2. **Check out.** The hold becomes an order.
3. **Pay.** A worker charges the card and retries if it fails.

No checkout, or a declined card, and the unit goes back on sale.

## Run it

Needs Docker and [uv](https://docs.astral.sh/uv/).

```
docker compose --profile app up -d --build
```

Then open http://localhost:8000.

Tests:

```
uv sync
uv run python -m drop.migrate
uv run pytest -q
```

## Limits

Laptop benchmarks. Mock payments. One server, no backups. The demo's buyers
run inside the server, so its times leave out the network.

## Stack

Python, FastAPI, PostgreSQL, Redis, React, TypeScript, Docker, AWS.

MIT licence.
