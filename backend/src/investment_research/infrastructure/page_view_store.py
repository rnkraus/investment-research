"""Fixed number of short-lived page views in the Redis instance that also carries the queue."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from investment_research.modules.evidence.page_view import (
    ClaimOutcome,
    PageViewKey,
    PageViewStoreError,
)
from investment_research.modules.processing.page_view import PageView
from investment_research.settings import QueueSettings

# Redis holds 128 MB, never evicts and also carries jobs. Views use at most 16 MiB of it.
PAGE_VIEW_SLOTS: Final = 8
PAGE_VIEW_BYTES: Final = 2 * 1024**2
READY_SECONDS: Final = 600
WAITING_SECONDS: Final = 120
RENDERING_SECONDS: Final = 60
FAILED_SECONDS: Final = 30

# Scan only the fixed slots. A waiting slot is never replaced, so jobs are bounded as well.
_SLOTS = """
local op, id, seconds = ARGV[1], ARGV[2], tonumber(ARGV[3])
local key, free, victim, oldest
for i = 1, #KEYS - 1 do
    local owner = redis.call('HGET', KEYS[i], 'id')
    if owner == id then
        key = KEYS[i]
    elseif not owner then
        free = free or KEYS[i]
    elseif redis.call('HGET', KEYS[i], 'state') ~= 'PENDING' then
        local age = tonumber(redis.call('HGET', KEYS[i], 'age')) or 0
        if not oldest or age < oldest then oldest = age; victim = KEYS[i] end
    end
end
if op == 'claim' then
    if key then
        return {redis.call('HGET', key, 'state'), redis.call('HGET', key, 'value') or ''}
    end
    key = free or victim
    if not key then return {'FULL', ''} end
    redis.call('DEL', key)
    redis.call('HSET', key, 'id', id, 'state', 'PENDING', 'age', redis.call('INCR', KEYS[#KEYS]))
    redis.call('EXPIRE', key, seconds)
    redis.call('EXPIRE', KEYS[#KEYS], 86400)
    return {'CLAIMED', ''}
end
if not key or redis.call('HGET', key, 'state') ~= 'PENDING' then return {'GONE', ''} end
if op == 'release' then
    redis.call('DEL', key)
elseif op == 'begin' then
    redis.call('EXPIRE', key, seconds)
else
    redis.call('HSET', key, 'state', op, 'value', ARGV[4])
    redis.call('EXPIRE', key, seconds)
end
return {'OK', ''}
"""


@contextmanager
def open_page_view_redis(queue: QueueSettings) -> Iterator[Redis]:
    """Own a small bounded pool for the lifetime of one process."""

    with Redis.from_url(
        queue.require_redis_url(),
        socket_connect_timeout=2,
        socket_timeout=2,
        retry=Retry(NoBackoff(), 0),
        max_connections=4,
    ) as redis:
        yield redis


@dataclass(frozen=True, slots=True)
class RedisPageViewStore:
    """Atomic slot changes without locks. Expiry is the only cleanup."""

    redis: Redis
    prefix: str = "investment-research:page-view:v1"

    def claim(self, key: PageViewKey) -> tuple[ClaimOutcome, PageView | None]:
        """Return a stored view, or reserve a slot."""

        state, value = self._call("claim", key, WAITING_SECONDS)
        try:
            outcome = ClaimOutcome(state)
            view = PageView.model_validate_json(value) if outcome is ClaimOutcome.READY else None
        except ValidationError, ValueError:
            raise PageViewStoreError("stored page view is invalid") from None
        return outcome, view

    def begin(self, key: PageViewKey) -> bool:
        """Keep a reserved slot while the page is rendered."""

        return self._call("begin", key, RENDERING_SECONDS)[0] == "OK"

    def publish(self, key: PageViewKey, view: PageView) -> None:
        """Store a view within the size limit. Record a larger one as failed."""

        value = view.model_dump_json()
        if len(value) > PAGE_VIEW_BYTES:
            # Rendering again gives the same size, so do not retry soon.
            self._call("FAILED", key, READY_SECONDS)
        else:
            self._call("READY", key, READY_SECONDS, value)

    def fail(self, key: PageViewKey) -> None:
        """Let readers stop waiting and allow a later attempt."""

        self._call("FAILED", key, FAILED_SECONDS)

    def release(self, key: PageViewKey) -> None:
        """Free a reserved slot at once."""

        self._call("release", key, 1)

    @property
    def keys(self) -> tuple[str, ...]:
        """Return every key this store may write."""

        return (*(f"{self.prefix}:{i}" for i in range(PAGE_VIEW_SLOTS)), f"{self.prefix}:clock")

    def _call(self, op: str, key: PageViewKey, seconds: int, value: str = "") -> tuple[str, bytes]:
        keys = self.keys
        try:
            result: object = self.redis.eval(
                _SLOTS, len(keys), *keys, op, str(key), str(seconds), value
            )
        except RedisError, OSError:
            raise PageViewStoreError("page view store is unavailable") from None
        if (
            not isinstance(result, list)
            or len(result) != 2
            or not all(isinstance(item, bytes) for item in result)
            or len(result[1]) > PAGE_VIEW_BYTES
        ):
            raise PageViewStoreError("page view store returned an invalid result")
        return result[0].decode("ascii", errors="replace"), result[1]
