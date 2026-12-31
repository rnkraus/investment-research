"""Import PDFs and ask questions with the services of the application, for one reading path.

compare_pdf_paths, compare_company_search and compare_final_paths start it inside a disposable
Compose project. "old" is the application without the company search, "current" is with it. "new"
adds PDFium, search words, headings from earlier pages, and text and table rows from images. "text"
is "new" without the images. "tables" is "text" with labels for the reranking and the company
search. The vectors stay in a local file, so no Pinecone index is used. The step "find" only
searches and never calls Luna. "select" lets Luna grade the passages but answers nothing. "recheck"
repeats the evidence checks of the answers with two reasoning efforts and needs no documents.
"""

import argparse
import json
import os
import sqlite3
import struct
from array import array
from collections import Counter, deque
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import sqrt, sumprod
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from investment_research import bootstrap
from investment_research.composition_options import ApiCompositionOptions
from investment_research.infrastructure.acceptance import create_m1_acceptance_embedding_provider
from investment_research.infrastructure.database.company_unit_of_work import (
    create_company_read_unit_of_work_factory,
    create_company_write_unit_of_work_factory,
)
from investment_research.infrastructure.database.image_text import PostgresImageTextStore
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.evidence.openai import (
    create_openai_statement_support_evaluator,
)
from investment_research.infrastructure.search.deterministic_index import (
    DeterministicSqliteDenseIndex,
)
from investment_research.modules.companies.application import CompanyService
from investment_research.modules.companies.contracts import CreateCompanyCommand
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.company_assignment import CompanySelection
from investment_research.modules.documents.contracts import PdfCaptureInput
from investment_research.modules.documents.domain import DocumentCategory, SourceLocatorKind
from investment_research.modules.documents.persistence import DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.operations.persistence import ProviderOperationRow
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
    ProcessingRetryableError,
)
from investment_research.modules.processing.contracts import ProcessingJobV1
from investment_research.modules.processing.domain import ProcessingRun, ProcessingState
from investment_research.modules.processing.image_evidence_persistence import ImageEvidenceRow
from investment_research.modules.processing.image_text_persistence import (
    ImageTextPageRow,
    ImageTextRunRow,
)
from investment_research.modules.processing.image_text_runs import (
    ImageTextJobV1,
    ImageTextRunState,
)
from investment_research.modules.processing.persistence import ChunkRow, StructureBlockRow
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserProtocolError,
    ParserTransportError,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    ResearchModel,
    ResearchRetrievalInput,
)
from investment_research.modules.research.luna_reranking import (
    ListwiseRanking,
    LunaRerankingUnavailableError,
    PointwiseGrades,
)
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_DIMENSIONS,
    DenseRetrievalHit,
    DenseRetrievalQuery,
)
from investment_research.modules.search.persistence import RetrievalRunRow
from investment_research.settings import load_api_settings, load_worker_settings
from scripts import pdf_check_effort as effort

