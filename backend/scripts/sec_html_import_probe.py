"""Internal worker probe for the disposable SEC HTML acceptance project."""

import json
import os
import signal
import sys
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
from time import monotonic
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import select

from investment_research.bootstrap import WorkerContainer, build_worker_container
from investment_research.infrastructure import sec
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_chunks import publish_html_chunks
from investment_research.infrastructure.database.sec_execution import PostgresFilingExecution
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.sec_sources import SecSourceReservations
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.parsing.client import HttpDocumentParser
from investment_research.infrastructure.sec_download import SecOriginalDownloader
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.delivery.application import DrainOutboxService
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.deletion import RequestDocumentDeletionService
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.documents.persistence import DocumentRow, OriginalArtifactRow
from investment_research.modules.documents.ports import ObjectNotFoundError
from investment_research.modules.processing.application import M0_0_PROCESSING_PROFILE
from investment_research.modules.processing.domain import StructureBlockType
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.sec.application import SecFilingService
from investment_research.modules.sec.confirmation import ConfirmSecImportService
from investment_research.modules.sec.contracts import SecDocumentSelection, SecResolvedDocument
from investment_research.modules.sec.downloads import SecTransferBudget
from investment_research.modules.sec.execution import ExecuteSecFilingService
from investment_research.modules.sec.html_extraction import PARSER, READABLE_PARSERS, ExtractRequest
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecHtmlExtractionRow,
    SecImportItemRow,
    SecSourceIssuerRow,
)
from investment_research.modules.sec.sources import SecDownloadLimits
from investment_research.settings import (
    SecClientSettings,
    load_sec_client_settings,
    load_worker_settings,
)
from scripts.compare_sec_chunks import Block, chunks
from scripts.sec_import_probe import ACCESSION, CIK, INDEX, ROOT, SUBMISSIONS, OfflineEdgar
from scripts.sec_research_probe import Measurement, accepted, measure

SYNTHETIC = (
    b"<DOCUMENT><TYPE>EX-99.2\n<SEQUENCE>2\n<FILENAME>letter.htm\n<TEXT>"
    b"<html><body><p>Revenue &amp; profit</p><p hidden>omitted</p>"
    b'<img src="page.jpg"><table><tr><td>12%</td></tr></table>'
    b"<p>Media: news@example.com</p></body></html>"
    b"</TEXT></DOCUMENT>"
).ljust(2048, b" ")


class Exhibit(OfflineEdgar):
    def _reply(self, path: str) -> tuple[int, str, bytes]:
        if path == ROOT + "letter.htm":
            return (
                200,
                "text/html",
                self.pdf.replace(b"</body>", b'<script src="/abc/xyz"></script></body>'),
            )
        assert path in (SUBMISSIONS, INDEX)
        code, media, body = super()._reply(path)
        return code, media, body.replace(b"letter.pdf", b"letter.htm")


class CorpusExhibit(Exhibit):
    """Keep the synthetic SEC identity, serve only the admitted original bytes."""

    def _reply(self, path: str) -> tuple[int, str, bytes]:
        if path == ROOT + "letter.htm":
            return 200, "text/html", self.pdf
        return super()._reply(path)


class Metadata(sec.SecHttpClient):
    """Reuse only this run's two fresh metadata responses during confirmation and replay."""

    def bind(self, cik: str, accession: str) -> None:
        self.allowed = {
            f"/submissions/CIK{cik}.json",
            f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}-index.htm",
        }
        self.responses: dict[str, bytes] = {}

    def _request(self, host: str, path: str, deadline: float, accept: str) -> bytes:
        assert path in self.allowed
        if path not in self.responses:
            self.responses[path] = super()._request(host, path, deadline, accept)
        return self.responses[path]


