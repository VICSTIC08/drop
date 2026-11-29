# drop

[![CI](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml/badge.svg)](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml)

A flash-sale backend that does not oversell. 100 units go on sale, 1,000 buyers
click at the same moment, and exactly 100 are sold, to 100 different people,
once each. It stays that way when a process is killed in the middle of a
purchase.

Live demo: https://52-14-9-145.sslip.io (one small AWS machine, be gentle)

I built the reservation step five different ways and measured them against each
other. The reasoning is in [DESIGN.md](DESIGN.md) and what I expected against
what happened is in [EXPERIMENTS.md](EXPERIMENTS.md).

## What I found

- The naive version oversold in 5 of 5 runs: 986 to 996 units sold out of 100.
  The four safe versions sold exactly 100 every time.
- One row per unit with `SKIP LOCKED` did about twice the requests per second
  of a single row lock (3,142 against 1,529) with a p99 about a quarter as long
  (29.0 ms against 117.1 ms).
- That all-PostgreSQL version reached 89% of the Redis version's throughput,
  without writing to two systems.
- 4,500 orders with up to 30% of payment calls failing: every order paid
  exactly once, 0 double charges.
- 60 real `SIGKILL`s in the middle of checkout: 0 lost orders, 0 double charges.
- A waiting room cut the reservation requests in flight at once from 1,000 to
  at most 21.
- On the deployed server, over the internet: 1,000 buyers, exactly 100 sold, 5
  of 5 runs.

One thing I got wrong: I thought the Redis version's slow tail came from
waiting for database connections. A bigger pool made it worse. I do not know
the real cause yet.

## How it works

A purchase has two steps. Reserving puts a hold on one unit for a couple of
minutes. Checking out turns the hold into an order and queues the payment. If
the buyer never checks out, the hold expires and the unit goes back on sale.

The five ways of reserving:

| Strategy | How it claims a unit | Result |
|---|---|---|
| `naive` | Read the stock, decide in Python, write it back | Oversells. Kept as the baseline |
| `row_lock` | Same, but lock the row first (`SELECT ... FOR UPDATE`) | Correct, slowest: everyone queues on one row |
| `atomic_update` | One statement: `UPDATE ... WHERE available > 0` | Correct and simple |
| `redis_counter` | A Lua script in Redis decides, then the hold is saved in PostgreSQL | Fastest, but two systems can disagree after a crash, so it needs a repair step |
| `unit_rows` | One row per unit, each buyer locks a different free one (`FOR UPDATE SKIP LOCKED`) | Correct, close to Redis, PostgreSQL only |

`unit_rows` is modelled on the pattern Shopify Engineering described in May
2026 for moving reservations from Redis into SQL. This is a small PostgreSQL
version of the idea, not a copy of their system.

Checkout does not wait for the payment. In one transaction it confirms the
hold, creates a pending order and adds a job to a queue table. A worker charges
the card afterwards and retries with backoff if the payment provider fails.
Retrying a checkout with the same `Idempotency-Key` returns the first answer,
so a retry never creates a second order or a second charge.

A drop can have a waiting room: buyers line up in Redis and a fixed number per
second are let through, first come first served or by lottery. The stock number
is pushed to the page over Server-Sent Events. The page itself is React and
TypeScript.

After every test, benchmark and kill, `src/drop/verify.py` checks six rules on
the final database state:

1. No oversell.
2. One unit per buyer.
3. Units held plus units left equals units for sale.
4. Every checked-out hold has exactly one order.
5. Every paid order has exactly one charge.
6. Every unpaid order still has a job that will pay it.

## Results

Every table below is generated from the files in `bench/results/`.

<!-- results:start -->
**Burst (the flash-sale moment)**: 100 units, 1000 buyers, 200 at a time, pool of 10 connections.

| Strategy | Sold (min–max) | Oversold (min–max) | Runs breaking a rule | Requests/s | p50 ms | p99 ms |
|---|---|---|---|---|---|---|
| `naive` | 986–996 | 886–896 | 5 of 5 | 1034 | 112.0 | 292.2 |
| `row_lock` | 100–100 | 0–0 | 0 of 5 | 2239 | 65.3 | 118.3 |
| `atomic_update` | 100–100 | 0–0 | 0 of 5 | 3811 | 38.8 | 85.4 |
| `redis_counter` | 100–100 | 0–0 | 0 of 5 | 4413 | 30.9 | 125.1 |
| `unit_rows` | 100–100 | 0–0 | 0 of 5 | 4090 | 38.1 | 103.9 |

