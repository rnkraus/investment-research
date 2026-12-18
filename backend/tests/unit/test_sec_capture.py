"""Synthetic SEC capture through real PDF validation and private local storage."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from investment_research.infrastructure.database import sec_capture
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.documents.ports import (
    CaptureCommitUncertainError,
    CaptureUnitOfWork,
)
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import SecDownloadedPdf, SecTransferBudget
from investment_research.modules.sec.sources import (
    SecSourceClaim,
    SecSourceConflictError,
    SecSourceUnavailableError,
    SecSourceWork,
)
from tests.unit.test_document_capture import (
    CAPTURED_AT,
    PDF_CONTENT,
    WORKSPACE_ID,
    RecordingProcessingDispatcher,
    RecordingUnitOfWork,
    make_context,
    make_service,
)
from tests.unit.test_sec_download import budget, target


class SyntheticDownloader:
    def __init__(self, body: bytes = PDF_CONTENT) -> None:
        self.body = body
        self.calls = 0
        self.digest = sha256(body).hexdigest()

    @contextmanager
    def download_pdf(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> Iterator[SecDownloadedPdf]:
        self.calls += 1
        budget.charge(len(self.body))
        with BytesIO(self.body) as stream:
            yield SecDownloadedPdf(stream, len(self.body), self.digest)


@pytest.mark.parametrize("scenario", ["ok", "expired", "digest", "rollback", "unknown"])
def test_capture_orders_writes_and_compensates_only_known_failures(
    scenario: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = make_context()
    work = SecSourceWork(uuid4(), 1, uuid4(), 0, target())
    claim = SecSourceClaim(
        WORKSPACE_ID, work, 1, uuid4(), CAPTURED_AT + timedelta(minutes=1), budget()
    )
    db = Mock()
    db.execute.return_value.scalar_one.return_value = CAPTURED_AT
    monkeypatch.setattr(sec_capture, "transactional_session", Mock(return_value=nullcontext(db)))
    lock = Mock()
    monkeypatch.setattr(sec_capture, "lock_owned_source", lock)
    uow = RecordingUnitOfWork()
    dispatcher = RecordingProcessingDispatcher(uow)
    archive = make_service(tmp_path, uow, processing_dispatcher=dispatcher)
    download = SyntheticDownloader()
    sessions = Mock()
    service = SecArchiveCapture(sessions, download, archive)
    if scenario == "expired":
        lock.side_effect = SecSourceUnavailableError
    if scenario == "digest":
        download.digest = "0" * 64

    @contextmanager
    def transaction(
        factory: SessionFactory, *, finalize: Callable[[Session], None]
    ) -> Iterator[CaptureUnitOfWork]:
        assert factory is sessions
        with uow.open() as repos:
            yield repos
            assert not dispatcher.jobs
            uow.outbox_mock.add_processing_event.assert_called_once()
            finalize(db)
        if scenario == "unknown":
            raise CaptureCommitUncertainError

    monkeypatch.setattr(sec_capture, "sqlalchemy_capture_unit_of_work", transaction)
    bind = Mock()
    monkeypatch.setattr(sec_capture, "bind_captured_source", bind)
    if scenario == "rollback":
        bind.side_effect = SecSourceUnavailableError
    if scenario == "unknown":
        db.scalars.side_effect = RuntimeError("database unavailable")

    def capture() -> None:
        service.capture(
            context, claim, category=DocumentCategory.EARNINGS_BRIEF, execution_deadline=100
        )

    if scenario == "ok":
        capture()
        assert len(dispatcher.jobs) == 1
        assert dispatcher.transaction_states == [False]
        bind.assert_called_once()
        _, document, version, original = uow.document_mock.add_capture.call_args.args
        assert bind.call_args.kwargs == {
            "document_id": document.id,
            "version_id": version.id,
            "byte_size": original.byte_size,
        }
        assert version.published_at is None and version.available_at is None
        assert work.resolved.document.filename in version.title
    else:
        expected = {"unknown": CaptureCommitUncertainError, "digest": SecSourceConflictError}.get(
            scenario, SecSourceUnavailableError
        )
        with pytest.raises(expected):
            capture()
        assert not dispatcher.jobs
    assert download.calls == (0 if scenario == "expired" else 1)
    objects = list(tmp_path.rglob("*.pdf"))
    if scenario in ("ok", "unknown"):
        assert len(objects) == 1 and objects[0].read_bytes() == PDF_CONTENT
    else:
        assert not objects