DATA = Path("/evaluation-data")
ORIGINALS = Path("/originals")
# Invented reports of a test. All other PDFs come from the originals.
MADE = DATA / "pdfs"
ARMS = {
    "old": M1_PROCESSING_PROFILE,
    "current": M1_PROCESSING_PROFILE,
    "new": PDF_SEARCH_CONTEXT_PROFILE,
    "text": PDF_SEARCH_CONTEXT_PROFILE,
    "tables": PDF_SEARCH_CONTEXT_PROFILE,
}
# The options of the application before the change to PDFium. Its defaults are different now.
PYPDF_OPTIONS: dict[str, Any] = {"table_headings": False, "passage_labels": False}
ANSWER_OPTIONS: dict[str, dict[str, Any]] = {
    "old": PYPDF_OPTIONS,
    "current": PYPDF_OPTIONS | {"company_search": 40},
    "new": {"table_headings": True, "passage_labels": False, "image_evidence": True},
    "tables": {"table_headings": True, "passage_labels": True, "company_search": 40},
}
# Additional candidates per lane from the companies in the question. 0 is the search of today.
COMPANY_CANDIDATES = (0, 20, 40)
SELECTION_VARIANTS: dict[str, dict[str, Any]] = {
    "today": PYPDF_OPTIONS | {"company_search": 0},
    "companies": PYPDF_OPTIONS | {"company_search": 40},
    "companies and labels": PYPDF_OPTIONS | {"company_search": 40, "passage_labels": True},
}
MODEL = ResearchModel.LUNA_6
PARALLEL_QUESTIONS = 3
MAX_FAILURES = 5
# A question that failed once is asked again before the documents are removed.
ATTEMPTS = 2
# One release in the archive is a scan without text.
MAX_UNREADABLE = 3
IMAGE_TEXT_LIMIT = timedelta(minutes=60)
OPEN_STATES = (ImageTextRunState.PENDING, ImageTextRunState.READING)
PARTS_PER_PAGE = (
    select(func.count())
    .select_from(ImageEvidenceRow)
    .group_by(ImageEvidenceRow.image_text_run_id, ImageEvidenceRow.page_number)
)


class NotGradedError(RuntimeError):
    """The application fell back to its selection without Luna, so the answer would not compare."""


class LocalDenseRetriever:
    """Rank all vectors exactly. It keeps them in memory, so each question reads no file."""

    def __init__(self, path: Path) -> None:
        self.rows: list[tuple[UUID, UUID, array[float]]] = []
        with closing(sqlite3.connect(path)) as connection:
            for chunk, version, values in connection.execute(
                "SELECT chunk_id, document_version_id, vector_values FROM dense_vectors"
            ):
                vector = struct.unpack(f"!{M1_EMBEDDING_DIMENSIONS}d", values)
                length = sqrt(sumprod(vector, vector))
                scaled = array("f", (value / length for value in vector))
                self.rows.append((UUID(chunk), UUID(version), scaled))

    def retrieve(
        self, context: WorkspaceContext, query: DenseRetrievalQuery
    ) -> Sequence[DenseRetrievalHit]:
        """The file holds one workspace only. Eligibility is checked later, as for Pinecone."""
        versions = query.document_version_ids
        length = sqrt(sumprod(query.query_vector, query.query_vector))
        scored = [
            (sumprod(query.query_vector, values) / length, chunk)
            for chunk, version, values in self.rows
            if versions is None or version in versions
        ]
        scored.sort(key=lambda item: (-item[0], item[1].hex))
        return tuple(
            DenseRetrievalHit(chunk_id=chunk, raw_score=score)
            for score, chunk in scored[: query.candidate_limit]
        )

    def close(self) -> None:
        self.rows.clear()


class RehearsalEmbedding:
    """Give the acceptance vectors the interface of a provider client. It calls nothing."""

    def __init__(self) -> None:
        self.provider = create_m1_acceptance_embedding_provider()
        self.embed = self.provider.embed

    def close(self) -> None:
        return


class Collected:
    """Keep jobs for this process instead of sending them to a queue."""

    def __init__(self) -> None:
        self.jobs: deque[Any] = deque()

    def dispatch(self, job: ProcessingJobV1 | ImageTextJobV1) -> None:
        self.jobs.append(job)


def index_path(arm: str) -> Path:
    return DATA / f"index-{arm}.sqlite3"


def composition(arm: str, *, rehearsal: bool) -> ExitStack:
    """Replace only the profile, the vector store and, in a rehearsal, the embeddings."""
    path = index_path(arm)
    changes: dict[str, Any] = {
        "PDF_PROCESSING_PROFILE": ARMS[arm],
        "create_pinecone_dense_index_writer": lambda **_: DeterministicSqliteDenseIndex(path),
        "create_pinecone_dense_retriever": lambda **_: LocalDenseRetriever(path),
    }
    if rehearsal:
        changes["create_openai_embedding_provider"] = lambda **_: RehearsalEmbedding()
    stack = ExitStack()
    for name, value in changes.items():
        stack.enter_context(patch.object(bootstrap, name, value))
    return stack


