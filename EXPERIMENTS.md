# Experiments

Everything here ran on my laptop (Apple Silicon, 8 cores) with the load
generator on the same machine, except the live server run. The numbers are good
for comparing the strategies with each other and not much else.

The tables are generated from `bench/results/` by `bench/table.py`. No number
was typed by hand.

## What I found

The naive version oversold every time, selling 986 to 996 units out of 100. The
other four never oversold.

Row locking is correct but slow, because every buyer waits on the same row.
Giving each unit its own row and using `SKIP LOCKED` doubled the throughput and
cut p99 to about a quarter. It reached 89% of the Redis version without needing
Redis.

I thought a bigger connection pool would fix the slow tail on the Redis
version. It made it worse, and I haven't figured out why.

Checkout held up. 4,500 orders with up to 30% of payments failing, and 60
processes killed mid-checkout, all ended with every order paid exactly once.

The waiting room cut requests in flight at once from 1,000 to at most 21. First
come first served gave 99 of the 100 units to the first 100 people in line,
not 100. My guess is one early buyer checked for their turn a moment late.

On the live server it sold exactly 100 in all 5 runs, but each run took about
15 seconds. I haven't worked out where that time goes.

## Running them

```
uv run python bench/run.py burst
uv run python bench/run.py throughput
uv run python bench/run.py sweep
uv run python bench/run.py pool
uv run python bench/pipeline.py
uv run python bench/crash.py
uv run python bench/waitroom.py
uv run python bench/table.py --readme
```

## Tables

<!-- results:start -->
### Burst

100 units, 1000 buyers, 200 at a time, pool of 10 connections.

| Strategy | Sold (min–max) | Oversold (min–max) | Runs breaking a rule | Requests/s | p50 ms | p99 ms |
|---|---|---|---|---|---|---|
| `naive` | 986–996 | 886–896 | 5 of 5 | 1034 | 112.0 | 292.2 |
| `row_lock` | 100–100 | 0–0 | 0 of 5 | 2239 | 65.3 | 118.3 |
| `atomic_update` | 100–100 | 0–0 | 0 of 5 | 3811 | 38.8 | 85.4 |
| `redis_counter` | 100–100 | 0–0 | 0 of 5 | 4413 | 30.9 | 125.1 |
| `unit_rows` | 100–100 | 0–0 | 0 of 5 | 4090 | 38.1 | 103.9 |

5 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data in `bench/results/20261121-004951-895ebbe/burst.json`.

### Throughput

2000 units, 2000 buyers, 50 at a time, pool of 10 connections.

| Strategy | Sold (min–max) | Oversold (min–max) | Runs breaking a rule | Requests/s | p50 ms | p99 ms |
|---|---|---|---|---|---|---|
| `naive` | 2000–2000 | 0–0 | 5 of 5 | 1607 | 24.6 | 88.9 |
| `row_lock` | 2000–2000 | 0–0 | 0 of 5 | 1529 | 27.3 | 117.1 |
| `atomic_update` | 2000–2000 | 0–0 | 0 of 5 | 1978 | 23.7 | 40.6 |
| `redis_counter` | 2000–2000 | 0–0 | 0 of 5 | 3538 | 13.3 | 25.2 |
| `unit_rows` | 2000–2000 | 0–0 | 0 of 5 | 3142 | 15.2 | 29.0 |

5 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data in `bench/results/20261121-005345-895ebbe/throughput.json`.

### Rising concurrency

2000 units, 2000 buyers, pool of 10. Each cell is requests/s, then p99 in ms.

| Strategy | at a time: 10 | at a time: 25 | at a time: 50 | at a time: 100 | at a time: 200 |
|---|---|---|---|---|---|
| `naive` | 1903 / 20.8 | 1991 / 26.8 | 1993 / 39.7 | 1792 / 72.7 | 1940 / 118.1 |
| `row_lock` | 1517 / 74.4 | 1715 / 120.6 | 1687 / 141.6 | 1386 / 172.4 | 1633 / 211.3 |
| `atomic_update` | 2180 / 17.5 | 2099 / 25.3 | 2058 / 37.8 | 1968 / 70.7 | 2071 / 108.1 |
| `redis_counter` | 3819 / 4.0 | 3708 / 16.5 | 3677 / 23.5 | 3404 / 60.7 | 3303 / 97.5 |
| `unit_rows` | 3445 / 5.4 | 3304 / 16.1 | 3058 / 27.3 | 2973 / 53.7 | 2990 / 97.7 |

