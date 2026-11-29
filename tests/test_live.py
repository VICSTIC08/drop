"""Live stock over Server-Sent Events.

The stream never ends, so the in-process test client (which waits for a whole
response) cannot read it. The hub is tested directly, and the HTTP endpoint is
tested against a real API process.
"""

import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest

from conftest import TEST_REDIS_URL, user_headers
from drop.live import StockHub, channel, sse
from drop.procs import start_api, stop
from drop.sweeper import expire_holds


async def next_stock(updates, seconds: float = 3.0) -> dict:
    while True:
        stock = await asyncio.wait_for(anext(updates), seconds)
        if stock is not None:
            return stock


async def test_viewer_gets_the_stock_now_and_again_after_a_reservation(
    client, make_drop, app_state
):
    drop = await make_drop(total_units=3, strategy="unit_rows")
    updates = app_state.hub.watch(UUID(drop["id"]))
    assert await next_stock(updates) == {"available": 3, "total_units": 3}
    await client.post(f"/drops/{drop['id']}/reservations", headers=user_headers())
    assert await next_stock(updates) == {"available": 2, "total_units": 3}
    await updates.aclose()


@pytest.mark.parametrize("strategy", ["row_lock", "redis_counter", "unit_rows"])
async def test_viewer_sees_units_come_back_when_a_hold_expires(
    client, make_drop, app_state, db, strategy
):
    drop = await make_drop(total_units=2, strategy=strategy)
    await client.post(f"/drops/{drop['id']}/reservations", headers=user_headers())
    updates = app_state.hub.watch(UUID(drop["id"]))
    assert (await next_stock(updates))["available"] == 1
    db.execute("UPDATE holds SET expires_at = now() - interval '1 second'")
    assert await expire_holds(app_state.pool, app_state.strategies) == 1
    assert (await next_stock(updates))["available"] == 2
    await updates.aclose()


async def test_many_viewers_share_one_database_read_per_change(app_state):
    reads = 0
    stock = {"available": 5, "total_units": 5}

    async def load_stock(drop_id):
        nonlocal reads
        reads += 1
        return dict(stock)

    hub = StockHub(app_state.redis, load_stock, min_interval=0.01)
    await hub.start()
    drop_id = uuid4()
    viewers = [hub.watch(drop_id) for _ in range(50)]
    for viewer in viewers:
        assert (await next_stock(viewer))["available"] == 5
    await asyncio.sleep(0.2)
    before = reads
    stock["available"] = 4
    await app_state.redis.publish(channel(drop_id), "stock")
    for viewer in viewers:
        assert (await next_stock(viewer))["available"] == 4
    # One change, 50 viewers: a read or two, not 50.
    assert reads - before <= 3
    for viewer in viewers:
        await viewer.aclose()
    assert hub.feeds == {}
    await hub.close()


async def test_a_slow_viewer_only_gets_the_latest_number(app_state):
    stock = {"available": 10, "total_units": 10}

    async def load_stock(drop_id):
        return dict(stock)

    hub = StockHub(app_state.redis, load_stock, min_interval=0.01)
    await hub.start()
    drop_id = uuid4()
    viewer = hub.watch(drop_id)
    assert (await next_stock(viewer))["available"] == 10
    await asyncio.sleep(0.1)
    for left in (9, 8, 7, 6):
        stock["available"] = left
        await app_state.redis.publish(channel(drop_id), "stock")
        await asyncio.sleep(0.05)
    assert (await next_stock(viewer))["available"] == 6
    await viewer.aclose()
    await hub.close()


async def test_a_missed_message_is_repaired_by_the_periodic_refresh(app_state):
    stock = {"available": 3, "total_units": 3}

    async def load_stock(drop_id):
        return dict(stock)

    hub = StockHub(app_state.redis, load_stock, min_interval=0.01, refresh_seconds=0.2)
    await hub.start()
    viewer = hub.watch(uuid4())
    assert (await next_stock(viewer))["available"] == 3
    await asyncio.sleep(0.1)
    stock["available"] = 1  # changed, and nobody announced it
    assert (await next_stock(viewer))["available"] == 1
    await viewer.aclose()
    await hub.close()


async def test_unknown_drop_has_no_stream(client):
    response = await client.get(f"/drops/{uuid4()}/events")
    assert response.status_code == 404


def test_event_text_format():
    assert sse("stock", {"available": 1}) == 'event: stock\ndata: {"available": 1}\n\n'


def read_event(lines) -> dict:
    """Read one `stock` event from an open SSE response."""
    for line in lines:
        if line.startswith("data: "):
            return json.loads(line.removeprefix("data: "))
    raise AssertionError("the stream ended")


def test_browser_style_stream_over_real_http(database_url, db, cache):
    process, base_url = start_api(database_url, TEST_REDIS_URL)
    try:
        with httpx.Client(base_url=base_url, timeout=10) as http:
            drop = http.post(
                "/drops", json={"name": "live", "total_units": 2, "strategy": "unit_rows"}
            ).json()
            with http.stream("GET", f"/drops/{drop['id']}/events") as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                lines = response.iter_lines()
                assert read_event(lines) == {"available": 2, "total_units": 2}
                with httpx.Client(base_url=base_url, timeout=10) as buyer:
                    hold = buyer.post(f"/drops/{drop['id']}/reservations", headers=user_headers())
                    assert hold.status_code == 201
                assert read_event(lines) == {"available": 1, "total_units": 2}
    finally:
        stop(process)