class Transfer(SecOriginalDownloader):
    expected: SecResolvedDocument
    raw: bytes | None = None

    def stage_html(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> bytes:
        assert resolved == self.expected and self.raw is None
        self.raw = super().stage_html(
            resolved, budget=budget, execution_deadline=execution_deadline
        )
        return self.raw


def check_replay_status(version: str, expected: str, actual: str, replayed: str) -> None:
    """Compare exact current results and preserve historical publication boundaries."""
    assert version in {value for _, value in READABLE_PARSERS} | {
        "sec-text-v3.3/selectolax-1.0.2",
        "sec-text-v3.4/selectolax-1.0.2",
    }
    assert actual == replayed
    if actual != expected:
        successes = {"SUCCESS", "SUCCESS_WITH_WARNINGS"}
        assert version != PARSER
        assert expected in successes and actual in successes
        print(
            json.dumps(
                dict(
                    baseline_parser=version,
                    baseline_status=expected,
                    current_parser=PARSER,
                    current_status=actual,
                )
            ),
            flush=True,
        )


def verify(
    container: WorkerContainer,
    live: bool,
    *,
    sample: bytes | None = None,
    expected_status: str | None = None,
    expected_parser: str | None = None,
    research_position: int | None = None,
    labelled: bool = False,
    notices: bool = False,
) -> Measurement | None:
    measurement = None
    if research_position is not None:
        assert not live and sample is not None
    context = container.identity_context_provider.resolve()
    sessions = container.session_factory
    storage = container.object_storage
    assert container.embedding_provider is None and container.dense_index_writer is None
    with sessions() as db:
        assert db.scalar(select(DocumentRow)) is None
    parser = HttpDocumentParser(
        container.settings.require_parser_endpoint_url(),
        M0_0_PROCESSING_PROFILE.parser_version,
        M0_0_PROCESSING_PROFILE.parser_config_version,
        30,
        MAX_HTML,
    )
    client = (
        load_sec_client_settings(env_file=None).model_copy(update={"max_retries": 0})
        if live
        else SecClientSettings(contact_email="research@example.test", max_retries=0)
    )
    cik, accession, sequence = (
        ("0001513845", "0001104659-26-126238", 3) if live else (CIK, ACCESSION, 2)
    )
    form, document_type = "6-K", "EX-99.2"
    if notices:
        assert live and sample is None
        cik, accession, sequence = "0000018230", "0000018230-26-000052", 2
        form, document_type = "8-K", "EX-99.1"
    with sec.open_sec_redis(container.settings) as redis:
        metadata = Metadata(client, redis=redis)
        if sample is not None:
            # Each independent fixture reuses the synthetic issuer identity.
            metadata._issuers = RedisIssuerCache(None)
        metadata.bind(cik, accession)
        with metadata.operation() as reader:
            (filing,) = (
                f
                for f in reader.submissions(cik).recent
                if f.accession_number == accession and f.form == form and f.is_selectable
            )
            (doc,) = (
                d
                for d in reader.filing_documents(filing)
                if d.sequence == sequence
                and d.document_type == document_type
                and d.is_selectable
                and d.filename.lower().endswith((".htm", ".html"))
            )
        assert metadata.responses.keys() == metadata.allowed
        selection = SecDocumentSelection(
            cik=cik,
            accession_number=accession,
            filing_date=filing.filing_date,
            sequence=sequence,
            filename=doc.filename,
            document_type=doc.document_type,
        )
        transfer = Transfer(client, redis=redis)
        transfer.expected = SecResolvedDocument(filing=filing, document=doc)
        archive = CaptureDocumentService(
            object_storage=storage,
            unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
            max_upload_bytes=MAX_HTML,
            processing_dispatcher=Mock(),
            review_sec_notices=notices,
        )
        executor = ExecuteSecFilingService(
            PostgresFilingExecution(sessions),
            SecFilingService(metadata),
            SecSourceReservations(sessions, SecDownloadLimits(MAX_HTML, MAX_HTML)),
            SecArchiveCapture(sessions, transfer, archive, stager=transfer, admitter=parser),
            DocumentCategory.EARNINGS_BRIEF,
            allow_html=True,
        )
        confirmation = ConfirmSecImportService(create_sec_admission_factory(sessions))
        for expected in ("CAPTURED", "ALREADY_PRESENT"):
            job = confirmation.confirm(
                context, SecImportRequest(request_id=uuid4(), selections=(selection,))
            )
            publisher = Mock(publish_sec_filing=Mock())
            publisher.is_ready.return_value = True
            drain = DrainOutboxService(
                create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True),
                publisher,
            )
            drain.drain(context)
            publisher.publish_sec_filing.assert_called_once()
            delivery = publisher.publish_sec_filing.call_args.args[0]
            executor.execute(context, delivery)
            with sessions() as db:
                item = db.scalars(
                    select(SecImportItemRow).where(
                        SecImportItemRow.job_id == job,
                        SecImportItemRow.workspace_id == context.workspace_id,
                    )
                ).one()
                if item.status != expected:
                    print(json.dumps({"stage": "capture", "error": item.error}), flush=True)
                    raise AssertionError
            executor.execute(context, delivery)
    assert transfer.raw is not None
    with sessions() as db:
        source = db.scalars(select(SecDocumentSourceRow)).one()
        issuer = db.scalars(select(SecSourceIssuerRow)).one()
        artifact = db.scalars(select(OriginalArtifactRow)).one()
        document = db.scalars(select(DocumentRow)).one().id
        run = db.scalars(select(ProcessingRunRow)).one().id
        assert (
            context.workspace_id
            == source.workspace_id
            == issuer.workspace_id
            == artifact.workspace_id
        )
        assert (
            source.document_id == document
            and source.document_version_id
            == issuer.document_version_id
            == artifact.document_version_id
        )
        assert (
            issuer.cik == cik and issuer.form == form and issuer.filing_date == filing.filing_date
        )
        assert (
            source.accession_number == accession
            and source.filename == doc.filename
            and source.sequence == sequence
            and source.document_type == document_type
        )
        assert source.transfer_sha256 == sha256(
            transfer.raw
        ).hexdigest() and source.transfer_bytes == len(transfer.raw)
        key = artifact.storage_key
        with storage.open(context, key) as stream:
            body = stream.read(MAX_HTML + 1)
        assert len(body) == source.size_bytes == doc.size_bytes == artifact.byte_size
        digest = sha256(body).hexdigest()
        assert digest == source.original_sha256 == artifact.checksum_sha256
        if source.exclusion_start is None:
            assert body == transfer.raw
        else:
            assert source.exclusion_end is not None
            assert (
                body
                == transfer.raw[: source.exclusion_start] + transfer.raw[source.exclusion_end :]
            )
    extraction = SecHtmlExtractionService(sessions, storage, parser)
    if notices:
        from dataclasses import replace

        from investment_research.bootstrap import _build_provider_operation_executor
        from investment_research.infrastructure.generation.sec_notice import (
            AccountedNoticeReview,
            create_notice_client,
        )
        from investment_research.modules.operations.persistence import ProviderOperationRow
        from investment_research.settings import _secret_configuration_value

        key_value = _secret_configuration_value("INVESTMENT_RESEARCH_OPENAI_SEC_NOTICE_API_KEY", {})
        assert key_value
        executor_service = _build_provider_operation_executor(
            session_factory=sessions,
            tracer=container.operation_tracer,
            monthly_budget_micro_usd=10000,
        )
        with closing(create_notice_client(key_value)) as notice_client:
            extraction = replace(
                extraction, review=AccountedNoticeReview(notice_client, executor_service)
            )
            result = extraction.extract(context, run)
        with sessions() as db:
            op = db.scalars(select(ProviderOperationRow)).one()
            assert op.processing_run_id == run and op.state.value == "SUCCEEDED"
            print(
                json.dumps(
                    {"notice_usage": dict(input_units=op.input_units, output_units=op.output_units)}
                ),
                flush=True,
            )
    else:
        result = extraction.extract(context, run)
    assert result == extraction.extract(context, run)
    prepared = extraction.prepare_for_chunking(context, run)
    if sample is not None:
        assert body == sample
    replay = parser.extract(
        body, ExtractRequest.create(len(body), digest, MAX_HTML, 2000000), deadline=monotonic() + 30
    )
    if sample is None:
        assert replay.status == result.status
    else:
        assert expected_parser is not None and expected_status is not None
        check_replay_status(expected_parser, expected_status, result.status, replay.status)
    review = sample is not None and result.status == "REVIEW_REQUIRED"
    assert result.block_count == 0 if review else result.block_count > 0
    text = "\n".join(b.text for b in replay.blocks)
    with sessions() as db:
        record = db.scalars(select(SecHtmlExtractionRow)).one()
        assert record.original_sha256 == digest and record.processing_run_id == run
        blocks = db.scalars(select(StructureBlockRow).order_by(StructureBlockRow.ordinal)).all()
        assert len(blocks) == result.block_count and db.scalar(select(ChunkRow)) is None
        withheld = set(replay.diagnostics.withheld_ordinals)
        assert record.diagnostics["withheld_ordinals"] == sorted(withheld)
        eligible = [] if review else [b for b in replay.blocks if b.ordinal not in withheld]
        assert result.withheld_blocks == len(replay.blocks) - len(eligible)
        assert (prepared is None) == review
        if prepared is not None:
            assert prepared.withheld_ordinals == tuple(sorted(withheld))
            assert prepared.omitted_images == result.omitted_images
            published = [item.block for segment in prepared.segments for item in segment]
            assert [b.id for b in published] == [b.id for b in blocks]
            for segment in prepared.segments:
                start = segment[0].block.ordinal
                assert all(item.block.ordinal == start + i for i, item in enumerate(segment))
        for block, entry, original in zip(blocks, record.block_manifest, eligible, strict=True):
            assert block.ordinal == entry["ordinal"] == original.ordinal
            assert block.ordinal not in withheld
            assert block.processing_run_id == run and entry["id"] == str(block.id)
            assert block.text == original.text == text[block.start_character : block.end_character]
            assert entry["digest"] == sha256(block.text.encode()).hexdigest()
        if sample is None:
            assert any(b.block_type == "PARAGRAPH" and b.text.strip() for b in blocks)
        if not live and sample is None:
            assert (
                body == SYNTHETIC
                and result.omitted_images == 1
                and text == "Revenue & profit\n12%\nMedia: news@example.com"
                and prepared
                and prepared.standard_ordinals == frozenset({2})
            )
    chunk_count = 0
    if notices:
        from investment_research.infrastructure.evidence.sec_reading import read_page

        assert prepared and prepared.standard_ordinals
        assert publish_html_chunks(extraction, context, run)
        with sessions() as db:
            staged = db.scalars(select(SecHtmlExtractionRow)).one()
            stored_chunks = db.scalars(select(ChunkRow)).all()
            chunk_count = len(stored_chunks)
            visible = {
                b.id
                for segment in prepared.segments
                for item in segment
                if (b := item.block).ordinal not in prepared.standard_ordinals
            }
            assert visible == set(db.scalars(select(ChunkSourceRangeRow.structure_block_id)))
            page = read_page(db, staged, result, 0)
            marked = set(page.standard_ordinals)
            for n in range(1, page.pages):
                marked.update(read_page(db, staged, result, n).standard_ordinals)
            assert marked == prepared.standard_ordinals
            assert any(entry["section_v6"] == "contact" for entry in staged.block_manifest)
            assert any(entry["section_v6"] == "disclaimer" for entry in staged.block_manifest)
            assert any("Caterpillar\u2019s actual results" in chunk.text for chunk in stored_chunks)
    if not live:
        batch = publish_html_chunks(extraction, context, run)
        assert (batch is None) == review
        # Retained evidence includes standard sections. Retrieval must skip
        # precisely the labelled ordinals and preserve the resulting gaps.
        excluded = (prepared.standard_ordinals or frozenset()) if prepared else frozenset()
        searchable = [b for b in eligible if b.ordinal not in excluded]
        reference = chunks(
            [
                Block(
                    ordinal=b.ordinal,
                    kind=StructureBlockType(b.kind),
                    length=len(b.text),
                    cell=(b.cell[0], b.cell[1], b.cell[2]) if b.cell else None,
                    continuation=b.continues_paragraph,
                )
                for b in searchable
            ],
            2000,
            64,
        )
        with sessions() as db:
            stored = db.scalars(select(ChunkRow).order_by(ChunkRow.ordinal)).all()
            by_id = {b.id: b for b in db.scalars(select(StructureBlockRow))}
            ranges = db.scalars(
                select(ChunkSourceRangeRow)
                .join(ChunkRow, ChunkRow.id == ChunkSourceRangeRow.chunk_id)
                .order_by(ChunkRow.ordinal, ChunkSourceRangeRow.ordinal)
            ).all()
            assert len(ranges) == len(searchable)
            cursor = 0
            for chunk, group in zip(stored, reference, strict=True):
                assert chunk.chunk_set_id == batch
                assert chunk.structure_block_id == ranges[cursor].structure_block_id
                offset = 0
                for index, member_info in enumerate(group):
                    member = ranges[cursor]
                    block = by_id[member.structure_block_id]
                    assert member.chunk_id == chunk.id and member.ordinal == index
                    assert block.ordinal == member_info.ordinal
                    assert (member.chunk_start, member.chunk_end) == (
                        offset,
                        offset + member_info.length,
                    )
                    assert chunk.text[member.chunk_start : member.chunk_end] == block.text
                    offset = member.chunk_end + 1
                    cursor += 1
                assert offset - 1 == len(chunk.text)
            assert cursor == len(ranges)
            chunk_count = len(stored)
            if research_position is not None:
                assert prepared is not None
                measurement = measure(
                    db,
                    context,
                    research_position,
                    document,
                    record,
                    stored,
                    ranges,
                    [item.block for segment in prepared.segments for item in segment],
                    result.withheld_blocks,
                    labelled=labelled,
                )
    deletion = create_document_deletion_unit_of_work_factory(sessions)
    RequestDocumentDeletionService(deletion).request(
        context, DeleteDocumentsCommand(document_ids=(document,))
    )
    container.purge_document_service.purge(context, document)
    with sessions() as db:
        for model in (
            ChunkSourceRangeRow,
            ChunkRow,
            ChunkSetRow,
            SecHtmlExtractionRow,
            StructureBlockRow,
            SecDocumentSourceRow,
            SecSourceIssuerRow,
            OriginalArtifactRow,
        ):
            assert db.scalar(select(model)) is None
    try:
        with storage.open(context, key):
            raise AssertionError
    except ObjectNotFoundError:
        pass
    print(
        json.dumps(
            dict(
                status=result.status,
                transfer_bytes=len(transfer.raw),
                original_bytes=len(body),
                blocks=result.block_count,
                chunks=chunk_count,
                withheld=result.withheld_blocks,
                omitted_images=result.omitted_images,
                purged=True,
            )
        )
    )

    return measurement


