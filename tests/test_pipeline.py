"""Payment happens after checkout, in a worker, against a provider that fails on purpose."""

import asyncio
import random

import pytest

from drop import failpoints
from drop.strategies import STRATEGY_NAMES
from drop.verify import verify_drop
from drop.worker import backoff_seconds, claim_job, run_one_job


def _order_status(db, order_id: str) -> str:
    return db.execute("SELECT status FROM orders WHERE id = %s", (order_id,)).fetchone()[0]


def _job(db) -> tuple:
    return db.execute("SELECT status, attempts, last_error FROM jobs").fetchone()


def _charges(db) -> int:
    return db.execute("SELECT count(*) FROM payment_charges").fetchone()[0]


async def test_worker_charges_once_and_marks_the_order_paid(client, make_drop, buy, work, db):
    drop = await make_drop(strategy="unit_rows", price_cents=2500)
    _, order = await buy(drop["id"])
    assert order["status"] == "pending"

    handled = await work()

    assert handled == 1
    assert (await client.get(f"/orders/{order['id']}")).json()["status"] == "paid"
    assert db.execute("SELECT amount_cents FROM payment_charges").fetchall() == [(2500,)]
    assert _job(db)[:2] == ("succeeded", 1)
    assert verify_drop(db, drop["id"]).ok


async def test_a_temporary_failure_is_retried_until_it_works(make_drop, buy, work, app_state, db):
    drop = await make_drop(strategy="unit_rows")
    _, order = await buy(drop["id"])
    app_state.payments.plan.extend(["unavailable", "unavailable", "ok"])

    await work()

    assert _order_status(db, order["id"]) == "paid"
    assert _job(db)[:2] == ("succeeded", 3)
    assert _charges(db) == 1
    assert verify_drop(db, drop["id"]).ok


async def test_a_timeout_after_the_money_was_taken_does_not_charge_twice(
    make_drop, buy, work, app_state, db
):
    """The dangerous failure: the charge went through but we were told it failed.

    The retry sends the same idempotency key, so the provider recognises the
    charge it already made and takes no second payment.
    """
    drop = await make_drop(strategy="unit_rows")
    _, order = await buy(drop["id"])
    app_state.payments.plan.extend(["timeout_after_charge"])

    await work()

    assert _order_status(db, order["id"]) == "paid"
    assert _job(db)[:2] == ("succeeded", 2)
    assert _charges(db) == 1
    assert app_state.payments.calls == 2
    assert verify_drop(db, drop["id"]).ok


@pytest.mark.parametrize("strategy", sorted(STRATEGY_NAMES))
async def test_a_declined_card_fails_the_order_and_returns_the_unit(
    client, make_drop, buy, work, app_state, db, strategy
):
    drop = await make_drop(total_units=1, strategy=strategy)
    _, order = await buy(drop["id"])
    assert (await client.get(f"/drops/{drop['id']}")).json()["available"] == 0
    app_state.payments.plan.extend(["decline"])

    await work()

    assert _order_status(db, order["id"]) == "failed"
    assert _job(db) == ("dead", 1, "card declined")
    assert _charges(db) == 0
    assert (await client.get(f"/drops/{drop['id']}")).json()["available"] == 1
    report = verify_drop(db, drop["id"])
    assert report.ok, report.violations
    assert report.live_holds == 0
    _, second_order = await buy(drop["id"])
    assert second_order["status"] == "pending", "the returned unit can be bought by someone else"


async def test_giving_up_after_too_many_failures_dead_letters_the_job(
    client, make_drop, buy, work, app_state, db
):
    drop = await make_drop(total_units=1, strategy="row_lock")
    _, order = await buy(drop["id"])
    db.execute("UPDATE jobs SET max_attempts = 3")
    app_state.payments.plan.extend(["unavailable"] * 3)

    await work()

    assert _order_status(db, order["id"]) == "failed"
    status, attempts, last_error = _job(db)
    assert (status, attempts) == ("dead", 3)
    assert "gave up after 3 attempts" in last_error
    assert verify_drop(db, drop["id"]).ok
    dead = (await client.get("/admin/dead-jobs")).json()
    assert [job["payload"]["order_id"] for job in dead] == [order["id"]]