5 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data: `bench/results/20261121-004951-895ebbe/burst.json`.

**Throughput (a unit for every buyer)**: 2000 units, 2000 buyers, 50 at a time, pool of 10 connections.

| Strategy | Sold (min–max) | Oversold (min–max) | Runs breaking a rule | Requests/s | p50 ms | p99 ms |
|---|---|---|---|---|---|---|
| `naive` | 2000–2000 | 0–0 | 5 of 5 | 1607 | 24.6 | 88.9 |
| `row_lock` | 2000–2000 | 0–0 | 0 of 5 | 1529 | 27.3 | 117.1 |
| `atomic_update` | 2000–2000 | 0–0 | 0 of 5 | 1978 | 23.7 | 40.6 |
| `redis_counter` | 2000–2000 | 0–0 | 0 of 5 | 3538 | 13.3 | 25.2 |
| `unit_rows` | 2000–2000 | 0–0 | 0 of 5 | 3142 | 15.2 | 29.0 |

5 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data: `bench/results/20261121-005345-895ebbe/throughput.json`.

**Rising concurrency: 2000 units, 2000 buyers, pool of 10.** Each cell: requests/s, then p99 in ms.

| Strategy | at a time: 10 | at a time: 25 | at a time: 50 | at a time: 100 | at a time: 200 |
|---|---|---|---|---|---|
| `naive` | 1903 / 20.8 | 1991 / 26.8 | 1993 / 39.7 | 1792 / 72.7 | 1940 / 118.1 |
| `row_lock` | 1517 / 74.4 | 1715 / 120.6 | 1687 / 141.6 | 1386 / 172.4 | 1633 / 211.3 |
| `atomic_update` | 2180 / 17.5 | 2099 / 25.3 | 2058 / 37.8 | 1968 / 70.7 | 2071 / 108.1 |
| `redis_counter` | 3819 / 4.0 | 3708 / 16.5 | 3677 / 23.5 | 3404 / 60.7 | 3303 / 97.5 |
| `unit_rows` | 3445 / 5.4 | 3304 / 16.1 | 3058 / 27.3 | 2973 / 53.7 | 2990 / 97.7 |

3 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data: `bench/results/20261121-005711-895ebbe/sweep.json`.

**Connection pool size: 100 units, 1000 buyers, 200 at a time.** Each cell: requests/s, then p99 in ms.

| Strategy | pool of 5 | pool of 10 | pool of 20 | pool of 40 |
|---|---|---|---|---|
| `row_lock` | 2232 / 133.2 | 2042 / 154.2 | 2458 / 124.8 | 2489 / 132.4 |
| `atomic_update` | 3520 / 84.6 | 3835 / 97.0 | 3745 / 97.7 | 3609 / 116.3 |
| `redis_counter` | 4722 / 71.8 | 4466 / 118.7 | 4883 / 175.7 | 5156 / 163.3 |
| `unit_rows` | 3763 / 82.1 | 4113 / 109.3 | 4050 / 155.6 | 3669 / 229.2 |

3 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data: `bench/results/20261121-010047-895ebbe/pool.json`.

**Payment failures**: 500 orders per run, 4 workers. Half of the injected failures take the money and then report an error.

| Payment calls failing | Orders | Paid | Failed, unit returned | Left unresolved | Charges | Double charges | Repeat charges absorbed | Runs breaking a rule |
|---|---|---|---|---|---|---|---|---|
| 0% | 1500 | 1500 | 0 | 0 | 1500 | 0 | 0 | 0 of 3 |
| 10% | 1500 | 1500 | 0 | 0 | 1500 | 0 | 69 | 0 of 3 |
| 30% | 1500 | 1500 | 0 | 0 | 1500 | 0 | 254 | 0 of 3 |

Totals over 3 runs per row. Commit `0e78f8b`. Raw data: `bench/results/20261129-202155-0e78f8b/pipeline.json`.

**Process kills**: a real process is killed with SIGKILL, the buyer retries with the same idempotency key, and a new worker finishes the job.

| Process killed, and when | Kills | Orders created | Ended paid | Charges | Double charges | Rounds breaking a rule |
|---|---|---|---|---|---|---|
| API, inside the checkout transaction | 20 | 20 | 20 | 20 | 0 | 0 of 20 |
| API, after saving the order, before answering | 20 | 20 | 20 | 20 | 0 | 0 of 20 |
| Worker, after the charge, before marking the order paid | 20 | 20 | 20 | 20 | 0 | 0 of 20 |

