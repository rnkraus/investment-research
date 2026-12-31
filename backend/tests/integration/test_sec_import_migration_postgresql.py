"""Verify manual SEC import boundaries on disposable PostgreSQL databases."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from investment_research.modules.delivery.domain import OutboxEvent
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.persistence import DocumentVersionRow
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecImportTombstoneRow,
    SecSourceIssuerRow,
)
from tests.integration.factories import FIXTURE_TIME, make_research_source, persist_research_source
from tests.integration.test_company_migration_postgresql import (
    company_migration_database as company_migration_database,
)

PREVIOUS = "0030_support_warnings"
ACCESSION = "0000000042-26-000001"
CIK = "0000000042"
JOINT = "0000000043"


def job(workspace_id: UUID, request_id: UUID) -> SecImportJobRow:
    return SecImportJobRow(
        workspace_id=workspace_id,
        id=uuid4(),
        request_id=request_id,
        fingerprint="a" * 64,
        created_at=FIXTURE_TIME,
    )


def filing(workspace_id: UUID, job_id: UUID, cik: str) -> SecImportFilingRow:
    return SecImportFilingRow(
        workspace_id=workspace_id,
        id=uuid4(),
        job_id=job_id,
        cik=cik,
        accession_number=ACCESSION,
        filing_date=FIXTURE_TIME.date(),
    )


def claim(
    workspace_id: UUID, job_id: UUID, cik: str, filename: str = "Report.pdf"
) -> SecDocumentSourceRow:
    return SecDocumentSourceRow(
        workspace_id=workspace_id,
        accession_number=ACCESSION,
        filename=filename,
        archive_cik=CIK,
        sequence=1,
        document_type="EX-99.2",
        owner_job_id=job_id,
        owner_cik=cik,
        claim_token=uuid4(),
        claim_expires_at=FIXTURE_TIME,
    )


def issuer(workspace_id: UUID, version_id: UUID, cik: str) -> SecSourceIssuerRow:
    return SecSourceIssuerRow(
        workspace_id=workspace_id,
        accession_number=ACCESSION,
        filename="Report.pdf",
        document_version_id=version_id,
        cik=cik,
        form="6-K",
        filing_date=FIXTURE_TIME.date(),
        verified_at=FIXTURE_TIME,
    )


def test_upgrade_preserves_archive_and_empty_rollback(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, PREVIOUS)
    archive = make_research_source()
    persist_research_source(engine, archive)
    before = set(inspect(engine).get_table_names())
    command.upgrade(config, "head")
    command.check(config)
    assert set(inspect(engine).get_table_names()) == before | {
        "sec_import_jobs",
        "sec_import_tombstones",
        "sec_import_filings",
        "sec_import_items",
        "sec_document_sources",
        "sec_html_extractions",
        "chunk_source_ranges",
        "sec_source_issuers",
        "sec_company_groups",
        "pdf_batch_members",
        "document_embedding_cache",
        "image_text_runs",
        "image_text_pages",
        "image_evidence",
        "company_aliases",
    }
    command.downgrade(config, PREVIOUS)
    assert set(inspect(engine).get_table_names()) == before
    with Session(engine) as session:
        assert session.get(DocumentVersionRow, archive.version.id) is not None


def test_replay_budget_and_scoped_filing_constraints(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "head")
    first, second = make_research_source(), make_research_source()
    for archive in (first, second):
        persist_research_source(engine, archive)
    a, b = first.workspace.id, second.workspace.id
    request = uuid4()
    with Session(engine) as session, session.begin():
        original, other = job(a, request), job(b, request)
        session.add_all([original, other])
        session.flush()
        session.add_all([filing(a, original.id, CIK), filing(b, other.id, CIK)])
        session.flush()
        for invalid in (
            job(a, request),
            filing(b, original.id, CIK),
            filing(a, original.id, CIK),
            claim(b, original.id, CIK),
            claim(a, original.id, CIK, "../a.pdf"),
        ):
            with pytest.raises(IntegrityError), session.begin_nested():
                session.add(invalid)
                session.flush()
        original.charged_bytes = 104857600
        session.flush()
        with pytest.raises(IntegrityError), session.begin_nested():
            original.reserved_bytes = 1
            session.flush()
        session.add_all([claim(a, original.id, CIK), claim(b, other.id, CIK)])
    with pytest.raises(RuntimeError, match="Cannot discard SEC"):
        command.downgrade(config, PREVIOUS)
    with Session(engine) as session:
        assert len(session.scalars(select(SecImportJobRow)).all()) == 2


def test_joint_filers_require_independent_verification_of_one_bound_version(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "head")
    archive, foreign = make_research_source(), make_research_source()
    persist_research_source(engine, archive)
    persist_research_source(engine, foreign)
    workspace = archive.workspace.id
    version = archive.version.id
    with Session(engine) as session, session.begin():
        original = job(workspace, uuid4())
        session.add(original)
        session.flush()
        for cik in (CIK, JOINT):
            session.add(filing(workspace, original.id, cik))
        session.flush()
        source = claim(workspace, original.id, CIK)
        session.add_all([source, claim(workspace, original.id, JOINT, "report.pdf")])
        item = SecImportItemRow(
            workspace_id=workspace,
            job_id=original.id,
            position=0,
            cik=JOINT,
            accession_number=ACCESSION,
            filename="Report.pdf",
            sequence=1,
            document_type="EX-99.2",
        )
        session.add(item)
        session.flush()
        for invalid in (claim(workspace, original.id, JOINT), issuer(workspace, version, CIK)):
            with pytest.raises(IntegrityError), session.begin_nested():
                session.add(invalid)
                session.flush()
        with pytest.raises(IntegrityError), session.begin_nested():
            item.status = "RETRY_WAIT"
            item.retry_at = FIXTURE_TIME
            item.error = "INVALID_ORIGINAL"
            session.flush()
        for document_id, version_id in (
            (foreign.document.id, foreign.version.id),
            (uuid4(), version),
        ):
            with pytest.raises(IntegrityError), session.begin_nested():
                source.owner_job_id = source.owner_cik = source.claim_token = (
                    source.claim_expires_at
                ) = None
                source.document_id = document_id
                source.document_version_id = version_id
                session.flush()
        source.owner_job_id = source.owner_cik = source.claim_token = source.claim_expires_at = None
        source.document_id = archive.document.id
        source.document_version_id = version
        session.flush()
        session.add(issuer(workspace, version, CIK))
        session.flush()
        with pytest.raises(IntegrityError), session.begin_nested():
            item.status = "ALREADY_PRESENT"
            item.document_version_id = version
            session.flush()
        session.add(issuer(workspace, version, JOINT))
        session.flush()
        item.status = "ALREADY_PRESENT"
        item.document_version_id = version
        session.flush()
        assert set(session.scalars(select(SecSourceIssuerRow.cik))) == {CIK, JOINT}


def test_outbox_upgrade_preserves_existing_filings_and_rejects_foreign_delivery(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "0031_sec_imports")
    first, second = make_research_source(), make_research_source()
    for archive in (first, second):
        persist_research_source(engine, archive)
    workspace = first.workspace.id
    original = job(workspace, uuid4())
    group = filing(workspace, original.id, CIK)
    filing_id = group.id
    with Session(engine) as session, session.begin():
        session.add(original)
        session.flush()
        # Seed the original schema without referencing newer ORM columns.
        session.execute(
            text(
                "INSERT INTO sec_import_filings (workspace_id, id,job_id, "
                "cik, accession_number,filing_date,generation) "
                "VALUES (:workspace,:filing,:job,:cik,:accession,:day,1)"
            ),
            dict(
                workspace=workspace,
                filing=filing_id,
                job=group.job_id,
                cik=CIK,
                accession=ACCESSION,
                day=group.filing_date,
            ),
        )
    command.upgrade(config, "head")
    with Session(engine) as session, session.begin():
        assert (
            session.scalar(select(OutboxEventRow).where(OutboxEventRow.sec_filing_id == filing_id))
            is None
        )
        restored = session.get(SecImportFilingRow, (workspace, filing_id))
        assert restored is not None and restored.delivery_start == 1
        with pytest.raises(IntegrityError), session.begin_nested():
            restored.delivery_start = 2
            session.flush()
        foreign = OutboxEvent.for_sec_filing(
            workspace_id=second.workspace.id, filing_id=filing_id, created_at=FIXTURE_TIME
        )
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(OutboxEventRow(**foreign.model_dump(), sec_filing_id=filing_id))
            session.flush()
        local = OutboxEvent.for_sec_filing(
            workspace_id=workspace, filing_id=filing_id, created_at=FIXTURE_TIME
        )
        session.add(OutboxEventRow(**local.model_dump(), sec_filing_id=filing_id))
    with pytest.raises(DBAPIError, match="Cannot discard SEC filing delivery history"):
        command.downgrade(config, "0031_sec_imports")
    with Session(engine) as session:
        assert session.get(OutboxEventRow, local.event_id) is not None

    with Session(engine) as session, session.begin():
        continuation = OutboxEvent.for_sec_filing(
            workspace_id=workspace, filing_id=filing_id, generation=3, created_at=FIXTURE_TIME
        )
        session.add(OutboxEventRow(**continuation.model_dump(), sec_filing_id=filing_id))
    with pytest.raises(DBAPIError, match="Cannot discard SEC execution state"):
        command.downgrade(config, "0032_sec_outbox")


def test_upgrade_preserves_live_keys_and_downgrade_refuses_tombstones(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "0033_sec_execution")
    archive = make_research_source()
    persist_research_source(engine, archive)
    scope = archive.workspace.id
    request = uuid4()
    live = job(scope, request)
    key = (scope, live.id)
    with Session(engine) as session, session.begin():
        session.add(live)
    command.upgrade(config, "head")
    with Session(engine) as session, session.begin():
        restored = session.get(SecImportJobRow, key)
        assert restored and restored.request_id == request and restored.fingerprint == "a" * 64
        with pytest.raises(IntegrityError), session.begin_nested():
            restored.fingerprint = None
            session.flush()
        session.delete(restored)
        session.add(
            SecImportTombstoneRow(workspace_id=scope, request_id=request, purged_at=FIXTURE_TIME)
        )
    with pytest.raises(DBAPIError, match="Cannot discard SEC replay protection"):
        command.downgrade(config, "0033_sec_execution")
    with Session(engine) as session:
        assert session.get(SecImportTombstoneRow, (scope, request)) is not None


def test_parenthesized_exhibits_require_new_constraints(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "0034_sec_purge")
    archive = make_research_source()
    persist_research_source(engine, archive)
    workspace = archive.workspace.id
    original = job(workspace, uuid4())
    job_id = original.id
    with Session(engine) as session, session.begin():
        session.add(original)
        session.flush()
        session.add(filing(workspace, job_id, CIK))
        session.flush()
        # Seed the historical schema without columns introduced after revision 0034.
        session.execute(
            text("""INSERT INTO sec_document_sources
                (workspace_id, accession_number, filename, archive_cik, sequence,
                 document_type, generation, owner_job_id, owner_cik, claim_token, claim_expires_at)
                VALUES (:workspace, :accession, 'Report.pdf', :cik, 1, 'EX-99.2', 1,
                        :job, :cik, :token, :expires)"""),
            dict(
                workspace=workspace,
                accession=ACCESSION,
                cik=CIK,
                job=job_id,
                token=uuid4(),
                expires=FIXTURE_TIME,
            ),
        )
        session.add(
            SecImportItemRow(
                workspace_id=workspace,
                job_id=job_id,
                position=0,
                cik=CIK,
                accession_number=ACCESSION,
                filename="Report.pdf",
                sequence=1,
                document_type="EX-99.2",
            )
        )
    command.upgrade(config, "head")
    with Session(engine) as session, session.begin():
        source = session.scalars(select(SecDocumentSourceRow)).one()
        item = session.scalars(select(SecImportItemRow)).one()
        assert source.document_type == item.document_type == "EX-99.2"
        for record in (source, item):
            with pytest.raises(IntegrityError), session.begin_nested():
                record.document_type = "EX-10.(III"
                session.flush()
            for kind in ("EX-10.8(A)", "EX-10.(III)(A3)"):
                record.document_type = kind
                session.flush()
    with pytest.raises(IntegrityError):
        command.downgrade(config, "0034_sec_purge")
    with Session(engine) as session:
        assert session.scalar(select(SecImportItemRow.document_type)) == "EX-10.(III)(A3)"
        assert session.scalar(select(SecDocumentSourceRow.document_type)) == "EX-10.(III)(A3)"


def test_html_original_blocks_lossy_downgrade(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "0036_sec_html_capture")
    archive = make_research_source()
    archive = replace(
        archive, original=archive.original.model_copy(update={"media_type": "text/html"})
    )
    persist_research_source(engine, archive)
    with pytest.raises(IntegrityError):
        command.downgrade(config, "0035_sec_exhibit_labels")
    with engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT media_type FROM original_artifacts WHERE id=:id"),
                {"id": archive.original.id},
            )
            == "text/html"
        )
        assert (
            conn.scalar(text("SELECT version_num FROM alembic_version")) == "0036_sec_html_capture"
        )
