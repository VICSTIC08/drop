import asyncio
import random
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from conftest import user_headers
from drop.verify import verify_drop
from drop.waitingroom import WaitingRoom, admitted_key, gate_key, queue_key


async def join(client, drop_id: str, buyer: dict) -> dict:
    response = await client.post(f"/drops/{drop_id}/queue", headers=buyer)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_drop_without_a_waiting_room_admits_everyone(client, make_drop):
    drop = await make_drop(strategy="unit_rows")
    assert drop["admit_per_second"] is None
    buyer = user_headers()
    assert (await join(client, drop["id"], buyer))["status"] == "admitted"
    hold = await client.post(f"/drops/{drop['id']}/reservations", headers=buyer)
    assert hold.status_code == 201


async def test_reserving_without_a_turn_is_refused(client, make_drop, db):
    drop = await make_drop(strategy="unit_rows", admit_per_second=1)
    response = await client.post(f"/drops/{drop['id']}/reservations", headers=user_headers())
    assert response.status_code == 403
    assert response.json()["detail"] == "not_admitted"
    assert db.execute("SELECT count(*) FROM holds").fetchone()[0] == 0


async def test_first_buyer_is_admitted_and_the_rest_wait_in_arrival_order(client, make_drop):
    drop = await make_drop(strategy="unit_rows", admit_per_second=1)
    buyers = [user_headers() for _ in range(4)]
    places = [await join(client, drop["id"], buyer) for buyer in buyers]
    assert places[0]["status"] == "admitted"
    assert places[0]["admitted_until"] is not None
    assert [place["status"] for place in places[1:]] == ["waiting"] * 3
    assert [place["position"] for place in places[1:]] == [1, 2, 3]


async def test_asking_again_keeps_your_place(client, make_drop):
    drop = await make_drop(strategy="unit_rows", admit_per_second=1)
    buyers = [user_headers() for _ in range(3)]
    for buyer in buyers:
        await join(client, drop["id"], buyer)
    again = await join(client, drop["id"], buyers[2])
    assert (again["status"], again["position"]) == ("waiting", 2)


async def test_admitted_buyer_can_reserve_and_the_turn_is_used_up(client, make_drop, cache):
    drop = await make_drop(strategy="unit_rows", admit_per_second=1)
    buyer = user_headers()
    assert (await join(client, drop["id"], buyer))["status"] == "admitted"
    hold = await client.post(f"/drops/{drop['id']}/reservations", headers=buyer)
    assert hold.status_code == 201
    assert cache.zscore(admitted_key(drop["id"]), buyer["X-User-Id"]) is None


async def test_buyers_are_let_in_at_the_set_rate(client, make_drop):
    drop = await make_drop(strategy="unit_rows", admit_per_second=20)
    buyers = [user_headers() for _ in range(30)]
    for buyer in buyers:
        await join(client, drop["id"], buyer)
    await asyncio.sleep(0.5)
    places = [await join(client, drop["id"], buyer) for buyer in buyers]
    admitted = sum(place["status"] == "admitted" for place in places)
    # About 0.5 s at 20 a second, plus the first buyer. Never all 30.
    assert 8 <= admitted <= 16
    # Whoever is still waiting is exactly the tail of the arrival order.
    assert [place["status"] for place in places] == ["admitted"] * admitted + ["waiting"] * (
        30 - admitted
    )


async def test_a_quiet_spell_cannot_build_up_a_flood(app_state, cache):
    room = WaitingRoom(app_state.redis)
    drop_id = uuid4()
    await room.enter(drop_id, uuid4(), admit_per_second=5, admit_seconds=60)
    # Pretend the gate last opened an hour ago.
    cache.hset(gate_key(drop_id), "last_ms", int(cache.time()[0] * 1000) - 3_600_000)
    places = [await room.enter(drop_id, uuid4(), 5, 60) for _ in range(20)]
    assert sum(place.status == "admitted" for place in places) <= 6


async def test_a_turn_runs_out(app_state, cache):
    room = WaitingRoom(app_state.redis)
    drop_id, user_id = uuid4(), uuid4()
    assert (await room.enter(drop_id, user_id, 1, 60)).status == "admitted"
    assert await room.is_admitted(drop_id, user_id)
    cache.zadd(admitted_key(drop_id), {str(user_id): 1})
    assert not await room.is_admitted(drop_id, user_id)
    assert (await room.enter(drop_id, user_id, 1, 60, join=False)).status == "not_in_line"


