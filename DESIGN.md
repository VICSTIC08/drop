# Design

```
browser
   |
 Caddy (HTTPS)
   |
FastAPI ------> Redis
   |
Postgres
   |
worker -------> payment provider (mock)
```

Postgres is the source of truth. Redis runs the waiting room, the live stock
updates, and one of the five strategies. If Redis and Postgres disagree,
Postgres wins and Redis gets fixed.

Buying is two steps. Reserving puts a two minute hold on one unit. Checking out
turns the hold into an order and adds a payment job in the same transaction, so
a crash can never leave an order with no job. A worker then charges the card.
If the card fails for good, the order is cancelled and the unit goes back on
sale. Holds that nobody checks out expire and get swept back too.

Clients retry, so checkout takes an idempotency key. Sending the same request
twice gives back the same order. The worker can also end up running a job twice
if it dies at the wrong moment, so the payment call has its own key and the
second try doesn't charge again.

The rules that matter are enforced by the database with unique indexes, not
just in Python. After every test and benchmark, `verify.py` checks the final
state for oversells, lost units and double charges.

The crash tests kill the real process with SIGKILL at a few points in checkout.
Raising an exception isn't the same thing, because cleanup code still runs.

The live demo runs a whole sale inside the API process, through the real
endpoints. Its orders go to their own job queue with their own workers, so a
visitor who turns on payment failures never touches a real order. Only one sale
runs at a time, and everyone watching sees the same one.

It all runs on one AWS machine with Docker Compose. That keeps it simple, but
there are no backups and nothing to fail over to. Next I'd add backups, a
second server, and run the benchmarks from a separate machine.
