"""Offline SEC journey for the disposable M1 queue verifier only."""

import json
import os
import signal
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPResponse
from io import BytesIO
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from celery.contrib.testing.worker import start_worker  # type: ignore[import-untyped]
from sqlalchemy import select
from uvicorn import Config, Server

from investment_research.bootstrap import ApiContainer
from investment_research.infrastructure import sec
from investment_research.main import create_app
from investment_research.modules.documents.persistence import DocumentRow, OriginalArtifactRow
from investment_research.modules.documents.ports import ObjectNotFoundError
from investment_research.modules.processing.persistence import ChunkRow, ProcessingRunRow
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecHtmlExtractionRow,
    SecImportJobRow,
    SecSourceIssuerRow,
)
from investment_research.settings import (
    ApiSettings,
    SecClientSettings,
    SecRuntimeSettings,
    load_api_settings,
    load_worker_settings,
)

CIK = "0000098765"
ACCESSION = "0000098765-26-000001"
ROOT = f"/Archives/edgar/data/{int(CIK)}/{ACCESSION.replace('-', '')}/"
INDEX = ROOT + ACCESSION + "-index.htm"
PDF = ROOT + "letter.pdf"
HTML = ROOT + "report.htm"
SUBMISSIONS = f"/submissions/CIK{CIK}.json"
REFERENCE = {"cik": CIK, "filing_date": "2026-03-01", "accession_number": ACCESSION}
PRIMARY = {**REFERENCE, "filename": "report.htm", "sequence": 1, "document_type": "6-K"}
EXHIBIT = {**REFERENCE, "filename": "letter.pdf", "sequence": 2, "document_type": "EX-99.2"}
IMPORTS = "/api/v1/sec/imports"
CLIENT = SecClientSettings(contact_email="research@example.test", max_retries=1)
GOOD = (
    b"<html><body><p>Revenue &amp; profit</p><p hidden>omitted</p>"
    b"<table><tr><td>12%</td></tr></table></body></html>"
)
REVIEW = b'<html><body><p style="transform:rotate(30deg)">Check me</p></body></html>'
MIXED = (
    ("release.htm", "EX-99.1", GOOD),
    ("review.htm", "EX-99.3", REVIEW),
)


class OfflineEdgar:
    """Replace only the HTTPS connection. Unknown hosts and paths fail closed."""

    def __init__(self, pdf: bytes) -> None:
        self.pdf = pdf
        self.calls: Counter[str] = Counter()
        self.responses: list[HTTPResponse] = []
        self.closed = 0

    def connection(self, host: str, *, timeout: float) -> Mock:
        assert timeout > 0
        connection = Mock()

        def response() -> HTTPResponse:
            method, path = connection.request.call_args.args
            assert method == "GET"
            assert host == ("data.sec.gov" if path == SUBMISSIONS else "www.sec.gov")
            self.calls[path] += 1
            code, media, body = self._reply(path)
            raw = (
                f"HTTP/1.1 {code} Synthetic\r\nContent-Type: {media}\r\n"
                f"Content-Length: {len(body)}\r\n\r\n"
            ).encode() + body
            sock = Mock()
            sock.makefile.return_value = BytesIO(raw)
            result = HTTPResponse(sock)
            result.begin()
            self.responses.append(result)
            return result

        def close() -> None:
            self.closed += 1

        connection.getresponse.side_effect = response
        connection.close.side_effect = close
        return connection

    def _reply(self, path: str) -> tuple[int, str, bytes]:
        if path == SUBMISSIONS:
            recent = {
                "form": ["6-K"],
                "accessionNumber": [ACCESSION],
                "filingDate": [REFERENCE["filing_date"]],
                "primaryDocument": ["report.htm"],
            }
            return (
                200,
                "application/json",
                json.dumps({"cik": CIK, "filings": {"recent": recent}}).encode(),
            )
        if path == INDEX:
            header = (
                "<table class='tableFile' summary='Document Format Files'>"
                "<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>"
            )
            rows = "".join(
                f"<tr><td>{seq}</td><td>Test</td><td><a href='{ROOT}{name}'>"
                f"{name}</a></td><td>{kind}</td><td>{size}</td></tr>"
                for seq, name, kind, size in (
                    (1, "report.htm", "6-K", 17),
                    (2, "letter.pdf", "EX-99.2", len(self.pdf)),
                )
            )
            return 200, "text/html", (header + rows + "</table>").encode()
        if path == PDF:
            if self.calls[path] == 1:
                return 503, "text/plain", b"Unavailable"
            return 200, "application/pdf", self.pdf
        raise AssertionError("Unexpected SEC request")

    def verify_closed(self) -> None:
        assert self.closed == sum(self.calls.values()) == len(self.responses)
        assert all(response.closed for response in self.responses)