def record_spending(arm: str, sessions: Callable[[], Session]) -> int:
    """Store what this project has spent so far, so that an interrupted run still counts.

    An unfinished call counts with its reservation. The first call names the project.
    """
    cost = func.coalesce(
        ProviderOperationRow.actual_cost_micro_usd, ProviderOperationRow.reserved_cost_micro_usd
    )
    with sessions() as db:
        first, spent = db.execute(
            select(func.min(ProviderOperationRow.started_at), func.coalesce(func.sum(cost), 0))
        ).one()
    if first is not None:
        with (DATA / f"spent-{arm}.jsonl").open("a") as ledger:
            row = {"project": first.isoformat(), "micro_usd": int(spent)}
            ledger.write(json.dumps(row) + "\n")
    return int(spent)


def require_grading(sessions: Callable[[], Session], request_id: UUID) -> None:
    """Refuse an answer whose passages Luna did not grade, before it costs anything."""
    with sessions() as db:
        version = db.scalar(
            select(RetrievalRunRow.selector_config_version).where(
                RetrievalRunRow.research_request_id == request_id
            )
        )
    if version is None or "luna-pointwise" not in version:
        raise NotGradedError


def process(worker: bootstrap.WorkerContainer, job: ProcessingJobV1) -> ProcessingRun:
    """Repeat a job after a temporary provider failure, as the queue does."""
    for wait in (5, 30):
        try:
            return worker.execute_processing_job_service.execute(job)
        except ProcessingRetryableError:
            sleep(wait)
    return worker.execute_processing_job_service.execute(job)


def import_state(worker: bootstrap.WorkerContainer, job: ProcessingJobV1) -> ProcessingState:
    """A PDF without readable text fails alone, as in the application. Other errors stop the run."""
    try:
        return process(worker, job).state
    except ParserTransportError, ParserProtocolError:
        raise
    except DocumentParserError:
        return ProcessingState.FAILED


def import_documents(arm: str, documents: list[dict[str, str]], *, rehearsal: bool) -> None:
    """Capture, parse, embed and index every PDF, and read the images in the new path."""
    started = monotonic()
    index_path(arm).unlink(missing_ok=True)
    settings = load_worker_settings(env_file=None)
    states: dict[str, str] = {}
    ids: dict[str, str] = {}
    unreadable = 0
    with composition(arm, rehearsal=rehearsal):
        worker = bootstrap.build_worker_container(settings)
        try:
            context = worker.identity_context_provider.resolve()
            sessions = worker.session_factory
            companies = CompanyService(
                write_unit_of_work_factory=create_company_write_unit_of_work_factory(sessions),
                read_unit_of_work_factory=create_company_read_unit_of_work_factory(sessions),
            )
            known = {
                name: companies.create(
                    context, CreateCompanyCommand(name=name, ticker=ticker)
                ).company_id
                for name, ticker in {
                    each["company"]: each.get("ticker") for each in documents
                }.items()
            }
            capture = CaptureDocumentService(
                object_storage=worker.object_storage,
                unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
                max_upload_bytes=settings.max_parser_request_bytes,
                processing_dispatcher=Collected(),
                processing_profile=ARMS[arm],
            )
            for number, each in enumerate(documents, start=1):
                metadata = PdfCaptureInput(
                    title=each["title"],
                    filename=each["file"],
                    media_type="application/pdf",
                    document_type=DocumentCategory(each["category"]),
                    company_selection=CompanySelection(company_ids=(known[each["company"]],)),
                )
                made = MADE / each["file"]
                with (made if made.exists() else ORIGINALS / each["file"]).open("rb") as content:
                    captured = capture.capture_pdf(context, metadata, content)
                job = ProcessingJobV1.create(
                    workspace_id=context.workspace_id, processing_run_id=captured.processing_run_id
                )
                state = import_state(worker, job)
                states[each["file"]] = state.value
                ids[str(captured.document_id)] = each["file"]
                if state is not ProcessingState.SEARCHABLE:
                    print(f"{arm}: {each['file']} is {state.value}", flush=True)
                    unreadable += 1
                if unreadable > MAX_UNREADABLE:
                    raise SystemExit(f"{arm}: too many PDFs could not be imported")
                if number % 20 == 0 or number == len(documents):
                    record_spending(arm, sessions)
                    print(f"{arm}: {number} of {len(documents)} PDFs", flush=True)
            images = read_images(worker, context) if arm == "new" else {}
        finally:
            worker.close()
    report = {
        "documents": ids,
        "states": states,
        "images": images,
        "seconds": round(monotonic() - started),
    }
    (DATA / f"import-{arm}.json").write_text(json.dumps(report, ensure_ascii=False))
    print(f"{arm}: {dict(Counter(states.values()))}, images {images}", flush=True)