3 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data in `bench/results/20261121-005711-895ebbe/sweep.json`.

### Pool size

100 units, 1000 buyers, 200 at a time. Each cell is requests/s, then p99 in ms.

| Strategy | pool of 5 | pool of 10 | pool of 20 | pool of 40 |
|---|---|---|---|---|
| `row_lock` | 2232 / 133.2 | 2042 / 154.2 | 2458 / 124.8 | 2489 / 132.4 |
| `atomic_update` | 3520 / 84.6 | 3835 / 97.0 | 3745 / 97.7 | 3609 / 116.3 |
| `redis_counter` | 4722 / 71.8 | 4466 / 118.7 | 4883 / 175.7 | 5156 / 163.3 |
| `unit_rows` | 3763 / 82.1 | 4113 / 109.3 | 4050 / 155.6 | 3669 / 229.2 |

3 runs per row, median shown. Commit `895ebbe`, Darwin 25.5.0 arm64, 8 CPUs, PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Raw data in `bench/results/20261121-010047-895ebbe/pool.json`.

### Payment failures

500 orders per run, 4 workers. Half of the injected failures take the money and then report an error.

| Payment calls failing | Orders | Paid | Failed, unit returned | Left unresolved | Charges | Double charges | Repeat charges absorbed | Runs breaking a rule |
|---|---|---|---|---|---|---|---|---|
| 0% | 1500 | 1500 | 0 | 0 | 1500 | 0 | 0 | 0 of 3 |
| 10% | 1500 | 1500 | 0 | 0 | 1500 | 0 | 69 | 0 of 3 |
| 30% | 1500 | 1500 | 0 | 0 | 1500 | 0 | 254 | 0 of 3 |

Totals over 3 runs per row. Commit `0e78f8b`. Raw data in `bench/results/20261129-202155-0e78f8b/pipeline.json`.

### Process kills

A real process is killed with SIGKILL, the buyer retries with the same idempotency key, and a new worker finishes the job.

| Process killed, and when | Kills | Orders created | Ended paid | Charges | Double charges | Rounds breaking a rule |
|---|---|---|---|---|---|---|
| API, inside the checkout transaction | 20 | 20 | 20 | 20 | 0 | 0 of 20 |
| API, after saving the order, before answering | 20 | 20 | 20 | 20 | 0 | 0 of 20 |
| Worker, after the charge, before marking the order paid | 20 | 20 | 20 | 20 | 0 | 0 of 20 |

Commit `5c14950`. Raw data in `bench/results/20261129-203555-5c14950/crash.json`.

### Waiting room

100 units, 1000 buyers. With a waiting room, every buyer lines up before the sale opens and 100 are let in per second.

| Setup | Units sold | Units that went to the first 100 in line | Reservation requests in flight at once (peak) | Seconds to sell out | Runs breaking a rule |
|---|---|---|---|---|---|
| No waiting room | 100 | no line | 1000 | 0.335–0.465 | 0 of 3 |
| Waiting room, first come first served | 100 | 99 | 5–8 | 1.07–1.116 | 0 of 3 |
| Waiting room, lottery | 100 | 11–15 | 9–21 | 1.049–1.094 | 0 of 3 |

Lowest to highest over 3 runs per row. The app ran inside the test process, so this shows order and crowding, not speed. Commit `a9a83dc`. Raw data in `bench/results/20261129-214845-a9a83dc/waitroom.json`.

### Live server

Over the internet, 100 units, 1000 buyers, 200 at a time, per-unit rows.

| Run | Units sold | Buyers told sold out | Left afterwards | Seconds | p50 ms | p99 ms |
|---|---|---|---|---|---|---|
| 1 | 100 | 900 | 0 | 15.47 | 2346.0 | 7754.6 |
| 2 | 100 | 900 | 0 | 13.214 | 1628.0 | 9085.3 |
| 3 | 100 | 900 | 0 | 16.231 | 2193.4 | 7093.3 |
| 4 | 100 | 900 | 0 | 15.226 | 2281.5 | 8638.1 |
| 5 | 100 | 900 | 0 | 13.26 | 1474.7 | 6514.5 |

0 of 5 runs had a problem. Checked from outside through the API, so the database rules were not checked here. Timings include my home internet, so they don't compare with the laptop tables. Commit `4b74b01`. Raw data in `bench/results/20261129-231246-4b74b01/live.json`.
<!-- results:end -->
