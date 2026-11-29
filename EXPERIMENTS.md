# Experiments

What I expected before each experiment and what the runs showed. The tables are
in the [README](README.md); the raw files are in `bench/results/`.

Everything except the last experiment ran on one laptop (Apple Silicon, 8 CPUs)
with the load generator on the same machine.

## 1. Does it oversell?

100 units, 1,000 buyers, 200 at a time, 5 runs per strategy.

Expected: the naive version oversells, the other four do not.

Result: as expected. Naive sold 986 to 996 units in 5 of 5 runs. Row lock,
one-statement update, Redis counter and per-unit rows each sold exactly 100 in
5 of 5.

Not expected: in the throughput run, where there is a unit for every buyer,
naive sold the right number but still broke a rule in 5 of 5 runs. Its stock
counter no longer matched what had been sold. So "sold the right amount" is not
enough of a check.

## 2. How fast, and how bad is the tail?

2,000 units, 2,000 buyers, 50 at a time, 5 runs.

Expected: row lock is the slowest safe version because every buyer waits on the
same row. Per-unit rows beats it. I did not know whether per-unit rows could
keep up with Redis on one machine.

Result: row lock 1,529 requests/s with p99 117.1 ms. Per-unit rows 3,142 with
p99 29.0 ms, about twice the throughput and a quarter of the tail. Redis was
ahead at 3,538 with p99 25.2 ms, so per-unit rows got to 89% of Redis.

## 3. What happens as the crowd grows?

Same drop, 10 to 200 buyers at a time, 3 runs each.

Expected: row lock's p99 grows fastest.

Result: it did, and it was the worst at every level: 74.4 ms at 10 at a time,
211.3 ms at 200. Per-unit rows went from 5.4 to 97.7 ms and Redis from 4.0 to
97.5 ms, so at 200 at a time those two were the same within noise.

## 4. Is the bottleneck the query or the connections?

The burst again with a pool of 5, 10, 20 and 40 database connections, 3 runs.

Expected: Redis had the best throughput in the burst but a worse p99 than the
one-statement update (125.1 ms against 85.4 ms). I thought its requests were
waiting for one of 10 connections, so a bigger pool should fix the tail.

Result: wrong. Throughput stayed roughly flat and the tail got worse with a
bigger pool: Redis p99 went from 71.8 ms at 5 connections to 163.3 ms at 40,
per-unit rows from 82.1 ms to 229.2 ms. More connections competing for the same
8 CPUs would explain it, but this experiment does not prove that, and with 3
runs per cell it is noisy. Open question.

## 5. Does checkout survive a bad payment provider?

500 orders per run, 4 workers, 0%, 10% and 30% of payment calls failing, 3 runs
each. Half of the failures take the money and then report an error.

Expected: every order ends paid exactly once.

Result: 4,500 orders, 4,500 paid, 4,500 charges, 0 double charges, 0 left
unresolved. At 30% the payment provider's idempotency key absorbed 254 repeat
charge attempts. Those are the ones that would have charged someone twice.

## 6. Does it survive being killed?

A real API or worker process is killed with `SIGKILL` at three points, 20 times
each: inside the checkout transaction, after the order is saved but before the
buyer gets an answer, and after the charge but before the order is marked paid.
The buyer retries with the same key and a new worker picks up the job.

Expected: nothing lost, nothing paid twice.

Result: 60 kills, 60 orders paid, 60 charges, 0 rule violations.

## 7. What does a waiting room change?

100 units, 1,000 buyers, 100 let in per second, 3 runs each of no waiting room,
first come first served, and lottery. The app runs inside the test process, so
this measures order and crowding, not speed.

Expected: far fewer requests reach the reservation step at once. First come
first served gives the units to the first 100 in line. The lottery gives the
first 100 about 10 of them, which is what chance predicts.

Result: requests in flight at once went from 1,000 to between 5 and 21. The
lottery gave the first 100 buyers 11 to 15 units. First come first served gave
them 99 of 100, not 100, in all 3 runs. I think that is because buyers ask for
their place at intervals, so one early buyer can ask a moment after a later
one. I have not measured that directly. Selling out took about 1.1 s with a
waiting room against 0.3 to 0.5 s without.

## 8. Does it hold on a real server?

The burst from my laptop to the deployed server (one t3.small in Ohio, HTTPS,
per-unit rows), 5 runs.

Expected: exactly 100 sold. Slower than the laptop runs.

Result: 100 sold and 900 told "sold out" in 5 of 5 runs, no duplicate holds,
0 left afterwards. Each run took 13 to 16 s, with p50 between 1.5 and 2.3 s and
p99 between 6.5 and 9.1 s. That is far slower than on the laptop. The requests
cross home internet, go through HTTPS and a proxy, and land on a 2-CPU machine
running everything. I have not worked out which of those costs the most.
Only what is visible through the public API was checked here; the six database
rules were not.

## Not done

- The k6 benchmarks from a separate load machine against the server.
- An experiment where a share of buyers abandon their holds. Expiry is covered
  by tests, not by a measured run.