def read_images(worker: bootstrap.WorkerContainer, context: WorkspaceContext) -> dict[str, int]:
    """Run the image job of the application until no run is open."""
    if worker.read_image_text_service is None:
        raise RuntimeError("image text is not configured")
    queue = Collected()
    service = replace(worker.read_image_text_service, dispatcher=queue)
    store = service.store
    assert isinstance(store, PostgresImageTextStore)
    while store.request_missing(context, captured_since=None, now=datetime.now(UTC)):
        pass
    end = monotonic() + IMAGE_TEXT_LIMIT.total_seconds()
    steps = 0
    while monotonic() < end:
        service.continue_runs()
        while queue.jobs and monotonic() < end:
            service.execute(queue.jobs.popleft())
            steps += 1
            if steps % 50 == 0:
                print(f"new: {steps} steps of the image job", flush=True)
        with worker.session_factory() as db:
            left = db.scalar(
                select(func.count())
                .select_from(ImageTextRunRow)
                .where(ImageTextRunRow.state.in_(OPEN_STATES))
            )
        if not left:
            break
        sleep(5)
    with worker.session_factory() as db:
        runs = db.execute(
            select(ImageTextRunRow.state, func.count()).group_by(ImageTextRunRow.state)
        ).all()
        pages = db.execute(
            select(ImageTextPageRow.state, func.count()).group_by(ImageTextPageRow.state)
        ).all()
        parts = db.scalars(PARTS_PER_PAGE).all()
    return (
        {"citable parts": sum(parts), "pages with parts": len(parts)}
        | {f"runs {state}": count for state, count in runs}
        | {f"pages {state}": count for state, count in pages}
    )


def command(question: str, *, rehearsal: bool) -> ResearchRetrievalInput:
    """Ask like the chat does with Luna and pointwise reranking."""
    return ResearchRetrievalInput(
        question=question,
        generation_model=MODEL,
        support_model=MODEL,
        rerank_with_luna=not rehearsal,
        luna_strategy=None if rehearsal else "pointwise",
    )


def finished(path: Path) -> Iterator[str]:
    if path.exists():
        for line in path.read_text().splitlines():
            row = json.loads(line)
            if row["state"] != "FAILED":
                yield row["id"]


def image_sources(row: dict[str, Any]) -> int:
    kind = SourceLocatorKind.PDF_IMAGE_REGION.value
    return sum(source["kind"] == kind for source in row["context"])


def require_image_sources(results: Path) -> None:
    """Stop before a paid run if the question on an image got no row from one."""
    rows = [json.loads(line) for line in results.read_text().splitlines()]
    missing = [
        row["id"] for row in rows if row["id"].startswith("image-") and not image_sources(row)
    ]
    if missing:
        raise SystemExit(f"new: no row from an image reached {', '.join(missing)}")


