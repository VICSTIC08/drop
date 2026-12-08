# drop

[![CI](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml/badge.svg)](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml)

A flash-sale backend. 1,000 buyers hit 100 units at once, exactly 100 get
sold, and every order is charged once, even when payments fail or the server
is killed mid-checkout.

Live demo: https://52-14-9-145.sslip.io

Pick a concurrency strategy, run a whole sale on the server, turn on payment
failures if you want, and check every unit afterwards.

## Concurrency control

I built the reserve step five ways and load-tested each with k6. After every
run an invariant checker looks for oversells, lost units and double charges.

<!-- summary:start -->
| Strategy | Method | Sold (of 100) | Requests/s | p99 ms |
|---|---|---|---|---|
| `naive` | read, then write (baseline, lost-update race) | 986–996 | 1607 | 88.9 |
| `row_lock` | pessimistic lock, `SELECT ... FOR UPDATE` | 100 | 1529 | 117.1 |
| `atomic_update` | conditional `UPDATE ... WHERE available > 0` | 100 | 1978 | 40.6 |
| `redis_counter` | atomic Lua script in Redis | 100 | 3538 | 25.2 |
| `unit_rows` | one row per unit, `FOR UPDATE SKIP LOCKED` | 100 | 3142 | 29.0 |
<!-- summary:end -->

The naive version oversold every run. Row locking is correct but every buyer
queues on one row. One row per unit with `SKIP LOCKED` doubled the throughput
of row locking at a quarter of the p99, and reached 89% of the Redis version
without a second datastore.

![p99 latency against concurrency for each strategy](figures/p99_vs_concurrency.png)

## Failure handling

- **Idempotency keys** on checkout and on the payment call, so a retry never
  charges twice.
- **Outbox pattern.** The order and its payment job commit in one
  transaction, so a crash can't leave an order with no job.
- **Postgres job queue** using `SKIP LOCKED`, with retries, backoff and
  dead-lettering. Delivery is at least once and the work is idempotent.
- **Expiring holds.** A reserved unit is held for two minutes, then swept
  back on sale.
- **Rules enforced by the database** with unique indexes, not only in Python.
- **Redis waiting room** that admits 100 buyers a second, first come first
  served or by lottery.

Tested with fault injection and real crashes:

- 4,500 orders with up to 30% of payment calls failing. 0 double charges.
- 60 `SIGKILL`s at three points in checkout. 0 orders lost.
- The waiting room cut requests in flight from 1,000 to at most 21.
- Live AWS server, 1,000 buyers over the internet. Exactly 100 sold, 5 runs
  out of 5.

Full tables in [EXPERIMENTS.md](EXPERIMENTS.md). Architecture and trade-offs
in [DESIGN.md](DESIGN.md).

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

Python, FastAPI, PostgreSQL, Redis, k6, React, TypeScript, Docker, Caddy,
AWS EC2, GitHub Actions.

MIT licence.
