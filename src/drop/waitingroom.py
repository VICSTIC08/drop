"""A waiting room: let the crowd in at a rate the database can take, in a fair order.

Without one, every buyer hits the reservation endpoint in the same second and
the winners are whoever's request happened to arrive first. With one, buyers
line up in Redis (cheap, no database involved) and are let through a few at a
time. Only buyers whose turn has come may try to reserve.

Everything is decided inside Redis by one script, so it is correct no matter
how many copies of the API are running, and it uses one clock: Redis's own.

Redis keys, all per drop:
    drop:{id}:queue      sorted set, buyer -> place in line (lowest goes first)
    drop:{id}:admitted   sorted set, buyer -> when their turn runs out (ms)
    drop:{id}:gate       hash: next ticket number, when we last let people in,
                         and the leftover fraction of a person
"""

import random
from dataclasses import dataclass
from uuid import UUID

from redis.asyncio import Redis

# One indivisible step: let the next buyers through, then answer for this buyer.
#
# Letting buyers through is a "token bucket": time passing earns tokens at
# admit_per_second, each token lets one buyer in. Unused tokens are capped at one
# second's worth, so a quiet minute cannot turn into a sudden flood later.
#
# KEYS: queue, admitted, gate
# ARGV: user, admit_per_second, admit_seconds, lottery ticket (-1 = first come first served),
#       join (1 = put me in line if I am not there, 0 = only look),
#       starts_at in ms (0 = already open): before it, buyers line up but nobody is let in
# Returns {state, position, admitted_until_ms}; state 0 = not in line, 1 = waiting, 2 = admitted.
ENTER_SCRIPT = """
local queue, admitted, gate = KEYS[1], KEYS[2], KEYS[3]
local user = ARGV[1]
local rate = tonumber(ARGV[2])
local turn_ms = tonumber(ARGV[3]) * 1000
local ticket = tonumber(ARGV[4])
local join = ARGV[5] == '1'
local starts_at = tonumber(ARGV[6])

local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)

redis.call('ZREMRANGEBYSCORE', admitted, '-inf', now)

local until_ms = redis.call('ZSCORE', admitted, user)
if not until_ms and join and not redis.call('ZSCORE', queue, user) then
    if ticket < 0 then
        ticket = redis.call('HINCRBY', gate, 'next_ticket', 1)
    end
    redis.call('ZADD', queue, ticket, user)
end

if now >= starts_at then
    local last = tonumber(redis.call('HGET', gate, 'last_ms'))
    local tokens = tonumber(redis.call('HGET', gate, 'tokens') or '0')
    if last then
        tokens = math.min(tokens + (now - last) * rate / 1000, rate)
    else
        tokens = math.min(rate, 1)
    end
    local let_in = math.floor(tokens)
    if let_in > 0 then
        local next_up = redis.call('ZPOPMIN', queue, let_in)
        for i = 1, #next_up, 2 do
            redis.call('ZADD', admitted, now + turn_ms, next_up[i])
        end
        tokens = tokens - (#next_up / 2)
    end
    redis.call('HSET', gate, 'last_ms', now, 'tokens', tostring(tokens))
end

until_ms = redis.call('ZSCORE', admitted, user)
if until_ms then
    return {2, 0, tonumber(until_ms)}
end
local rank = redis.call('ZRANK', queue, user)
if rank then
    return {1, rank + 1, 0}
end
return {0, 0, 0}
"""

# Is this buyer's turn still running? Uses Redis's clock, like everything above.
CHECK_SCRIPT = """
local until_ms = redis.call('ZSCORE', KEYS[1], ARGV[1])
if not until_ms then return 0 end
local t = redis.call('TIME')
if tonumber(until_ms) <= t[1] * 1000 + math.floor(t[2] / 1000) then return 0 end
return 1
"""


def queue_key(drop_id: UUID | str) -> str:
    return f"drop:{drop_id}:queue"


def admitted_key(drop_id: UUID | str) -> str:
    return f"drop:{drop_id}:admitted"


def gate_key(drop_id: UUID | str) -> str:
    return f"drop:{drop_id}:gate"


@dataclass(frozen=True)
class Place:
    status: str  # "not_in_line", "waiting" or "admitted"
    position: int | None = None  # 1 = next to be let in
    admitted_until_ms: int | None = None


class WaitingRoom:
    def __init__(self, redis: Redis, rng: random.Random | None = None):
        self.redis = redis
        self.random = rng or random.Random()
        self._enter = redis.register_script(ENTER_SCRIPT)
        self._check = redis.register_script(CHECK_SCRIPT)

    async def enter(
        self,
        drop_id: UUID,
        user_id: UUID,
        admit_per_second: int,
        admit_seconds: int,
        queue_mode: str = "fifo",
        join: bool = True,
        starts_at_ms: int = 0,
    ) -> Place:
        """Join the line (or look up your place) and let the next buyers through."""
        ticket = self.random.randrange(2**31) if queue_mode == "lottery" else -1
        state, position, until_ms = await self._enter(
            keys=[queue_key(drop_id), admitted_key(drop_id), gate_key(drop_id)],
            args=[
                str(user_id),
                admit_per_second,
                admit_seconds,
                ticket,
                1 if join else 0,
                starts_at_ms,
            ],
        )
        if state == 2:
            return Place("admitted", admitted_until_ms=until_ms)
        if state == 1:
            return Place("waiting", position=position)
        return Place("not_in_line")

    async def is_admitted(self, drop_id: UUID, user_id: UUID) -> bool:
        return await self._check(keys=[admitted_key(drop_id)], args=[str(user_id)]) == 1

    async def leave(self, drop_id: UUID, user_id: UUID) -> None:
        """The buyer got their unit: their turn is used up."""
        await self.redis.zrem(admitted_key(drop_id), str(user_id))