def ask_questions(arm: str, questions: list[dict[str, str]], *, rehearsal: bool) -> None:
    """Answer every question that has no stored answer yet."""
    documents = json.loads((DATA / f"import-{arm}.json").read_text())["documents"]
    results = DATA / f"{'rehearsal' if rehearsal else 'answers'}-{arm}.jsonl"
    lock = Lock()
    failures = spent = 0
    options = ApiCompositionOptions(**ANSWER_OPTIONS[arm])
    settings = load_api_settings(env_file=None)
    # The application counts by month. This limit also holds if the month ends during a run.
    budget = settings.provider_monthly_budget_micro_usd or 0
    with composition(arm, rehearsal=rehearsal):
        api = bootstrap.build_api_container(settings, options=options)
    try:
        context = api.identity_context_provider.resolve()

        def ask(question: dict[str, str]) -> None:
            nonlocal failures, spent
            if failures >= MAX_FAILURES or (spent >= budget and not rehearsal):
                return
            row: dict[str, Any] = {"id": question["id"], "context": []}
            effort.asked.set(question["id"])

            def keep(prepared: AnswerGenerationInput) -> None:
                if not rehearsal:
                    require_grading(api.session_factory, prepared.research_request_id)
                row["context"] = [
                    {
                        "file": documents.get(str(source.document_id)),
                        "kind": source.source_locator_kind.value,
                        "page": source.page_number,
                        "text": source.text,
                    }
                    for source in prepared.sources
                ]

            started = monotonic()
            try:
                request = command(question["question"], rehearsal=rehearsal)
                service = api.answer_research_request_service
                if rehearsal:
                    # Stops before the answer, so no model is called.
                    assert service.model_services is not None
                    found = api.retrieve_research_service.retrieve(context, request)
                    pair = service.model_services[(MODEL, MODEL)]
                    keep(pair.prepare_generation_input(context, found))
                    row["state"] = "REHEARSED"
                else:

                    def reject(_: object, decision: Any) -> None:
                        row["rejection"] = [
                            {
                                "rule": str(each.rule),
                                "reason": each.support_reason or str(each.reason),
                            }
                            for each in decision.findings
                            if not each.passed
                        ]

                    result = service.answer(context, request, on_context=keep, on_rejection=reject)
                    row["state"] = result.answer.state.value
                    row["coverage"] = result.answer.coverage_status
                    row["answer"] = result.answer.rendered_text
                    row["evidence"] = [
                        {
                            "kind": span.source_locator_kind.value,
                            "page": span.page_number,
                            "text": span.exact_text,
                        }
                        for span in result.evidence_spans
                    ]
            except Exception as error:
                # Provider messages can hold request content, so only the type is kept.
                row |= {"state": "FAILED", "error": type(error).__name__}
            row["seconds"] = round(monotonic() - started, 1)
            with lock:
                failures = failures + 1 if row["state"] == "FAILED" else 0
                with results.open("a", encoding="utf-8") as journal:
                    journal.write(json.dumps(row, ensure_ascii=False) + "\n")
                spent = record_spending(arm, api.session_factory)
                read = image_sources(row)
                print(
                    f"{arm}: {row['id']} {row['state']} {row['seconds']} s, {read} from images",
                    flush=True,
                )

        for _ in range(ATTEMPTS):
            done = set(finished(results))
            waiting = [each for each in questions if each["id"] not in done]
            with (
                effort.recorded(DATA / f"checks-{arm}.jsonl"),
                ThreadPoolExecutor(PARALLEL_QUESTIONS) as pool,
            ):
                list(pool.map(ask, waiting))
        with api.session_factory() as db:
            costs = db.execute(
                select(
                    ProviderOperationRow.operation,
                    func.count(),
                    func.coalesce(func.sum(ProviderOperationRow.actual_cost_micro_usd), 0),
                ).group_by(ProviderOperationRow.operation)
            ).all()
    finally:
        api.close()
    totals = {str(name): {"calls": calls, "micro_usd": int(cost)} for name, calls, cost in costs}
    with (DATA / f"costs-{arm}.jsonl").open("a") as ledger:
        ledger.write(json.dumps({"rehearsal": rehearsal, "costs": totals}) + "\n")
    print(f"{arm}: costs {totals}", flush=True)
    if failures >= MAX_FAILURES:
        raise SystemExit(f"{arm}: stopped after {MAX_FAILURES} failures in a row")
    if spent >= budget and not rehearsal:
        raise SystemExit(f"{arm}: stopped at the cost limit")
    if rehearsal and arm == "new":
        require_image_sources(results)


