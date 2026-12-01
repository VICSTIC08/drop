"""The worker: takes jobs off the queue and does them, surviving failures.

A job is delivered AT LEAST ONCE: if a worker dies halfway, the job's lock runs
out and another worker picks it up, so the work may be attempted twice. That is
only safe because the work itself is idempotent: charging the same order twice
charges it once, and marking a paid order paid changes nothing.
At-least-once delivery + idempotent work = each order is paid exactly once.

Run a standalone worker with: python -m drop.worker
"""

import asyncio
import logging
import random
from dataclasses import dataclass

from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis

from drop import config, failpoints
from drop.db import make_pool
from drop.payments import MockPaymentProvider, PaymentDeclined, PaymentUnavailable
from drop.strategies import build_strategies
from drop.strategies.base import ReservationStrategy

log = logging.getLogger("drop.worker")

BACKOFF_CAP_SECONDS = 30.0


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    payload: dict
    attempts: int
    max_attempts: int


def backoff_seconds(attempt: int, base: float, rng: random.Random | None = None) -> float:
    """How long to wait before retry number `attempt` (1 = first retry).

    Exponential: each retry waits twice as long as the one before, up to a cap, so
    a struggling provider gets breathing room instead of a flood. Jitter: the wait
    is then scaled by a random factor between 0.5 and 1, so many jobs that failed
    at the same moment do not all come back at the same moment.
    """
    rng = rng or random
    ceiling = min(BACKOFF_CAP_SECONDS, base * 2 ** (attempt - 1))
    return ceiling * rng.uniform(0.5, 1.0)


