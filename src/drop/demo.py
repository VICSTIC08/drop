"""The live demo on the home page: a whole flash sale, run on this server.

A visitor picks a reservation strategy and a few options. The server then plays
1,000 buyers against 100 units through its own HTTP endpoints, checks the
winners out, pays them with workers that run inside this process, and finally
checks the six rules in verify.py against the database. Every step is written
down with its time, so the page can draw the sale and replay it.

Only one sale runs at a time, and everyone watching sees the same one.

Redis keys:
    demo:lock              held while a sale runs (expires on its own)
    demo:current           id of the newest sale
    demo:run:{id}          the sale's settings, phase and results (JSON)
    demo:run:{id}:events   what happened, in order: [ms, kind, ...] (JSON each)
    demo:history           summaries of recent sales, newest first
    demo:ip:{address}      a short cooldown per visitor
"""

import asyncio
import contextlib
import contextvars
import json
import logging
import random
import statistics
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from drop import config, failpoints
from drop.payments import MockPaymentProvider, PaymentDeclined, PaymentUnavailable
from drop.strategies import STRATEGY_NAMES
from drop.verify import verify_drop
from drop.waitingroom import queue_key
from drop.worker import run_one_job

log = logging.getLogger("drop.demo")

LOCK = "demo:lock"
CURRENT = "demo:current"
HISTORY = "demo:history"
KEEP_RUNS = 30
KEEP_SECONDS = 7 * 24 * 3600

RULES = [
    ("I1", "No oversell"),
    ("I2", "One unit per buyer"),
    ("I3", "Held plus left equals stock"),
    ("I4", "One order per checked-out hold"),
    ("I5", "One charge per paid order"),
    ("I6", "No unpaid order without a job"),
]


def meta_key(run_id: str) -> str:
    return f"demo:run:{run_id}"


def events_key(run_id: str) -> str:
    return f"demo:run:{run_id}:events"


class DemoRequest(BaseModel):
    strategy: str
    waiting_room: bool = False
    payment_failures: bool = False
    worker_crash: bool = False


@dataclass
class DemoSettings:
    units: int = 100
    buyers: int = 1000
    at_a_time: int = 200
    admit_per_second: int = 100
    checkout_at_a_time: int = 50
    workers: int = 6
    # Share of payment calls that fail when the visitor turns failures on. Half of
    # them take the money first and then report an error, like a timeout would.
    failure_rate: float = 0.3
    # Demo jobs are locked for a short time, so a stopped worker's job is picked up
    # again within seconds instead of the usual 30.
    lock_seconds: float = 2.0
    backoff_base: float = 0.2
    cooldown_seconds: int = 10
    time_limit: float = 120.0


# Small per-task notes the payment provider and the stop-the-worker hook leave for
# the code around them. Each worker is its own asyncio task, so they never mix.
_outcome: contextvars.ContextVar[str | None] = contextvars.ContextVar("outcome", default=None)
_buyer: contextvars.ContextVar[int | None] = contextvars.ContextVar("buyer", default=None)
_stop_after_charge: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "stop_after_charge", default=None
)


async def _maybe_stop_worker() -> None:
    """Hooked to the worker's "after the charge" point. Stops one chosen worker once."""
    armed = _stop_after_charge.get()
    if armed and armed[0]:
        armed[0] = False
        raise failpoints.Crash()


class WatchedProvider(MockPaymentProvider):
    """The mock payment provider, reporting each call it answers to the recorder."""

    def __init__(self, pool, rates, record, buyer_of: dict[str, int]):
        super().__init__(pool, rates)
        self.record = record
        self.buyer_of = buyer_of

    def _next_outcome(self) -> str:
        outcome = super()._next_outcome()
        _outcome.set(outcome)
        return outcome

    async def charge(self, idempotency_key: str, order_id: UUID, amount_cents: int) -> None:
        buyer = self.buyer_of.get(str(order_id))
        _buyer.set(buyer)
        # If no outcome gets drawn, the provider recognised the key: a repeat.
        _outcome.set("repeat")
        try:
            await super().charge(idempotency_key, order_id, amount_cents)
        except PaymentUnavailable:
            taken = _outcome.get() == "timeout_after_charge"
            self.record("T" if taken else "u", buyer)
            raise
        except PaymentDeclined:
            self.record("n", buyer)
            raise
        self.record("x" if _outcome.get() == "repeat" else "c", buyer)