def replay_corpus(
    container: WorkerContainer, *, research: bool = False, labelled: bool = False
) -> None:
    results: list[Measurement] = []
    stream = sys.stdin.buffer
    count = int.from_bytes(stream.read(1))
    assert 20 <= count <= 25
    for index in range(count):
        size = int.from_bytes(stream.read(4))
        assert 0 < size <= MAX_HTML
        version, status = json.loads(stream.readline(128))
        assert isinstance(version, str) and isinstance(status, str)
        assert status in {"SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED"}
        sample = stream.read(size)
        assert len(sample) == size
        print("Offline original", index + 1, flush=True)
        fixture = CorpusExhibit(sample)
        with patch.object(sec, "HTTPSConnection", fixture.connection):
            measured = verify(
                container,
                False,
                sample=sample,
                expected_status=status,
                expected_parser=version,
                research_position=index + 1 if research else None,
                labelled=labelled,
            )
        if research:
            assert measured is not None
            results.append(measured)
            print(json.dumps(asdict(measured)), flush=True)
        assert fixture.calls == {SUBMISSIONS: 1, INDEX: 1, ROOT + "letter.htm": 1}
        fixture.verify_closed()
    assert not stream.read(1)
    if research:
        passed = accepted(results, labelled=labelled, current=True)
        print(
            json.dumps(
                dict(
                    documents=len(results),
                    chunks=sum(r.chunks for r in results),
                    members=sum(r.members for r in results),
                    withheld=sum(r.withheld for r in results),
                    evaluation="7.12.1" if labelled else "7.12",
                    top_one=sum(r.rank == 1 for r in results),
                    top_five=sum(r.rank is not None for r in results),
                    misses=[r.position for r in results if r.rank is None],
                    units=sum(r.units for r in results),
                    boundaries=sum(r.boundaries for r in results),
                    reduced=sum(r.reduced for r in results),
                    passed=passed,
                )
            ),
            flush=True,
        )
        if not passed:
            raise SystemExit(1)


