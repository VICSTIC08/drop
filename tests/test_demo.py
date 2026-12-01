"""The live demo: a whole sale on the server, judged by the same six rules."""

import asyncio
import json

from drop.demo import DemoSettings
from drop.worker import claim_job

SMALL = DemoSettings(
    units=10,
    buyers=60,
    at_a_time=30,
    admit_per_second=40,
    checkout_at_a_time=10,
    workers=3,
    lock_seconds=0.5,
    backoff_base=0.02,
    cooldown_seconds=1,
    time_limit=60,
)


async def run_sale(client, app_state, **options) -> dict:
    app_state.demo.settings = SMALL
    started = await client.post("/demo/runs", json={"strategy": "unit_rows", **options})
    assert started.status_code == 202, started.text
    run_id = started.json()["id"]
    await asyncio.wait_for(app_state.demo.task, 60)
    state = (await client.get("/demo/state", params={"run": run_id})).json()
    assert state["run"]["status"] == "done", state["run"]["error"]
    return state


def kinds(state: dict) -> list[str]:
    return [event[1] for event in state["events"]]


async def test_a_safe_strategy_sells_exactly_the_stock_and_passes_every_rule(client, app_state):
    state = await run_sale(client, app_state)
    summary = state["run"]["summary"]
    assert summary["sold"] == 10
    assert summary["oversold"] == 0
    assert summary["told_sold_out"] == 50
    assert summary["orders"] == 10
    assert summary["second_clicks_absorbed"] == 10  # every winner clicked Pay twice
    assert summary["paid"] == 10
    assert summary["charges"] == 10
    assert summary["double_charges"] == 0
    assert summary["rules_passed"] == 6
    assert all(rule["ok"] for rule in state["run"]["rules"])
    assert kinds(state).count("h") == 10


async def test_payment_failures_and_a_stopped_worker_still_pay_everyone_once(client, app_state):
    state = await run_sale(client, app_state, payment_failures=True, worker_crash=True)
    summary = state["run"]["summary"]
    assert summary["worker_stopped"] is True
    assert "k" in kinds(state)
    # The stopped worker's job was picked up again and its charge recognised.
    assert summary["repeat_charges_absorbed"] >= 1
    assert summary["paid"] + summary["failed"] == summary["orders"]
    assert summary["charges"] == summary["paid"]
    assert summary["double_charges"] == 0
    assert summary["rules_passed"] == 6


async def test_waiting_room_lets_the_first_in_line_buy(client, app_state):
    state = await run_sale(client, app_state, waiting_room=True)
    summary = state["run"]["summary"]
    assert summary["sold"] == 10
    assert summary["rules_passed"] == 6
    assert "O" in kinds(state)  # the doors opened
    winners = sorted(event[2] for event in state["events"] if event[1] == "h")
    # Buyers polling at slightly different moments can swap a place or two.
    assert sum(1 for number in winners if number <= 12) >= 9
    assert summary["peak_in_flight"] < 30


async def test_only_one_sale_runs_at_a_time(client, app_state):
    app_state.demo.settings = SMALL
    first = await client.post("/demo/runs", json={"strategy": "row_lock"})
    second = await client.post(
        "/demo/runs", json={"strategy": "row_lock"}, headers={"X-Forwarded-For": "10.0.0.2"}
    )
    assert first.status_code == 202
    assert second.status_code == 409
    await asyncio.wait_for(app_state.demo.task, 60)


async def test_a_visitor_waits_between_sales(client, app_state):
    app_state.demo.settings = DemoSettings(**{**SMALL.__dict__, "cooldown_seconds": 30})
    first = await client.post("/demo/runs", json={"strategy": "atomic_update"})
    await asyncio.wait_for(app_state.demo.task, 60)
    again = await client.post("/demo/runs", json={"strategy": "atomic_update"})
    assert first.status_code == 202
    assert again.status_code == 429


async def test_unknown_strategy_is_refused(client):
    answer = await client.post("/demo/runs", json={"strategy": "magic"})
    assert answer.status_code == 422


async def test_history_lists_the_newest_sale_first(client, app_state):
    await run_sale(client, app_state)
    history = (await client.get("/demo/history")).json()
    assert history[0]["strategy"] == "unit_rows"
    assert history[0]["sold"] == 10
    assert history[0]["rules_passed"] == 6


async def test_demo_drops_stay_out_of_the_list(client, app_state, make_drop):
    await make_drop(total_units=1)
    await run_sale(client, app_state)
    names = [drop["name"] for drop in (await client.get("/drops")).json()]
    assert names == ["test drop"]


async def test_the_normal_worker_never_takes_a_demo_job(client, app_state, make_drop, buy, db):
    demo = await make_drop(total_units=1, demo=True)
    await buy(demo["id"])
    assert await claim_job(app_state.pool) is None
    job = await claim_job(app_state.pool, queue="demo")
    assert job is not None
    assert db.execute("SELECT queue FROM jobs").fetchone()[0] == "demo"


async def test_state_before_any_sale_is_empty(client):
    state = (await client.get("/demo/state")).json()
    assert state == {"run": None, "events": [], "next": 0}


async def test_events_can_be_read_in_pieces(client, app_state):
    state = await run_sale(client, app_state)
    run_id = state["run"]["id"]
    later = (await client.get("/demo/state", params={"run": run_id, "since": 5})).json()
    assert later["events"] == state["events"][5:]
    assert later["next"] == len(state["events"])
    assert json.dumps(later["run"]) == json.dumps(state["run"])


async def test_a_naive_sale_still_finishes_and_reports_the_rules(client, app_state):
    app_state.demo.settings = SMALL
    started = await client.post("/demo/runs", json={"strategy": "naive"})
    assert started.status_code == 202
    await asyncio.wait_for(app_state.demo.task, 60)
    state = (await client.get("/demo/state")).json()
    assert state["run"]["status"] == "done"
    assert len(state["run"]["rules"]) == 6
    summary = state["run"]["summary"]
    assert summary["oversold"] == max(0, summary["sold"] - 10)
