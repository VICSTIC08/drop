"""A buyer who retries a checkout must never buy, or be charged, twice."""

import asyncio

from conftest import user_headers
from drop.verify import verify_drop


async def _hold(client, drop_id: str, buyer: dict) -> str:
    response = await client.post(f"/drops/{drop_id}/reservations", headers=buyer)
    assert response.status_code == 201, response.text
    return response.json()["hold_id"]


async def test_retry_with_the_same_key_returns_the_same_order(client, make_drop, db):
    drop = await make_drop(strategy="unit_rows")
    buyer = {**user_headers(), "Idempotency-Key": "checkout-1"}
    hold_id = await _hold(client, drop["id"], buyer)

    first = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)
    second = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)

    assert (first.status_code, second.status_code) == (202, 202)
    assert second.json() == first.json()
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    assert verify_drop(db, drop["id"]).ok


async def test_twenty_simultaneous_retries_create_one_order_and_one_job(client, make_drop, db):
    drop = await make_drop(strategy="unit_rows")
    buyer = {**user_headers(), "Idempotency-Key": "double-click"}
    hold_id = await _hold(client, drop["id"], buyer)

    responses = await asyncio.gather(
        *(client.post(f"/reservations/{hold_id}/checkout", headers=buyer) for _ in range(20))
    )

    assert {r.status_code for r in responses} == {202}
    assert len({r.json()["id"] for r in responses}) == 1
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


async def test_a_retry_still_gets_its_answer_after_the_order_is_paid(client, make_drop, work, db):
    drop = await make_drop(strategy="unit_rows")
    buyer = {**user_headers(), "Idempotency-Key": "slow-network"}
    hold_id = await _hold(client, drop["id"], buyer)
    first = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)
    await work()

    late_retry = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)

    assert late_retry.status_code == 202
    assert late_retry.json()["id"] == first.json()["id"]
    assert db.execute("SELECT count(*) FROM payment_charges").fetchone()[0] == 1


async def test_same_key_for_a_different_request_is_rejected(client, make_drop):
    drop_a = await make_drop(strategy="unit_rows")
    drop_b = await make_drop(strategy="unit_rows")
    buyer = {**user_headers(), "Idempotency-Key": "reused"}
    hold_a = await _hold(client, drop_a["id"], buyer)
    hold_b = await _hold(client, drop_b["id"], buyer)
    await client.post(f"/reservations/{hold_a}/checkout", headers=buyer)

    response = await client.post(f"/reservations/{hold_b}/checkout", headers=buyer)

    assert response.status_code == 422
    assert "idempotency_key_reused" in response.json()["detail"]


async def test_two_buyers_may_use_the_same_key_text(client, make_drop, db):
    drop = await make_drop(total_units=2, strategy="unit_rows")
    orders = []
    for _ in range(2):
        buyer = {**user_headers(), "Idempotency-Key": "abc"}
        hold_id = await _hold(client, drop["id"], buyer)
        response = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)
        assert response.status_code == 202
        orders.append(response.json()["id"])

    assert len(set(orders)) == 2


async def test_a_failed_checkout_does_not_use_up_the_key(client, make_drop, db):
    drop = await make_drop(strategy="unit_rows")
    buyer = {**user_headers(), "Idempotency-Key": "try-again"}
    hold_id = await _hold(client, drop["id"], buyer)
    db.execute(
        "UPDATE holds SET expires_at = now() - interval '1 second' WHERE id = %s", (hold_id,)
    )

    expired = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)

    assert expired.status_code == 410
    assert db.execute("SELECT count(*) FROM idempotency_keys").fetchone()[0] == 0


async def test_without_a_key_a_second_checkout_is_refused_not_repeated(client, make_drop, db):
    drop = await make_drop(strategy="unit_rows")
    buyer = user_headers()
    hold_id = await _hold(client, drop["id"], buyer)
    await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)

    second = await client.post(f"/reservations/{hold_id}/checkout", headers=buyer)

    assert second.status_code == 409
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
