"""Bounded public EDGAR metadata shared independently of workspace records."""

import json
from dataclasses import dataclass

from redis import Redis
from redis.exceptions import RedisError

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.directory import parse_company_directory
from investment_research.modules.sec.submissions import parse_recent_filings

_PREFIX = "investment-research:sec:public:v1"
# Redis also hosts the broker. Bound payloads even when many issuers are requested.
_SUBMISSION_SLOTS = 16
_MIB = 1024 * 1024


def reject_nonfinite(value: str) -> object:
    raise ValueError("Non-finite JSON number")


@dataclass(frozen=True)
class SecMetadataCache:
    """One directory or issuer slot. Always check issuer identity on a slot collision."""

    redis: Redis | None
    cik: str | None = None

    @property
    def key(self) -> str:
        if self.cik is None:
            return f"{_PREFIX}:directory"
        return f"{_PREFIX}:submissions:{int(self.cik) % _SUBMISSION_SLOTS}"

    @property
    def limit(self) -> int:
        return 2 * _MIB if self.cik is None else _MIB

    def validate(self, payload: dict[str, object]) -> None:
        if self.cik is None:
            parse_company_directory(payload)
        else:
            parse_recent_filings(payload, self.cik)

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
            self.validate(payload)
            return payload
        except RedisError, OSError, ValueError, RecursionError, SecAccessError:
            # A miss still requires a separate successful Redis admission.
            return None

    def write(self, payload: dict[str, object]) -> None:
        self.validate(payload)
        if self.redis is None:
            return
        try:
            raw = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
            if len(raw) <= self.limit:
                ttl = 86400 if self.cik is None else 900
                self.redis.setex(self.key, ttl, raw)
        except RedisError, OSError, ValueError, RecursionError:
            # An optional cache write must not invalidate an approved provider result.
            return
