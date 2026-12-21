"""Measure non-overlapping SEC chunk layouts without producing searchable text."""

import argparse
import json
import os
from collections import Counter
from collections.abc import Sequence
from hashlib import sha256
from itertools import groupby, pairwise
from statistics import median

from pydantic import BaseModel, ConfigDict, Field

from investment_research.modules.processing.domain import StructureBlockType
from investment_research.modules.sec.html_transfer import PARSER


class Block(BaseModel):
    model_config = ConfigDict(frozen=True)
    ordinal: int = Field(ge=0, lt=20000, strict=True)
    kind: StructureBlockType
    length: int = Field(ge=1, le=4000, strict=True)
    cell: tuple[int, int, int] | None = None
    continuation: bool = Field(default=False, strict=True)


def width(group: Sequence[Block]) -> int:
    """One separator per pair of blocks. Separators have no source coordinates."""
    return sum(b.length for b in group) + len(group) - 1


def chunks(blocks: list[Block], target: int, cap: int = 20000) -> list[list[Block]]:
    """Pack whole rows where possible. Never split a block or cross a gap or table."""
    groups: list[list[Block]] = []
    pending: list[Block] = []
    previous = None
    for block in blocks:
        if (block.kind == "TABLE") != (block.cell is not None):
            raise ValueError("Invalid table block")
        if previous is not None and block.ordinal <= previous.ordinal:
            raise ValueError("Invalid order")
        if previous is None or (
            previous.ordinal + 1 != block.ordinal
            or block.kind == "HEADING"
            or (previous.cell or ())[:1] != (block.cell or ())[:1]
        ):
            pending = []
            groups.append(pending)
        pending.append(block)
        previous = block

    result: list[list[Block]] = []
    for group in groups:
        current: list[Block] = []
        size = 0
        for _, items in groupby(group, key=lambda b: b.cell[:2] if b.cell else b.ordinal):
            row = list(items)
            if current and (size + width(row) + 1 > target or len(current) + len(row) > cap):
                result.append(current)
                current = []
                size = 0
            for item in row:
                if current and (size + 1 + item.length > target or len(current) >= cap):
                    result.append(current)
                    current = []
                    size = 0
                size += item.length + bool(current)
                current.append(item)
        if current:
            result.append(current)
    if [b for chunk in result for b in chunk] != blocks:
        raise ValueError("Lost or duplicated block")
    return result


def describe(layouts: list[list[list[Block]]]) -> dict[str, int | float]:
    groups = [g for layout in layouts for g in layout]
    sizes = [width(group) for group in groups]
    counts = sorted(map(len, groups))
    return dict(
        chunks=len(groups),
        median_chars=median(sizes),
        under_100=sum(size < 100 for size in sizes),
        max_chars=max(sizes),
        p95_blocks=counts[(95 * len(counts) - 1) // 100],
        max_blocks=max(counts),
        row_breaks=sum(
            bool(
                a[-1].cell
                and b[0].cell
                and a[-1].cell[:2] == b[0].cell[:2]
                and a[-1].ordinal + 1 == b[0].ordinal
            )
            for layout in layouts
            for a, b in pairwise(layout)
        ),
        continuation_breaks=sum(g[0].continuation for g in groups),
    )


def main() -> None:
    from scripts.verify_sec_corpus import DIRECTORY, inspect_html, verify

    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--offline", action="store_true", required=True)
    cli.parse_args()
    if os.environ.get("CI") or DIRECTORY.resolve() != DIRECTORY:
        raise SystemExit(2)
    verify(DIRECTORY)
    documents = []
    for entry in json.loads((DIRECTORY / "manifest.json").read_bytes())["entries"]:
        if "path" not in entry:
            continue
        path = DIRECTORY / entry["path"]
        body = path.read_bytes()
        if (
            path.resolve() != path
            or sha256(body).hexdigest() != entry["receipt"]["original_sha256"]
        ):
            raise ValueError("Original mismatch")
        data = inspect_html(body, len(body), layout=True)
        if (
            data["parser"] != PARSER
            or data["status"] != entry["status"]
            or data["status"] == "REVIEW_REQUIRED"
        ):
            raise ValueError("Invalid extraction")
        blocks = [
            Block(ordinal=i, kind=k, length=n, cell=c, continuation=p)
            for i, k, n, c, p in data["blocks"]
        ]
        if (
            len(blocks) != entry["blocks"] - entry["withheld_blocks"]
            or sum(b.length for b in blocks) != entry["characters"] - entry["withheld_characters"]
        ):
            raise ValueError("Unexpected coverage")
        documents.append(blocks)
        print(entry["ticker"], len(blocks), len(chunks(blocks, 2000)), flush=True)
    all_blocks = [b for doc in documents for b in doc]
    for kind, count in Counter(b.kind for b in all_blocks).items():
        lengths = [b.length for b in all_blocks if b.kind == kind]
        print(kind, count, sum(lengths), median(lengths), sum(n < 100 for n in lengths))
    print("baseline", describe([[[b] for b in doc] for doc in documents]))
    for target in (1200, 1600, 2000, 2400):
        for cap in (20000, 64, 32, 16):
            groups = [chunks(doc, target, cap) for doc in documents]
            print(target, cap, describe(groups))


if __name__ == "__main__":
    main()