class Recorder:
    """Collects events with their time and writes them to Redis in small batches."""

    def __init__(self, redis, run_id: str):
        self.redis = redis
        self.key = events_key(run_id)
        self.started = time.monotonic()
        self.pending: list[list] = []
        self.counts: dict[str, int] = {}

    def ms(self) -> int:
        return round((time.monotonic() - self.started) * 1000)

    def __call__(self, kind: str, *values: Any) -> None:
        self.pending.append([self.ms(), kind, *values])
        self.counts[kind] = self.counts.get(kind, 0) + 1

    async def flush(self) -> None:
        if not self.pending:
            return
        batch, self.pending = self.pending, []
        await self.redis.rpush(self.key, *(json.dumps(e, separators=(",", ":")) for e in batch))
        await self.redis.expire(self.key, KEEP_SECONDS)

    async def flush_forever(self) -> None:
        while True:
            await asyncio.sleep(0.1)
            await self.flush()


class DemoBusy(Exception):
    pass


class DemoCooldown(Exception):
    pass


class DemoRunner:
    def __init__(self, app, database_url: str, settings: DemoSettings | None = None):
        self.app = app
        self.database_url = database_url
        self.settings = settings or DemoSettings()
        self.task: asyncio.Task | None = None

    @property
    def redis(self):
        return self.app.state.redis

    async def start(self, request: DemoRequest, visitor: str) -> str:
        if request.strategy not in STRATEGY_NAMES:
            raise ValueError(f"unknown strategy: {request.strategy}")
        run_id = uuid4().hex[:12]
        s = self.settings
        if not await self.redis.set(LOCK, run_id, nx=True, ex=int(s.time_limit) + 30):
            raise DemoBusy()
        if not await self.redis.set(f"demo:ip:{visitor}", 1, nx=True, ex=s.cooldown_seconds):
            await self.redis.delete(LOCK)
            raise DemoCooldown()
        meta = {
            "id": run_id,
            "strategy": request.strategy,
            "waiting_room": request.waiting_room,
            "payment_failures": request.payment_failures,
            "worker_crash": request.worker_crash,
            "units": s.units,
            "buyers": s.buyers,
            "at_a_time": s.at_a_time,
            "admit_per_second": s.admit_per_second if request.waiting_room else None,
            "workers": s.workers,
            "status": "running",
            "phase": "setup",
            "started_at": datetime.now(UTC).isoformat(),
            "summary": None,
            "rules": None,
            "error": None,
        }
        await self._save(meta)
        await self.redis.set(CURRENT, run_id)
        self.task = asyncio.create_task(self._run(meta))
        return run_id

    async def close(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task

    async def _save(self, meta: dict) -> None:
        await self.redis.set(meta_key(meta["id"]), json.dumps(meta), ex=KEEP_SECONDS)

    async def _run(self, meta: dict) -> None:
        record = Recorder(self.redis, meta["id"])
        flusher = asyncio.create_task(record.flush_forever())
        try:
            await asyncio.wait_for(self._sale(meta, record), self.settings.time_limit)
            meta["status"] = "done"
            meta["phase"] = "done"
        except Exception as error:
            log.exception("demo run %s failed", meta["id"])
            meta["status"] = "error"
            meta["error"] = (
                "the sale ran out of time" if isinstance(error, TimeoutError) else str(error)
            )
        finally:
            flusher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await flusher
            record("P", meta["phase"])
            await record.flush()
            await self._save(meta)
            if meta["summary"]:
                await self._remember(meta)
            await self.redis.delete(LOCK)
        with contextlib.suppress(Exception):
            await self._clean_up_old_drops()

    async def _phase(self, meta: dict, record: Recorder, phase: str) -> None:
        meta["phase"] = phase
        record("P", phase)
        await record.flush()
        await self._save(meta)

    async def _sale(self, meta: dict, record: Recorder) -> None:
        s = self.settings
        app = self.app
        transport = ASGITransport(app=app)
        admin = {"X-Admin-Token": config.admin_token()} if config.admin_token() else {}
        async with AsyncClient(transport=transport, base_url="http://demo", timeout=60) as client:
            body: dict[str, Any] = {
                "name": f"demo {meta['id']}",
                "total_units": s.units,
                "strategy": meta["strategy"],
                "demo": True,
            }
            if meta["waiting_room"]:
                # Long enough for every buyer to line up before the doors open.
                opens = datetime.now(UTC) + timedelta(seconds=1.5 + s.buyers / 500)
                body |= {
                    "admit_per_second": s.admit_per_second,
                    "queue_mode": "fifo",
                    "starts_at": opens.isoformat(),
                }
            created = await client.post("/drops", json=body, headers=admin)
            created.raise_for_status()
            drop_id = created.json()["id"]
            meta["drop_id"] = drop_id
            buyers = [str(uuid4()) for _ in range(s.buyers + 1)]  # buyer numbers start at 1

            if meta["waiting_room"]:
                holds, latencies, reserve_seconds, peak = await self._line_up_and_buy(
                    meta, record, client, drop_id, buyers, opens
                )
            else:
                holds, latencies, reserve_seconds, peak = await self._burst(
                    meta, record, client, drop_id, buyers
                )

            await self._phase(meta, record, "checkout")
            order_of = await self._check_out(record, client, holds, buyers)

        await self._phase(meta, record, "pay")
        await self._pay(meta, record, drop_id, order_of)

        await self._phase(meta, record, "verify")
        report = await asyncio.to_thread(self._verify, drop_id)
        meta["rules"] = [
            {
                "id": rule_id,
                "name": name,
                "ok": not [v for v in report.violations if v.startswith(rule_id + " ")],
                "detail": "; ".join(
                    v.split(": ", 1)[1] for v in report.violations if v.startswith(rule_id + " ")
                ),
            }
            for rule_id, name in RULES
        ]
        record("v", sum(rule["ok"] for rule in meta["rules"]))
        charges = await self._count_charges(drop_id)
        latencies.sort()
        counts = record.counts
        meta["summary"] = {
            "sold": len(holds),
            "oversold": max(0, len(holds) - s.units),
            "told_sold_out": counts.get("s", 0),
            "reserve_seconds": round(reserve_seconds, 3),
            "requests_per_second": round(len(latencies) / reserve_seconds)
            if reserve_seconds
            else 0,
            "p50_ms": round(statistics.median(latencies), 1) if latencies else None,
            "p99_ms": round(latencies[max(0, int(len(latencies) * 0.99) - 1)], 1)
            if latencies
            else None,
            "peak_in_flight": peak,
            # Every winner clicks Pay twice, so each order means two requests.
            "checkout_requests": 2 * counts.get("o", 0),
            "orders": counts.get("o", 0),
            "second_clicks_absorbed": counts.get("d", 0),
            "paid": counts.get("p", 0),
            "failed": counts.get("f", 0),
            "payment_errors": counts.get("u", 0) + counts.get("T", 0),
            "money_taken_then_error": counts.get("T", 0),
            "repeat_charges_absorbed": counts.get("x", 0),
            "worker_stopped": counts.get("k", 0) > 0,
            "charges": charges["charges"],
            "double_charges": charges["double_charges"],
            "rules_passed": sum(rule["ok"] for rule in meta["rules"]),
            "total_seconds": round(record.ms() / 1000, 2),
        }

    async def _burst(self, meta, record, client, drop_id, buyers):
        """Everyone clicks at once, at most `at_a_time` requests in flight."""
        s = self.settings
        await self._phase(meta, record, "reserve")
        gate = asyncio.Semaphore(s.at_a_time)
        holds: dict[int, str] = {}
        latencies: list[float] = []
        flight = {"now": 0, "peak": 0}

        async def gauge():
            while True:
                record("g", flight["now"], 0)
                await asyncio.sleep(0.05)

        async def buy(number: int):
            async with gate:
                flight["now"] += 1
                flight["peak"] = max(flight["peak"], flight["now"])
                began = time.perf_counter()
                answer = await client.post(
                    f"/drops/{drop_id}/reservations", headers={"X-User-Id": buyers[number]}
                )
                latencies.append((time.perf_counter() - began) * 1000)
                flight["now"] -= 1
            self._note_reserve(record, holds, number, answer)

        watcher = asyncio.create_task(gauge())
        began = time.perf_counter()
        try:
            await asyncio.gather(*(buy(n) for n in range(1, s.buyers + 1)))
        finally:
            watcher.cancel()
        record("g", 0, 0)
        return holds, latencies, time.perf_counter() - began, flight["peak"]

    async def _line_up_and_buy(self, meta, record, client, drop_id, buyers, opens):
        """Everyone lines up before the doors open, then is let in at a fixed rate."""
        s = self.settings
        rate = s.admit_per_second
        await self._phase(meta, record, "line")
        holds: dict[int, str] = {}
        latencies: list[float] = []
        flight = {"now": 0, "peak": 0}
        dice = random.Random()
        places: dict[int, dict] = {}

        async def gauge():
            while True:
                in_line = await self.redis.zcard(queue_key(drop_id))
                record("g", flight["now"], in_line)
                await asyncio.sleep(0.1)

        watcher = asyncio.create_task(gauge())
        try:
            # One at a time, so buyer number n really is n-th in line.
            for number in range(1, s.buyers + 1):
                answer = await client.post(
                    f"/drops/{drop_id}/queue", headers={"X-User-Id": buyers[number]}
                )
                answer.raise_for_status()
                places[number] = answer.json()
            wait = (opens - datetime.now(UTC)).total_seconds()
            if wait > 0:
                await asyncio.sleep(wait)
            await self._phase(meta, record, "reserve")
            record("O")
            began = time.perf_counter()

            async def wait_then_buy(number: int):
                place = places[number]
                while place["status"] != "admitted":
                    # Like a real page: the further back you are, the less often you ask.
                    expected = (place["position"] or 1) / rate
                    await asyncio.sleep(
                        min(max(expected * 0.6, 0.05), 2.0) * dice.uniform(0.8, 1.2)
                    )
                    answer = await client.post(
                        f"/drops/{drop_id}/queue", headers={"X-User-Id": buyers[number]}
                    )
                    answer.raise_for_status()
                    place = answer.json()
                record("w", number)
                flight["now"] += 1
                flight["peak"] = max(flight["peak"], flight["now"])
                started = time.perf_counter()
                answer = await client.post(
                    f"/drops/{drop_id}/reservations", headers={"X-User-Id": buyers[number]}
                )
                latencies.append((time.perf_counter() - started) * 1000)
                flight["now"] -= 1
                self._note_reserve(record, holds, number, answer)

            await asyncio.gather(*(wait_then_buy(n) for n in range(1, s.buyers + 1)))
        finally:
            watcher.cancel()
        record("g", 0, 0)
        return holds, latencies, time.perf_counter() - began, flight["peak"]

    @staticmethod
    def _note_reserve(record, holds: dict[int, str], number: int, answer) -> None:
        if answer.status_code == 201:
            holds[number] = answer.json()["hold_id"]
            record("h", number)
        elif answer.status_code == 409 and answer.json().get("detail") == "sold_out":
            record("s", number)
        else:
            record("e", number, answer.status_code)

    async def _check_out(self, record, client, holds: dict[int, str], buyers) -> dict[str, int]:
        """Every winner clicks Pay twice with the same idempotency key."""
        gate = asyncio.Semaphore(self.settings.checkout_at_a_time)
        order_of: dict[str, int] = {}

        async def pay(number: int, hold_id: str):
            headers = {"X-User-Id": buyers[number], "Idempotency-Key": f"demo-{hold_id}"}
            path = f"/reservations/{hold_id}/checkout"
            async with gate:
                first, second = await asyncio.gather(
                    client.post(path, headers=headers), client.post(path, headers=headers)
                )
            if first.status_code != 202:
                record("e", number, first.status_code)
                return
            order_id = first.json()["id"]
            order_of[order_id] = number
            record("o", number)
            if second.status_code == 202 and second.json()["id"] == order_id:
                record("d", number)

        await asyncio.gather(*(pay(number, hold) for number, hold in holds.items()))
        return order_of

    async def _pay(self, meta, record, drop_id: str, order_of: dict[str, int]) -> None:
        """Workers inside this process take the demo's payment jobs until none are left."""
        s = self.settings
        state = self.app.state
        half = s.failure_rate / 2 if meta["payment_failures"] else 0.0
        rates = {"unavailable": half, "timeout_after_charge": half}
        provider = WatchedProvider(state.pool, rates, record, order_of)
        if meta["worker_crash"]:
            failpoints.set_hook("worker.after_charge", _maybe_stop_worker)
        settled: set[str] = set()
        alive = {"workers": 0}

        async def worker(stops: bool):
            _stop_after_charge.set([True] if stops else None)
            alive["workers"] += 1
            try:
                while True:
                    try:
                        busy = await run_one_job(
                            state.pool,
                            state.strategies,
                            provider,
                            backoff_base=s.backoff_base,
                            lock_seconds=s.lock_seconds,
                            queue="demo",
                        )
                    except failpoints.Crash:
                        # This worker is gone. Its job stays locked until the lock runs out.
                        record("k", _buyer.get())
                        return
                    if not busy:
                        await asyncio.sleep(0.05)
            finally:
                alive["workers"] -= 1

        async def watch_orders():
            async with state.pool.connection() as conn:
                while True:
                    cur = await conn.execute(
                        """
                        SELECT id::text, status FROM orders
                        WHERE drop_id = %s AND status <> 'pending'
                        """,
                        (drop_id,),
                    )
                    for row in await cur.fetchall():
                        if row["id"] not in settled:
                            settled.add(row["id"])
                            record("p" if row["status"] == "paid" else "f", order_of.get(row["id"]))
                    record("W", alive["workers"])
                    if len(settled) >= len(order_of):
                        return
                    await asyncio.sleep(0.1)

        crews = [
            asyncio.create_task(worker(meta["worker_crash"] and n == 0)) for n in range(s.workers)
        ]
        try:
            await watch_orders()
        finally:
            for crew in crews:
                crew.cancel()
            await asyncio.gather(*crews, return_exceptions=True)

    def _verify(self, drop_id: str):
        with psycopg.connect(self.database_url) as conn:
            return verify_drop(conn, drop_id)

    async def _count_charges(self, drop_id: str) -> dict:
        async with self.app.state.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT count(*) AS charges,
                       count(*) - count(DISTINCT c.order_id) AS double_charges
                FROM payment_charges c JOIN orders o ON o.id = c.order_id
                WHERE o.drop_id = %s
                """,
                (drop_id,),
            )
            return await cur.fetchone()

    async def _remember(self, meta: dict) -> None:
        summary = meta["summary"]
        entry = {
            "id": meta["id"],
            "at": meta["started_at"],
            "strategy": meta["strategy"],
            "waiting_room": meta["waiting_room"],
            "payment_failures": meta["payment_failures"],
            "worker_crash": meta["worker_crash"],
            **{
                key: summary[key]
                for key in ("sold", "oversold", "reserve_seconds", "p99_ms", "paid", "rules_passed")
            },
        }
        await self.redis.lpush(HISTORY, json.dumps(entry))
        dropped = await self.redis.lrange(HISTORY, KEEP_RUNS, -1)
        if dropped:
            await self.redis.ltrim(HISTORY, 0, KEEP_RUNS - 1)
            old = [json.loads(item)["id"] for item in dropped]
            await self.redis.delete(*(meta_key(i) for i in old), *(events_key(i) for i in old))

    async def _clean_up_old_drops(self) -> None:
        """Keep the database small: delete the demo's drops beyond the newest few."""
        async with self.app.state.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "SELECT id FROM drops WHERE demo ORDER BY created_at DESC OFFSET %s",
                (KEEP_RUNS,),
            )
            old = [row["id"] for row in await cur.fetchall()]
            if not old:
                return
            await conn.execute(
                """
                DELETE FROM payment_charges
                WHERE order_id IN (SELECT id FROM orders WHERE drop_id = ANY(%s))
                """,
                (old,),
            )
            await conn.execute(
                """
                DELETE FROM jobs WHERE queue = 'demo'
                  AND payload ->> 'order_id' IN
                      (SELECT id::text FROM orders WHERE drop_id = ANY(%s))
                """,
                (old,),
            )
            await conn.execute(
                """
                DELETE FROM idempotency_keys
                WHERE key IN (SELECT 'demo-' || id FROM holds WHERE drop_id = ANY(%s))
                """,
                (old,),
            )
            await conn.execute("DELETE FROM drops WHERE id = ANY(%s)", (old,))


