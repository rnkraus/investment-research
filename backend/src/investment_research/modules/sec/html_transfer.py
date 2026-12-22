"""Versioned SEC HTML admission contract. No HTML parser in the worker."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .downloads import SecInvalidOriginalError


@dataclass(frozen=True, slots=True)
class HtmlLimits:
    size: int = 4 * 1024 * 1024
    nodes: int = 100000
    tables: int = 256
    cells: int = 20000
    slots: int = 30000
    blocks: int = 20000
    characters: int = 2000000


HTML_LIMITS = HtmlLimits()
MAX_HTML = HTML_LIMITS.size
type ParserVersion = Literal["sec-text-v3.10/selectolax-1.0.2"]
PARSER: ParserVersion = "sec-text-v3.10/selectolax-1.0.2"
type Size = Annotated[int, Field(gt=0, le=MAX_HTML)]
type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_TERMINAL = re.compile(
    rb'(<script\s+(?:type="text/javascript"\s+)?src="/[a-z0-9_~-]+(?:/[a-z0-9_~-]+)+"\s*></script>)'
    rb"\s*</body>\s*</html>\s*(?:</text>\s*</document>\s*)?\Z",
    re.I,
)


def _unique(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        return cls.model_validate(json.loads(raw.decode("ascii"), object_pairs_hook=_unique))


class HtmlAdmission(_Wire):
    protocol: Literal["v3"]
    operation: Literal["admit"]
    parser: ParserVersion
    configuration: Literal["sec-admit-v1"]
    policy: Literal["sec-html-v1"]
    limit: Size
    character_limit: Annotated[int, Field(gt=0, le=2000000)]
    index_size: Size
    transfer_size: Size
    transfer_sha256: Digest

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if not self.index_size <= self.transfer_size <= self.limit:
            raise ValueError("invalid transfer size")
        return self

    @classmethod
    def create(cls, body: bytes, index_size: int, limit: int, characters: int) -> Self:
        return cls(
            protocol="v3",
            operation="admit",
            parser=PARSER,
            configuration="sec-admit-v1",
            policy="sec-html-v1",
            limit=min(limit, MAX_HTML),
            character_limit=min(characters, 2000000),
            index_size=index_size,
            transfer_size=len(body),
            transfer_sha256=sha256(body).hexdigest(),
        )


class HtmlReceipt(_Wire):
    request: HtmlAdmission
    action: Literal["unchanged", "delivery_removed"]
    original_size: Size
    original_sha256: Digest
    start: int | None
    end: int | None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        request = self.request
        if self.original_size != request.index_size:
            raise ValueError("wrong original size")
        if self.action == "unchanged":
            if (
                self.start is not None
                or self.end is not None
                or request.transfer_size != self.original_size
                or request.transfer_sha256 != self.original_sha256
            ):
                raise ValueError("inconsistent unchanged transfer")
        elif (
            self.start is None
            or self.end is None
            or not max(0, request.transfer_size - 4096)
            <= self.start
            < self.end
            <= request.transfer_size
            or self.end - self.start != request.transfer_size - self.original_size
        ):
            raise ValueError("invalid exclusion")
        return self


def candidate(body: bytes, request: HtmlAdmission) -> tuple[bytes, HtmlReceipt]:
    """Independently reconstruct the only permissible byte copy on either side."""
    if len(body) != request.transfer_size or sha256(body).hexdigest() != request.transfer_sha256:
        raise SecInvalidOriginalError("transfer mismatch")
    count = body.lower().count(b"<script")
    original = body
    start = end = None
    if count:
        match = _TERMINAL.search(body, max(0, len(body) - 4096))
        if count != 1 or not match:
            raise SecInvalidOriginalError("unexpected script")
        start, end = match.span(1)
        original = body[:start] + body[end:]
    if len(original) != request.index_size:
        raise SecInvalidOriginalError("index mismatch")
    return original, HtmlReceipt(
        request=request,
        action="delivery_removed" if count else "unchanged",
        original_size=len(original),
        original_sha256=sha256(original).hexdigest(),
        start=start,
        end=end,
    )


class HtmlAdmitter(Protocol):
    def admit(self, body: bytes, request: HtmlAdmission, *, deadline: float) -> HtmlReceipt: ...
