"""Bounded EDGAR issuer hashes with atomic admission and independent field lifetimes."""

from dataclasses import dataclass
from uuid import uuid4

from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure.sec_cache import ISSUER_BYTES, ISSUER_SLOTS
from investment_research.infrastructure.sec_codec import (
    decode_metadata,
    encode_metadata,
    history_field,
)
from investment_research.modules.sec.contracts import (
    SecHistoryBatch,
    SecHistoryFile,
    SecIssuerSubmissions,
)

# Scan only the fixed slots. The counter and slot metadata expire even without further traffic.
# No locks span a provider request. A stale writer must still own its observed generation.
_ISSUER = """
local op, cik, expected, field, limit = ARGV[1], ARGV[2], ARGV[3], ARGV[4], tonumber(ARGV[5])
local key, free, victim, oldest
for i=1,#KEYS-1 do
    local owner = redis.call('HGET', KEYS[i], 'cik')
    if owner == cik then key = KEYS[i]; break end
    if not owner then
        free = free or KEYS[i]
    else
        local age = tonumber(redis.call('HGET', KEYS[i], 'touch')) or 0
        if not oldest or age < oldest then oldest = age; victim = KEYS[i] end
    end
end
local function touch()
    redis.call('HSET', key, 'touch', redis.call('INCR', KEYS[#KEYS]))
    redis.call('EXPIRE', KEYS[#KEYS], 86401)
end
local gen = key and redis.call('HGET', key, 'gen') or ''
local recent = field == 'recent'
if not recent and (not key or gen ~= expected or gen == '' or
    redis.call('HEXISTS', key, 'recent') == 0 or
    not string.find(redis.call('HGET', key, 'manifest') or '', field, 1, true)) then
    return {'', ''}
end
if op == 'read' then
    if not key or gen == '' or redis.call('HSTRLEN', key, field) > limit then
        return {gen, ''}
    end
    local value = redis.call('HGET', key, field)
    if value then touch() end
    return {gen, value or ''}
end
if gen ~= expected then return {'', ''} end
local value, token, manifest = ARGV[6], ARGV[7], ARGV[8]
local used = #value
if recent then
    used = used + #manifest
    if used > limit then return {'', ''} end
    if not key then
        key = free or victim
        redis.call('DEL', key)
    end
    local allowed = {}
    for name in string.gmatch(manifest, '[^,]+') do allowed[name] = true end
    for _, name in ipairs(redis.call('HKEYS', key)) do
        if string.sub(name,1,2) == 'h:' then
            local size = redis.call('HSTRLEN', key, name)
            if allowed[name] and used + size <= limit then
                used = used + size
            else
                redis.call('HDEL', key, name)
            end
        end
    end
    gen = token
    redis.call('HSET', key, 'gen', gen, 'cik', cik, 'manifest', manifest)
else
    if redis.call('HGET', key, field) == value then return {gen, ''} end
    for _, name in ipairs(redis.call('HKEYS', key)) do
        if name ~= field and (name == 'recent' or name == 'manifest' or
            string.sub(name,1,2) == 'h:') then
            used = used + redis.call('HSTRLEN', key, name)
        end
    end
    if used > limit then return {'', ''} end
end
redis.call('HSET', key, field, value)
redis.call('HEXPIRE', key, recent and 900 or 86400, 'FIELDS', 1, field)
redis.call('EXPIRE', key, 86400)
touch()
return {gen, ''}
"""


@dataclass(frozen=True)
class RedisIssuerCache:
    redis: Redis | None
    prefix: str = "investment-research:sec:issuer:v2"

    @property
    def keys(self) -> tuple[str, ...]:
        return (*(f"{self.prefix}:{i}" for i in range(ISSUER_SLOTS)), f"{self.prefix}:clock")

    def _call(
        self, op: str, cik: str, expected: str | None, field: str, *args: str
    ) -> tuple[str | None, bytes]:
        if self.redis is not None:
            try:
                keys = self.keys
                result = self.redis.eval(
                    _ISSUER,
                    len(keys),
                    *keys,
                    op,
                    cik,
                    expected or "",
                    field,
                    str(ISSUER_BYTES),
                    *args,
                )
                if isinstance(result, list) and len(result) == 2:
                    token, raw = result
                    if (
                        isinstance(token, bytes)
                        and len(token) == 32
                        and isinstance(raw, bytes)
                        and len(raw) <= ISSUER_BYTES
                    ):
                        return token.decode("ascii"), raw
            except RedisError, OSError, UnicodeError:
                pass
        return None, b""

    def read(
        self, cik: str, file: SecHistoryFile | None = None, generation: str | None = None
    ) -> tuple[str | None, SecIssuerSubmissions | SecHistoryBatch | None]:
        if file and (not generation or cik != file.cik):
            return None, None
        token, raw = self._call("read", cik, generation, history_field(file) if file else "recent")
        if raw and (file is None or token == generation):
            try:
                return token, decode_metadata(raw, cik, file)
            except ValueError, RecursionError, TypeError, OverflowError:
                pass
        return token, None

    def publish(
        self, value: SecIssuerSubmissions | SecHistoryBatch, expected: str | None
    ) -> str | None:
        if self.redis is None:
            return None
        if isinstance(value, SecIssuerSubmissions):
            cik, field = value.cik, "recent"
            manifest = ",".join(history_field(file) for file in value.history_files)
        elif expected:
            cik, field, manifest = value.file.cik, history_field(value.file), ""
        else:
            return None
        raw = encode_metadata(value)
        if len(raw) + len(manifest) > ISSUER_BYTES:
            return None
        token, _ = self._call(
            "write", cik, expected, field, raw.decode("utf-8"), uuid4().hex, manifest
        )
        return token
