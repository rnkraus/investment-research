"""Verify the offline EDGAR adapter and discard-only HTML diagnostics."""

import json
from unittest.mock import Mock

import pytest

from investment_research.infrastructure import sec, sec_download
from investment_research.modules.sec import SecHttpError
from investment_research.modules.sec.application import SecFilingService
from investment_research.modules.sec.contracts import SecDocumentSelection
from investment_research.modules.sec.downloads import SecInvalidOriginalError, SecTransferMetrics
from scripts import sec_import_probe as probe
from scripts.verify_queue_recovery import FIXTURE_PDF
from tests.unit.test_sec_download import budget
from tests.unit.test_sec_retries import Scenario


def test_probe_refuses_normal_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INVESTMENT_RESEARCH_QUEUE_RECOVERY_VERIFICATION", raising=False)
    assert probe.main() == 2


def test_synthetic_edgar_reaches_verified_pdf_after_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = Scenario(monkeypatch)
    monkeypatch.setattr(sec_download, "monotonic", lambda: scenario.now)
    edgar = probe.OfflineEdgar(FIXTURE_PDF.read_bytes())
    monkeypatch.setattr(sec, "HTTPSConnection", edgar.connection)
    resolver = SecFilingService(scenario.client)
    selections = tuple(
        SecDocumentSelection.model_validate_json(json.dumps(d))
        for d in (probe.PRIMARY, probe.EXHIBIT)
    )
    html, pdf = resolver.resolve_documents(selections)
    assert html.document.filename == "report.htm"
    download = sec_download.SecOriginalDownloader(probe.CLIENT, redis=scenario.redis)
    allowance = budget(len(edgar.pdf))
    with download.download_pdf(pdf, budget=allowance, execution_deadline=30) as original:
        assert original.stream.read() == edgar.pdf
    assert original.stream.closed
    assert allowance.charged_bytes == len(edgar.pdf)
    assert resolver.resolve_documents((selections[1],)) == (pdf,)
    assert edgar.calls == {probe.SUBMISSIONS: 1, probe.INDEX: 2, probe.PDF: 2}
    assert scenario.waits == [1]
    edgar.verify_closed()


@pytest.mark.parametrize("case", ["success", "wrong_type", "wrong_size", "redirect"])
def test_html_diagnostic_never_stages_or_leaks_response(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    scenario = Scenario(monkeypatch)
    monkeypatch.setattr(sec_download, "monotonic", lambda: scenario.now)
    stage = Mock(side_effect=AssertionError("HTML diagnostic attempted to stage content"))
    monkeypatch.setattr(sec_download, "TemporaryFile", stage)

    class Diagnostic(probe.OfflineEdgar):
        def _reply(self, path: str) -> tuple[int, str, bytes]:
            if path != probe.HTML:
                return super()._reply(path)
            body = b"<html>test</html>"
            if case == "wrong_type":
                return 200, "application/pdf", body
            if case == "wrong_size":
                return 200, "text/html", body + b"x"
            if case == "redirect":
                return 302, "text/html", body
            return 200, "text/html", body

    edgar = Diagnostic(b"unused")
    monkeypatch.setattr(sec, "HTTPSConnection", edgar.connection)
    resolved = SecFilingService(scenario.client).resolve_document(
        SecDocumentSelection.model_validate_json(json.dumps(probe.PRIMARY))
    )
    download = sec_download.SecOriginalDownloader(probe.CLIENT, redis=scenario.redis)
    allowance = budget()
    if case == "success":
        result = download.diagnose_html(resolved, budget=allowance, execution_deadline=30)
        assert result == SecTransferMetrics(200, "text/html", 17, 0)
        assert allowance.charged_bytes == 17
    else:
        with pytest.raises(SecHttpError if case == "redirect" else SecInvalidOriginalError):
            download.diagnose_html(resolved, budget=allowance, execution_deadline=30)
        assert allowance.charged_bytes == 0
    assert edgar.calls == {probe.SUBMISSIONS: 1, probe.INDEX: 1, probe.HTML: 1}
    stage.assert_not_called()
    edgar.verify_closed()
