import hashlib
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from drop import failpoints


class CheckoutError(Exception):
    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


async def checkout(
    conn: AsyncConnection, hold_id: UUID, user_id: UUID, idempotency_key: str | None = None
) -> dict:
    """Turn an active hold into a pending order and queue its payment, all-or-nothing.

    Three things are saved in ONE transaction: the hold is confirmed, the order is
    created, and a "charge this order" job is queued. Either all three exist
    afterwards or none do. Queuing the job in the same database as the order is
    the transactional outbox pattern: there is no moment where an order exists
    with nothing scheduled to pay for it.

    The response is 202 "accepted": the order is real but not paid yet. A worker
    takes the payment afterwards.
    """
    request_hash = hashlib.sha256(f"checkout:{hold_id}".encode()).hexdigest()
    order = await _checkout_in_transaction(conn, hold_id, user_id, idempotency_key, request_hash)
    await failpoints.hit("checkout.after_commit")
    return order


async def _checkout_in_transaction(
    conn: AsyncConnection,
    hold_id: UUID,
    user_id: UUID,
    idempotency_key: str | None,
    request_hash: str,
) -> dict:
    async with conn.transaction():
        if idempotency_key is not None:
            earlier = await _claim_key(conn, user_id, idempotency_key, request_hash)
            if earlier is not None:
                return earlier

        cur = await conn.execute(
            """
            UPDATE holds
            SET status = 'confirmed'
            WHERE id = %s AND user_id = %s AND status = 'active' AND expires_at > now()
            RETURNING drop_id
            """,
            (hold_id, user_id),
        )
        confirmed = await cur.fetchone()
        if confirmed is None:
            raise await _why_not(conn, hold_id, user_id)
        cur = await conn.execute(
            """
            INSERT INTO orders (hold_id, drop_id, user_id, status, amount_cents)
            SELECT %(hold_id)s, d.id, %(user_id)s, 'pending', d.price_cents
            FROM drops d
            WHERE d.id = %(drop_id)s
            RETURNING id, hold_id, drop_id, user_id, status, amount_cents, created_at
            """,
            {"hold_id": hold_id, "user_id": user_id, "drop_id": confirmed["drop_id"]},
        )
        order = await cur.fetchone()
        # Demo orders go to the demo's own queue (see migrations/006_demo.sql).
        await conn.execute(
            """
            INSERT INTO jobs (kind, payload, queue)
            SELECT 'charge_payment', %s, CASE WHEN d.demo THEN 'demo' ELSE 'default' END
            FROM drops d WHERE d.id = %s
            """,
            (Jsonb({"order_id": str(order["id"])}), confirmed["drop_id"]),
        )
        if idempotency_key is not None:
            await conn.execute(
                "UPDATE idempotency_keys SET response_body = %s WHERE user_id = %s AND key = %s",
                (Jsonb(_as_json(order)), user_id, idempotency_key),
            )
        await failpoints.hit("checkout.before_commit")
        return order


async def _claim_key(
    conn: AsyncConnection, user_id: UUID, key: str, request_hash: str
) -> dict | None:
    """Record that this key is being used. Return the stored answer if it was used before.

    If two requests with the same key arrive together, the second INSERT waits for
    the first request's transaction. If the first commits, the second finds its
    stored answer and returns that. If the first fails and rolls back, its key
    disappears with it and the second request simply does the work itself.
    """
    cur = await conn.execute(
        """
        INSERT INTO idempotency_keys (user_id, key, request_hash)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id, key) DO NOTHING
        RETURNING key
        """,
        (user_id, key, request_hash),
    )
    if await cur.fetchone() is not None:
        return None
    cur = await conn.execute(
        "SELECT request_hash, response_body FROM idempotency_keys WHERE user_id = %s AND key = %s",
        (user_id, key),
    )
    stored = await cur.fetchone()
    if stored["request_hash"] != request_hash:
        raise CheckoutError(422, "idempotency_key_reused_for_a_different_request")
    return stored["response_body"]


def _as_json(order: dict) -> dict:
    return {
        "id": str(order["id"]),
        "hold_id": str(order["hold_id"]),
        "drop_id": str(order["drop_id"]),
        "user_id": str(order["user_id"]),
        "status": order["status"],
        "amount_cents": order["amount_cents"],
        "created_at": order["created_at"].isoformat(),
    }


async def _why_not(conn: AsyncConnection, hold_id: UUID, user_id: UUID) -> CheckoutError:
    cur = await conn.execute(
        "SELECT status, expires_at <= now() AS expired FROM holds WHERE id = %s AND user_id = %s",
        (hold_id, user_id),
    )
    hold = await cur.fetchone()
    if hold is None:
        return CheckoutError(404, "hold not found")
    if hold["status"] == "confirmed":
        return CheckoutError(409, "already_checked_out")
    if hold["status"] == "active" and hold["expired"]:
        return CheckoutError(410, "hold_expired")
    return CheckoutError(409, f"hold_{hold['status']}")