async def test_looking_without_joining_does_not_add_you(app_state, cache):
    room = WaitingRoom(app_state.redis)
    drop_id = uuid4()
    await room.enter(drop_id, uuid4(), 1, 60)
    place = await room.enter(drop_id, uuid4(), 1, 60, join=False)
    assert place.status == "not_in_line"
    assert cache.zcard(queue_key(drop_id)) == 0


async def test_lottery_ignores_arrival_order(app_state):
    room = WaitingRoom(app_state.redis, rng=random.Random(7))
    drop_id = uuid4()
    await room.enter(drop_id, uuid4(), 1, 60, "lottery")
    users = [uuid4() for _ in range(40)]
    for user in users:
        await room.enter(drop_id, user, 1, 60, "lottery")
    positions = [(await room.enter(drop_id, user, 1, 60, "lottery")).position for user in users]
    waiting = [position for position in positions if position is not None]
    assert sorted(waiting) == list(range(1, len(waiting) + 1))
    assert waiting != sorted(waiting)


async def test_a_gated_stampede_still_sells_exactly_the_stock(client, make_drop, db):
    drop = await make_drop(total_units=10, strategy="unit_rows", admit_per_second=400)
    buyers = [user_headers() for _ in range(60)]

    async def shop(buyer: dict) -> int:
        for _ in range(200):
            if (await join(client, drop["id"], buyer))["status"] == "admitted":
                break
            await asyncio.sleep(0.01)
        response = await client.post(f"/drops/{drop['id']}/reservations", headers=buyer)
        return response.status_code

    codes = await asyncio.gather(*(shop(buyer) for buyer in buyers))
    assert codes.count(201) == 10
    assert codes.count(409) == 50
    report = verify_drop(db, drop["id"])
    assert report.ok, report.violations


async def test_unknown_drop_has_no_queue(client):
    response = await client.post(f"/drops/{uuid4()}/queue", headers=user_headers())
    assert response.status_code == 404


def in_seconds(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


async def test_before_the_start_buyers_line_up_but_nobody_is_let_in(client, make_drop):
    drop = await make_drop(strategy="unit_rows", admit_per_second=50, starts_at=in_seconds(0.6))
    buyers = [user_headers() for _ in range(5)]
    places = [await join(client, drop["id"], buyer) for buyer in buyers]
    assert [place["status"] for place in places] == ["waiting"] * 5
    assert [place["position"] for place in places] == [1, 2, 3, 4, 5]
    refused = await client.post(f"/drops/{drop['id']}/reservations", headers=buyers[0])
    assert refused.status_code == 403

    await asyncio.sleep(0.8)
    await join(client, drop["id"], buyers[0])
    await asyncio.sleep(0.2)
    places = [await join(client, drop["id"], buyer) for buyer in buyers]
    assert [place["status"] for place in places] == ["admitted"] * 5


async def test_a_drop_without_a_waiting_room_refuses_reservations_before_the_start(
    client, make_drop
):
    drop = await make_drop(strategy="unit_rows", starts_at=in_seconds(0.4))
    assert drop["starts_at"] is not None
    buyer = user_headers()
    early = await client.post(f"/drops/{drop['id']}/reservations", headers=buyer)
    assert (early.status_code, early.json()["detail"]) == (409, "not_started")
    await asyncio.sleep(0.5)
    on_time = await client.post(f"/drops/{drop['id']}/reservations", headers=buyer)
    assert on_time.status_code == 201


async def test_start_time_needs_a_time_zone(client):
    body = {"name": "x", "total_units": 1, "starts_at": "2030-01-01T00:00:00"}
    assert (await client.post("/drops", json=body)).status_code == 422


async def test_lottery_before_the_start_gives_late_arrivals_an_equal_chance(app_state, cache):
    room = WaitingRoom(app_state.redis, rng=random.Random(3))
    drop_id = uuid4()
    opens = int(cache.time()[0] * 1000) + 60_000
    users = [uuid4() for _ in range(200)]
    for user in users:
        await room.enter(drop_id, user, 1, 60, "lottery", starts_at_ms=opens)
    front = set(cache.zrange(queue_key(drop_id), 0, 49))
    early_birds = sum(str(user) in front for user in users[:50])
    # With first come first served this would be 50 out of 50.
    assert 3 <= early_birds <= 25
