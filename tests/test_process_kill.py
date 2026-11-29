"""Kill the real API and worker processes at the worst moments, then check the database.

Unlike the other tests, nothing here runs inside the test process. The API and the
worker are separate programs, killed with SIGKILL (no cleanup, like a power cut),
then started again. `verify` judges what is left.
"""

import time
from uuid import uuid4

import httpx
import pytest

from conftest import TEST_REDIS_URL
from drop.procs import start_api, start_worker, stop, wait_for_exit
from drop.reconcile import reconcile
from drop.verify import verify_drop

KILLED = -9


@pytest.fixture
def processes():
    started = []
    yield started
    for process in started:
        stop(process)


@pytest.fixture
def api(database_url, db, cache, processes):
    """Start an API process, optionally one that will kill itself at a named point."""

    def _api(kill_at: str = "") -> tuple:
        process, base_url = start_api(database_url, TEST_REDIS_URL, DROP_FAILPOINTS=kill_at)
        processes.append(process)
        return process, base_url

    return _api


def _reserve(base_url: str, strategy: str = "unit_rows") -> tuple[str, dict, str]:
    drop = httpx.post(
        f"{base_url}/drops", json={"name": "kill", "total_units": 1, "strategy": strategy}
    ).json()
    buyer = {"X-User-Id": str(uuid4()), "Idempotency-Key": str(uuid4())}
    hold = httpx.post(f"{base_url}/drops/{drop['id']}/reservations", headers=buyer)
    assert hold.status_code == 201, hold.text
    return drop["id"], buyer, hold.json()["hold_id"]


def _count(db, table: str) -> int:
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_api_killed_before_commit_saves_nothing_and_the_retry_succeeds(api, db):
    healthy, healthy_url = api()
    drop_id, buyer, hold_id = _reserve(healthy_url)
    doomed, doomed_url = api(kill_at="checkout.before_commit")

    with pytest.raises(httpx.HTTPError):
        httpx.post(f"{doomed_url}/reservations/{hold_id}/checkout", headers=buyer, timeout=10)

    assert wait_for_exit(doomed) == KILLED
    assert (_count(db, "orders"), _count(db, "jobs"), _count(db, "idempotency_keys")) == (0, 0, 0)
    assert verify_drop(db, drop_id).ok, "a half-finished checkout must leave no trace"

    retry = httpx.post(f"{healthy_url}/reservations/{hold_id}/checkout", headers=buyer)

    assert retry.status_code == 202
    assert (_count(db, "orders"), _count(db, "jobs")) == (1, 1)
    assert verify_drop(db, drop_id).ok


def test_api_killed_after_commit_and_the_retry_gets_the_same_order(api, db):
    healthy, healthy_url = api()
    drop_id, buyer, hold_id = _reserve(healthy_url)
    doomed, doomed_url = api(kill_at="checkout.after_commit")

    with pytest.raises(httpx.HTTPError):
        httpx.post(f"{doomed_url}/reservations/{hold_id}/checkout", headers=buyer, timeout=10)

    assert wait_for_exit(doomed) == KILLED
    saved = db.execute("SELECT id::text FROM orders").fetchall()
    assert len(saved) == 1, "the order was committed even though the buyer never heard back"

    retry = httpx.post(f"{healthy_url}/reservations/{hold_id}/checkout", headers=buyer)

    assert retry.status_code == 202
    assert retry.json()["id"] == saved[0][0]
    assert (_count(db, "orders"), _count(db, "jobs")) == (1, 1)
    assert verify_drop(db, drop_id).ok


def test_worker_killed_after_charging_and_a_new_worker_finishes_without_a_second_charge(
    api, db, database_url, processes
):
    healthy, base_url = api()
    drop_id, buyer, hold_id = _reserve(base_url)
    order = httpx.post(f"{base_url}/reservations/{hold_id}/checkout", headers=buyer).json()

    doomed = start_worker(
        database_url, TEST_REDIS_URL, DROP_FAILPOINTS="worker.after_charge", JOB_LOCK_SECONDS="1"
    )
    processes.append(doomed)

    assert wait_for_exit(doomed) == KILLED
    assert _count(db, "payment_charges") == 1, "the money was taken"
    status = db.execute("SELECT status FROM orders").fetchone()[0]
    assert status == "pending", "but nothing recorded that the order was paid"

    replacement = start_worker(database_url, TEST_REDIS_URL, JOB_LOCK_SECONDS="1")
    processes.append(replacement)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if httpx.get(f"{base_url}/orders/{order['id']}").json()["status"] == "paid":
            break
        time.sleep(0.1)

    assert httpx.get(f"{base_url}/orders/{order['id']}").json()["status"] == "paid"
    assert _count(db, "payment_charges") == 1
    assert db.execute("SELECT status, attempts FROM jobs").fetchone() == ("succeeded", 2)
    assert verify_drop(db, drop_id).ok


def test_api_killed_between_redis_and_postgres_leaks_a_unit_until_reconciled(api, db, cache):
    healthy, healthy_url = api()
    drop = httpx.post(
        f"{healthy_url}/drops", json={"name": "kill", "total_units": 3, "strategy": "redis_counter"}
    ).json()
    doomed, doomed_url = api(kill_at="redis.after_decrement")

    with pytest.raises(httpx.HTTPError):
        httpx.post(
            f"{doomed_url}/drops/{drop['id']}/reservations",
            headers={"X-User-Id": str(uuid4())},
            timeout=10,
        )

    assert wait_for_exit(doomed) == KILLED
    report = verify_drop(db, drop["id"])
    assert (report.live_holds, report.available) == (0, 2)
    assert [v[:2] for v in report.violations] == ["I3"], "one unit is gone and nobody holds it"

    assert reconcile(db, cache, drop["id"]) == 1
    assert verify_drop(db, drop["id"]).ok