Commit `5c14950`. Raw data: `bench/results/20261129-203555-5c14950/crash.json`.

**Waiting room**: 100 units, 1000 buyers. With a waiting room, every buyer lines up before the sale opens and 100 are let in per second.

| Setup | Units sold | Units that went to the first 100 in line | Reservation requests in flight at once (peak) | Seconds to sell out | Runs breaking a rule |
|---|---|---|---|---|---|
| No waiting room | 100 | no line | 1000 | 0.335–0.465 | 0 of 3 |
| Waiting room, first come first served | 100 | 99 | 5–8 | 1.07–1.116 | 0 of 3 |
| Waiting room, lottery | 100 | 11–15 | 9–21 | 1.049–1.094 | 0 of 3 |

Lowest to highest over 3 runs per row. The app ran inside the test process, so this shows order and crowding, not speed. Commit `a9a83dc`. Raw data: `bench/results/20261129-214845-a9a83dc/waitroom.json`.

**On the deployed server, over the internet**: 100 units, 1000 buyers, 200 at a time, per-unit rows.

| Run | Units sold | Buyers told sold out | Left afterwards | Seconds | p50 ms | p99 ms |
|---|---|---|---|---|---|---|
| 1 | 100 | 900 | 0 | 15.47 | 2346.0 | 7754.6 |
| 2 | 100 | 900 | 0 | 13.214 | 1628.0 | 9085.3 |
| 3 | 100 | 900 | 0 | 16.231 | 2193.4 | 7093.3 |
| 4 | 100 | 900 | 0 | 15.226 | 2281.5 | 8638.1 |
| 5 | 100 | 900 | 0 | 13.26 | 1474.7 | 6514.5 |

0 of 5 runs had a problem. Judged from outside through the public API (units sold, duplicate holds, stock left); the database rules cannot be read from outside. Timings include the internet between the client and the server (`https://52-14-9-145.sslip.io`, client Darwin 25.5.0 arm64), so they are not comparable with the laptop tables. Commit `4b74b01`. Raw data: `bench/results/20261129-231246-4b74b01/live.json`.
<!-- results:end -->

![p99 latency against concurrency for each strategy](figures/p99_vs_concurrency.png)

## Run it

Needs Docker, [uv](https://docs.astral.sh/uv/) and Python 3.12. The benchmarks
also need [k6](https://k6.io).

Tests:

```
docker compose up -d
uv sync
uv run python -m drop.migrate
uv run pytest -q
```

The whole thing in containers, then a check from outside:

```
docker compose --profile app up -d --build
uv run python scripts/smoke.py http://localhost:8000
```

The page is at http://localhost:8000 and the API docs at
http://localhost:8000/docs.

Benchmarks:

```
uv run python bench/run.py burst
uv run python bench/run.py throughput
uv run python bench/run.py sweep
uv run python bench/run.py pool
uv run python bench/pipeline.py
uv run python bench/crash.py
uv run python bench/waitroom.py
uv run python bench/table.py --readme
uv run python bench/figure.py
```

## Deploy

The demo is one EC2 machine (t3.small, Ubuntu) running the same containers with
[Caddy](https://caddyserver.com) in front for HTTPS. In AWS CloudShell:

```
git clone https://github.com/VICSTIC08/drop.git
sh drop/scripts/aws-launch.sh you@example.com
sh drop/scripts/aws-fixed-ip.sh
```

The first script creates the firewall, the machine and a budget alert. The
machine sets itself up on first boot. Only ports 80 and 443 are open to the
public; the database, Redis and the API are not reachable from outside.
`scripts/aws-teardown.sh` deletes everything.

To run the burst against a deployed copy:

```
LIVE_URL=https://your-server ADMIN_TOKEN=... uv run python bench/live.py
```

## Limits

- Laptop numbers: the load generator shares the machine with the system it is
  measuring. They compare the strategies with each other and nothing more.
- The live run goes over home internet to a 2-CPU server, so its timings are
  slow and say little about the code. It shows the count is right.
- No real accounts or payments. Buyers are random ids and the payment provider
  is a mock that fails on purpose.
- One machine, one database, no backups.
- The waiting room lets people in at a fixed rate even after the stock is gone.

## Stack

Python 3.12, FastAPI, PostgreSQL 18, Redis 8, psycopg 3 (raw SQL, no ORM),
React, TypeScript, Vite, Docker Compose, Caddy, AWS EC2, pytest, k6, GitHub
Actions.

## Licence

MIT
