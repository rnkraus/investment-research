"""Text-free frozen rank lists and deterministic weighted RRF. No provider or DB adapters."""

import hashlib
import os
from fractions import Fraction
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.research.citable_unit_contracts import M1_5_CITABLE_UNIT_LIMIT
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
)
from investment_research.modules.search.fusion_contracts import RRF_RANK_CONSTANT
from scripts.retrieval_benchmark import rank_summary

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "local-docs" / "pdf-hybrid-a94" / "rankings.json"
PDF_CACHE = ROOT / "local-docs" / "pdf-hybrid-a13" / "rankings.json"
DEPTH = 20
type Weights = tuple[int, int, int]
type Order = list[int]
type Scores = dict[str, tuple[int | None, ...]]
VARIANTS: dict[str, Weights] = {
    "bm25": (1, 0, 0),
    "postgres": (0, 1, 0),
    "dense": (0, 0, 1),
    "bm25+postgres": (1, 1, 0),
    "bm25+dense": (1, 0, 1),
    "postgres+dense": (0, 1, 1),
    "all": (1, 1, 1),
}


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Size(Frozen):
    characters: int = Field(gt=0)
    units: int = Field(gt=0)


class CaseRanks(Frozen):
    key: str = Field(pattern=r"^(?:[12]A|[1-5]R)[0-9]+$")
    numeric: list[bool] = Field(min_length=1)
    bm25: Order
    postgres: Order
    dense: Order
    matches: list[list[int]]

    @property
    def lanes(self) -> tuple[Order, Order, Order]:
        return self.bm25, self.postgres, self.dense

    @model_validator(mode="after")
    def check(self) -> CaseRanks:
        pool = set().union(*self.lanes)
        if any(len(ids) > DEPTH or len(ids) != len(set(ids)) for ids in self.lanes):
            raise ValueError("invalid ranking")
        if len(self.matches) != len(self.numeric) or any(
            not pool.issuperset(ids) for ids in self.matches
        ):
            raise ValueError("invalid target membership")
        return self


class Layout(Frozen):
    chunker: str
    sizes: dict[int, Size]
    cases: list[CaseRanks]

    @model_validator(mode="after")
    def check(self) -> Layout:
        if len({c.key for c in self.cases}) != len(self.cases):
            raise ValueError("duplicate question")
        if set(self.sizes) != {idx for case in self.cases for lane in case.lanes for idx in lane}:
            raise ValueError("incomplete chunk sizes")
        for case in self.cases:
            if len(case.dense) != DEPTH or any(idx < 0 for lane in case.lanes for idx in lane):
                raise ValueError("invalid chunk ordinal or incomplete dense lane")
        return self


class Snapshot(Frozen):
    schema_version: Literal["paired-129-hybrid-v1", "paired-129-pdf-only-v1"]
    corpus: str
    questions: str
    embedding: str
    sqlite: str
    postgres: Literal["postgres-weighted-or-v1"]
    fallback: list[str]
    cost_micro_usd: int = Field(ge=0, le=100000)
    baseline: Layout
    preview: Layout

    @model_validator(mode="after")
    def check(self) -> Snapshot:
        left = [(c.key, c.numeric) for c in self.baseline.cases]
        if (
            left != [(c.key, c.numeric) for c in self.preview.cases]
            or not set(self.fallback) <= dict(left).keys()
        ):
            raise ValueError("unpaired questions")
        return self


class Recording(Frozen):
    sha256: str
    snapshot: Snapshot


def save(path: Path, snapshot: Snapshot) -> None:
    """Publish a complete file exclusively, never replace an earlier paid recording."""
    payload = snapshot.model_dump_json().encode()
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(
            Recording(sha256=hashlib.sha256(payload).hexdigest(), snapshot=snapshot)
            .model_dump_json()
            .encode()
        )
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def load(path: Path) -> Snapshot:
    if path.resolve() != path or path.stat().st_size > 8_000_000:
        raise ValueError("invalid rank file")
    data = Recording.model_validate_json(path.read_bytes())
    if data.sha256 != hashlib.sha256(data.snapshot.model_dump_json().encode()).hexdigest():
        raise ValueError("damaged rank file")
    return data.snapshot


def merge(case: CaseRanks, weights: Weights, depth: int) -> Order:
    if not 1 <= depth <= DEPTH or not any(weights) or any(w < 0 or w > 1000 for w in weights):
        raise ValueError("invalid weights or depth")
    scores: dict[int, Fraction] = {}
    for weight, order in zip(weights, case.lanes, strict=True):
        if weight:
            for rank, idx in enumerate(order[:depth], 1):
                scores[idx] = scores.get(idx, Fraction()) + Fraction(
                    weight, RRF_RANK_CONSTANT + rank
                )
    return sorted(scores, key=lambda i: (-scores[i], i))


def fitting(layout: Layout, order: Order) -> tuple[int, bool]:
    """Count the leading chunks that fit the context. Report a citation unit cutoff."""
    chars = units = count = 0
    for idx in order[:M1_CONTEXT_CHUNK_LIMIT]:
        size = layout.sizes[idx]
        chars += size.characters
        if chars > M1_CONTEXT_CHARACTER_LIMIT:
            break
        units += size.units
        if units > M1_5_CITABLE_UNIT_LIMIT:
            return count, True
        count += 1
    return count, False


def score(layout: Layout, weights: Weights, depth: int) -> tuple[Scores, dict[str, object]]:
    ranks: Scores = {}
    retained = []
    numeric: list[tuple[int | None, ...]] = []
    reduced = 0
    for case in layout.cases:
        order = merge(case, weights, depth)
        positions = {idx: i for i, idx in enumerate(order, 1)}
        row = tuple(
            min((positions[i] for i in ids if i in positions), default=None) for ids in case.matches
        )
        ranks[case.key] = row
        numeric.extend((r,) for r, n in zip(row, case.numeric, strict=True) if n)
        count, cut = fitting(layout, order)
        reduced += cut
        retained.append(tuple(r if r and r <= count else None for r in row))
    return ranks, {
        "depth_per_lane": depth,
        "direct": [rank_summary(list(ranks.values()), k) for k in (5, 10)],
        "numeric": rank_summary(numeric, 10) if numeric else None,
        "retained": rank_summary(retained, M1_CONTEXT_CHUNK_LIMIT),
        "reduced_catalogs": reduced,
    }


def compare(layout: Layout, custom: Weights | None, depth: int | None) -> dict[str, object]:
    variants = VARIANTS.copy()
    if custom:
        variants["custom"] = custom
    results: dict[str, object] = {}
    scores = {}
    for name, weights in variants.items():
        limit = depth if depth is not None else 18 // sum(w > 0 for w in weights)
        scores[name], results[name] = score(layout, weights, limit)

    # Isolate adding BM25 to the existing PostgreSQL + embedding combination.
    def hits(name: str) -> set[str]:
        return {
            f"{key}.{i}"
            for key, row in scores[name].items()
            for i, r in enumerate(row, 1)
            if r and r <= 10
        }

    f, g = hits("postgres+dense"), hits("all")
    results["adding_bm25_at_10"] = {"gained": sorted(g - f), "lost": sorted(f - g)}
    return results