async def claim_job(
    pool: AsyncConnectionPool, lock_seconds: float | None = None, queue: str = "default"
) -> Job | None:
    """Take the next job that is ready from one queue, or return None.

    Ready means: queued and due, or "running" under a lock that has expired
    (its worker died or stalled). SKIP LOCKED lets many workers claim at once
    without two of them ever getting the same job. The lock is a deadline, not
    a promise: it is what lets a dead worker's job be picked up again.
    """
    lock_seconds = config.job_lock_seconds() if lock_seconds is None else lock_seconds
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            UPDATE jobs
            SET status = 'running',
                attempts = attempts + 1,
                locked_until = now() + make_interval(secs => %s),
                updated_at = now()
            WHERE id = (
                SELECT id FROM jobs
                WHERE queue = %s
                  AND ((status = 'queued' AND run_at <= now())
                    OR (status = 'running' AND locked_until <= now()))
                ORDER BY run_at
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id, kind, payload, attempts, max_attempts
            """,
            (lock_seconds, queue),
        )
        row = await cur.fetchone()
    return Job(**row) if row else None


async def run_one_job(
    pool: AsyncConnectionPool,
    strategies: dict[str, ReservationStrategy],
    payments: MockPaymentProvider,
    *,
    backoff_base: float | None = None,
    lock_seconds: float | None = None,
    queue: str = "default",
) -> bool:
    """Claim and handle one job. Returns False when there was nothing ready to do."""
    job = await claim_job(pool, lock_seconds, queue)
    if job is None:
        return False
    base = config.job_backoff_base_seconds() if backoff_base is None else backoff_base
    if job.kind != "charge_payment":
        await _bury(pool, job, f"unknown job kind: {job.kind}")
        return True
    try:
        await _charge_payment(pool, strategies, payments, job, base)
    except Exception as error:
        # An unexpected bug in our own handler. Treat it like a temporary failure
        # so the job is retried instead of vanishing.
        log.exception("job %s failed unexpectedly", job.id)
        await _retry_or_give_up(pool, strategies, payments, job, base, repr(error))
    return True


async def _charge_payment(pool, strategies, payments, job: Job, base: float) -> None:
    order_id = job.payload["order_id"]
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, status, amount_cents FROM orders WHERE id = %s", (order_id,)
        )
        order = await cur.fetchone()
    if order is None or order["status"] != "pending":
        # Already settled by an earlier attempt. Doing nothing IS the right work.
        await _finish(pool, job)
        return

    try:
        await payments.charge(str(order["id"]), order["id"], order["amount_cents"])
    except PaymentDeclined as error:
        await _fail_order(pool, strategies, job, str(error))
        return
    except PaymentUnavailable as error:
        await _retry_or_give_up(pool, strategies, payments, job, base, str(error))
        return

    await failpoints.hit("worker.after_charge")
    await _mark_paid(pool, job)


async def _retry_or_give_up(pool, strategies, payments, job: Job, base: float, reason: str):
    if job.attempts < job.max_attempts:
        delay = backoff_seconds(job.attempts, base)
        async with pool.connection() as conn:
            await conn.execute(
                """
                UPDATE jobs
                SET status = 'queued', run_at = now() + make_interval(secs => %s),
                    locked_until = NULL, last_error = %s, updated_at = now()
                WHERE id = %s AND status = 'running'
                """,
                (delay, reason, job.id),
            )
        return
    # Out of attempts. Before giving up, ask the provider directly: a timeout may
    # have hidden a charge that actually went through.
    if await payments.was_charged(job.payload["order_id"]):
        await _mark_paid(pool, job)
    else:
        await _fail_order(pool, strategies, job, f"gave up after {job.attempts} attempts: {reason}")


async def _mark_paid(pool, job: Job) -> None:
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE orders SET status = 'paid' WHERE id = %s AND status = 'pending'",
            (job.payload["order_id"],),
        )
        await _finish_in(conn, job)


async def _finish(pool, job: Job) -> None:
    async with pool.connection() as conn:
        await _finish_in(conn, job)


async def _finish_in(conn, job: Job) -> None:
    await conn.execute(
        """
        UPDATE jobs SET status = 'succeeded', locked_until = NULL, updated_at = now()
        WHERE id = %s
        """,
        (job.id,),
    )


async def _bury(pool, job: Job, reason: str) -> None:
    async with pool.connection() as conn:
        await _bury_in(conn, job, reason)


async def _bury_in(conn, job: Job, reason: str) -> None:
    """Move a job to the dead-letter state: kept, visible, and never retried again."""
    await conn.execute(
        """
        UPDATE jobs
        SET status = 'dead', locked_until = NULL, last_error = %s, updated_at = now()
        WHERE id = %s
        """,
        (reason, job.id),
    )


async def _fail_order(pool, strategies, job: Job, reason: str) -> None:
    """The payment will never succeed: undo the purchase so someone else can buy.

    Compensation: we cannot "roll back" across the payment provider, so we run the
    opposite steps ourselves, in one transaction: dead-letter the job, fail the
    order, release the hold, and return the unit to stock.
    """
    released = None
    async with pool.connection() as conn, conn.transaction():
        await _bury_in(conn, job, reason)
        cur = await conn.execute(
            """
            UPDATE orders o SET status = 'failed'
            FROM drops d
            WHERE o.id = %s AND o.status = 'pending' AND d.id = o.drop_id
            RETURNING o.hold_id, o.drop_id, d.strategy
            """,
            (job.payload["order_id"],),
        )
        order = await cur.fetchone()
        if order is not None:
            cur = await conn.execute(
                """
                UPDATE holds SET status = 'released'
                WHERE id = %s AND status = 'confirmed'
                RETURNING id
                """,
                (order["hold_id"],),
            )
            if await cur.fetchone() is not None:
                strategy = strategies[order["strategy"]]
                await strategy.release(conn, order["drop_id"], order["hold_id"])
                released = (strategy, order["drop_id"])
    if released is not None:
        strategy, drop_id = released
        await strategy.after_release_committed(drop_id, 1)


async def drain(pool, strategies, payments, **options) -> int:
    """Run jobs until none is ready right now. Returns how many were handled."""
    handled = 0
    while await run_one_job(pool, strategies, payments, **options):
        handled += 1
    return handled


async def work_forever(pool, strategies, payments, interval: float) -> None:
    while True:
        try:
            if await run_one_job(pool, strategies, payments):
                continue
        except Exception:
            log.exception("worker loop error; will retry")
        await asyncio.sleep(interval)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    pool = make_pool(config.database_url(), max_size=config.pool_max_size())
    await pool.open()
    redis = Redis.from_url(config.redis_url(), decode_responses=True)
    payments = MockPaymentProvider(pool, config.payment_failure_rates())
    log.info("worker started")
    try:
        interval = config.worker_interval_seconds() or 0.2
        await work_forever(pool, build_strategies(redis), payments, interval)
    finally:
        await redis.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