class MixedEdgar(OfflineEdgar):
    def _reply(self, path: str) -> tuple[int, str, bytes]:
        if path == ROOT + "appendix.pdf":
            return 200, "application/pdf", self.pdf
        for name, _, data in MIXED:
            if path == ROOT + name:
                return 200, "text/html", data
        status, media, body = super()._reply(path)
        if path == INDEX:
            rows = "".join(
                f"<tr><td>{seq}</td><td>Test</td><td><a href='{ROOT}{name}'>"
                f"{name}</a></td><td>{kind}</td><td>{len(data)}</td></tr>"
                for seq, (name, kind, data) in enumerate(
                    (*MIXED, ("appendix.pdf", "EX-99.4", self.pdf)), 3
                )
            )
            body = body.replace(b"</table>", rows.encode() + b"</table>")
        return status, media, body


class LocalApi:
    def __init__(self, port: int) -> None:
        self.port = port

    def request(
        self, path: str, payload: dict[str, Any] | None = None, expected: int = 200
    ) -> bytes:
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            if payload is None:
                connection.request("GET", path)
            else:
                connection.request(
                    "POST", path, json.dumps(payload), {"Content-Type": "application/json"}
                )
            with connection.getresponse() as response:
                if response.status != expected:
                    raise RuntimeError(f"Unexpected local response {response.status}")
                return response.read()
        finally:
            connection.close()

    def read(
        self, path: str, payload: dict[str, Any] | None = None, expected: int = 200
    ) -> dict[str, Any]:
        result = json.loads(self.request(path, payload, expected))
        assert isinstance(result, dict)
        return result

    def recent(self) -> dict[str, dict[str, Any]]:
        summaries = json.loads(self.request(IMPORTS))
        assert isinstance(summaries, list) and len(summaries) <= 20
        jobs = {entry["import_id"]: entry for entry in summaries}
        assert len(jobs) == len(summaries)
        for summary in summaries:
            assert set(summary) == {"import_id", "label", "counts", "status", "created_at"}
            if summary["label"] is not None:
                assert set(summary["label"]) == {
                    "cik",
                    "accession_number",
                    "filing_date",
                    "document_type",
                    "sequence",
                }
        return jobs

    def wait(self, path: str, field: str, expected: str) -> dict[str, Any]:
        deadline = monotonic() + 60
        while monotonic() < deadline:
            result = self.read(path)
            if result[field] == expected:
                return result
            sleep(0.25)
        raise TimeoutError(f"Missing SEC transition to {expected}")


@contextmanager
def local_api(settings: ApiSettings) -> Iterator[tuple[LocalApi, ApiContainer]]:
    app = create_app(settings)
    server = Server(
        Config(app, host="127.0.0.1", port=0, access_log=False, log_config=None, ws="none")
    )
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        until = monotonic() + 15
        while not server.started:
            if not thread.is_alive() or monotonic() >= until:
                raise RuntimeError("SEC verification API startup failed")
            sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield LocalApi(port), app.state.container
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        if thread.is_alive():
            raise RuntimeError("SEC verification API did not stop")


