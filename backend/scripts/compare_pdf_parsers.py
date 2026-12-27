"""One local, read-only comparison of current PDF text and PDFium on the A.13 cohort."""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPConnection
from statistics import median
from uuid import UUID, uuid4

from investment_research.infrastructure.parsing.media import _split_visible_source
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    build_lexical_output,
    create_captured_processing_run,
)
from investment_research.modules.processing.contracts import ParsedBlockV2, ParsedPdfDocument
from investment_research.modules.processing.domain import StructureBlockType
from scripts import compare_pdf_chunking as ranking
from scripts import pdf_comparison_corpus as corpus
from scripts import pdf_weighted_or
from scripts.pdf_financial_fixtures import CASES, financial_pdf
from scripts.pdf_text_probe import FAILURES, MAX_BYTES, Result
from scripts.score_portfolio_retrieval import matches_target, normalized

IMAGE = "investment-research-pdf-comparison:b2-archive"
ENGINES = ("pypdf", "pdfium")
PDF = SourceLocatorKind.PDF_PAGE
NUMBER = re.compile(r"[+\u2212-]?\$?\d+(?:[.,]\d+)*%?")


def image_id(tag: str = IMAGE) -> str:
    image = (
        subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", tag], timeout=10
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise ValueError("invalid image")
    return image


def isolated(image: str, data: bytes, engine: str) -> bytes:
    command = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65532:65532",
        "--log-driver=none",
        "--cpus=1",
        "--memory=640m",
        "--memory-swap=640m",
        "--pids-limit=64",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=32m",
        image,
        engine,
    ]
    completed = subprocess.run(
        command,
        input=data,
        timeout=45,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    if len(completed.stdout) > 16 * 1024**2:
        raise ValueError("oversized parser output")
    return completed.stdout


def parse(image: str, data: bytes, engine: str) -> Result:
    return Result.model_validate_json(isolated(image, data, engine), strict=True)


def original(doc: corpus.Document, checksum: str, size: int) -> bytes:
    version = doc.blocks[0].document_version_id
    if not 0 < size <= MAX_BYTES or doc.blocks[0].source_locator_kind != PDF:
        raise ValueError("ineligible original")
    with closing(HTTPConnection("127.0.0.1", 3000, timeout=45)) as connection:
        connection.request("GET", f"/api/v1/documents/{doc.id}/versions/{version}/original")
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/pdf":
                print(f"Original response rejected (HTTP {response.status})", file=sys.stderr)
                raise ValueError("original unavailable")
            data = response.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != checksum:
        raise ValueError("wrong original")
    return data


def metadata_sql(scope: dict[UUID, UUID]) -> str:
    return (
        corpus._begin(scope)
        + f"""
    SELECT json_build_array(v.id, a.checksum_sha256, a.byte_size)
    FROM wanted w
    JOIN documents d ON d.id=w.document_id AND d.current_version_id=w.version_id
    JOIN document_versions v ON v.workspace_id=d.workspace_id AND v.id=w.version_id
        AND v.document_id=d.id
    JOIN original_artifacts a ON a.workspace_id=d.workspace_id AND a.document_version_id=v.id
        AND a.checksum_sha256=v.content_sha256 AND a.media_type='application/pdf'
    WHERE d.workspace_id='{corpus.SCOPE}' AND d.lifecycle_state='ACTIVE'
    ORDER BY v.id;
    """
    )


def diagnose(image: str, position: int) -> None:
    scope = corpus.paired_cohort(*corpus.cohort())
    if not 1 <= position <= 124:
        raise ValueError("invalid position")
    statement = (
        metadata_sql(scope).rstrip().removesuffix(";")
        + f" LIMIT 1 OFFSET {position - 1}; ROLLBACK;"
    )
    key, checksum, size = json.loads(corpus._execute(statement))
    version = UUID(key)
    (doc,) = corpus.read_archive({version: scope[version]})
    data = original(doc, checksum, size)
    for engine in ENGINES:
        try:
            result = parse(image, data, engine)
        except subprocess.CalledProcessError as exc:
            print(engine, FAILURES.get(exc.returncode, "container_failure"))
        else:
            print(
                engine, "ok", result.document.page_count, result.document.extracted_character_count
            )


def inputs() -> tuple[list[corpus.Document], list[corpus.Question], dict[UUID, tuple[str, int]]]:
    versions, questions = corpus.cohort()
    scope = corpus.paired_cohort(versions, questions)
    # Bind downloads and canonical blocks to the same read-only snapshot.
    statement = (
        metadata_sql(scope)
        + corpus._wanted(scope)
        + corpus.query(scope).removeprefix(corpus._begin(scope))
    )
    rows = corpus._execute(statement).splitlines()
    files = {}
    for row in rows[:124]:
        key, checksum, size = json.loads(row)
        files[UUID(key)] = (checksum, size)
    docs = corpus.decode(b"\n".join(rows[124:]), scope)
    pdfs = {d.blocks[0].document_version_id for d in docs if d.blocks[0].source_locator_kind == PDF}
    if len(files) != 124 or files.keys() != pdfs or len(docs) != 129:
        raise ValueError("cohort changed")
    return docs, questions, files


def rebuild(
    doc: corpus.Document, result: Result, engine: str = "pypdf", pdfium: str = "5.15.2"
) -> corpus.Document:
    first = doc.blocks[0]
    profile = M1_PROCESSING_PROFILE
    if engine == "pdfium":
        profile = replace(profile, parser_version="pypdfium2-5.15.2-raised-v1")
    elif engine == "layout":
        profile = replace(profile, parser_version="pypdfium2-5.15.2-layout-v2")
    elif engine in ("pypdf-3000", "pdfium-3000"):
        profile = replace(
            profile,
            chunker_version="pdf-page-3000-v1",
            parser_version=profile.parser_version
            if engine == "pypdf-3000"
            else f"pypdfium2-{pdfium}-layout-v3",
        )
    elif engine != "pypdf":
        raise ValueError("unrecognized parser")
    run = create_captured_processing_run(
        context=FixedLocalIdentityContextProvider().resolve(),
        document_version_id=first.document_version_id,
        processing_run_id=uuid4(),
        created_at=first.created_at,
        profile=profile,
    ).claim_for_processing(
        lease_id=uuid4(),
        claimed_at=first.created_at,
        lease_expires_at=first.created_at + profile.lease_duration,
        maximum_attempts=profile.maximum_attempts,
    )
    blocks: list[ParsedBlockV2] = []
    for page in result.document.pages:
        if engine in ("pypdf-3000", "pdfium-3000"):
            from scripts.pdf_layout_v3 import block_ranges

            for start, end in block_ranges(page.text):
                blocks.append(
                    ParsedBlockV2(
                        ordinal=len(blocks),
                        source_locator_kind=PDF,
                        page_number=page.page_number,
                        block_type=StructureBlockType.PARAGRAPH,
                        text=page.text[start:end],
                        start_character=start,
                        end_character=end,
                    )
                )
            continue
        blocks.extend(
            _split_visible_source(
                page.text,
                first_ordinal=len(blocks),
                source_locator_kind=PDF,
                page_number=page.page_number,
            )
        )
    if not blocks:
        raise ValueError("empty extraction")
    parsed = ParsedPdfDocument(physical_page_count=result.document.page_count, blocks=tuple(blocks))
    output = build_lexical_output(run=run, parsed_document=parsed, created_at=first.created_at)
    return corpus.Document(doc.id, doc.category, output.blocks)


def available(docs: list[corpus.Document], questions: list[corpus.Question]) -> set[str]:
    lookup = {d.blocks[0].document_version_id: d.blocks for d in docs}
    return {
        f"{q.key}.{i}"
        for q in questions
        for i, t in enumerate(q.case.context_targets, 1)
        if any(
            matches_target(p, b.page_number, normalized(b.text))
            for p in t.passages
            for b in lookup[q.aliases[p.source]]
            if not p.pages or b.page_number in p.pages
        )
    }


def evaluate(
    docs: list[corpus.Document], questions: list[corpus.Question], sql: list[str]
) -> tuple[ranking.Scores, dict[str, object]]:
    chunks = [c for doc in docs for c in ranking.candidates(doc, False)]
    rows = pdf_weighted_or.rankings(chunks, sql)
    scores, metrics = ranking.evaluate(chunks, questions, False, rows)
    return scores, {
        k: metrics[k]
        for k in (
            "chunker",
            "direct",
            "numeric_marker_targets",
            "retained_member_hits",
            "citation_units_replayed",
        )
    } | {"chunks": len(chunks)}


def run(image: str) -> dict[str, object]:
    docs, questions, files = inputs()
    sql, fallback = pdf_weighted_or.prepare(questions)
    arms: dict[str, list[corpus.Document]] = {engine: [] for engine in ENGINES}
    times: dict[str, list[float]] = {engine: [] for engine in ENGINES}
    stats: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for doc in docs:
            version = doc.blocks[0].document_version_id
            if version not in files:
                for arm in arms.values():
                    arm.append(doc)
                continue
            index = stats["pdfs"] + 1
            stage = "download"
            try:
                data = original(doc, *files[version])
                jobs = {e: pool.submit(parse, image, data, e) for e in ENGINES}
                outputs = {}
                for engine in ENGINES:
                    stage = engine
                    result = jobs[engine].result()
                    outputs[engine] = result.document.pages
                    times[engine].append(result.cpu_ms)
                    arms[engine].append(rebuild(doc, result, engine))
                    stats[engine + "_characters"] += result.document.extracted_character_count
                    stats[engine + "_nulls"] += sum(
                        p.text.count("\x00") for p in result.document.pages
                    )
                    stats[engine + "_separators"] += result.separators
                    stats[engine + "_unaligned"] += result.unaligned_pages
                del data
                stage = "page_alignment"
                for left, right in zip(*outputs.values(), strict=True):
                    stats["pages"] += 1
                    stats["same_folded_text"] += " ".join(left.text.split()) == " ".join(
                        right.text.split()
                    )
                    numbers = NUMBER.findall(left.text), NUMBER.findall(right.text)
                    stats["same_number_order"] += numbers[0] == numbers[1]
                    stats["same_number_multiset"] += Counter(numbers[0]) == Counter(numbers[1])
                stats["pdfs"] += 1
                stats["pypdf_matches_archived_blocks"] += [
                    (b.page_number, b.text) for b in arms["pypdf"][-1].blocks
                ] == [(b.page_number, b.text) for b in doc.blocks]
                if index % 20 == 0:
                    print(f"Compared {index} PDFs", file=sys.stderr, flush=True)
            except Exception:
                print(f"Stopped at PDF {index} during {stage}", file=sys.stderr)
                raise
    before, after = (available(arms[e], questions) for e in ENGINES)
    result_pair = ranking.paired_results(
        evaluate(arms["pypdf"], questions, sql), evaluate(arms["pdfium"], questions, sql)
    )
    return {
        "policy": "pdf-parser-weighted-or-v1",
        "corpus": corpus.fingerprint(docs),
        "questions": len(questions),
        "targets": sum(len(q.case.context_targets) for q in questions),
        "fallback_queries": len(fallback),
        "pasted_unchanged": len(docs) - len(files),
        "median_cpu_ms": {e: round(median(times[e]), 2) for e in ENGINES},
        "pages": dict(stats),
        "available": [len(before), len(after)],
        "extraction_lost": sorted(before - after),
        "extraction_gained": sorted(after - before),
        **result_pair,
        "activation": "blocked",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--paired-129", action="store_true")
    group.add_argument("--diagnose-pdf", type=int)
    args = parser.parse_args()
    try:
        image = image_id()
        if args.paired_129:
            print(json.dumps(run(image), indent=2))
        elif args.diagnose_pdf is not None:
            diagnose(image, args.diagnose_pdf)
        else:
            ops, expected = CASES["footnote"]
            for engine in ENGINES:
                result = parse(image, financial_pdf(ops).getvalue(), engine)
                if " ".join(result.document.pages[0].text.split()) != expected:
                    raise ValueError("failed financial control")
            print("Synthetic parser isolation check passed")
    except Exception as exc:
        code = f" exit {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else ""
        trace = exc.__traceback__
        while trace and trace.tb_next:
            trace = trace.tb_next
        location = f"{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}" if trace else "unknown"
        sys.exit(
            f"PDF comparison stopped ({type(exc).__name__}{code}, {location}). No automatic retry."
        )


if __name__ == "__main__":
    main()
