# drop

[![CI](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml/badge.svg)](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml)

A flash-sale backend that handles the concurrency conflict when 1,000 buyers
try to reserve the same 100 units at once. I built the reserve step five ways
and load-tested each with k6, then made checkout and payment safe to retry and
to crash in the middle of.

Live demo: https://52-14-9-145.sslip.io

On the demo you pick a strategy and run a whole sale on the server: 1,000
buyers, checkout, payment (with failures, or a worker stopping, if you want),
then the same six checks the tests use. Hover any unit to see what happened
to it.

## Results

Timed on my laptop. Every run ends with a check for oversells, lost units and
double charges.

<!-- summary:start -->
| Strategy | How | Sold (of 100) | Requests/s | p99 ms |
|---|---|---|---|---|
| `naive` | read the stock, then write it back | 986–996 | 1607 | 88.9 |
| `row_lock` | `SELECT ... FOR UPDATE` on the stock row | 100 | 1529 | 117.1 |
| `atomic_update` | `UPDATE ... WHERE available > 0` | 100 | 1978 | 40.6 |
| `redis_counter` | atomic Lua script in Redis | 100 | 3538 | 25.2 |
| `unit_rows` | one row per unit, `FOR UPDATE SKIP LOCKED` | 100 | 3142 | 29.0 |
<!-- summary:end -->

Row locking is correct, but every buyer waits on the same row. Giving each
unit its own row and skipping the locked ones doubled the throughput at a
quarter of the p99, and reached 89% of the Redis version without a second
datastore.

- 0 double charges across 4,500 orders with up to 30% of payments failing.
- 0 orders lost across 60 process kills at three points in checkout.
- Exactly 100 sold on the live server with 1,000 buyers, in 5 runs out of 5.

![p99 latency against concurrency for each strategy](figures/p99_vs_concurrency.png)

More in [EXPERIMENTS.md](EXPERIMENTS.md) and [DESIGN.md](DESIGN.md).

## How it works

1. **Reserve.** Hold one unit for two minutes. A sweeper puts expired holds
   back on sale.
2. **Check out.** The hold becomes an order. The order and its payment job are
   written in the same transaction, so a crash can't leave one without the
   other.
3. **Pay.** Workers claim jobs from a Postgres queue with `SKIP LOCKED`, charge
   the card, and retry with backoff. A job that keeps failing is marked dead.

Checkout and payment both take an idempotency key, so a retried request never
makes a second order or a second charge. No checkout, or a declined card, and
the unit goes back on sale. A Redis waiting room can let buyers in at a fixed
rate to protect the database.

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

Python, FastAPI, PostgreSQL, Redis, k6, React, TypeScript, Docker, AWS.

MIT licence.