async def test_before_giving_up_the_worker_asks_whether_the_charge_went_through(
    make_drop, buy, work, app_state, db
):
    """Every attempt 'failed', but the first one actually took the money.

    Failing the order here would keep a customer's payment and give them nothing.
    Asking the provider directly finds the charge, so the order is marked paid.
    """
    drop = await make_drop(strategy="row_lock")
    _, order = await buy(drop["id"])
    db.execute("UPDATE jobs SET max_attempts = 1")
    app_state.payments.plan.extend(["timeout_after_charge"])

    await work()

    assert _order_status(db, order["id"]) == "paid"
    assert _charges(db) == 1
    assert verify_drop(db, drop["id"]).ok


async def test_worker_dying_after_charging_loses_nothing_and_charges_once(
    make_drop, buy, work, app_state, db
):
    """The crash that matters most: money taken, then the worker dies.

    Nothing recorded that the order was paid. The job is still marked "running"
    under a lock. When the lock runs out another worker takes the job, asks the
    provider to charge again with the same key (no second charge), and finishes.
    """
    drop = await make_drop(strategy="unit_rows")
    _, order = await buy(drop["id"])

    async def die():
        raise failpoints.Crash

    failpoints.set_hook("worker.after_charge", die)
    with pytest.raises(failpoints.Crash):
        await work()
    failpoints.clear()

    assert _order_status(db, order["id"]) == "pending"
    assert _charges(db) == 1
    assert _job(db)[0] == "running"
    assert verify_drop(db, drop["id"]).ok, "mid-flight is not a violation: the job is still live"
    assert await work() == 0, "the dead worker's lock has not run out yet"

    db.execute("UPDATE jobs SET locked_until = now() - interval '1 second'")
    await work()

    assert _order_status(db, order["id"]) == "paid"
    assert _charges(db) == 1
    assert _job(db)[:2] == ("succeeded", 2)
    assert verify_drop(db, drop["id"]).ok


async def test_three_workers_at_once_pay_every_order_exactly_once(make_drop, buy, app_state, db):
    drop = await make_drop(total_units=30, strategy="unit_rows")
    for _ in range(30):
        await buy(drop["id"])
    app_state.payments.rates = {"unavailable": 0.3, "timeout_after_charge": 0.2}
    app_state.payments.random = random.Random(7)

    async def worker() -> None:
        while await run_one_job(
            app_state.pool, app_state.strategies, app_state.payments, backoff_base=0
        ):
            pass

    await asyncio.gather(worker(), worker(), worker())
    await worker()

    paid, failed = (
        db.execute("SELECT count(*) FROM orders WHERE status = %s", (s,)).fetchone()[0]
        for s in ("paid", "failed")
    )
    assert paid + failed == 30
    assert _charges(db) == paid
    report = verify_drop(db, drop["id"])
    assert report.ok, report.violations


async def test_a_job_waiting_for_its_retry_time_is_not_taken_early(make_drop, buy, app_state, db):
    drop = await make_drop(strategy="unit_rows")
    await buy(drop["id"])
    db.execute("UPDATE jobs SET run_at = now() + interval '1 hour'")

    assert await claim_job(app_state.pool) is None


async def test_handling_a_job_whose_order_is_already_settled_does_nothing(
    make_drop, buy, work, app_state, db
):
    drop = await make_drop(strategy="unit_rows")
    _, order = await buy(drop["id"])
    await work()
    db.execute("UPDATE jobs SET status = 'queued'")

    await work()

    assert _order_status(db, order["id"]) == "paid"
    assert _charges(db) == 1
    assert app_state.payments.calls == 1


def test_backoff_doubles_each_time_up_to_a_cap():
    no_jitter = random.Random()
    no_jitter.uniform = lambda low, high: high
    waits = [backoff_seconds(attempt, 0.5, no_jitter) for attempt in range(1, 9)]
    assert waits == [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


def test_backoff_jitter_spreads_retries_between_half_and_full():
    rng = random.Random(1)
    waits = [backoff_seconds(3, 1.0, rng) for _ in range(200)]
    assert all(2.0 <= wait <= 4.0 for wait in waits)
    assert max(waits) - min(waits) > 1.0
