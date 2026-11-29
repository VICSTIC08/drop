"""Live stock numbers for browsers, pushed over Server-Sent Events (SSE).

The naive way to show "37 left" is for every browser to ask again every second
(polling): 10,000 viewers means 10,000 requests a second that mostly answer
"nothing changed". Here the server keeps one connection open per browser and
writes a line down it only when the number changes.

How a change reaches a browser:
    1. Whatever changed the stock (a reservation, an expired hold, a failed
       payment) publishes a tiny "this drop changed" message on a Redis channel.
       It can be a different process, or a different machine.
    2. Each API process has ONE Redis subscription for all drops (`StockHub`).
    3. For each drop someone is watching, the hub reads the stock from the
       database once and hands the same answer to every viewer of that drop.
       1,000 viewers cost one query per change, not 1,000.

Redis pub/sub is fire-and-forget: a message sent while we were disconnected is
gone. So the hub also re-reads the stock every few seconds regardless. A viewer
can be briefly out of date, never permanently wrong.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from uuid import UUID

from redis.asyncio import Redis

log = logging.getLogger("drop.live")

CHANNEL_PATTERN = "drop:*:events"
# Handed to every viewer when the server shuts down, so their streams end cleanly.
CLOSED: dict = {"closed": True}


def channel(drop_id: UUID | str) -> str:
    return f"drop:{drop_id}:events"


async def announce(redis: Redis | None, drop_id: UUID | str) -> None:
    """Tell anyone watching that this drop's stock changed. Never fails the caller."""
    if redis is None:
        return
    try:
        await redis.publish(channel(drop_id), "stock")
    except Exception:
        log.warning("could not announce a stock change for drop %s", drop_id)


def sse(event: str, data: dict) -> str:
    """One event in the text format browsers expect: lines, then a blank line."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


class _Feed:
    """Everything about one drop that at least one browser is watching."""

    def __init__(self) -> None:
        self.viewers: set[asyncio.Queue] = set()
        self.changed = asyncio.Event()
        self.latest: dict | None = None
        self.task: asyncio.Task | None = None


class StockHub:
    def __init__(
        self,
        redis: Redis,
        load_stock: Callable[[UUID], Awaitable[dict | None]],
        min_interval: float = 0.1,
        refresh_seconds: float = 5.0,
    ):
        self.redis = redis
        self.load_stock = load_stock
        # Wait at least this long between two reads for one drop. During a rush the
        # stock changes hundreds of times a second; viewers need the latest number,
        # not every number.
        self.min_interval = min_interval
        self.refresh_seconds = refresh_seconds
        self.feeds: dict[UUID, _Feed] = {}
        self._listener: asyncio.Task | None = None

    async def start(self) -> None:
        self._listener = asyncio.create_task(self._listen())

    async def close(self) -> None:
        tasks = [self._listener] + [feed.task for feed in self.feeds.values()]
        for feed in self.feeds.values():
            for viewer in feed.viewers:
                _offer(viewer, CLOSED)
        for task in tasks:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        self.feeds.clear()

    async def _listen(self) -> None:
        """The one Redis subscription: turn each message into a nudge for that drop's feed."""
        while True:
            try:
                async with self.redis.pubsub() as pubsub:
                    await pubsub.psubscribe(CHANNEL_PATTERN)
                    # Anything published while we were not subscribed is lost: re-read all.
                    for feed in self.feeds.values():
                        feed.changed.set()
                    async for message in pubsub.listen():
                        if message["type"] != "pmessage":
                            continue
                        with suppress(ValueError, IndexError):
                            feed = self.feeds.get(UUID(message["channel"].split(":")[1]))
                            if feed is not None:
                                feed.changed.set()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("lost the Redis subscription; reconnecting")
                await asyncio.sleep(1)

    async def _broadcast(self, drop_id: UUID, feed: _Feed) -> None:
        """Read the stock when it changed (or every few seconds) and hand it to every viewer."""
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(feed.changed.wait(), self.refresh_seconds)
            feed.changed.clear()
            try:
                stock = await self.load_stock(drop_id)
            except Exception:
                log.exception("could not read the stock of drop %s", drop_id)
                stock = feed.latest
            if stock is not None and stock != feed.latest:
                feed.latest = stock
                for viewer in feed.viewers:
                    _offer(viewer, stock)
            await asyncio.sleep(self.min_interval)

    async def watch(self, drop_id: UUID, idle_seconds: float = 15.0) -> AsyncIterator[dict | None]:
        """Yield the stock now, then again every time it changes, until the viewer leaves.

        Yields None when nothing has changed for `idle_seconds`, so the caller can
        send a keep-alive line.
        """
        first = await self.load_stock(drop_id)
        if first is None:
            return
        feed = self.feeds.get(drop_id)
        if feed is None:
            feed = self.feeds[drop_id] = _Feed()
            feed.task = asyncio.create_task(self._broadcast(drop_id, feed))
        viewer: asyncio.Queue = asyncio.Queue(maxsize=1)
        feed.viewers.add(viewer)
        try:
            yield first
            last = first
            # The number may have moved between our read and joining the feed.
            if feed.latest is not None:
                _offer(viewer, feed.latest)
            feed.changed.set()
            while True:
                try:
                    stock = await asyncio.wait_for(viewer.get(), idle_seconds)
                except TimeoutError:
                    yield None
                    continue
                if stock is CLOSED:
                    return
                if stock != last:
                    last = stock
                    yield stock
        finally:
            feed.viewers.discard(viewer)
            if not feed.viewers and self.feeds.get(drop_id) is feed:
                del self.feeds[drop_id]
                if feed.task is not None:
                    feed.task.cancel()


def _offer(viewer: asyncio.Queue, stock: dict) -> None:
    """Give a viewer the newest value, replacing one they have not read yet.

    A slow browser must never make the server queue up old numbers for it.
    """
    with suppress(asyncio.QueueEmpty):
        viewer.get_nowait()
    viewer.put_nowait(stock)


async def stream(hub: StockHub, drop_id: UUID, keepalive_seconds: float = 15.0):
    """The body of the SSE response: stock events, with a comment line now and then
    so proxies do not close a connection that looks idle."""
    async for stock in hub.watch(drop_id, keepalive_seconds):
        yield ": keep-alive\n\n" if stock is None else sse("stock", stock)
