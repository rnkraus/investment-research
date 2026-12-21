"""Verify lost outbox publications, pool-worker recovery, and synthetic-source cleanup."""

import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import URL, Engine, create_engine, func, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.queue.celery import REPAIR_OUTBOX_TASK_NAME
from investment_research.modules.delivery.domain import OutboxKind, OutboxState
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.deletion_contracts import DocumentDeletionState
from investment_research.modules.documents.persistence import (
    DocumentDeletionRow,
    DocumentPurgeAttemptsRow,
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.identity.application import LOCAL_DEVELOPMENT_WORKSPACE_ID
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from scripts.compose_health import ComposeHealthVerificationError, wait_for_service_health
from scripts.docker_secrets import (
    COMPOSE_SECRET_FILES,
    disposable_compose_secret_environment,
)
from scripts.queue_http_recovery_probe import (
    HttpRecoveryVerificationError,
    verify_http_capture_recovery,
)
from scripts.repair_scheduler_probe import SchedulerVerificationError, verify_periodic_scheduler

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = BACKEND_ROOT.parent
COMPOSE_FILE = REPOSITORY_ROOT / "compose.yaml"
COMPOSE_TEST_FILE = REPOSITORY_ROOT / "compose.test.yaml"
COMPOSE_M1_FILE = REPOSITORY_ROOT / "compose.m1-acceptance.yaml"
COMPOSE_API_LOCAL_FILE = REPOSITORY_ROOT / "compose.api-local.yaml"
FIXTURE_PDF = (
    REPOSITORY_ROOT / "fixtures/m0_0/documents/northstar-grid-analytics-fy2025-earnings-brief.pdf"
)
SEC_IMPORT_PROBE = BACKEND_ROOT / "scripts/sec_import_probe.py"
EXPIRED_EXECUTION_PROBE = BACKEND_ROOT / "scripts/queue_expired_execution_probe.py"
POSTGRES_DATABASE = "investment_research"
POSTGRES_USER = "investment_research"
RECOVERY_LEASE_SECONDS = 10
STATE_TIMEOUT_SECONDS = 45.0
POLL_INTERVAL_SECONDS = 0.25

CAPTURE_PROBE_CODE = """\
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from pydantic import SecretStr
from redis import Redis
from sqlalchemy import select

from investment_research.bootstrap import build_api_container
from investment_research.infrastructure import sec
from investment_research.infrastructure.sec_cache import SecMetadataCache
from investment_research.infrastructure.sec_codec import history_field, encode_metadata
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec.submissions import parse_submissions
from investment_research.modules.sec.contracts import SecHistoryBatch, SecIssuerSubmissions
from investment_research.infrastructure.sec_continuations import RedisSecContinuations
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.queue.outbox import BoundedCeleryOutboxPublisher
from investment_research.infrastructure.queue.celery import PROCESSING_QUEUE_NAME
from investment_research.modules.delivery.application import (
    OUTBOX_BROKER_OPERATION_SECONDS, DrainOutboxService, DrainStopReason,
)
from investment_research.modules.delivery.domain import (
    OUTBOX_UNSTARTED_GRACE_SECONDS, OutboxState,
)
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.delivery.ports import (
    OutboxPublicationInvalidError, OutboxPublicationUnavailableError,
)
from investment_research.modules.delivery.repair import RepairOutboxService
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.contracts import PdfCaptureInput
from investment_research.modules.processing.application import M0_0_PROCESSING_PROFILE
from investment_research.modules.processing.contracts import ProcessingJobV1
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.persistence import ProcessingRunRow
from investment_research.modules.sec import SecAccessError, SecContinuationError
from investment_research.modules.sec.contracts import SecFilingCheckpoint, SecFilingQuery
from investment_research.settings import SecClientSettings, load_api_settings
from investment_research.settings_models import QueueSettings


class DeferredDispatcher:
    def dispatch(self, job: ProcessingJobV1) -> None:
        pass

assert len(sys.argv) == 2 and sys.argv[1] in {"capture-outage", "recover-loss"}
phase = sys.argv[1]
container = build_api_container(load_api_settings(env_file=None))
try:
    context = container.identity_context_provider.resolve()
    sec_settings = SecClientSettings(contact_email="research@example.test", max_retries=0)
    if phase == "capture-outage":
        with patch.object(sec, "HTTPSConnection") as https:
            with sec.open_sec_client(container.settings, sec_settings) as reader:
                try:
                    reader.company_tickers()
                except SecAccessError as error:
                    assert "admission" in str(error)
                else:
                    raise AssertionError("SEC request allowed during Redis outage")
            https.assert_not_called()
        capture_input = PdfCaptureInput(
            filename="northstar-grid-analytics-fy2025-earnings-brief.pdf",
            media_type="application/pdf",
            title="Queue recovery verification fixture",
            language="en",
            published_at=datetime(2026, 2, 20, 12, tzinfo=UTC),
            available_at=datetime(2026, 2, 20, 12, tzinfo=UTC),
        )
        capture_service = CaptureDocumentService(
            object_storage=container.object_storage,
            unit_of_work_factory=create_capture_unit_of_work_factory(container.session_factory),
            max_upload_bytes=container.settings.max_upload_bytes,
            processing_dispatcher=DeferredDispatcher(),
        )
        with Path("/verification-fixture.pdf").open("rb") as content:
            result = capture_service.capture_pdf(context, capture_input, content)
        assert result.state is ProcessingState.CAPTURED
        processing_run_id = result.processing_run_id
    else:
        # Reuse the one captured run; never recapture or modify canonical state after outage.
        with container.session_factory() as session:
            processing_run_id = session.scalars(select(ProcessingRunRow.id).where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ProcessingRunRow.state == ProcessingState.CAPTURED,
            )).one()
    publisher = BoundedCeleryOutboxPublisher(QueueSettings(
        runtime_location=container.settings.runtime_location,
        redis_url=container.settings.redis_url,
    ))
    maximum_attempts = M0_0_PROCESSING_PROFILE.maximum_attempts
    factory = create_outbox_delivery_unit_of_work_factory(
        container.session_factory, maximum_processing_attempts=maximum_attempts,
    )

    def snapshot():
        with container.session_factory() as session:
            run = session.scalars(select(ProcessingRunRow).where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ProcessingRunRow.id == processing_run_id,
            )).one().to_domain()
            events = tuple(row.to_domain() for row in session.scalars(
                select(OutboxEventRow).where(
                    OutboxEventRow.workspace_id == context.workspace_id,
                    OutboxEventRow.target_id == processing_run_id,
                ).order_by(OutboxEventRow.generation)
            ))
        return run, events

    class UncertainPublisher:
        def is_ready(self, *, timeout_seconds):
            return publisher.is_ready(timeout_seconds=timeout_seconds)

        def publish(self, job, *, timeout_seconds):
            publisher.publish(job, timeout_seconds=timeout_seconds)
            # Test-only failure after Redis accepted the job, before a canonical receipt.
            raise OutboxPublicationUnavailableError("synthetic lost publication acknowledgement")

    initial_run, initial_events = snapshot()
    assert initial_run.attempt_count == 0 and len(initial_events) == 1
    assert initial_events[0].state is OutboxState.PENDING
    assert initial_events[0].attempt_count == 0 and initial_events[0].published_at is None
    if phase == "capture-outage":
        repair = RepairOutboxService(factory, publisher, maximum_attempts)
        for _ in range(2):
            unavailable = repair.repair(context)
            assert unavailable.delivery.stop_reason is DrainStopReason.BROKER_UNAVAILABLE
            assert unavailable.used_targets == unavailable.delivery.claimed == 0
            assert unavailable.delivery.published == 0
            assert snapshot() == (initial_run, initial_events)
        print("Capture retained pending intent during Redis outage without consuming attempts.",
              flush=True)
        raise SystemExit(0)  # Always runs the container cleanup below.
    with Redis.from_url(
        container.settings.require_redis_url(), socket_connect_timeout=2, socket_timeout=2,
    ) as broker:
        assert broker.llen(PROCESSING_QUEUE_NAME) == 0, "isolated processing queue is not empty"

        # Exercise the atomic reservation and remaining TTL with two real connections.
        # Use a longer slot only in this isolated probe to tolerate slow CI scheduling.
        with broker.client() as peer, patch.object(sec, "_SLOT_MS", 10000):
            sec._require_admission(broker)
            try:
                sec._require_admission(peer)
            except sec._SlotBusyError as busy:
                assert 0 < broker.pttl(sec._ADMISSION_KEY) <= busy.milliseconds <= 10000
            else:
                raise AssertionError("independent Redis clients admitted the same SEC slot")
            sec._pause(broker, 60)
            sec._pause(peer, 1)
            assert 10000 < peer.pttl(sec._ADMISSION_KEY) <= 60000
            directory = {
                "fields": ["cik", "name", "ticker", "exchange"],
                "data": [[42, "Example Inc.", "TEST", "Test Exchange"]],
            }
            cache = SecMetadataCache(broker)
            cache.write(directory)
            assert SecMetadataCache(peer).read() == directory
            assert 0 < peer.ttl(cache.key) <= 86400
            assert peer.pttl(sec._ADMISSION_KEY) > 0
            checkpoint = SecFilingCheckpoint(
                version="sec-scan-v1", query=SecFilingQuery(cik="42"),
                snapshot_digest="a" * 64, next_file=1, candidates=(), seen={},
            )
            token = RedisSecContinuations(broker).save(checkpoint)
            checkpoints = RedisSecContinuations(peer)
            assert checkpoints.load(token) == checkpoint
            key = f"investment-research:sec:continuations:v1:{token[0]}"
            assert 0 < peer.ttl(key) <= 900
            assert broker.expire(key, 0)
            try:
                checkpoints.load(token)
            except SecContinuationError:
                pass
            else:
                raise AssertionError("Expired SEC continuation remained usable")
            print("SEC continuation replay and expiry verified.", flush=True)

        # Two independent pools share the real gate. Only the SEC transport is synthetic.
        issuers = ("0000000051", "0000000054")
        responses = {}
        for issuer in issuers:
            history = f"CIK{issuer}-submissions-001.json"
            recent = {
                "form": ["10-K"], "filingDate": ["2026-03-01"],
                "accessionNumber": [f"{issuer}-26-000001"], "primaryDocument": ["new.htm"],
            }
            files = [{
                "name": history, "filingCount": 1,
                "filingFrom": "2025-03-01", "filingTo": "2025-03-01",
            }]
            responses[f"/submissions/CIK{issuer}.json"] = json.dumps({
                "cik": issuer, "filings": {"recent": recent, "files": files},
            }).encode()
            responses[f"/submissions/{history}"] = json.dumps({
                "form": ["10-K"], "filingDate": ["2025-03-01"],
                "accessionNumber": [f"{issuer}-25-000001"], "primaryDocument": ["old.htm"],
            }).encode()

        def metadata(host, path, deadline, accept):
            assert host == "data.sec.gov" and accept == "application/json"
            return responses[path]

        parallel = Barrier(2)
        bounded = SecClientSettings(
            contact_email="research@example.test", max_retries=0, max_operation_requests=1,
        )

        def search(issuer):
            with sec.open_sec_filing_service(container.settings, bounded) as service:
                parallel.wait(timeout=10)
                page = service.list_filings(SecFilingQuery(cik=issuer))
            assert page.status == "incomplete" and page.incomplete_reason == "request_budget"
            assert [r.accession_number for r in page.items] == [f"{issuer}-26-000001"]
            assert page.continuation_cursor
            query = SecFilingQuery(cik=issuer, continuation_cursor=page.continuation_cursor)
            with sec.open_sec_filing_service(container.settings, bounded) as resumed:
                last = resumed.list_filings(query)
                assert last.status == "complete" and resumed.list_filings(query) == last
                assert [r.accession_number for r in last.items] == [f"{issuer}-25-000001"]

        with (
            patch.object(sec, "_ADMISSION_KEY", "probe:sec:parallel"),
            patch.object(sec, "HTTPSConnection", side_effect=AssertionError("unexpected HTTPS")),
            patch.object(sec.SecHttpClient, "_request", side_effect=metadata) as transport,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            started = time.monotonic()
            sec._require_admission(broker)
            list(pool.map(search, issuers))
            assert time.monotonic() - started >= 0.800
            assert sorted(c.args[1] for c in transport.call_args_list) == sorted(responses)
        print("SEC parallel search, shared admission and continuation replay verified.", flush=True)

        # Exercise the actual pool, HTTP parser and cache without any SEC traffic.
        with patch.object(sec, "HTTPSConnection") as https:
            with sec.open_sec_client(container.settings, sec_settings) as reader:
                assert reader.company_tickers() == directory
                try:
                    reader.submissions("42")
                except sec.SecRateLimitedError:
                    pass
                else:
                    raise AssertionError("SEC cache miss bypassed shared backoff")
            https.assert_not_called()
            filings = {"cik": "0000000042", "filings": {"recent": {
                "accessionNumber": [], "form": [], "filingDate": [], "primaryDocument": [],
            }}}
            sock = Mock()
            sock.makefile.return_value = BytesIO(
                b"HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\n\\r\\n"
                + json.dumps(filings).encode()
            )
            response = HTTPResponse(sock)
            response.begin()
            https.return_value.getresponse.return_value = response
            # Keep the existing cooldown intact while testing a fresh admission key.
            with patch.object(sec, "_ADMISSION_KEY", "probe:sec:request-slot"):
                with sec.open_sec_client(container.settings, sec_settings) as reader:
                    assert reader.submissions("42") == parse_submissions(filings, "42")
                with sec.open_sec_client(container.settings, sec_settings) as reader:
                    assert reader.submissions("0000000042") == parse_submissions(filings, "42")
            https.assert_called_once()
            assert RedisIssuerCache(broker).read("0000000042")[1] is not None
            print("SEC Redis admission, cooldown and cross-client cache verified.", flush=True)

        # No provider traffic. Exercise the same Lua against real Redis, including
        # empty history, independent expiration, concurrent writes and slot pressure.
        cache = RedisIssuerCache(broker, "probe:sec:issuer")
        cik = issuers[0]
        base = parse_submissions(json.loads(responses[f"/submissions/CIK{cik}.json"]), cik)
        files = tuple(base.history_files[0].model_copy(update={"number": n})
                      for n in range(73, 0, -1))
        issuer = SecIssuerSubmissions(cik, base.recent, files)
        gen = cache.publish(issuer, None)
        assert gen and cache.publish(issuer, None) is None
        slot = cache.keys[0]
        def ttl(field):
            return broker.execute_command("HTTL", slot, "FIELDS", 1, field)[0]
        assert 0 < ttl("recent") <= 900
        batches = [SecHistoryBatch(file, ()) for file in files]
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(lambda b: cache.publish(b, gen), batches)) == [gen] * 73
        assert all(cache.read(cik, b.file, gen)[1] == b for b in batches)
        keep = history_field(files[-1])
        assert 900 < ttl(keep) <= 86400
        assert broker.execute_command("HEXPIRE", slot, 1234, "FIELDS", 1, keep) == [1]
        assert broker.execute_command("HEXPIRE", slot, 0, "FIELDS", 1, "recent") == [2]
        assert cache.read(cik) == (gen, None)
        assert cache.read(cik, files[-1], gen)[1] is None
        assert cache.publish(batches[-1], gen) is None
        new_file = files[0].model_copy(update={"filing_count": 2})
        refreshed = SecIssuerSubmissions(cik, base.recent, (new_file, *files[2:]))
        current = cache.publish(refreshed, gen)
        assert current and current != gen
        assert cache.publish(issuer, gen) is None
        assert cache.publish(batches[0], gen) is None
        assert cache.publish(batches[0], current) is None
        assert not broker.hexists(slot, history_field(files[0]))
        assert not broker.hexists(slot, history_field(files[1]))
        assert cache.read(cik, files[-1], current)[1] == batches[-1]
        assert 0 < ttl(keep) <= 1234
        # Force an aggregate overflow even though the new field fits alone.
        with patch("investment_research.infrastructure.sec_issuer_cache.ISSUER_BYTES",
                   len(encode_metadata(refreshed)) + len(broker.hget(slot, "manifest")) +
                   sum(len(encode_metadata(b)) for b in batches[2:])):
            assert cache.publish(SecHistoryBatch(new_file, ()), current) is None
            assert cache.read(cik)[1] == refreshed
            assert cache.read(cik, files[-1], current)[1] == batches[-1]
        for n in range(100, 115):
            assert cache.publish(SecIssuerSubmissions(str(n).zfill(10), (), ()), None)
        assert cache.read(cik)[1] == refreshed
        assert cache.publish(SecIssuerSubmissions("0000000115", (), ()), None)
        assert cache.read("0000000100")[1] is None
        assert cache.read(cik)[1] == refreshed
        assert cache.read("0000000115")[1] is not None
        print("SEC issuer cache, atomic refresh, history TTL and LRU verified.", flush=True)

        def lose_one_message():
            # Only this paused, disposable project's explicit processing queue is touched.
            assert broker.llen(PROCESSING_QUEUE_NAME) == 1, "expected one isolated queued job"
            assert broker.lpop(PROCESSING_QUEUE_NAME) is not None
            assert broker.llen(PROCESSING_QUEUE_NAME) == 0

        uncertain = DrainOutboxService(
            factory, UncertainPublisher(), jitter=lambda low, high: 0,
        ).drain(context)
        assert uncertain.claimed == 1 and uncertain.published == 0
        assert uncertain.stop_reason is DrainStopReason.BROKER_UNAVAILABLE
        run, events = snapshot()
        assert run == initial_run and events[0].state is OutboxState.RETRY_WAIT
        assert events[0].attempt_count == 1 and events[0].published_at is None
        lose_one_message()

        repair = RepairOutboxService(factory, publisher, maximum_attempts)
        retried = repair.repair(context)
        assert retried.delivery.claimed == retried.delivery.published == 1, (
            "Outbox retry recovery failed: "
            f"scanned={retried.delivery.scanned}, claimed={retried.delivery.claimed}, "
            f"published={retried.delivery.published}, "
            f"rejected_receipts={retried.delivery.rejected_receipts}, "
            f"stop_reason={retried.delivery.stop_reason.value}"
        )
        run, events = snapshot()
        assert run == initial_run and len(events) == 1
        assert events[0].state is OutboxState.PUBLISHED and events[0].attempt_count == 2
        published = events[0]
        lose_one_message()

        premature = repair.repair(context)
        assert premature.unstarted.prepared == premature.delivery.published == 0
        assert snapshot() == (initial_run, (published,))

        # Advance only this probe's injected UTC clock, not database rows, production grace,
        # the system clock, or the monotonic broker deadline. No seven-minute sleep is needed.
        repair_time = datetime.now(UTC) + timedelta(seconds=OUTBOX_UNSTARTED_GRACE_SECONDS + 1)
        recovery = RepairOutboxService(
            factory, publisher, maximum_attempts, clock=lambda: repair_time,
        )
        recovered = recovery.repair(context)
        assert recovered.unstarted.prepared == recovered.delivery.published == 1
        assert recovered.used_targets == 2
        run, events = snapshot()
        assert run == initial_run and len(events) == 2 and events[0] == published
        assert events[1].generation == 1 and events[1].state is OutboxState.PUBLISHED
        assert events[1].attempt_count == 1
        repeated = recovery.repair(context)
        assert repeated.used_targets == repeated.delivery.published == 0
        assert snapshot() == (initial_run, events)
        assert broker.llen(PROCESSING_QUEUE_NAME) == 1
    print("Lost publications before and after receipt recovered with retained history.", flush=True)
    invalid_publisher = BoundedCeleryOutboxPublisher(QueueSettings(
        runtime_location="container",
        redis_url=SecretStr("redis://:synthetic-invalid-probe@redis:6379/0"),
    ))
    try:
        invalid_publisher.is_ready(timeout_seconds=OUTBOX_BROKER_OPERATION_SECONDS)
    except OutboxPublicationInvalidError:
        pass
    else:
        raise AssertionError("broker authentication failure was not classified safely")
finally:
    container.close()
"""

KILL_POOL_WORKER_CODE = """\
import os
import signal

from investment_research.worker import app

try:
    responses = app.control.inspect(timeout=5).stats()
finally:
    app.close()
if not responses or len(responses) != 1:
    raise SystemExit("expected exactly one Celery worker response")
worker_stats = next(iter(responses.values()))
pool_stats = worker_stats.get("pool")
pool_workers = None if not isinstance(pool_stats, dict) else pool_stats.get("processes")
if not isinstance(pool_workers, list) or len(pool_workers) != 1:
    raise SystemExit("expected exactly one Celery pool worker")
os.kill(int(pool_workers[0]), signal.SIGKILL)
"""

PURGE_PROBE_CODE = """\
from sqlalchemy import select

from investment_research.bootstrap import build_api_container
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.queue.celery import CeleryDocumentPurgeDispatcher
from investment_research.modules.documents.deletion import RequestDocumentDeletionService
from investment_research.modules.documents.deletion_contracts import (
    DeleteDocumentsCommand,
    DocumentPurgeJobV1,
)
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.settings import load_api_settings

container = build_api_container(load_api_settings(env_file=None))
try:
    context = container.identity_context_provider.resolve()
    with container.session_factory() as session:
        document_id = session.scalars(select(DocumentRow.id).where(
            DocumentRow.workspace_id == context.workspace_id
        )).one()
    service = RequestDocumentDeletionService(
        create_document_deletion_unit_of_work_factory(container.session_factory)
    )
    service.request(context, DeleteDocumentsCommand(document_ids=(document_id,)))
    job = DocumentPurgeJobV1.create(workspace_id=context.workspace_id, document_id=document_id)
    dispatcher = CeleryDocumentPurgeDispatcher(container.queue_application)
    dispatcher.dispatch(job)
    dispatcher.dispatch(job)
finally:
    container.close()
"""

SCHEDULER_PROBE_CODE = """\
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from investment_research.infrastructure.logging import configure_logging
from investment_research.infrastructure.queue.scheduler import (
    OutboxRepairScheduler, REPAIR_SCHEDULE_NAME, create_scheduler_application,
)
from investment_research.settings import load_scheduler_settings

output = StringIO()
configure_logging(process_name="scheduler-verification", level="INFO", stream=output)
with create_scheduler_application(load_scheduler_settings()) as application:
    with TemporaryDirectory(prefix="outbox-schedule-probe-") as directory:
        scheduler = OutboxRepairScheduler(
            app=application, schedule_filename=str(Path(directory) / "schedule"),
        )
        try:
            # Only disposable Beat state is made due; canonical rows and system clocks stay intact.
            scheduler.schedule[REPAIR_SCHEDULE_NAME].last_run_at -= timedelta(seconds=31)
            assert scheduler.tick() == 0
            assert output.getvalue().count('"event":"delivery.repair_tick.published"') == 1
            assert scheduler.tick() > 0
            assert output.getvalue().count('"event":"delivery.repair_tick.published"') == 1
        finally:
            scheduler.close()
print("One due Beat step published a bounded repair tick without immediate repetition.", flush=True)
"""

REPAIR_TICK_PROBE_CODE = """\
import sys

from investment_research.infrastructure.queue.celery import (
    PROCESSING_QUEUE_NAME, REPAIR_OUTBOX_TASK_NAME,
)
from investment_research.modules.delivery.contracts import OutboxRepairTickV1
from investment_research.worker import app

try:
    app.send_task(
        REPAIR_OUTBOX_TASK_NAME,
        kwargs={"payload": OutboxRepairTickV1.create().model_dump(mode="json")},
        task_id=sys.argv[1], queue=PROCESSING_QUEUE_NAME,
        serializer="json", ignore_result=True, retry=False,
    )
finally:
    app.close()
"""


class QueueRecoveryVerificationError(RuntimeError):
    """Report a failed recovery invariant without exposing credentials."""


def find_docker_executable() -> str | None:
    """Return the Docker executable path when it is available."""

    return shutil.which("docker")


def generate_disposable_credential() -> str:
    """Return a random credential used only by one isolated Compose project."""

    return secrets.token_hex(24)


def find_available_loopback_port() -> int:
    """Reserve and release one currently available local TCP port."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def run_command(
    label: str,
    command: Sequence[str],
    *,
    environment: Mapping[str, str],
    working_directory: Path = REPOSITORY_ROOT,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    """Run one visible command without rendering its environment values."""

    print(f"\n==> {label}", flush=True)
    print(f"$ {shlex.join(command)}", flush=True)
    return subprocess.run(
        command,
        cwd=working_directory,
        env=environment,
        check=check,
    )


def compose_container_id(
    compose_command: Sequence[str],
    service: str,
    *,
    environment: Mapping[str, str],
) -> str:
    """Resolve exactly one running container for a Compose service."""

    result = subprocess.run(
        [*compose_command, "ps", "--quiet", service],
        cwd=REPOSITORY_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    container_id = result.stdout.strip()
    if not container_id or "\n" in container_id:
        raise QueueRecoveryVerificationError(f"expected one running {service} container")
    return container_id


def create_verification_engine(*, password: str, port: int) -> Engine:
    """Create a host-side engine for observing the disposable canonical state."""

    return create_engine(
        URL.create(
            "postgresql+psycopg",
            username=POSTGRES_USER,
            password=password,
            host="127.0.0.1",
            port=port,
            database=POSTGRES_DATABASE,
        ),
        pool_pre_ping=True,
    )


def find_processing_run_id(engine: Engine) -> UUID:
    """Return the single captured run created by the recovery probe."""

    with Session(engine) as session:
        identifiers = tuple(
            session.scalars(
                select(ProcessingRunRow.id).where(
                    ProcessingRunRow.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID
                )
            )
        )
    if len(identifiers) != 1:
        raise QueueRecoveryVerificationError("expected exactly one captured processing run")
    return identifiers[0]


def wait_for_processing_state(
    engine: Engine,
    processing_run_id: UUID,
    expected_state: ProcessingState,
) -> None:
    """Wait until PostgreSQL exposes one expected processing state."""

    deadline = time.monotonic() + STATE_TIMEOUT_SECONDS
    last_state: ProcessingState | None = None
    last_attempt_count: int | None = None
    last_lease_expires_at: datetime | None = None
    while time.monotonic() < deadline:
        with Session(engine) as session:
            snapshot = session.execute(
                select(
                    ProcessingRunRow.state,
                    ProcessingRunRow.attempt_count,
                    ProcessingRunRow.lease_expires_at,
                ).where(
                    ProcessingRunRow.id == processing_run_id,
                    ProcessingRunRow.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID,
                )
            ).one_or_none()
        if snapshot is not None:
            last_state, last_attempt_count, last_lease_expires_at = snapshot
        if last_state is expected_state:
            return
        if last_state is ProcessingState.FAILED:
            raise QueueRecoveryVerificationError(
                "processing entered FAILED before the expected recovery state"
            )
        time.sleep(POLL_INTERVAL_SECONDS)
    lease_is_expired = last_lease_expires_at is not None and last_lease_expires_at <= datetime.now(
        UTC
    )
    raise QueueRecoveryVerificationError(
        "processing did not reach "
        f"{expected_state.value} before timeout; "
        f"last_state={getattr(last_state, 'value', None)}, "
        f"attempt_count={last_attempt_count}, "
        f"lease_expired={lease_is_expired}"
    )


def shorten_active_lease(engine: Engine, processing_run_id: UUID) -> None:
    """Compress only the disposable test lease so recovery remains a short gate."""

    retry_at = datetime.now(UTC) + timedelta(seconds=RECOVERY_LEASE_SECONDS)
    with Session(engine) as session, session.begin():
        updated_id = session.scalar(
            update(ProcessingRunRow)
            .where(
                ProcessingRunRow.id == processing_run_id,
                ProcessingRunRow.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID,
                ProcessingRunRow.state == ProcessingState.PARSING,
            )
            .values(lease_expires_at=retry_at)
            .returning(ProcessingRunRow.id)
        )
        if updated_id != processing_run_id:
            raise QueueRecoveryVerificationError("active processing lease could not be shortened")


def verify_single_recovered_output(engine: Engine, processing_run_id: UUID) -> None:
    """Require one reclaimed attempt and one canonical fixture output."""

    with Session(engine) as session:
        run = session.get(ProcessingRunRow, processing_run_id)
        block_count = session.scalar(
            select(func.count())
            .select_from(StructureBlockRow)
            .where(StructureBlockRow.processing_run_id == processing_run_id)
        )
        chunk_set_count = session.scalar(
            select(func.count())
            .select_from(ChunkSetRow)
            .where(ChunkSetRow.processing_run_id == processing_run_id)
        )
        chunk_count = session.scalar(
            select(func.count())
            .select_from(ChunkRow)
            .where(ChunkRow.processing_run_id == processing_run_id)
        )
    if run is None or run.state is not ProcessingState.LEXICAL_READY:
        raise QueueRecoveryVerificationError("recovered processing run is not lexical-ready")
    if run.attempt_count != 2:
        raise QueueRecoveryVerificationError("worker loss did not produce exactly one reclaim")
    if (block_count, chunk_set_count, chunk_count) != (4, 1, 4):
        raise QueueRecoveryVerificationError(
            "recovery did not produce one canonical fixture output"
        )


def find_document_id(engine: Engine, processing_run_id: UUID) -> UUID:
    """Resolve the exact synthetic source before any irreversible test cleanup."""

    with Session(engine) as session:
        document_id = session.scalar(
            select(DocumentVersionRow.document_id)
            .join(ProcessingRunRow, ProcessingRunRow.document_version_id == DocumentVersionRow.id)
            .where(
                DocumentVersionRow.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID,
                ProcessingRunRow.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID,
                ProcessingRunRow.id == processing_run_id,
            )
        )
    if document_id is None:
        raise QueueRecoveryVerificationError("synthetic purge target is unavailable")
    return document_id


def wait_for_document_purge(engine: Engine, document_id: UUID) -> None:
    """Require completed canonical cleanup after real worker/S3 execution."""

    deadline = time.monotonic() + STATE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        with Session(engine) as session:
            receipt = session.get(
                DocumentDeletionRow, (LOCAL_DEVELOPMENT_WORKSPACE_ID, document_id)
            )
            if receipt is not None and receipt.state is DocumentDeletionState.COMPLETED:
                for model in (
                    DocumentRow,
                    DocumentVersionRow,
                    OriginalArtifactRow,
                    ProcessingRunRow,
                    StructureBlockRow,
                    ChunkSetRow,
                    ChunkRow,
                ):
                    remaining = session.scalar(
                        select(func.count())
                        .select_from(model)
                        .where(model.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID)
                    )
                    if remaining != 0:
                        raise QueueRecoveryVerificationError(
                            "completed purge retained canonical source data"
                        )
                return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise QueueRecoveryVerificationError("document purge did not complete before timeout")


def verify_purge_recovery(engine: Engine, document_id: UUID) -> None:
    """One abandoned start and one successful worker, with only one repair publication."""
    with Session(engine) as session:
        attempts = session.get(
            DocumentPurgeAttemptsRow, (LOCAL_DEVELOPMENT_WORKSPACE_ID, document_id)
        )
        events = session.scalars(
            select(OutboxEventRow).where(
                OutboxEventRow.workspace_id == LOCAL_DEVELOPMENT_WORKSPACE_ID,
                OutboxEventRow.kind == OutboxKind.PURGE_DOCUMENT,
                OutboxEventRow.target_id == document_id,
            )
        ).all()
        if (
            attempts is None
            or attempts.attempt_count != 2
            or attempts.manual_retry_pending
            or len(events) != 1
            or events[0].state is not OutboxState.CANCELLED
            or events[0].attempt_count != 1
            or events[0].lease_id is not None
        ):
            raise QueueRecoveryVerificationError("unexpected purge recovery accounting")


def wait_for_repair_tick(
    compose_command: Sequence[str], task_id: str, *, environment: Mapping[str, str]
) -> None:
    """Observe this explicit test tick only; logs are not canonical business-job state."""

    deadline = time.monotonic() + STATE_TIMEOUT_SECONDS
    marker = f"{REPAIR_OUTBOX_TASK_NAME}[{task_id}] succeeded"
    while time.monotonic() < deadline:
        result = subprocess.run(
            [*compose_command, "logs", "--no-color", "--tail", "100", "worker"],
            cwd=REPOSITORY_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        if marker in result.stdout + result.stderr:
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise QueueRecoveryVerificationError("explicit repair tick did not complete before timeout")


def verify_queue_recovery() -> int:
    """Run and always remove one isolated worker-loss recovery environment."""

    if find_docker_executable() is None:
        print("Docker is required for queue recovery verification.", file=sys.stderr)
        return 127
    if not all(
        path.is_file()
        for path in (
            FIXTURE_PDF,
            EXPIRED_EXECUTION_PROBE,
            COMPOSE_M1_FILE,
            COMPOSE_API_LOCAL_FILE,
            SEC_IMPORT_PROBE,
        )
    ):
        print("A required fixture, probe, or Compose override is unavailable.", file=sys.stderr)
        return 2

    run_id = uuid4().hex[:8]
    project_name = f"investment-research-queue-check-{run_id}"
    postgres_port = find_available_loopback_port()
    api_port = find_available_loopback_port()
    secret_values = {name: generate_disposable_credential() for name in COMPOSE_SECRET_FILES}
    postgres_password = secret_values["POSTGRES_PASSWORD"]
    compose_command = [
        "docker",
        "compose",
        "--project-name",
        project_name,
        "--file",
        str(COMPOSE_FILE),
        "--file",
        str(COMPOSE_TEST_FILE),
    ]
    http_compose_command = [
        *compose_command,
        "--file",
        str(COMPOSE_M1_FILE),
        "--file",
        str(COMPOSE_API_LOCAL_FILE),
    ]
    python_command = [sys.executable, "-m"]
    parser_container_id: str | None = None
    parser_is_paused = False
    worker_container_id: str | None = None
    worker_is_paused = False
    engine: Engine | None = None
    exit_code = 0

    with disposable_compose_secret_environment(secret_values) as secret_sources:
        compose_environment = os.environ.copy() | secret_sources
        compose_environment.update(
            {
                "COMPOSE_DISABLE_ENV_FILE": "1",
                "POSTGRES_DB": POSTGRES_DATABASE,
                "POSTGRES_USER": POSTGRES_USER,
                "POSTGRES_PORT": str(postgres_port),
                "INVESTMENT_RESEARCH_API_PORT": str(api_port),
                "INVESTMENT_RESEARCH_S3_BUCKET": f"queue-recovery-{run_id}",
                "INVESTMENT_RESEARCH_S3_REGION_NAME": "us-east-1",
            }
        )
        migration_environment = os.environ.copy()
        migration_environment.update(
            {
                "INVESTMENT_RESEARCH_ENVIRONMENT": "test",
                "INVESTMENT_RESEARCH_DATABASE_URL": (
                    f"postgresql+psycopg://{POSTGRES_USER}:{postgres_password}"
                    f"@127.0.0.1:{postgres_port}/{POSTGRES_DATABASE}"
                ),
                "INVESTMENT_RESEARCH_REDIS_URL": "redis://:unused@127.0.0.1:1/0",
            }
        )

        try:
            run_command(
                "Build and start isolated processing runtime",
                [*compose_command, "up", "--build", "--detach", "--wait", "worker"],
                environment=compose_environment,
            )
            run_command(
                "Migrate isolated PostgreSQL database",
                [*python_command, "alembic", "-c", "alembic.ini", "upgrade", "head"],
                environment=migration_environment,
                working_directory=BACKEND_ROOT,
            )
            run_command(
                "Seed isolated PostgreSQL workspaces",
                [*python_command, "scripts.seed_m0_0"],
                environment=migration_environment,
                working_directory=BACKEND_ROOT,
            )
            engine = create_verification_engine(password=postgres_password, port=postgres_port)
            parser_container_id = compose_container_id(
                compose_command,
                "parser",
                environment=compose_environment,
            )
            run_command(
                "Pause parser before publishing the recovery probe",
                ["docker", "pause", parser_container_id],
                environment=compose_environment,
            )
            parser_is_paused = True
            worker_container_id = compose_container_id(
                compose_command,
                "worker",
                environment=compose_environment,
            )
            run_command(
                "Pause isolated worker before removing test publications",
                ["docker", "pause", worker_container_id],
                environment=compose_environment,
            )
            worker_is_paused = True
            run_command(
                "Stop isolated Redis before fixture capture",
                [*compose_command, "stop", "redis"],
                environment=compose_environment,
            )
            probe_command = [
                *compose_command,
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "/app/.venv/bin/python",
                "--volume",
                f"{FIXTURE_PDF}:/verification-fixture.pdf:ro",
                "--volume",
                f"{REPOSITORY_ROOT / 'config' / 'rag.toml'}:/config/rag.toml:ro",
                "--env",
                "INVESTMENT_RESEARCH_API_HOST=0.0.0.0",
                "worker",
                "-c",
                CAPTURE_PROBE_CODE,
            ]
            run_command(
                "Capture fixture while isolated Redis is stopped",
                [*probe_command, "capture-outage"],
                environment=compose_environment,
            )
            run_command(
                "Restart isolated Redis before outbox recovery",
                [*compose_command, "start", "redis"],
                environment=compose_environment,
            )
            wait_for_service_health(
                compose_command, service="redis", environment=compose_environment
            )
            run_command(
                "Recover retained fixture and lost outbox publications",
                [*probe_command, "recover-loss"],
                environment=compose_environment,
            )
            run_command(
                "Resume isolated worker after outbox recovery probes",
                ["docker", "unpause", worker_container_id],
                environment=compose_environment,
            )
            worker_is_paused = False
            processing_run_id = find_processing_run_id(engine)
            wait_for_processing_state(engine, processing_run_id, ProcessingState.PARSING)
            shorten_active_lease(engine, processing_run_id)

            worker_loss = run_command(
                "Kill the active Celery pool worker after its canonical claim",
                [
                    "docker",
                    "exec",
                    worker_container_id,
                    "/app/.venv/bin/python",
                    "-c",
                    KILL_POOL_WORKER_CODE,
                ],
                environment=compose_environment,
                check=False,
            )
            if worker_loss.returncode not in {0, 137}:
                raise QueueRecoveryVerificationError(
                    "Celery pool worker could not be terminated for recovery verification"
                )
            run_command(
                "Resume parser for the reclaimed delivery",
                ["docker", "unpause", parser_container_id],
                environment=compose_environment,
            )
            parser_is_paused = False

            wait_for_processing_state(engine, processing_run_id, ProcessingState.LEXICAL_READY)
            verify_single_recovered_output(engine, processing_run_id)
            print("Queue recovery produced one canonical lexical output.", flush=True)
            document_id = find_document_id(engine, processing_run_id)
            run_command(
                "Publish permanent deletion for the isolated synthetic document",
                [
                    *compose_command,
                    "run",
                    "--rm",
                    "--no-deps",
                    "--entrypoint",
                    "/app/.venv/bin/python",
                    "--volume",
                    f"{REPOSITORY_ROOT / 'config' / 'rag.toml'}:/config/rag.toml:ro",
                    "--env",
                    "INVESTMENT_RESEARCH_API_HOST=0.0.0.0",
                    "worker",
                    "-c",
                    PURGE_PROBE_CODE,
                ],
                environment=compose_environment,
            )
            wait_for_document_purge(engine, document_id)
            print("Queue purge completed canonical and original cleanup.", flush=True)
            run_command(
                "Pause worker before expired-execution fixture",
                ["docker", "pause", worker_container_id],
                environment=compose_environment,
            )
            worker_is_paused = True
            run_command(
                "Verify live-fence rejection and expired-execution repair",
                [
                    *compose_command,
                    "run",
                    "--rm",
                    "--no-deps",
                    "--entrypoint",
                    "/app/.venv/bin/python",
                    "--volume",
                    f"{FIXTURE_PDF}:/verification-fixture.pdf:ro",
                    "--volume",
                    f"{REPOSITORY_ROOT / 'config' / 'rag.toml'}:/config/rag.toml:ro",
                    "--volume",
                    f"{EXPIRED_EXECUTION_PROBE}:/verification-expired-execution.py:ro",
                    "--env",
                    "INVESTMENT_RESEARCH_API_HOST=0.0.0.0",
                    "--env",
                    "INVESTMENT_RESEARCH_QUEUE_RECOVERY_VERIFICATION=1",
                    "worker",
                    "/verification-expired-execution.py",
                ],
                environment=compose_environment,
            )
            run_command(
                "Resume worker for repaired expired execution",
                ["docker", "unpause", worker_container_id],
                environment=compose_environment,
            )
            worker_is_paused = False
            expired_run_id = find_processing_run_id(engine)
            wait_for_processing_state(engine, expired_run_id, ProcessingState.LEXICAL_READY)
            verify_single_recovered_output(engine, expired_run_id)
            print("Expired-execution repair produced one canonical lexical output.", flush=True)
            expired_document_id = find_document_id(engine, expired_run_id)
            run_command(
                "Purge the isolated expired-execution fixture",
                [
                    *compose_command,
                    "run",
                    "--rm",
                    "--no-deps",
                    "--entrypoint",
                    "/app/.venv/bin/python",
                    "--volume",
                    f"{REPOSITORY_ROOT / 'config' / 'rag.toml'}:/config/rag.toml:ro",
                    "--env",
                    "INVESTMENT_RESEARCH_API_HOST=0.0.0.0",
                    "--volume",
                    f"{EXPIRED_EXECUTION_PROBE}:/verification-expired-execution.py:ro",
                    "--env",
                    "INVESTMENT_RESEARCH_QUEUE_RECOVERY_VERIFICATION=1",
                    "worker",
                    "/verification-expired-execution.py",
                    str(expired_document_id),
                ],
                environment=compose_environment,
            )
            wait_for_document_purge(engine, expired_document_id)
            verify_purge_recovery(engine, expired_document_id)
            repair_task_id = f"outbox-repair-probe:{run_id}"
            run_command(
                "Publish one explicit repair tick after synthetic cleanup",
                [
                    "docker",
                    "exec",
                    worker_container_id,
                    "/app/.venv/bin/python",
                    "-c",
                    REPAIR_TICK_PROBE_CODE,
                    repair_task_id,
                ],
                environment=compose_environment,
            )
            wait_for_repair_tick(compose_command, repair_task_id, environment=compose_environment)
            wait_for_document_purge(engine, expired_document_id)
            print(
                "The registered worker executed one explicit content-free repair tick.", flush=True
            )
            run_command(
                "Verify one due scheduler step through the bounded broker sender",
                [
                    "docker",
                    "exec",
                    worker_container_id,
                    "/app/.venv/bin/python",
                    "-c",
                    SCHEDULER_PROBE_CODE,
                ],
                environment=compose_environment,
            )
            run_command(
                "Run one manual repair pass after synthetic cleanup",
                [
                    "docker",
                    "exec",
                    worker_container_id,
                    "/app/.venv/bin/python",
                    "-m",
                    "investment_research.repair_outbox",
                ],
                environment=compose_environment,
            )
            wait_for_document_purge(engine, document_id)
            wait_for_document_purge(engine, expired_document_id)
            # The inherited M0 parser deliberately accepts PDF only. Switch both processes
            # to the existing credential-free M1 PDF/text profile after its fixtures are purged.
            run_command(
                "Start isolated M1 API and worker with default repair scheduler",
                [*http_compose_command, "up", "--build", "--detach", "--wait", "api", "worker"],
                environment=compose_environment,
            )
            verify_periodic_scheduler(
                http_compose_command, project_name=project_name, environment=compose_environment
            )
            wait_for_document_purge(engine, document_id)
            wait_for_document_purge(engine, expired_document_id)
            verify_http_capture_recovery(
                http_compose_command,
                project_name=project_name,
                environment=compose_environment,
                engine=engine,
                api_port=api_port,
                fixture_pdf=FIXTURE_PDF,
            )
            # Only the disposable SEC-enabled consumer may receive these tasks.
            run_command(
                "Stop isolated default consumers before SEC verification",
                [*http_compose_command, "stop", "scheduler", "worker"],
                environment=compose_environment,
            )
            run_command(
                "Verify offline SEC import and permanent deletion",
                [
                    *http_compose_command,
                    "run",
                    "--rm",
                    "--no-deps",
                    "--entrypoint",
                    "/app/.venv/bin/python",
                    "--volume",
                    f"{SEC_IMPORT_PROBE}:/verification-sec-import.py:ro",
                    "--volume",
                    f"{FIXTURE_PDF}:/verification-fixture.pdf:ro",
                    "--volume",
                    f"{REPOSITORY_ROOT / 'config' / 'rag.toml'}:/config/rag.toml:ro",
                    "--env",
                    "INVESTMENT_RESEARCH_API_HOST=0.0.0.0",
                    "--env",
                    "INVESTMENT_RESEARCH_QUEUE_RECOVERY_VERIFICATION=1",
                    "worker",
                    "/verification-sec-import.py",
                ],
                environment=compose_environment,
            )
        except (
            ComposeHealthVerificationError,
            QueueRecoveryVerificationError,
            SchedulerVerificationError,
            HttpRecoveryVerificationError,
            subprocess.CalledProcessError,
        ) as error:
            if isinstance(
                error,
                (
                    ComposeHealthVerificationError,
                    QueueRecoveryVerificationError,
                    SchedulerVerificationError,
                    HttpRecoveryVerificationError,
                ),
            ):
                print(f"Queue recovery verification failed: {error}", file=sys.stderr)
                exit_code = 1
            else:
                exit_code = error.returncode or 1
            run_command(
                "Show isolated worker logs after verification failure",
                [*compose_command, "logs", "--no-color", "--tail", "200", "worker"],
                environment=compose_environment,
                check=False,
            )
        finally:
            if worker_is_paused and worker_container_id is not None:
                unpause_worker = run_command(
                    "Resume isolated worker before cleanup",
                    ["docker", "unpause", worker_container_id],
                    environment=compose_environment,
                    check=False,
                )
                if unpause_worker.returncode != 0 and exit_code == 0:
                    exit_code = unpause_worker.returncode
            if parser_is_paused and parser_container_id is not None:
                unpause = run_command(
                    "Resume parser before cleanup",
                    ["docker", "unpause", parser_container_id],
                    environment=compose_environment,
                    check=False,
                )
                if unpause.returncode != 0 and exit_code == 0:
                    exit_code = unpause.returncode
            if engine is not None:
                engine.dispose()
            cleanup = run_command(
                "Remove isolated queue-recovery project and its volumes",
                [
                    *http_compose_command,
                    "down",
                    "--volumes",
                    "--remove-orphans",
                ],
                environment=compose_environment,
                check=False,
            )
            if cleanup.returncode != 0 and exit_code == 0:
                exit_code = cleanup.returncode

    return exit_code


def main() -> int:
    """Run the queue recovery verification command."""

    return verify_queue_recovery()


if __name__ == "__main__":
    raise SystemExit(main())
