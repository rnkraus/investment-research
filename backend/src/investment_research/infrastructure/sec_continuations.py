"""Bounded, replayable Redis checkpoints for public EDGAR filing scans."""

import hmac
from hashlib import sha256
from secrets import token_hex

from pydantic import TypeAdapter
from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure.sec_cache import CONTINUATION_BYTES, CONTINUATION_SLOTS
from investment_research.modules.sec import SecAccessError, SecContinuationError
from investment_research.modules.sec.contracts import SecContinuationToken, SecFilingCheckpoint

_PREFIX = "investment-research:sec:continuations:v1"
_TTL = 900
_TOKEN = TypeAdapter(SecContinuationToken)
_INVALID = "SEC search continuation expired or invalid. Restart the search."


class RedisSecContinuations:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    def save(self, checkpoint: SecFilingCheckpoint) -> str:
        # The token is the SHA-256 digest of a random nonce plus the exact stored bytes.
        # Overwriting a slot invalidates old tokens without redirecting them to new data.
        payload = token_hex(32).encode("ascii") + checkpoint.model_dump_json().encode("utf-8")
        if len(payload) > CONTINUATION_BYTES:
            raise SecAccessError("SEC search state too large. Narrow the date range.")
        try:
            counter: object = self._redis.incr(f"{_PREFIX}:counter")
            if type(counter) is not int or counter < 1:
                raise SecAccessError("Invalid SEC continuation counter")
            slot = counter % CONTINUATION_SLOTS
            if self._redis.setex(f"{_PREFIX}:{slot}", _TTL, payload) is not True:
                raise SecAccessError("SEC continuation was not stored")
        except RedisError, OSError:
            raise SecAccessError("SEC continuation storage unavailable") from None
        return f"{slot}{sha256(payload).hexdigest()}"

    def load(self, token: str) -> SecFilingCheckpoint:
        try:
            _TOKEN.validate_python(token, strict=True)
            raw = self._redis.getrange(f"{_PREFIX}:{token[0]}", 0, CONTINUATION_BYTES)
            if not isinstance(raw, bytes) or not 64 < len(raw) <= CONTINUATION_BYTES:
                raise SecContinuationError(_INVALID)
            if not hmac.compare_digest(token[1:], sha256(raw).hexdigest()):
                raise SecContinuationError(_INVALID)
            return SecFilingCheckpoint.model_validate_json(raw[64:])
        except RedisError, OSError:
            raise SecAccessError("SEC continuation storage unavailable") from None
        except ValueError, RecursionError:
            raise SecContinuationError(_INVALID) from None
