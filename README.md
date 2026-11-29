# drop

[![CI](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml/badge.svg)](https://github.com/VICSTIC08/drop/actions/workflows/ci.yml)

A flash-sale backend that cannot oversell. 100 units go on sale, 1,000 buyers
click at the same moment, and exactly 100 units are sold, to 100 different
people, once each.

The same problem appears whenever many people compete for a limited thing:
concert tickets, seat selection, limited product releases, appointment slots.

This repository implements five ways to reserve stock behind one interface,
from a naive version that oversells to per-unit rows with `SKIP LOCKED`, and
measures each one for correctness, throughput and tail latency. Every number
below is generated from the raw benchmark files in `bench/results/`.

**Live demo:** https://3-143-227-253.sslip.io (one small AWS machine, so be
gentle). Design notes are in [DESIGN.md](DESIGN.md).

## Results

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

### What the numbers show

- **The naive strategy oversold in every run.** With 100 units and 1,000 buyers
  it sold 986 to 996 units, in 5 of 5 runs. The four safe strategies sold
  exactly 100 in 5 of 5 runs each.
- **A naive strategy can also be wrong without overselling.** In the throughput
  test, where there is a unit for every buyer, it sold the right number but
  broke the conservation rule in 5 of 5 runs: its stock counter no longer
  matched what had been sold.
- **One row per unit beat the single row lock.** `unit_rows` handled about twice
  the requests per second of `row_lock` (3,142 against 1,529) with a p99 about a
  quarter as long (29.0 ms against 117.1 ms). `row_lock` had the worst p99 at
  every concurrency level, from 74.4 ms at 10 buyers at a time to 211.3 ms at 200.
- **Keeping everything in PostgreSQL cost little against Redis.** `unit_rows`
  reached 89% of the throughput of `redis_counter` (3,142 against 3,538
  requests/s), and at 200 buyers at a time their p99 was the same within noise
  (97.7 ms and 97.5 ms). `unit_rows` gets there without writing to two systems.
- **The simplest correct strategy had the best tail in the burst.**
  `atomic_update`, one SQL statement, had the lowest burst p99 (85.4 ms).
  `redis_counter` answered the most requests per second (4,413) but its p99 was
  125.1 ms.
- **A bigger connection pool did not help, and made the tail worse.** I expected
  the Redis tail to come from requests waiting for one of 10 database
  connections. The pool test contradicts that: going from 5 to 40 connections
  left throughput roughly flat and raised p99 for `redis_counter` (71.8 ms to
  163.3 ms) and `unit_rows` (82.1 ms to 229.2 ms). One explanation consistent
  with this is that more connections mean more work competing for the same 8
  CPUs, which the load generator also shares. This test does not prove that
  cause; it has 3 runs per cell and the runs are noisy.
- **Every order was paid exactly once, even with 30% of payment calls failing.**
  Across 4,500 orders (500 per run, 3 runs at each of 0%, 10% and 30% injected
  failures, 4 workers), all 4,500 ended paid with exactly one charge each: 0
  double charges, 0 orders left unresolved, 0 runs breaking a rule. At 30%, the
  provider's idempotency key absorbed 254 repeat charge attempts that would
  otherwise have charged a buyer twice.
- **Killing real processes mid-checkout lost nothing.** A real API or worker
  process was killed with `SIGKILL` 60 times: 20 times inside the checkout
  transaction, 20 times after the order was saved but before the buyer got an
  answer, and 20 times after the charge but before the order was marked paid.
  Every one of the 60 orders ended paid with exactly one charge: 0 lost orders,
  0 duplicate orders, 0 double charges, 0 rounds breaking a rule.
- **A waiting room cut the crowd at the database from 1,000 requests to at most
  21, and decided who wins.** With no waiting room, all 1,000 reservation
  requests were in flight at once. With one letting in 100 buyers a second, the
  peak was 5 to 8 (first come first served) and 9 to 21 (lottery). First come
  first served gave 99 of the 100 units to the first 100 buyers in line in 3 of
  3 runs; the 100th went to buyer 101 or 102, because buyers check their place
  at intervals and one early buyer checked after a later one. The lottery gave
  those first 100 buyers 11 to 15 units, close to the 10 that chance predicts.
  The price is time: the stock sold out in 1.05 to 1.12 s with a waiting room
  against 0.34 to 0.47 s without. All 9 runs sold exactly 100 and broke no
  rule. The app ran inside the test process, so these show order and crowding,
  not speed.

