# Design notes

Why drop is built the way it is, what I gave up for each choice, and what I
would change. The numbers are in the [README](README.md); this file is the
reasoning.

## The problem

100 units, 1,000 buyers, one second. Sell exactly 100, to 100 different people,
once each. Keep that true when a process dies halfway through a purchase and
when the payment provider misbehaves.

## The shape of it

```
browser / load generator
        |
      Caddy            HTTPS, only thing exposed on the server
        |
     FastAPI  ------>  Redis        stock counter (one strategy), waiting
        |                           room line, stock-change announcements
        v
    PostgreSQL         source of truth: drops, stock, holds, orders,
        ^              idempotency keys, jobs
        |
      worker  ------>  mock payment provider (fails on purpose)
```

One purchase:

1. `POST /drops/{id}/reservations` claims a unit and creates a hold that expires.
2. `POST /reservations/{id}/checkout` confirms the hold, creates a pending
   order and queues a payment job, all in one transaction.
3. The worker takes the job, charges, and marks the order paid. If the charge
   fails for good, the order is failed and the unit goes back on sale.
4. A sweeper returns units from holds nobody checked out.

## Decisions

**PostgreSQL is the only source of truth.** Everything that matters is a row.
Redis is allowed to be wrong for a moment and gets repaired from Postgres.
Cost: one database, so it only scales up, not out.

**Raw SQL, no ORM.** The whole project is about which lock a query takes. I
wanted to see every query. Cost: more typing, no models.

**Five reservation strategies behind one interface.** The point was to measure
them against each other, so they share one contract and one test suite. The
naive one is there on purpose as the baseline that oversells.

**Rules enforced in the database.** One live hold per buyer per drop is a
partial unique index, and a hold can only become one order because of a unique
constraint. If the Python has a bug the database still says no.

**The database clock for expiry.** Holds expire by `now()` in Postgres, so two
API processes can never disagree about the time.

**A hold before payment.** Reserving and paying are separate steps. A buyer who
wins the race has time to pay, and a buyer who walks away does not block the
unit forever.

**Idempotency keys on checkout.** Clients retry. The key, a hash of the request
and the answer are stored, so a retry gets the same answer back, not a second
order.

**The job queue lives in Postgres.** "Order created" and "payment job queued"
commit together or not at all. With a separate broker those are two writes and
a crash between them loses a payment or charges for nothing. Cost: nowhere near
the throughput of a real broker. Fine at this size.

**At-least-once jobs, idempotent handler.** A job can run twice (a worker can
die after charging). The payment call carries its own key, so the second
attempt does not charge again.

**Retries with backoff and jitter, then a dead-letter state.** Failing jobs
wait longer each time, with randomness so they do not all come back at once.
After the last attempt the job is parked where a person can see it and the
buyer's unit is returned.

**Crash tests kill real processes.** The failure tests send SIGKILL at named
points, not a raised exception, because a real crash runs no cleanup code.

**A checker, not trust.** `verify.py` reads the final state of the database and
fails the run if any of six rules is broken. It runs after every test,
benchmark and kill, and it does not care which strategy was used.

**Waiting room in front of the database.** A token bucket in Redis lets a fixed
number of buyers through per second. Everyone else is turned away before a
database connection is used.

**Server-sent events for live stock.** The page only needs one-way updates, so
a plain HTTP stream is enough and WebSockets would be extra. One database read
per change is shared by every viewer.

**One machine on AWS.** Compose on a single EC2 instance with Caddy for HTTPS.
I can explain every part of it. Cost: single point of failure, no backups.

## What surprised me

- I expected the Redis strategy's slow tail in the burst test to come from
  requests waiting for a database connection. Making the pool bigger made the
  tail worse, so that was wrong. I have not found the real cause yet.
- The one-statement `UPDATE` is correct and fast. Row locking is correct and
  the slowest of the safe ones. Per-unit rows with `SKIP LOCKED` got close to
  Redis without needing a second system.
- First come first served gave 99 of 100 units to the first 100 in line, not
  100. Buyers poll for their turn, so one can miss a beat.

## What it does not do

No real accounts, no real payments, one region, one database, one API process
per container. The benchmark numbers are from a laptop where the load generator
shares the CPU with the system, so they compare the strategies with each other
and nothing else.

## At 100 times the load

- Several API machines behind a load balancer. The API holds no state, so this
  part is easy.
- A managed database with a replica and backups. Reads for the drop page go to
  the replica.
- Split by drop: each drop's stock is independent, so drops can live on
  different databases.
- A real message broker for payments once the jobs table becomes the hot spot.
- The waiting room matters more, not less: it is what keeps the crowd off the
  database.

## What I would do differently

- Benchmark from a separate machine from the start.
- Stop borrowing a database connection for requests Redis has already refused.
- Slow the waiting room down when stock runs out, so people are not let in to
  be told it is gone.
