import asyncio
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg import AsyncConnection
from redis.asyncio import BlockingConnectionPool, Redis

from drop import config
from drop.checkout import CheckoutError, checkout
from drop.db import make_pool
from drop.demo import DemoRunner
from drop.demo import router as demo_router
from drop.live import StockHub, announce, stream
from drop.payments import MockPaymentProvider
from drop.schemas import DropCreate, DropOut, HoldOut, OrderOut, QueuePlace
from drop.strategies import STRATEGY_NAMES, build_strategies
from drop.strategies.base import DropNotFound, Outcome
from drop.strategies.redis_counter import stock_key
from drop.sweeper import sweep_forever
from drop.waitingroom import WaitingRoom
from drop.worker import work_forever

DROP_COLUMNS = """
    d.id, d.name, d.total_units, d.strategy, d.hold_seconds, d.price_cents, d.created_at,
    d.admit_per_second, d.admit_seconds, d.queue_mode, d.starts_at,
    CASE WHEN d.strategy = 'unit_rows'
         THEN (SELECT count(*) FROM inventory_units u
               WHERE u.drop_id = d.id AND u.hold_id IS NULL)
         ELSE c.available
    END AS available
"""


async def get_conn(request: Request):
    """Borrow one pooled connection for the length of one request."""
    async with request.app.state.pool.connection() as conn:
        yield conn


Conn = Annotated[AsyncConnection, Depends(get_conn)]


def require_admin(token: Annotated[str | None, Header(alias="X-Admin-Token")] = None) -> None:
    """Guard for actions the public should not be able to do on a deployed copy."""
    expected = config.admin_token()
    if expected is None:
        return
    # compare_digest takes the same time whether the first or the last character is
    # wrong, so the response time does not leak how close a guess was.
    if token is None or not secrets.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(401, "admin token required")


Admin = Depends(require_admin)


