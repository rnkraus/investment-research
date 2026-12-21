"""Bounded public EDGAR metadata shared independently of workspace records."""

import json
from dataclasses import dataclass

from redis import Redis
from redis.exceptions import RedisError

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.directory import parse_company_directory

_PREFIX = "investment-research:sec:public:v1"
# Redis also hosts the broker. Bound payloads even when many issuers are requested.
ISSUER_SLOTS = 16
_MIB = 1024 * 1024
CONTINUATION_SLOTS = 8
CONTINUATION_BYTES = 256 * 1024
ISSUER_BYTES = (16 * _MIB - CONTINUATION_SLOTS * CONTINUATION_BYTES) // ISSUER_SLOTS


def reject_nonfinite(value: str) -> object:
    raise ValueError("Non-finite JSON number")


@dataclass(frozen=True)
class SecMetadataCache:
    """The public ticker directory has its own independent slot."""

    redis: Redis | None

    @property
    def key(self) -> str:
        return f"{_PREFIX}:directory"

    @property
    def limit(self) -> int:
        return 2 * _MIB

    def read(self) -> dict[str, object] | None:
        if self.redis is None:
            return None
        try:
            # GETRANGE includes its final offset. Read one extra byte to detect overflow.
            raw = self.redis.getrange(self.key, 0, self.limit)
            if not isinstance(raw, (bytes, str)) or not raw or len(raw) > self.limit:
                return None
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            payload = json.loads(text, parse_constant=reject_nonfinite)
            if not isinstance(payload, dict):
                return None
            parse_company_directory(payload)
            return payload
        except RedisError, OSError, ValueError, RecursionError, SecAccessError:
            # A miss still requires a separate successful Redis admission.
            return None

    def write(self, payload: dict[str, object]) -> None:
        parse_company_directory(payload)
        if self.redis is None:
            return
        try:
            raw = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
            if len(raw) <= self.limit:
                self.redis.setex(self.key, 86400, raw)
        except RedisError, OSError, ValueError, RecursionError:
            # An optional cache write must not invalidate an approved provider result.
            return