def main() -> None:
    if not __debug__ or sys.argv[1:] not in (
        ["--notice-live"],
        ["--live"],
        ["--offline"],
        ["--corpus"],
        ["--research"],
        ["--references"],
    ):
        raise SystemExit(2)
    research = sys.argv[1] in ("--research", "--references")
    signal.alarm(300 if research else 150)
    settings = load_worker_settings(env_file=None)
    assert settings.environment == "test" and settings.processing_profile == "m0-regression"
    assert settings.s3 and settings.s3.bucket.startswith("sec-html-")
    with closing(build_worker_container(settings)) as container:
        if sys.argv[1] == "--corpus" or research:
            replay_corpus(container, research=research, labelled=sys.argv[1] == "--references")
        elif sys.argv[1] in ("--live", "--notice-live"):
            assert not os.environ.get("CI")
            verify(container, True, notices=sys.argv[1] == "--notice-live")
        else:
            fixture = Exhibit(SYNTHETIC)
            with patch.object(sec, "HTTPSConnection", fixture.connection):
                verify(container, False)
            assert fixture.calls == {SUBMISSIONS: 1, INDEX: 1, ROOT + "letter.htm": 1}
            fixture.verify_closed()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback

        print(
            json.dumps(
                {
                    "failure": type(error).__name__,
                    "lines": [
                        frame.lineno
                        for frame in traceback.extract_tb(error.__traceback__)
                        if frame.filename == __file__
                    ],
                }
            )
        )
        sys.exit(1)