## The five strategies

All five implement the same `reserve(drop, buyer)` contract and pass the same
test suite when buyers arrive one at a time. They differ only in how they stop
two buyers from taking the same unit.

| Strategy | How it claims a unit | What it costs |
|---|---|---|
| `naive` | Read the stock, decide in Python, write the new number back | Two buyers can read the same number before either writes. It oversells. Kept as the control group |
| `row_lock` | The same, but the read takes a row lock (`SELECT ... FOR UPDATE`) | Correct. Every buyer queues behind one row |
| `atomic_update` | Check and subtract in one statement (`UPDATE ... WHERE available > 0`) | Correct, one round trip fewer. Still one hot row |
| `redis_counter` | An atomic Lua script in Redis decides; the hold is then saved in PostgreSQL | Fast, and sold-out buyers never reach the database. But one purchase now writes to two systems that cannot commit together |
| `unit_rows` | One row per unit; each buyer locks a different free row (`FOR UPDATE SKIP LOCKED`) | Correct and all in PostgreSQL, with no single hot row. Can say "sold out" slightly early while the last units are locked by requests that later fail |

`unit_rows` is modelled on the pattern Shopify Engineering described in May 2026
for moving inventory reservations from Redis into their SQL database. This is a
small PostgreSQL version of the idea, not a reproduction of their system.

## How correctness is judged

After every test and every benchmark run, a checker (`src/drop/verify.py`) looks
only at the final rows in the database and tests six rules. It does not know
which strategy ran.

1. **No oversell.** Live holds never exceed the units for sale.
2. **One per customer.** No buyer holds two units of the same drop. A partial
   unique index enforces this in the database itself.
3. **Conservation.** Live holds plus remaining stock equals the units for sale.
   This catches units that silently go missing.
4. **Orders match.** Every checked-out hold has exactly one open order.
5. **Money matches.** Every paid order has exactly one charge at the payment
   provider, and no charge exists for an order that is not paid.
6. **Nothing is lost.** Every unpaid order still has a job that will pay it.

Two races are forced to happen every time in the test suite instead of being
left to luck:

- **The lost update.** A pause point holds two buyers after both have read
  "1 left". Both then write "0 left" and both get the unit.
- **The dual write.** The request is killed after Redis has given out a unit and
  before PostgreSQL has recorded who got it. The checker reports one missing
  unit, and `src/drop/reconcile.py` repairs the counter from PostgreSQL.

## Holds expire

A reservation is a hold with a deadline. If the buyer does not check out in
time, a background sweeper marks the hold expired and returns the unit to
stock. Several sweepers can run at once without returning a unit twice, and a
hold can be checked out or expired but never both, because both paths read the
database clock.

## Checkout survives failure

Paying is slow and unreliable, so checkout does not wait for it. In one database
transaction it confirms the hold, creates a pending order and queues a payment
job, then answers `202 Accepted`. A worker takes the payment afterwards.

- **Idempotency keys.** A buyer who retries a checkout with the same
  `Idempotency-Key` gets the original answer back. Twenty simultaneous retries
  create one order and one job.
- **Retries with backoff.** A failed payment call is retried with exponentially
  growing, jittered waits.
- **Dead-letter queue.** A job that can never succeed is parked where it can be
  read (`GET /admin/dead-jobs`), the order is failed, and its unit goes back on
  sale.
- **The provider is idempotent too.** The mock payment provider can take the
  money and then report an error. The retry carries the same key, so it charges
  once.
- **A dead worker loses nothing.** If the worker dies after the charge and
  before the order is marked paid, the job's lock runs out and another worker
  finishes it without a second charge.
- **Real processes are killed to prove it.** The test suite starts the API and
  the worker as separate programs and kills them with `SIGKILL` at four points:
  inside the checkout transaction, just after it commits, after the charge, and
  between the Redis and PostgreSQL writes. After each kill the database is
  checked against the six rules.

## Waiting room

