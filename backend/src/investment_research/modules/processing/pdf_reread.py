"""Limit the cost of reading one stored PDF again before its new text is known."""

from collections.abc import Iterable

# PDFium returned at most 9 percent more bytes than pypdf for 127 local PDFs.
_ALLOWANCE_PERCENT = 125
_ALLOWANCE_BYTES = 1_000


def text_bytes(texts: Iterable[str]) -> int:
    return sum(len(text.encode("utf-8")) for text in texts)


def reread_allowance(stored_bytes: int) -> int:
    """Return the most text one confirmed pass may embed. Stored blocks never change."""
    if stored_bytes < 1:
        raise ValueError("a stored PDF needs text")
    return stored_bytes * _ALLOWANCE_PERCENT // 100 + _ALLOWANCE_BYTES