def find_pages(arm: str, questions: list[dict[str, str]], *, rehearsal: bool) -> None:
    """Store which pages the search offers to the reranking, for each size of company search."""
    documents = json.loads((DATA / f"import-{arm}.json").read_text())["documents"]
    results = DATA / f"found-{arm}.jsonl"
    results.unlink(missing_ok=True)
    for limit in COMPANY_CANDIDATES:
        with composition(arm, rehearsal=rehearsal):
            api = bootstrap.build_api_container(
                load_api_settings(env_file=None),
                options=ApiCompositionOptions(company_search=limit, **PYPDF_OPTIONS),
            )
        try:
            context = api.identity_context_provider.resolve()
            for number, question in enumerate(questions, start=1):
                started = monotonic()
                # A rehearsal request asks for no reranking, which holds for this step too.
                request = command(question["question"], rehearsal=True)
                found = api.retrieve_research_service.retrieve(context, request)
                seconds = round(monotonic() - started, 2)
                ranks = {
                    each.chunk_id: each.fused_rank
                    for each in found.candidates
                    if each.fused_rank is not None
                }
                with api.session_factory() as db:
                    chunks = db.execute(
                        select(
                            ChunkRow.id,
                            DocumentVersionRow.document_id,
                            StructureBlockRow.page_number,
                            func.octet_length(ChunkRow.text),
                        )
                        .join(
                            StructureBlockRow, StructureBlockRow.id == ChunkRow.structure_block_id
                        )
                        .join(
                            DocumentVersionRow,
                            DocumentVersionRow.id == ChunkRow.document_version_id,
                        )
                        .where(ChunkRow.id.in_(ranks))
                    ).all()
                row = {
                    "id": question["id"],
                    "limit": limit,
                    "companies": "company-search" in found.retrieval_run.selector_config_version,
                    "seconds": seconds,
                    "found": sorted(
                        (ranks[chunk], documents.get(str(document)), page, size)
                        for chunk, document, page, size in chunks
                    ),
                }
                with results.open("a", encoding="utf-8") as journal:
                    journal.write(json.dumps(row, ensure_ascii=False) + "\n")
                if number % 50 == 0:
                    print(f"{arm}: +{limit}, {number} of {len(questions)} questions", flush=True)
        finally:
            api.close()


def repeat_checks(arm: str) -> None:
    """Repeat the stored evidence checks with the key and the budget of the API."""
    settings = load_api_settings(env_file=None)
    evaluator = create_openai_statement_support_evaluator(
        api_key=settings.require_generation_provider().api_key.get_secret_value(),
        model=MODEL,
        include_attribution_context=True,
        include_document_attribution_context=True,
        include_decision_reason=True,
    )
    try:
        budget = settings.provider_monthly_budget_micro_usd or 0
        effort.repeat_checks(DATA, arm, evaluator, budget)
    finally:
        evaluator.close()


class RehearsalGrader:
    """Stand in for Luna. Fail if the passages do or do not carry labels as expected."""

    def __init__(self, *_: object) -> None:
        self.usage = ProviderUsage(input_units=0, output_units=0)

    def __call__(self, *_: object) -> ListwiseRanking:
        raise LunaRerankingUnavailableError("not part of this step")

    def grade(self, payload: str, count: int) -> PointwiseGrades:
        passages = json.loads(payload)["passages"]
        if any("report" in each for each in passages):
            raise RuntimeError("unexpected labels")
        return PointwiseGrades((1,) * count, self.usage)

    def grade_labeled(self, payload: str, count: int) -> PointwiseGrades:
        passages = json.loads(payload)["passages"]
        if not all(each.get("report") for each in passages):
            raise RuntimeError("a passage has no report title")
        return PointwiseGrades((1,) * count, self.usage)