router = APIRouter()


def _visitor(request: Request) -> str:
    # Behind Caddy the visitor's address arrives in X-Forwarded-For.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post("/demo/runs", status_code=202)
async def start_demo(body: DemoRequest, request: Request):
    """Start a sale. One at a time, for everyone."""
    try:
        run_id = await request.app.state.demo.start(body, _visitor(request))
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except DemoBusy:
        raise HTTPException(409, "a sale is already running") from None
    except DemoCooldown:
        raise HTTPException(429, "wait a few seconds before starting another sale") from None
    return {"id": run_id}


@router.get("/demo/state")
async def demo_state(
    request: Request,
    run: str | None = None,
    since: int = Query(default=0, ge=0),
):
    """A sale's settings and results, and its events from number `since` on."""
    redis = request.app.state.redis
    run_id = run or await redis.get(CURRENT)
    if run_id is None:
        return {"run": None, "events": [], "next": 0}
    raw = await redis.get(meta_key(run_id))
    if raw is None:
        raise HTTPException(404, "no such sale, or it is too old")
    events = await redis.lrange(events_key(run_id), since, -1)
    return {
        "run": json.loads(raw),
        "events": [json.loads(e) for e in events],
        "next": since + len(events),
    }


@router.get("/demo/history")
async def demo_history(request: Request):
    """Summaries of the most recent sales, newest first."""
    items = await request.app.state.redis.lrange(HISTORY, 0, KEEP_RUNS - 1)
    return [json.loads(item) for item in items]
