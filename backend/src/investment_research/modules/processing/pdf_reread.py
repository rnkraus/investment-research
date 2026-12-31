"""Limit the cost of reading one stored PDF again before its new text is known."""

from collections.abc import Iterable
from math import ceil
from typing import NamedTuple

from investment_research.modules.search.contracts import (
    M1_EMBEDDING_BATCH_LIMIT,
    M1_EMBEDDING_CHARACTER_LIMIT,
)

# PDFium returned at most 9 percent more bytes than pypdf for 127 local PDFs.
_ALLOWANCE_PERCENT = 125
_ALLOWANCE_BYTES = 1_000


class RereadAllowance(NamedTuple):
    """The most that one confirmed pass may embed. The cost of every request is rounded up."""

    text_bytes: int
    batches: int


def text_bytes(texts: Iterable[str]) -> int:
    return sum(len(text.encode("utf-8")) for text in texts)


def reread_allowance(stored_bytes: int, stored_chunks: int) -> RereadAllowance:
    """Derive the limit from the stored text, which never changes.

    A request is full by its characters or by its chunks, so both add up. None of 114 local PDFs
    needed as many requests.
    """
    if stored_bytes < 1:
        raise ValueError("a stored PDF needs text")
    allowed = stored_bytes * _ALLOWANCE_PERCENT // 100 + _ALLOWANCE_BYTES
    return RereadAllowance(
        allowed,
        ceil(allowed / M1_EMBEDDING_CHARACTER_LIMIT)
        + ceil(stored_chunks / M1_EMBEDDING_BATCH_LIMIT),
    )