def verify(
    api: LocalApi, container: ApiContainer, edgar: OfflineEdgar, repair: Callable[[], None]
) -> None:
    context = container.identity_context_provider.resolve()
    scope = context.workspace_id
    documents = select(DocumentRow.id).where(DocumentRow.workspace_id == scope)
    with container.session_factory() as session:
        baseline = set(session.scalars(documents))
    print("SEC offline: confirming mixed selection and replay", flush=True)
    manifest = {"request_id": str(uuid4()), "selections": [PRIMARY, EXHIBIT]}
    limits = "/api/v1/sec/limits"
    assert api.read(limits)["availability"] == "worker_unavailable"
    api.request(IMPORTS, manifest, 503)
    repair()
    assert api.read(limits)["availability"] == "ready"
    first = api.read(IMPORTS, manifest, 202)
    assert api.read(IMPORTS, manifest, 202) == first
    assert not edgar.calls
    path = IMPORTS + "/" + first["import_id"]
    assert api.read(path)["counts"]["pending"] == 2
    assert api.recent()[first["import_id"]]["counts"]["pending"] == 2
    repair()
    result = api.wait(path, "status", "PARTIAL")
    html, captured = result["items"]
    summary = api.recent()[first["import_id"]]
    assert summary["status"] == "PARTIAL" and summary["counts"] == result["counts"]
    assert summary["label"] == html["label"] and captured["label"] is not None
    assert html["position"] == 0 and html["status"] == "FAILED"
    assert html["error"] == "UNSUPPORTED_FORMAT" and html["document_id"] is None
    assert captured["status"] == "CAPTURED" and captured["attempts"] == 1
    assert result["counts"]["captured"] == result["counts"]["failed"] == 1
    assert edgar.calls == {SUBMISSIONS: 1, INDEX: 1, PDF: 2}
    doc_id = UUID(captured["document_id"])
    version = UUID(captured["document_version_id"])
    original = f"/api/v1/documents/{doc_id}/versions/{version}/original"
    assert api.request(original) == edgar.pdf
    deadline = monotonic() + 60
    while api.read(path)["items"][1]["processing_state"] != "SEARCHABLE":
        if monotonic() >= deadline:
            raise TimeoutError("SEC PDF did not reach SEARCHABLE")
        sleep(0.25)
    print("SEC offline: verifying reuse and provenance", flush=True)
    duplicate = {"request_id": str(uuid4()), "selections": [EXHIBIT]}
    second = api.read(IMPORTS, duplicate, 202)
    repair()
    other = IMPORTS + "/" + second["import_id"]
    reused = api.wait(other, "status", "COMPLETED")["items"][0]
    assert reused["status"] == "ALREADY_PRESENT" and UUID(reused["document_version_id"]) == version
    assert edgar.calls == {SUBMISSIONS: 1, INDEX: 2, PDF: 2}
    edgar.verify_closed()
    with container.session_factory() as session:
        issuer = session.get(SecSourceIssuerRow, (scope, ACCESSION, "letter.pdf", CIK))
        assert issuer and issuer.form == "6-K" and issuer.document_version_id == version
        assert issuer.filing_date.isoformat() == REFERENCE["filing_date"]
        job = session.get(SecImportJobRow, (scope, UUID(first["import_id"])))
        assert job and job.charged_bytes == len(edgar.pdf) and not job.reserved_bytes
        run = session.scalars(
            select(ProcessingRunRow).where(
                ProcessingRunRow.workspace_id == scope,
                ProcessingRunRow.document_version_id == version,
            )
        ).one()
        assert run.document_version_id == version
        assert set(session.scalars(documents)) == baseline | {doc_id}
        key = (
            session.scalars(
                select(OriginalArtifactRow).where(
                    OriginalArtifactRow.workspace_id == scope,
                    OriginalArtifactRow.document_version_id == version,
                )
            )
            .one()
            .to_domain()
            .storage_key
        )
    print("SEC offline: verifying canonical purge and replay protection", flush=True)
    api.read(
        "/api/v1/documents/deletions",
        {"document_ids": [str(doc_id)], "confirm_permanent": True},
        202,
    )
    api.wait(f"/api/v1/documents/{doc_id}/deletion", "state", "COMPLETED")
    remaining = api.read(path)
    assert remaining["import_id"] == first["import_id"]
    assert remaining["items"] == [html]
    assert api.recent()[first["import_id"]]["counts"] == remaining["counts"]
    assert remaining["status"] == "FAILED"
    assert remaining["counts"] == {
        "pending": 0,
        "running": 0,
        "retry_wait": 0,
        "captured": 0,
        "already_present": 0,
        "failed": 1,
    }
    api.request(other, expected=404)
    api.request(original, expected=404)
    for old in (manifest, duplicate):
        api.request(IMPORTS, old, 409)
    with container.session_factory() as session:
        assert session.get(SecDocumentSourceRow, (scope, ACCESSION, "letter.pdf")) is None
        assert session.get(SecSourceIssuerRow, (scope, ACCESSION, "letter.pdf", CIK)) is None
        assert set(session.scalars(documents)) == baseline
    try:
        with container.object_storage.open(context, key):
            raise AssertionError("Original survived purge")
    except ObjectNotFoundError:
        pass
    assert edgar.calls[HTML] == 0 and edgar.calls[PDF] == 2