A drop can be given a waiting room and an opening time. Buyers line up in Redis
before the sale opens, and once it opens a set number per second are let
through to the reservation endpoint. Everyone else is answered from Redis
alone, so a crowd standing in line costs the database nothing.

- One Lua script lets the next buyers in and answers the caller. It works like a
  token bucket: time passing earns admissions at the drop's rate, capped at one
  second's worth so a quiet spell cannot turn into a flood. It runs inside
  Redis, so it stays correct with several copies of the API.
- The order is first come first served, or a lottery in which every buyer who
  lined up before the opening gets a random place.
- A buyer whose turn has not come is refused with `403` before a database
  connection is borrowed. A turn expires if it is not used.

`bench/waitroom.py` sells the same drop with no waiting room, with first come
first served, and with a lottery, and records who won, how many reservation
requests were in flight at once, and the six rules.

## Live stock and the web page

`GET /drops/{id}/events` is a Server-Sent Events stream: the browser keeps one
connection open and the server writes the stock number down it when it changes.

- Whatever changes the stock (a reservation, an expired hold, a failed payment
  in the separate worker process) publishes a small message on a Redis channel.
- Each API process holds one Redis subscription for all drops. For each drop
  being watched it reads the stock once per change and hands the same answer to
  every viewer, at most ten times a second.
- Redis pub/sub does not redeliver a missed message, so the stock is also
  re-read every few seconds. A viewer can be briefly out of date, never stuck.

The page in `web/` (React and TypeScript, built with Vite) shows the live
number, the buyer's place in line, the hold countdown and the payment result.
The API serves the built page itself, so page and API share one address.

## Run it yourself

Requires Docker, [uv](https://docs.astral.sh/uv/), Python 3.12 and, for the
benchmarks, [k6](https://k6.io).

```
docker compose up -d
uv sync
uv run python -m drop.migrate
uv run pytest -q
```

Or run the whole system in containers (database, Redis, migrations, API and a
separate payment worker), then check it end to end from the outside:

```
docker compose --profile app up -d --build
uv run python scripts/smoke.py http://localhost:8000
```

Then open http://localhost:8000 for the web page. On a server the public can
reach, set `ADMIN_TOKEN` so that only you can create drops.

To develop without the containers, start the API yourself and open the
interactive docs at http://localhost:8000/docs:

```
uv run uvicorn drop.main:app --reload
```

### Put it on a server

The demo runs on one AWS EC2 machine (t3.small, Ubuntu). In AWS CloudShell:

```
git clone https://github.com/VICSTIC08/drop.git
sh drop/scripts/aws-launch.sh you@example.com
```

That creates a firewall with only the web ports open to the public, starts the
machine, and sets a budget alert for the email given. On its first boot the
machine installs Docker, clones this repo and runs `scripts/server.sh`, which
starts the same containers as above plus [Caddy](https://caddyserver.com) in
front for HTTPS. The database, Redis and the API are not reachable from outside;
Caddy is the only way in. `scripts/aws-teardown.sh` deletes the machine.

Reproduce the benchmarks, tables and figure:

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

## Limits of these numbers

- The load generator, the API and both databases share one laptop, so the load
  generator competes with the system it is measuring. The numbers compare the
  strategies with each other. They say nothing about production scale.
- The API is a single Python process.
- The demo is one machine with the database on its own disk and no backups. If
  the machine goes, so does the data.
- Buyers are opaque IDs sent in a header. There are no accounts, and the
  payment provider is a mock that fails on purpose.
- Every reservation borrows a PostgreSQL connection, including the ones the
  Redis strategy turns away, which understates what that strategy could do.
- The waiting-room experiment runs the app inside the test process. It shows
  order and crowding, not speed.
- The waiting room lets buyers in at a fixed rate. It does not slow down when
  the stock is gone, and a lottery is only fair among buyers who lined up before
  the opening.

## What is next

A public "try to make it oversell" event on the live demo, and re-running the
benchmarks against the server from a separate load machine.

## Stack

Python 3.12, FastAPI, PostgreSQL 18, Redis 8, psycopg 3 (raw SQL, no ORM),
React, TypeScript, Vite, Docker Compose, Caddy, AWS EC2, pytest, k6,
GitHub Actions.

## Licence

MIT
