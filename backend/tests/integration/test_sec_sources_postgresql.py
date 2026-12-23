"""Workspace source ownership, recovery and reuse against real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_sources import SecSourceReservations
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import ConfirmSecImportService
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.import_limits import MAX_IMPORT_BYTES
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecSourceIssuerRow,
)
from investment_research.modules.sec.sources import (
    SecDownloadLimits,
    SecSourceBusyError,
    SecSourceClaim,
    SecSourceConflictError,
    SecSourceReuse,
    SecSourceUnavailableError,
    SecSourceWork,
)
from tests.integration.factories import (
    ResearchSource,
    make_research_source,
    persist_research_source,
)
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.unit.test_sec_download import target
from tests.unit.test_sec_filing_service import SELECTION


def service(engine: Engine) -> SecSourceReservations:
    return SecSourceReservations(create_session_factory(engine), SecDownloadLimits(4096, 8192))


def start(
    engine: Engine,
    context: WorkspaceContext,
    cik: str = SELECTION.cik,
    *,
    html: bool = False,
    quarterly: bool = False,
) -> SecSourceWork:
    filename = "letter.htm" if html else SELECTION.filename
    selection = SELECTION.model_copy(update={"cik": cik, "filename": filename})
    row = target(size_bytes=2048)
    metadata = row.filing.model_copy(update={"cik": cik})
    if quarterly:
        assert html
        metadata = metadata.model_copy(update={"form": "10-Q", "primary_document": "quarter.htm"})
        selection = selection.model_copy(
            update={"document_type": "10-Q", "filename": "quarter.htm", "sequence": 1}
        )
    manifest = SecImportRequest(request_id=uuid4(), selections=(selection,))
    job = ConfirmSecImportService(
        create_sec_admission_factory(create_session_factory(engine))
    ).confirm(context, manifest)
    token = uuid4()
    with Session(engine) as session, session.begin():
        filing = session.scalars(
            select(SecImportFilingRow).where(
                SecImportFilingRow.workspace_id == context.workspace_id,
                SecImportFilingRow.job_id == job,
            )
        ).one()
        filing.lease_token = token
        filing.lease_expires_at = datetime.now(UTC) + timedelta(minutes=3)
        item = session.get(SecImportItemRow, (context.workspace_id, job, 0))
        assert item is not None
        item.status = "RUNNING"
        filing_id = filing.id
    resolved = SecResolvedDocument(
        filing=metadata,
        document=row.document.model_copy(update=selection.model_dump(exclude={"filing_date"})),
    )
    return SecSourceWork(filing_id, 1, token, 0, resolved, allow_html=html)


def test_concurrent_jobs_have_one_owner_and_scoped_settlement(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    other = workspace(engine)
    jobs = [start(engine, context), start(engine, context, "0000000043")]
    claims = service(engine)
    barrier = Barrier(2, timeout=10)

    def race(work: SecSourceWork) -> SecSourceClaim | None:
        barrier.wait()
        try:
            result = claims.reserve(context, work)
        except SecSourceBusyError:
            return None
        assert isinstance(result, SecSourceClaim)
        return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(race, jobs))
    assert results.count(None) == 1
    winner = next(result for result in results if result is not None)
    with pytest.raises(SecSourceUnavailableError):
        claims.reserve(other, winner.work)
    with pytest.raises(SecSourceUnavailableError):
        claims.release(other, winner)
    independent = claims.reserve(other, start(engine, other))
    assert isinstance(independent, SecSourceClaim)
    for stale in (replace(winner, token=uuid4()), replace(winner, generation=99)):
        with pytest.raises(SecSourceUnavailableError):
            claims.release(context, stale)
    winner.budget.charge(111)
    claims.release(context, winner)
    with pytest.raises(SecSourceUnavailableError):
        claims.release(context, winner)
    with Session(engine) as session:
        totals = session.execute(
            select(SecImportJobRow.charged_bytes, SecImportJobRow.reserved_bytes).where(
                SecImportJobRow.workspace_id == context.workspace_id
            )
        ).all()
        assert sorted(totals) == [(0, 0), (111, 0)]
    claims.release(other, independent, uncertain=True)


@pytest.mark.parametrize("takeover", [False, True])
def test_expired_claim_charges_full_reservation_once(
    integration_database_engine: Engine, takeover: bool
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    claims = service(engine)
    work = start(engine, context)
    original = claims.reserve(context, work)
    assert isinstance(original, SecSourceClaim)
    assert not claims.recover_expired(context, work)
    with engine.begin() as conn:
        conn.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.workspace_id == context.workspace_id)
            .values(claim_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    if takeover:
        new = claims.reserve(context, start(engine, context))
        assert isinstance(new, SecSourceClaim)
        assert new.generation == original.generation + 1
        assert new.token != original.token
    else:
        assert claims.recover_expired(context, work)
        assert not claims.recover_expired(context, work)
    with pytest.raises(SecSourceUnavailableError):
        claims.release(context, original)
    with Session(engine) as session:
        assert (
            sum(
                session.scalars(
                    select(SecImportJobRow.charged_bytes).where(
                        SecImportJobRow.workspace_id == context.workspace_id
                    )
                )
            )
            == 4096
        )


def retained(engine: Engine) -> ResearchSource:
    archive = make_research_source()
    persist_research_source(engine, archive)
    doc = target().document
    with Session(engine) as session, session.begin():
        session.add(
            SecDocumentSourceRow(
                workspace_id=archive.workspace.id,
                accession_number=doc.accession_number,
                filename=doc.filename,
                archive_cik=doc.archive_cik,
                sequence=doc.sequence,
                document_type=doc.document_type,
                document_id=archive.document.id,
                document_version_id=archive.version.id,
            )
        )
        session.flush()
        session.add(
            SecSourceIssuerRow(
                workspace_id=archive.workspace.id,
                accession_number=doc.accession_number,
                filename=doc.filename,
                cik=doc.cik,
                form=target().filing.form,
                filing_date=target().filing.filing_date,
                document_version_id=archive.version.id,
                verified_at=datetime.now(UTC),
            )
        )
    return archive


def test_joint_filer_reuses_verified_version_even_without_budget(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    archive = retained(engine)
    context = archive.context
    work = start(engine, context, "0000000043")
    with engine.begin() as conn:
        conn.execute(
            update(SecImportJobRow)
            .where(SecImportJobRow.workspace_id == context.workspace_id)
            .values(charged_bytes=MAX_IMPORT_BYTES)
        )
    outcome = service(engine).reserve(context, work)
    assert outcome == SecSourceReuse(
        archive.document.id, archive.version.id, archive.processing_run.state
    )
    with Session(engine) as session:
        assert set(
            session.scalars(
                select(SecSourceIssuerRow.cik).where(
                    SecSourceIssuerRow.workspace_id == context.workspace_id
                )
            )
        ) == {SELECTION.cik, "0000000043"}
        item = session.scalars(
            select(SecImportItemRow).where(SecImportItemRow.workspace_id == context.workspace_id)
        ).one()
        assert (item.status, item.document_version_id, item.reserved_bytes) == (
            "ALREADY_PRESENT",
            archive.version.id,
            0,
        )


def test_conflicting_or_deleting_original_never_gets_a_new_owner(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    archive = retained(engine)
    context = archive.context
    work = start(engine, context)
    claims = service(engine)
    for changed in (target(size_bytes=2049), target(archive_cik="0000000043"), target(sequence=1)):
        with pytest.raises(SecSourceConflictError):
            claims.reserve(context, replace(work, resolved=changed))
    with engine.begin() as conn:
        conn.execute(
            update(DocumentRow)
            .where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentRow.id == archive.document.id,
            )
            .values(lifecycle_state=DocumentLifecycleState.PURGE_PENDING)
        )
    with pytest.raises(SecSourceUnavailableError):
        claims.reserve(context, work)
    with Session(engine) as session:
        source = session.scalars(
            select(SecDocumentSourceRow).where(
                SecDocumentSourceRow.workspace_id == context.workspace_id
            )
        ).one()
        assert source.document_version_id == archive.version.id and source.claim_token is None
