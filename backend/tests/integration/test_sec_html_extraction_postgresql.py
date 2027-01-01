"""Private HTML capture through scoped immutable block publication."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from time import monotonic
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.parsing.isolation import IsolatedParseRunner
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.contracts import CaptureDocumentResult
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import (
    DeleteDocumentsCommand,
    DocumentDeletionState,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.documents.persistence import OriginalArtifactRow
from investment_research.modules.evidence.persistence import EvidenceSpanRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.processing.ports import ParserProtocolError, ParserTransportError
from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceClaim, SecSourceUnavailableError
from tests.fakes import RecordingProcessingDispatcher
from tests.integration import test_sec_capture_postgresql as fixture
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_sources_postgresql import service, start


def test_purge_preserves_same_filing_in_another_workspace(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = integration_database_engine
    sessions = create_session_factory(engine)
    owner, first, _, storage, body = _capture(engine, tmp_path, monkeypatch, "partial")
    other, second, _, _, _ = _capture(engine, tmp_path, monkeypatch, "partial")
    parser = RestrictedParser()
    extract = SecHtmlExtractionService(sessions, storage, parser).extract
    expected = extract(owner, first.processing_run_id)
    assert extract(other, second.processing_run_id) == expected
    for context, foreign in ((owner, second), (other, first)):
        with pytest.raises(SecSourceUnavailableError):
            extract(context, foreign.processing_run_id)
    deletion = create_document_deletion_unit_of_work_factory(sessions)
    RequestDocumentDeletionService(deletion).request(
        owner, DeleteDocumentsCommand(document_ids=(first.document_id,))
    )
    PurgeDocumentService(deletion, storage).purge(owner, first.document_id)
    assert extract(other, second.processing_run_id) == expected
    assert parser.calls == 2
    with Session(engine) as db:
        retained = db.get(OriginalArtifactRow, second.original_artifact_id)
        assert retained is not None
        with storage.open(other, retained.storage_key) as original:
            assert original.read() == body
        assert db.get(SecHtmlExtractionRow, (owner.workspace_id, first.processing_run_id)) is None
        assert (
            db.get(SecHtmlExtractionRow, (other.workspace_id, second.processing_run_id)) is not None
        )
        rows = db.scalars(
            select(StructureBlockRow).where(
                StructureBlockRow.processing_run_id.in_(
                    (first.processing_run_id, second.processing_run_id)
                )
            )
        ).all()
        assert len(rows) == 2 and all(row.workspace_id == other.workspace_id for row in rows)


class RestrictedParser:
    calls = 0

    def extract(self, body: bytes, request: ExtractRequest, *, deadline: float) -> ExtractionResult:
        self.calls += 1
        return IsolatedParseRunner(20, 1).extract(body, request)


def _capture(
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    *,
    cell_text: str = "12%",
    quarterly: bool = False,
    paragraphs: str = "",
) -> tuple[
    WorkspaceContext, CaptureDocumentResult, fixture.SyntheticHtml, LocalObjectStorage, bytes
]:
    context = workspace(engine)
    sessions = create_session_factory(engine)
    storage = LocalObjectStorage(tmp_path / "objects")
    archive = CaptureDocumentService(
        review_sec_notices=scenario == "notices",
        object_storage=storage,
        unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
        max_upload_bytes=4096,
        processing_dispatcher=RecordingProcessingDispatcher(),
        processing_profile=M1_PROCESSING_PROFILE
        if scenario in ("dense", "font")
        else M0_0_PROCESSING_PROFILE,
    )
    staged = fixture.SyntheticHtml()
    style = ' style="transform:rotate(30deg)"' if scenario == "review" else ""
    if scenario == "font":
        style = ' style="font:10pt Times New Roman, Times, serif"'
    if scenario == "indent":
        style = ' style="text-indent:-9pt"'
    images = (
        "".join(f'<img src="page{i}.jpg" alt="image-only fact">' for i in range(12))
        if scenario == "partial"
        else ""
    )
    extra = "<p>📊 Operating margins grew.</p>" if scenario in ("lexical", "dense") else ""
    if scenario == "notices":
        extra = (
            "<p>About Example</p><p>Example develops chips.</p>"
            "<p>Forward-Looking Statements</p><p>Actual results may differ.</p>"
            "<p>Investor relations</p><p>We expect growth.</p>"
        )
    if scenario == "footer":
        extra = "<p>About Example</p><p>Example develops systems.</p>"
    if scenario == "source_view":
        extra = (
            '<p style="text-indent:-9pt">withheld value</p>'
            "<p>📊 &lt;b&gt;Revenue&lt;/b&gt; &amp; profit</p>"
            '<img src="chart.jpg" alt="image-only fact">'
            "<p>Next paragraph</p><p>Outside the window</p>"
        )
    body = (
        (
            f"<html><body><p{style}>Revenue &amp; profit</p><p hidden>omitted</p>"
            f"{paragraphs}{extra}{images}<table><tr><td></td><td>{cell_text}</td></tr></table></body></html>"
        )
        .encode()
        .ljust(2048, b" ")
    )
    monkeypatch.setattr(fixture, "RAW", body.replace(b"</body>", fixture.SCRIPT + b"</body>"))
    claim = service(engine).reserve(context, start(engine, context, html=True, quarterly=quarterly))
    assert isinstance(claim, SecSourceClaim)
    captured = SecArchiveCapture(sessions, Mock(), archive, stager=staged, admitter=staged).capture(
        context,
        claim,
        execution_deadline=monotonic() + 60,
    )
    return context, captured, staged, storage, body


@pytest.mark.parametrize("scenario", ["success", "review", "tamper", "forged", "partial", "indent"])
def test_scoped_sec_blocks(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    engine = integration_database_engine
    context, captured, staged, storage, body = _capture(engine, tmp_path, monkeypatch, scenario)
    other = workspace(engine)
    sessions = create_session_factory(engine)
    parser = RestrictedParser()
    extraction = SecHtmlExtractionService(sessions, storage, parser)
    run = captured.processing_run_id
    key = (context.workspace_id, run)
    with pytest.raises(SecSourceUnavailableError):
        extraction.extract(other, run)
    assert parser.calls == 0
    blocks = (
        select(StructureBlockRow)
        .where(StructureBlockRow.processing_run_id == run)
        .order_by(StructureBlockRow.ordinal)
    )
    if scenario in {"tamper", "forged"}:
        if scenario == "tamper":
            next(tmp_path.rglob("*.html")).write_bytes(body.replace(b"12%", b"13%"))
        else:

            def forged(
                source: bytes, request: ExtractRequest, *, deadline: float
            ) -> ExtractionResult:
                result = IsolatedParseRunner(20, 1).extract(source, request)
                result.blocks.reverse()
                return result

            monkeypatch.setattr(parser, "extract", forged)
        with pytest.raises(ParserProtocolError):
            extraction.extract(context, run)
        assert parser.calls == 0
        with Session(engine) as db:
            assert db.get(SecHtmlExtractionRow, key) is None
            assert db.scalar(blocks) is None
        return
    summary = extraction.extract(context, run)
    assert extraction.extract(context, run) == summary
    with pytest.raises(SecSourceUnavailableError):
        extraction.prepare_for_chunking(other, run)
    prepared = extraction.prepare_for_chunking(context, run)
    assert prepared == extraction.prepare_for_chunking(context, run)
    assert parser.calls == 1 and staged.calls == 1
    with Session(engine) as db:
        manifest = db.get(SecHtmlExtractionRow, key)
        assert manifest and manifest.document_version_id == captured.document_version_id
        assert manifest.original_sha256 == sha256(body).hexdigest()
        assert manifest.diagnostics["output_blocks"] == 2
        assert db.scalar(select(ChunkRow).where(ChunkRow.processing_run_id == run)) is None
        rows = list(db.scalars(blocks))
        assert (prepared is None) == (scenario == "review")
        if prepared is not None:
            output = [item for segment in prepared.segments for item in segment]
            assert [item.block.id for item in output] == [row.id for row in rows]
            assert output[-1].cell == (1, 1, 2)
            assert prepared.omitted_images == summary.omitted_images
            assert prepared.withheld_ordinals == ((0,) if scenario == "indent" else ())
        if scenario == "indent":
            assert summary.status == "SUCCESS_WITH_WARNINGS"
            assert summary.withheld_blocks == summary.block_count == 1
            assert manifest.diagnostics["withheld_ordinals"] == [0]
            assert [entry["ordinal"] for entry in manifest.block_manifest] == [1]
            assert [(r.ordinal, r.text, r.start_character) for r in rows] == [(1, "12%", 17)]
            return
        if scenario == "review":
            assert summary.status == "REVIEW_REQUIRED" and summary.block_count == 0
            assert not rows and not manifest.block_manifest
            return
        assert summary.status == ("SUCCESS_WITH_WARNINGS" if scenario == "partial" else "SUCCESS")
        assert summary.omitted_images == (12 if scenario == "partial" else 0)
        assert summary.block_count == 2
        assert [row.text for row in rows] == ["Revenue & profit", "12%"]
        assert rows[1].start_character == rows[0].end_character + 1
        assert manifest.block_manifest[1]["cell"] == [1, 1, 2]
        assert manifest.block_manifest[1]["grid"] == [2, 3, 1]
        for row, entry in zip(rows, manifest.block_manifest, strict=True):
            assert row.page_number is None and row.source_locator_kind == "HTML_BLOCK"
            assert row.workspace_id == context.workspace_id
            assert row.document_version_id == captured.document_version_id
            assert entry["id"] == str(row.id) and entry["ordinal"] == row.ordinal
            assert entry["digest"] == sha256(row.text.encode()).hexdigest()
        for change in (
            update(StructureBlockRow)
            .where(StructureBlockRow.processing_run_id == run)
            .values(text="bad"),
            update(SecHtmlExtractionRow)
            .where(SecHtmlExtractionRow.processing_run_id == run)
            .values(parser_version="bad"),
        ):
            with pytest.raises(DBAPIError, match="immutable"), db.begin_nested():
                db.execute(change)


@pytest.mark.parametrize(
    "case", ["retry", "race", "delete_during_parse", "reprocess", "review_purge"]
)
def test_html_lifecycle(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    engine = integration_database_engine
    context, captured, stage, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "review" if case == "review_purge" else "partial"
    )
    sessions = create_session_factory(engine)
    deletion = create_document_deletion_unit_of_work_factory(sessions)

    def request_deletion() -> None:
        RequestDocumentDeletionService(deletion).request(
            context, DeleteDocumentsCommand(document_ids=(captured.document_id,))
        )

    parser = RestrictedParser()
    extract = SecHtmlExtractionService(sessions, storage, parser).extract
    run = captured.processing_run_id
    version = captured.document_version_id
    scope = context.workspace_id
    manifests = select(SecHtmlExtractionRow).where(
        SecHtmlExtractionRow.document_version_id == version
    )
    blocks = select(StructureBlockRow).where(StructureBlockRow.document_version_id == version)
    original_parse = parser.extract
    barrier = Barrier(2, timeout=15)

    def intercept(body: bytes, request: ExtractRequest, *, deadline: float) -> ExtractionResult:
        if case == "retry":
            raise ParserTransportError("temporary failure")
        if case == "race":
            barrier.wait()
        result = original_parse(body, request, deadline=deadline)
        if case == "delete_during_parse":
            request_deletion()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(parser, "extract", intercept)
        if case == "race":
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: extract(context, run), range(2)))
            assert results[0] == results[1] and results[0].omitted_images == 12
        elif case in {"retry", "delete_during_parse"}:
            with pytest.raises(
                ParserTransportError if case == "retry" else SecSourceUnavailableError
            ):
                extract(context, run)
            with Session(engine) as db:
                assert db.scalar(manifests) is None and db.scalar(blocks) is None
                assert db.get(OriginalArtifactRow, captured.original_artifact_id) is not None
    if case != "delete_during_parse":
        first = extract(context, run)
        with Session(engine) as db:
            assert len(db.scalars(manifests).all()) == 1
            assert len(db.scalars(blocks).all()) == (0 if case == "review_purge" else 2)
        if case == "reprocess":
            new_id = uuid4()
            with Session(engine) as db, db.begin():
                previous = db.get(ProcessingRunRow, run)
                assert previous is not None
                new_run = previous.to_domain().model_copy(
                    update={"id": new_id, "created_at": datetime.now(UTC)}
                )
                db.add(ProcessingRunRow.from_domain(new_run))
            assert extract(context, new_id) == first
            assert extract(context, run) == first
            assert parser.calls == 2
            with Session(engine) as db:
                records = db.scalars(manifests).all()
                assert {r.processing_run_id for r in records} == {run, new_id}
                assert len({r.original_sha256 for r in records}) == 1
                assert len({b.id for b in db.scalars(blocks)}) == 4
                assert [entry["digest"] for entry in records[0].block_manifest] == [
                    entry["digest"] for entry in records[1].block_manifest
                ]
        request_deletion()
    with pytest.raises(SecSourceUnavailableError):
        extract(context, run)
    purge = PurgeDocumentService(deletion, storage)
    completed = purge.purge(context, captured.document_id)
    assert completed.state == DocumentDeletionState.COMPLETED
    assert purge.purge(context, captured.document_id) == completed
    assert not list(tmp_path.rglob("*.html"))
    assert stage.calls == 1
    with Session(engine) as db:
        assert db.scalar(manifests) is None and db.scalar(blocks) is None
        assert db.get(OriginalArtifactRow, captured.original_artifact_id) is None
        assert (
            db.scalar(
                select(ProcessingRunRow).where(ProcessingRunRow.document_version_id == version)
            )
            is None
        )
        assert (
            db.scalar(
                select(SecDocumentSourceRow).where(SecDocumentSourceRow.workspace_id == scope)
            )
            is None
        )
    with pytest.raises(SecSourceUnavailableError):
        extract(context, run)


def test_html_span_binding(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "success")
    other = workspace(engine)
    run = capture.processing_run_id
    SecHtmlExtractionService(create_session_factory(engine), storage, RestrictedParser()).extract(
        context, run
    )
    with Session(engine) as db:
        block = db.scalars(
            select(StructureBlockRow).where(StructureBlockRow.processing_run_id == run)
        ).first()
        assert block and block.source_locator_kind is SourceLocatorKind.HTML_BLOCK
        values = dict(
            workspace_id=context.workspace_id,
            document_version_id=capture.document_version_id,
            structure_block_id=block.id,
            source_locator_kind=SourceLocatorKind.HTML_BLOCK,
            page_number=None,
            source_start_character=None,
            source_end_character=None,
            start_character=0,
            end_character=len(block.text),
            exact_text=block.text,
            text_sha256=sha256(block.text.encode()).hexdigest(),
            created_at=datetime.now(UTC),
        )
        for invalid in (
            dict(workspace_id=other.workspace_id),
            dict(document_version_id=uuid4()),
            dict(page_number=1),
            dict(source_start_character=0),
            dict(source_end_character=len(block.text)),
            dict(source_locator_kind=SourceLocatorKind.PDF_PAGE, page_number=1),
            dict(
                source_locator_kind=SourceLocatorKind.TEXT_PASSAGE,
                source_start_character=0,
                source_end_character=len(block.text),
            ),
        ):
            with pytest.raises(IntegrityError), db.begin_nested():
                db.add(EvidenceSpanRow(**(values | invalid)))
                db.flush()
        row = EvidenceSpanRow(**values)
        db.add(row)
        db.flush()
        db.refresh(row)
        assert row.to_domain().source_locator_kind is SourceLocatorKind.HTML_BLOCK
        assert row.to_domain().exact_text == block.text


def test_html_publication_rechecks_deletion_after_staging(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "success")
    sessions = create_session_factory(engine)
    parser = RestrictedParser()
    service = SecHtmlExtractionService(sessions, storage, parser)
    run = capture.processing_run_id
    ready = service.prepare_for_chunking(context, run)
    assert ready is not None and len(ready.segments[0]) == 2
    with pytest.raises(SecSourceUnavailableError):
        SecHtmlExtractionService(sessions, storage, parser, max_characters=2).prepare_for_chunking(
            context, run
        )
    deletion = create_document_deletion_unit_of_work_factory(sessions)
    RequestDocumentDeletionService(deletion).request(
        context, DeleteDocumentsCommand(document_ids=(capture.document_id,))
    )
    with pytest.raises(SecSourceUnavailableError):
        service.prepare_for_chunking(context, run)
    assert parser.calls == 1


@pytest.mark.parametrize("scenario", ["success", "budget", "crash", "delete", "timeout"])
def test_scoped_sec_notice_ledger_and_replay(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    import json

    from investment_research.infrastructure.database import sec_extraction
    from investment_research.infrastructure.database.sec_chunks import publish_html_chunks
    from investment_research.infrastructure.database.unit_of_work import (
        create_provider_operation_unit_of_work_factory,
    )
    from investment_research.infrastructure.evidence.sec_reading import read_page
    from investment_research.infrastructure.generation.sec_notice import AccountedNoticeReview
    from investment_research.infrastructure.operations.noop import NoopOperationTracer
    from investment_research.modules.operations.application import (
        ExecuteProviderOperationService,
        FinalizeProviderOperationService,
        ProviderBudgetPolicy,
        ReserveProviderOperationService,
    )
    from investment_research.modules.operations.persistence import ProviderOperationRow
    from investment_research.modules.processing.html_notice_review import Ranking

    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "notices")
    sessions = create_session_factory(engine)
    factory = create_provider_operation_unit_of_work_factory(sessions)
    executor = ExecuteProviderOperationService(
        ReserveProviderOperationService(
            factory, ProviderBudgetPolicy(0 if scenario == "budget" else 10000)
        ),
        FinalizeProviderOperationService(factory),
        NoopOperationTracer(),
    )
    client = Mock()
    call = client.with_options.return_value.responses.parse
    deletion = create_document_deletion_unit_of_work_factory(sessions)

    def respond(**kwargs: object) -> Mock:
        if scenario == "timeout":
            raise TimeoutError
        if scenario == "delete":
            RequestDocumentDeletionService(deletion).request(
                context, DeleteDocumentsCommand(document_ids=(capture.document_id,))
            )
        rows = json.loads(str(kwargs["input"]))["blocks"]
        labels = {
            "About Example": "about",
            "Example develops chips.": "about",
            "Forward-Looking Statements": "disclaimer",
            "Actual results may differ.": "disclaimer",
            "Investor relations": "contact",
            "We expect growth.": "disclaimer",
        }
        result = Ranking.model_validate(
            {"choices": [dict(case=b["case"], rule=labels.get(b["text"], "keep")) for b in rows]}
        )
        return Mock(
            status="completed", output_parsed=result, usage=Mock(input_tokens=200, output_tokens=40)
        )

    call.side_effect = respond
    service = SecHtmlExtractionService(
        sessions, storage, RestrictedParser(), review=AccountedNoticeReview(client, executor)
    )
    run = capture.processing_run_id
    if scenario == "crash":
        with monkeypatch.context() as local:
            local.setattr(
                sec_extraction, "_publish", Mock(side_effect=RuntimeError("crash before staging"))
            )
            with pytest.raises(RuntimeError, match="crash before staging"):
                service.extract(context, run)
    if scenario == "delete":
        with pytest.raises(SecSourceUnavailableError):
            service.extract(context, run)
        PurgeDocumentService(deletion, storage).purge(context, capture.document_id)
        with sessions() as db:
            row = db.scalars(
                select(ProviderOperationRow).where(
                    ProviderOperationRow.workspace_id == context.workspace_id
                )
            ).one()
            assert row.owner_deleted and row.processing_run_id is None and row.actual_cost_micro_usd
        return
    summary = service.extract(context, run)
    assert service.extract(context, run) == summary
    assert publish_html_chunks(service, context, run)
    assert call.call_count == int(scenario != "budget")
    with sessions() as db:
        ops = db.scalars(
            select(ProviderOperationRow).where(ProviderOperationRow.processing_run_id == run)
        ).all()
        assert len(ops) == call.call_count
        if ops:
            assert ops[0].operation.value == "SEC_NOTICE_REVIEW"
            assert ops[0].actual_cost_micro_usd and ops[0].research_request_id is None
            assert ops[0].state.value == ("FAILED" if scenario == "timeout" else "SUCCEEDED")
        record = db.get(SecHtmlExtractionRow, (context.workspace_id, run))
        assert record
        page = read_page(db, record, summary, 0)
        hidden = {b.text for b in page.blocks if b.ordinal in page.standard_ordinals}
        assert hidden == (
            {"Forward-Looking Statements", "Actual results may differ.", "Investor relations"}
            if scenario == "success"
            else set()
        )
        output = "\n".join(
            db.scalars(select(ChunkRow.text).where(ChunkRow.processing_run_id == run))
        )
        assert "About Example" in output and "We expect growth." in output
        assert ("Investor relations" in output) == (scenario != "success")
