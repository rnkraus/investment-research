"""Audit frozen PDF trials locally. No provider, indexing, or activation path."""

import argparse
import json
import os
from collections import Counter
from hashlib import sha256
from pathlib import Path
from traceback import extract_tb
from typing import Any
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.research.contracts import UnvalidatedGeneratedAnswer
from scripts import compare_pdf_product as product
from scripts import pdf_comparison_corpus as corpus
from scripts import pdf_hybrid_replay as replay
from scripts import pdf_product_probe as probe
from scripts.compare_pdf_chunking import candidates
from scripts.compare_pdf_hybrid import check_snapshot


def check_case(row: dict[str, Any], blocks: dict[UUID, StructureBlock] | None) -> int:
    """Reconstruct serialized context and check each quote against its own source."""
    passages = {}
    for location, source in zip(row["locators"], row["context"]["sources"], strict=True):
        candidate = UUID(location["candidate"])
        text = "".join(unit["before"] + unit["text"] for unit in source["units"]) + source["after"]
        if not text or candidate in passages:
            raise ValueError("invalid candidate")
        if blocks is not None:
            block = blocks[UUID(location["block"])]
            if (block.document_version_id, block.page_number, block.text) != (
                UUID(location["version"]),
                location["page"],
                text,
            ):
                raise ValueError("source changed")
        passages[candidate] = text
    if len(passages) != row["used"]:
        raise ValueError("missing source")
    answer = UnvalidatedGeneratedAnswer.model_validate(row["proposal"])
    if Counter(row["accepted"]) - Counter(s.text for s in answer.statements):
        raise ValueError("unknown statement")
    count = 0
    for statement in answer.statements:
        for ref in statement.evidence:
            text = passages[ref.retrieval_candidate_id]
            if text[ref.start_character : ref.end_character] != ref.exact_text:
                raise ValueError("inexact reference")
            count += 1
    return count


def report(
    path: Path, minimum: int, blocks: dict[UUID, StructureBlock] | None
) -> dict[str, object]:
    if path.resolve() != path or path.stat().st_size > 32_000_000:
        raise ValueError("invalid report")
    header, *body, footer = [json.loads(line) for line in path.read_bytes().splitlines()]
    # A.9.7 and A.9.8 are immutable recordings of the pre-A.13 profiles.
    if header["generation"] != {
        "generator_version": "openai-responses-citable-units-v4",
        "generation_config_version": "m1-5-gpt-6-luna-low-citable-units-en-v27",
        "prompt_version": "m1-5-citable-units-en-answer-prompt-v27",
    }:
        raise ValueError("answer profile")
    if header["validation"] != {
        "validation_config_version": "m1-5-document-attribution-batch-validation-v11-gpt-6-luna"
    }:
        raise ValueError("support profile")
    if (
        header["status"] != "ready"
        or header["version"] != (probe.SCORE_ONE_VERSION if minimum else probe.VERSION)
        # The first A.9.7 recording predates the score selector.
        or header.get("minimum_score", 0) != minimum
        or footer["status"] != "complete"
        or footer["live"] is not True
        or any(r["status"] != "case" for r in body)
    ):
        raise ValueError("incomplete or incompatible report")
    rows = [r["result"] for r in body]
    result = product.overview(rows)
    if sum(r["cost_micro_usd"] for r in rows) != footer["booked_micro_usd"]:
        raise ValueError("inconsistent accounting")
    for arm in ("baseline", "preview"):
        cases = {r["key"]: r for r in rows if r["layout"] == arm}
        questions = [cases[k]["context"]["question"] for k in probe.KEYS]
        if sha256(json.dumps(questions).encode()).hexdigest() != probe.QUESTIONS:
            raise ValueError("changed questions")
        result[arm + "_references"] = sum(check_case(r, blocks) for r in cases.values())
    return result


def compare_inputs(documents: list[corpus.Document]) -> dict[str, int]:
    """Check whether A.9 also repacked pasted text that A.12 leaves unchanged."""
    text_docs = changed = old = new = 0
    for doc in documents:
        if doc.blocks[0].source_locator_kind != SourceLocatorKind.TEXT_PASSAGE:
            continue
        text_docs += 1
        old += len(doc.blocks)
        packed = list(candidates(doc, True))
        new += len(packed)
        changed += [c.source.text for c in packed] != [b.text for b in doc.blocks]
    return dict(
        pasted_documents=text_docs, changed=changed, original_chunks=old, preview_chunks=new
    )


def audit(*, local_archive: bool) -> dict[str, object]:
    errors: dict[str, str] = {}
    result: dict[str, object] = {
        "activation": "blocked",
        "new_provider_calls": 0,
        "archive_checked": False,
        "errors": errors,
    }

    def failure(stage: str, error: Exception) -> None:
        # Never include exception messages, which may contain private source text.
        last = extract_tb(error.__traceback__)[-1]
        errors[stage] = (
            f"{type(error).__name__} in {Path(last.filename).name} at line {last.lineno}"
        )

    snapshot = None
    try:
        recorded = replay.load(replay.CACHE)
        check_snapshot(recorded)
        snapshot = recorded
        for label, layout in (("baseline", snapshot.baseline), ("preview", snapshot.preview)):
            _, result[label] = replay.score(layout, replay.VARIANTS["postgres+dense"], replay.DEPTH)
    except Exception as error:
        failure("rankings", error)

    blocks = None
    if local_archive and snapshot is not None:
        stage = "cohort"
        try:
            versions, questions = corpus.cohort()
            selected = corpus.paired_cohort(versions, questions)
            stage = "archive_read"
            documents = corpus.read_archive(selected)
            stage = "archive_fingerprint"
            if corpus.fingerprint(documents) != snapshot.corpus:
                raise ValueError("archive drift")
            blocks = {b.id: b for d in documents for b in d.blocks}
            stage = "competition"
            result["competition"] = compare_inputs(documents)
        except Exception as error:
            failure(stage, error)
    for minimum, path in enumerate((product.REPORT, product.SCORE_ONE_REPORT)):
        stage = f"minimum_{minimum}"
        try:
            result[stage] = report(path, minimum, blocks)
        except Exception as error:
            failure(stage, error)
    result["archive_checked"] = blocks is not None and not errors
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--local-archive",
        action="store_true",
        help="Also verify original blocks in a read-only PostgreSQL snapshot",
    )
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("Local recordings only")
    summary = audit(local_archive=args.local_archive)
    print(json.dumps(summary, indent=2))
    if summary["errors"]:
        raise SystemExit("PDF audit incomplete. Only successful stages are shown.")


if __name__ == "__main__":
    main()