def verify_mixed(
    api: LocalApi, container: ApiContainer, edgar: OfflineEdgar, repair: Callable[[], None]
) -> None:
    print("SEC offline: mixed HTML and PDF through worker dispatch", flush=True)
    repair()
    assert api.read("/api/v1/sec/limits")["enabled_formats"] == ["pdf", "html"]
    selections = [
        {**REFERENCE, "filename": name, "sequence": seq, "document_type": kind}
        for seq, (name, kind, _) in enumerate((*MIXED, ("appendix.pdf", "EX-99.4", edgar.pdf)), 3)
    ]
    manifest = {"request_id": str(uuid4()), "selections": selections}
    accepted = api.read(IMPORTS, manifest, 202)
    assert api.read(IMPORTS, manifest, 202) == accepted
    path = IMPORTS + "/" + accepted["import_id"]
    repair()
    items = api.wait(path, "status", "COMPLETED")["items"]
    assert [item["status"] for item in items] == ["CAPTURED"] * 3
    deadline = monotonic() + 60
    while True:
        states = [item["processing_state"] for item in api.read(path)["items"]]
        if states == ["SEARCHABLE", "FAILED", "SEARCHABLE"]:
            break
        if monotonic() >= deadline:
            raise TimeoutError("Mixed SEC processing did not finish")
        sleep(0.25)
    scope = container.identity_context_provider.resolve().workspace_id
    for selected, item in zip(selections, items, strict=True):
        assert edgar.calls[ROOT + str(selected["filename"])] == 1
        version = UUID(item["document_version_id"])
        with container.session_factory() as session:
            run = session.scalars(
                select(ProcessingRunRow).where(
                    ProcessingRunRow.workspace_id == scope,
                    ProcessingRunRow.document_version_id == version,
                )
            ).one()
            extraction = session.get(SecHtmlExtractionRow, (scope, run.id))
            chunks = session.scalars(
                select(ChunkRow)
                .where(ChunkRow.processing_run_id == run.id, ChunkRow.workspace_id == scope)
                .order_by(ChunkRow.ordinal)
            ).all()
            if item["position"] == 0:
                assert extraction and extraction.status.startswith("SUCCESS")
                assert [c.text for c in chunks] == ["Revenue & profit", "12%"]
            elif item["position"] == 1:
                assert extraction and extraction.status == "REVIEW_REQUIRED"
                assert not chunks and run.error_summary == "SEC HTML requires review"
            else:
                assert chunks and extraction is None
        if item["position"] < 2:
            api.request(
                f"/api/v1/documents/{item['document_id']}/versions/{version}/original", expected=404
            )
    catalog = {entry["document_id"]: entry for entry in api.read("/api/v1/documents")["items"]}
    for item in items:
        entry = catalog[item["document_id"]]
        if item["position"] < 2:
            assert entry["media_type"] == "text/html" and entry["original_url"] is None
        else:
            assert entry["media_type"] == "application/pdf" and entry["original_url"]
    assert api.recent()[accepted["import_id"]]["counts"]["captured"] == 3
    edgar.verify_closed()
    ids = [item["document_id"] for item in items]
    api.read("/api/v1/documents/deletions", {"document_ids": ids, "confirm_permanent": True}, 202)
    for doc in ids:
        api.wait(f"/api/v1/documents/{doc}/deletion", "state", "COMPLETED")
    api.request(path, expected=404)
    assert accepted["import_id"] not in api.recent()
    print("SEC offline: mixed processing, review exclusion and purge verified.", flush=True)


def main() -> int:
    if os.environ.get("INVESTMENT_RESEARCH_QUEUE_RECOVERY_VERIFICATION") != "1" or not __debug__:
        return 2
    api = load_api_settings(env_file=None)
    worker = load_worker_settings(env_file=None)
    for settings in (api, worker):
        if (
            settings.runtime_location != "container"
            or settings.environment != "test"
            or settings.processing_profile != "m1"
            or settings.acceptance_dense_index_path is None
            or settings.object_storage_provider != "s3"
        ):
            return 2
    from investment_research.worker import create_worker_application

    signal.alarm(180)
    pdf = Path("/verification-fixture.pdf").read_bytes()
    for runtime, edgar, check in (
        (SecRuntimeSettings(mode="pdf", client=CLIENT), OfflineEdgar(pdf), verify),
        (SecRuntimeSettings(mode="test_html", client=CLIENT), MixedEdgar(pdf), verify_mixed),
    ):
        configured = worker.model_copy(update={"sec": runtime, "sec_category": "earnings_brief"})
        app, executor = create_worker_application(configured)
        try:
            with (
                patch.object(sec, "_ADMISSION_KEY", "probe:sec:import"),
                patch.object(sec, "HTTPSConnection", edgar.connection),
                local_api(api.model_copy(update={"sec": runtime})) as (client, container),
                start_worker(app, pool="solo", perform_ping_check=False, loglevel="ERROR"),
            ):
                check(client, container, edgar, executor.execute_repair)
        finally:
            executor.close()
            app.close()
    signal.alarm(0)
    print("SEC offline import, retry, deduplication and purge verified.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"SEC offline journey failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