def select_pages(arm: str, questions: list[dict[str, str]], *, rehearsal: bool) -> None:
    """Let Luna grade the passages and store the pages it selects. It answers nothing."""
    documents = json.loads((DATA / f"import-{arm}.json").read_text())["documents"]
    results = DATA / f"selected-{arm}.jsonl"
    rows = (
        [json.loads(line) for line in results.read_text().splitlines()] if results.exists() else []
    )
    done = {(row["variant"], row["id"]) for row in rows if row["state"] == "SELECTED"}
    lock = Lock()
    failures = 0
    for variant, choices in SELECTION_VARIANTS.items():
        waiting = [each for each in questions if (variant, each["id"]) not in done]
        if not waiting:
            continue
        with ExitStack() as stack:
            stack.enter_context(composition(arm, rehearsal=rehearsal))
            if rehearsal:
                stack.enter_context(patch.object(bootstrap, "OpenAILunaReranker", RehearsalGrader))
            api = bootstrap.build_api_container(
                load_api_settings(env_file=None), options=ApiCompositionOptions(**choices)
            )
        try:
            context = api.identity_context_provider.resolve()

            def ask(
                question: dict[str, str],
                variant: str = variant,
                api: bootstrap.ApiContainer = api,
                context: WorkspaceContext = context,
            ) -> None:
                nonlocal failures
                if failures >= MAX_FAILURES:
                    return
                row: dict[str, Any] = {"variant": variant, "id": question["id"]}
                started = monotonic()
                try:
                    found = api.retrieve_research_service.retrieve(
                        context, command(question["question"], rehearsal=False)
                    )
                    # Without a grading the application keeps its standard selection.
                    graded = "luna-pointwise" in found.retrieval_run.selector_config_version
                    row["state"] = "SELECTED" if graded else "FALLBACK"
                    row["pages"] = [
                        (documents.get(str(source.document_id)), source.page_number)
                        for source in found.sources
                    ]
                except Exception as error:
                    # Provider messages can hold request content, so only the type is kept.
                    row |= {"state": "FAILED", "error": type(error).__name__}
                row["seconds"] = round(monotonic() - started, 1)
                with lock:
                    failures = 0 if row["state"] == "SELECTED" else failures + 1
                    with results.open("a", encoding="utf-8") as journal:
                        journal.write(json.dumps(row, ensure_ascii=False) + "\n")

            with ThreadPoolExecutor(PARALLEL_QUESTIONS) as pool:
                list(pool.map(ask, waiting))
            with api.session_factory() as db:
                spent = db.scalar(select(func.sum(ProviderOperationRow.actual_cost_micro_usd)))
            print(f"{arm}: {variant} is done, {spent or 0} micro-USD so far", flush=True)
        finally:
            api.close()
        if failures >= MAX_FAILURES:
            raise SystemExit(f"{arm}: stopped after {MAX_FAILURES} failures in a row")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("import", "ask", "find", "select", "recheck"))
    parser.add_argument("arm", choices=tuple(ARMS))
    parser.add_argument("--rehearsal", action="store_true", help="no provider call")
    arguments = parser.parse_args()
    os.umask(0o077)
    if arguments.step == "recheck":
        repeat_checks(arguments.arm)
        return
    work = json.loads((DATA / "input.json").read_text())
    if arguments.step == "import":
        import_documents(arguments.arm, work["documents"], rehearsal=arguments.rehearsal)
    elif arguments.step == "ask":
        ask_questions(arguments.arm, work["questions"], rehearsal=arguments.rehearsal)
    elif arguments.step == "select":
        select_pages(arguments.arm, work["questions"], rehearsal=arguments.rehearsal)
    else:
        find_pages(arguments.arm, work["questions"], rehearsal=arguments.rehearsal)


if __name__ == "__main__":
    main()
