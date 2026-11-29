"""A pretend payment provider that fails on purpose.

Real providers are slow and unreliable in three different ways, and each needs a
different response from us:

- unavailable:           nothing happened. Safe to try again.
- timeout_after_charge:  the money WAS taken, but we never heard back. From our
                         side it looks exactly like "unavailable".
- decline:               the card was refused. Trying again will not help.

Because the first two look the same to the caller, the provider accepts an
idempotency key: asking it to make the same charge twice only charges once.
"""

import random
from collections import deque
from uuid import UUID

from psycopg_pool import AsyncConnectionPool


class PaymentUnavailable(Exception):
    """Temporary failure. The charge may or may not have happened. Retry."""


class PaymentDeclined(Exception):
    """Permanent failure. The charge did not happen and never will."""


class MockPaymentProvider:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        rates: dict[str, float] | None = None,
        seed: int | None = None,
    ):
        self.pool = pool
        self.rates = rates or {}
        self.random = random.Random(seed)
        # Tests can queue exact outcomes here ("ok", "unavailable",
        # "timeout_after_charge", "decline"); they are used before the random rates.
        self.plan: deque[str] = deque()
        self.calls = 0
        self.replays = 0

    def _next_outcome(self) -> str:
        if self.plan:
            return self.plan.popleft()
        roll = self.random.random()
        for outcome in ("decline", "unavailable", "timeout_after_charge"):
            rate = self.rates.get(outcome, 0.0)
            if roll < rate:
                return outcome
            roll -= rate
        return "ok"

    async def charge(self, idempotency_key: str, order_id: UUID, amount_cents: int) -> None:
        self.calls += 1
        if await self.was_charged(idempotency_key):
            # A repeat of a charge already made: the idempotency key absorbs it.
            self.replays += 1
            return
        outcome = self._next_outcome()
        if outcome == "decline":
            raise PaymentDeclined("card declined")
        if outcome == "unavailable":
            raise PaymentUnavailable("payment provider unavailable")
        async with self.pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO payment_charges (idempotency_key, order_id, amount_cents)
                VALUES (%s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (idempotency_key, order_id, amount_cents),
            )
        if outcome == "timeout_after_charge":
            raise PaymentUnavailable("timed out waiting for the payment provider")

    async def was_charged(self, idempotency_key: str) -> bool:
        """Ask the provider whether a charge exists: the way out of "did it happen?"."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM payment_charges WHERE idempotency_key = %s", (idempotency_key,)
            )
            return await cur.fetchone() is not None