def create_app(
    database_url: str | None = None,
    redis_url: str | None = None,
    sweep_interval: float | None = None,
    worker_interval: float | None = None,
) -> FastAPI:
    url = database_url or config.database_url()
    cache_url = redis_url or config.redis_url()
    interval = config.sweep_interval_seconds() if sweep_interval is None else sweep_interval
    work_every = config.worker_interval_seconds() if worker_interval is None else worker_interval

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = make_pool(url, max_size=config.pool_max_size())
        await pool.open()
        # A "blocking" pool makes a request wait for a free Redis connection when all
        # are busy. The default pool fails the request instead, which turns a crowd
        # in the waiting room into errors.
        redis = Redis.from_pool(
            BlockingConnectionPool.from_url(
                cache_url, max_connections=config.redis_pool_max_size(), decode_responses=True
            )
        )
        app.state.pool = pool
        app.state.redis = redis
        app.state.strategies = build_strategies(redis)
        # A drop's settings never change, so remember them instead of asking Postgres
        # on every single reservation.
        app.state.drop_settings = {}
        app.state.waiting_room = WaitingRoom(redis)

        async def load_stock(drop_id: UUID) -> dict | None:
            async with pool.connection() as conn:
                try:
                    drop = await _load_drop(conn, redis, drop_id)
                except HTTPException:
                    return None
            return {"available": drop["available"], "total_units": drop["total_units"]}

        app.state.hub = StockHub(redis, load_stock)
        await app.state.hub.start()
        app.state.payments = MockPaymentProvider(pool, config.payment_failure_rates())
        app.state.demo = DemoRunner(app, url)
        background = []
        if interval > 0:
            background.append(sweep_forever(pool, app.state.strategies, interval))
        if work_every > 0:
            background.append(
                work_forever(pool, app.state.strategies, app.state.payments, work_every)
            )
        tasks = [asyncio.create_task(coroutine) for coroutine in background]
        yield
        await app.state.demo.close()
        for task in tasks:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await app.state.hub.close()
        await redis.aclose()
        await pool.close()

    app = FastAPI(title="drop", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz(conn: Conn):
        await conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.get("/drops", response_model=list[DropOut])
    async def list_drops(conn: Conn, request: Request):
        """The 20 newest drops."""
        cur = await conn.execute(
            f"""
            SELECT {DROP_COLUMNS}
            FROM drops d
            JOIN inventory_counters c ON c.drop_id = d.id
            WHERE NOT d.demo
            ORDER BY d.created_at DESC
            LIMIT 20
            """
        )
        rows = await cur.fetchall()
        for row in rows:
            await _use_redis_stock(request.app.state.redis, row)
        return rows

    @app.post("/drops", status_code=201, response_model=DropOut, dependencies=[Admin])
    async def create_drop(body: DropCreate, conn: Conn, request: Request):
        if body.strategy not in STRATEGY_NAMES:
            raise HTTPException(422, f"unknown strategy: {body.strategy}")
        async with conn.transaction():
            cur = await conn.execute(
                """
                INSERT INTO drops (name, total_units, strategy, hold_seconds, price_cents,
                                   admit_per_second, admit_seconds, queue_mode, starts_at, demo)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    body.name,
                    body.total_units,
                    body.strategy,
                    body.hold_seconds,
                    body.price_cents,
                    body.admit_per_second,
                    body.admit_seconds,
                    body.queue_mode,
                    body.starts_at,
                    body.demo,
                ),
            )
            drop_id = (await cur.fetchone())["id"]
            await conn.execute(
                "INSERT INTO inventory_counters (drop_id, available) VALUES (%s, %s)",
                (drop_id, body.total_units),
            )
            if body.strategy == "unit_rows":
                await conn.execute(
                    """
                    INSERT INTO inventory_units (drop_id, unit_no)
                    SELECT %s, generate_series(1, %s)
                    """,
                    (drop_id, body.total_units),
                )
        strategy = request.app.state.strategies[body.strategy]
        await strategy.on_drop_created(drop_id, body.total_units)
        return await _load_drop(conn, request.app.state.redis, drop_id)

    @app.get("/drops/{drop_id}", response_model=DropOut)
    async def get_drop(drop_id: UUID, conn: Conn, request: Request):
        return await _load_drop(conn, request.app.state.redis, drop_id)

    @app.post("/drops/{drop_id}/queue", response_model=QueuePlace)
    async def join_queue(
        drop_id: UUID,
        request: Request,
        user_id: Annotated[UUID, Header(alias="X-User-Id")],
    ):
        """Join the waiting room, or ask where you are in it. Safe to call again and again.

        Answered from Redis alone: a crowd waiting in line costs the database nothing.
        """
        settings = await _drop_settings(request.app.state, drop_id)
        if settings["admit_per_second"] is None:
            # No waiting room on this drop: everyone may go straight to reserving.
            return QueuePlace(status="admitted")
        place = await request.app.state.waiting_room.enter(
            drop_id,
            user_id,
            settings["admit_per_second"],
            settings["admit_seconds"],
            settings["queue_mode"],
            starts_at_ms=_ms(settings["starts_at"]),
        )
        until = place.admitted_until_ms
        return QueuePlace(
            status=place.status,
            position=place.position,
            admitted_until=datetime.fromtimestamp(until / 1000, UTC) if until else None,
        )

    @app.post("/drops/{drop_id}/reservations", status_code=201, response_model=HoldOut)
    async def reserve(
        drop_id: UUID,
        request: Request,
        user_id: Annotated[UUID, Header(alias="X-User-Id")],
    ):
        state = request.app.state
        settings = await _drop_settings(state, drop_id)
        gated = settings["admit_per_second"] is not None
        if not gated and settings["starts_at"] and datetime.now(UTC) < settings["starts_at"]:
            raise HTTPException(409, "not_started")
        if gated and not await state.waiting_room.is_admitted(drop_id, user_id):
            # Turned away before a database connection is even borrowed.
            raise HTTPException(403, "not_admitted")
        strategy = state.strategies[settings["strategy"]]
        async with state.pool.connection() as conn:
            try:
                result = await strategy.reserve(conn, drop_id, user_id)
            except DropNotFound:
                raise HTTPException(404, "drop not found") from None
        if result.outcome is not Outcome.HELD:
            raise HTTPException(409, result.outcome.value)
        if gated:
            await state.waiting_room.leave(drop_id, user_id)
        await announce(state.redis, drop_id)
        return HoldOut(
            hold_id=result.hold_id,
            drop_id=drop_id,
            user_id=user_id,
            expires_at=result.expires_at,
        )

    @app.get("/drops/{drop_id}/events")
    async def stock_events(drop_id: UUID, request: Request):
        """A stream that stays open and sends the stock number whenever it changes."""
        await _drop_settings(request.app.state, drop_id)
        return StreamingResponse(
            stream(request.app.state.hub, drop_id),
            media_type="text/event-stream",
            # Tell proxies not to cache or buffer: each event must arrive at once.
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/reservations/{hold_id}/checkout", status_code=202, response_model=OrderOut)
    async def checkout_hold(
        hold_id: UUID,
        conn: Conn,
        user_id: Annotated[UUID, Header(alias="X-User-Id")],
        idempotency_key: Annotated[
            str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200)
        ] = None,
    ):
        try:
            return await checkout(conn, hold_id, user_id, idempotency_key)
        except CheckoutError as error:
            raise HTTPException(error.status_code, error.reason) from None

    @app.get("/orders/{order_id}", response_model=OrderOut)
    async def get_order(order_id: UUID, conn: Conn):
        cur = await conn.execute(
            """
            SELECT id, hold_id, drop_id, user_id, status, amount_cents, created_at
            FROM orders WHERE id = %s
            """,
            (order_id,),
        )
        order = await cur.fetchone()
        if order is None:
            raise HTTPException(404, "order not found")
        return order

    @app.get("/admin/dead-jobs", dependencies=[Admin])
    async def dead_jobs(conn: Conn):
        """The dead-letter queue: jobs that will not be retried, kept for a human to read."""
        cur = await conn.execute(
            """
            SELECT id, kind, payload, attempts, last_error, updated_at
            FROM jobs WHERE status = 'dead'
            ORDER BY updated_at DESC
            LIMIT 100
            """
        )
        return await cur.fetchall()

    app.include_router(demo_router)

    # The web page, if it has been built. Mounted last so it never hides an API route.
    if Path(config.web_dir()).is_dir():
        app.mount("/", StaticFiles(directory=config.web_dir(), html=True), name="web")

    return app


def _ms(moment: datetime | None) -> int:
    return int(moment.timestamp() * 1000) if moment else 0


async def _drop_settings(state, drop_id: UUID) -> dict:
    """A drop's fixed settings, read from Postgres once and then remembered."""
    known = state.drop_settings
    if drop_id not in known:
        async with state.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT strategy, admit_per_second, admit_seconds, queue_mode, starts_at
                FROM drops WHERE id = %s
                """,
                (drop_id,),
            )
            row = await cur.fetchone()
        if row is None:
            raise HTTPException(404, "drop not found")
        known[drop_id] = row
    return known[drop_id]


async def _load_drop(conn: AsyncConnection, redis: Redis, drop_id: UUID) -> dict:
    cur = await conn.execute(
        f"""
        SELECT {DROP_COLUMNS}
        FROM drops d
        JOIN inventory_counters c ON c.drop_id = d.id
        WHERE d.id = %s
        """,
        (drop_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "drop not found")
    await _use_redis_stock(redis, row)
    return row


async def _use_redis_stock(redis: Redis, row: dict) -> None:
    """For the Redis strategy the live stock number is the one in Redis."""
    if row["strategy"] == "redis_counter":
        stock = await redis.get(stock_key(row["id"]))
        if stock is not None:
            row["available"] = int(stock)


app = create_app()
