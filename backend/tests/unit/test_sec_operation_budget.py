"""Operation-wide EDGAR limits with a simulated clock, Redis and HTTP transport."""

import json
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from investment_research.infrastructure.sec import SecHttpClient
from investment_research.modules.sec import SecDeadlineError, SecHttpError, SecRequestLimitError
from investment_research.modules.sec.application import SecCompanyService, SecFilingService
from investment_research.modules.sec.contracts import SecCompanyQuery, SecFilingQuery
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_filing_service import REFERENCE, SELECTION
from tests.unit.test_sec_history import CIK, ENTRY, columns, connection, snapshot
from tests.unit.test_sec_http import CONTACT, DIRECTORY
from tests.unit.test_sec_retries import Scenario, reply


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(monkeypatch)


def limited(case: Scenario, requests: int) -> SecHttpClient:
    settings = SecClientSettings(contact_email=CONTACT, max_operation_requests=requests)
    return SecHttpClient(settings, redis=case.redis)


def test_large_manifest_stops_before_admission_21(case: Scenario) -> None:
    files = [
        {**ENTRY, "name": f"CIK{CIK}-submissions-{number:03d}.json"} for number in range(1, 74)
    ]
    case.factory.side_effect = [connection(snapshot(*files))] + [
        connection(columns(i)) for i in range(2, 21)
    ]
    service = SecFilingService(case.client)
    with pytest.raises(SecRequestLimitError):
        service.list_filings(SecFilingQuery(cik=CIK, forms=("10-K",)))
    assert case.reserve.call_count == case.factory.call_count == 20
    assert not case.waits


def test_retries_charge_attempts_but_slot_waits_are_free(case: Scenario) -> None:
    case.reserve.side_effect = [121, 0, 0]
    case.factory.side_effect = [reply(503), connection(snapshot(ENTRY))]
    with pytest.raises(SecRequestLimitError):
        SecFilingService(limited(case, 2)).list_filings(SecFilingQuery(cik=CIK))
    assert case.factory.call_count == 2
    assert case.waits == [0.121, 1]


def test_final_http_failure_keeps_backoff_without_waiting(case: Scenario) -> None:
    case.factory.return_value = reply(503)
    with pytest.raises(SecHttpError) as error:
        SecFilingService(limited(case, 1)).list_filings(SecFilingQuery(cik=CIK))
    assert error.value.status == 503
    case.extend.assert_called_once()
    case.factory.assert_called_once()
    assert not case.waits


def test_connection_failure_counts_as_an_attempt(case: Scenario) -> None:
    failed = Mock()
    failed.connect.side_effect = TimeoutError()
    case.factory.side_effect = [failed, connection(snapshot(ENTRY))]
    with pytest.raises(SecRequestLimitError):
        SecFilingService(limited(case, 2)).list_filings(SecFilingQuery(cik=CIK))
    assert case.waits == [1]
    assert case.factory.call_count == 2


def test_cached_reads_allowed_after_last_attempt_and_nested_scope_cannot_reset(
    case: Scenario,
) -> None:
    case.factory.return_value = connection(snapshot())
    case.redis.getrange.side_effect = [b"", json.dumps(snapshot()).encode(), b""]
    with limited(case, 1).operation() as reader:
        assert reader.submissions(CIK) == snapshot()
        with reader.operation() as nested:
            assert nested.submissions(CIK) == snapshot()
            with pytest.raises(SecRequestLimitError):
                nested.company_tickers()
    case.reserve.assert_called_once()
    case.factory.assert_called_once()


def test_independent_scopes_have_separate_counters(case: Scenario) -> None:
    client = limited(case, 1)
    case.factory.side_effect = [connection(snapshot()), connection(snapshot())]
    with client.operation() as first, client.operation() as second:
        assert first.submissions(CIK) == second.submissions(CIK) == snapshot()
        for reader in (first, second):
            with pytest.raises(SecRequestLimitError):
                reader.company_tickers()
    assert case.factory.call_count == 2


def test_index_revalidation_shares_budget_with_submissions(case: Scenario) -> None:
    recent = {**columns(1, 2026), "accessionNumber": [REFERENCE.accession_number]}
    payload = {"cik": CIK, "filings": {"recent": recent}}
    case.factory.side_effect = [connection(payload), connection(payload)]
    service = SecFilingService(limited(case, 1))
    with pytest.raises(SecRequestLimitError):
        service.list_filing_documents(REFERENCE)
    with pytest.raises(SecRequestLimitError):
        service.resolve_document(SELECTION)
    assert case.reserve.call_count == case.factory.call_count == 2


def test_history_inherits_remaining_seconds_and_rejects_late_result(case: Scenario) -> None:
    first, second = connection(snapshot(ENTRY)), connection(columns(2))
    case.factory.side_effect = [first, second]
    first.connect.side_effect = lambda: setattr(case, "now", 8)
    response = second.getresponse.return_value

    def late() -> object:
        case.now = 10
        return response

    second.getresponse.side_effect = late
    with pytest.raises(SecDeadlineError):
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    case.factory.assert_called_with("data.sec.gov", timeout=2)
    second.sock.settimeout.assert_called_with(2)
    second.close.assert_called_once()


def test_retry_delay_and_slot_wait_share_deadline(case: Scenario) -> None:
    case.factory.side_effect = [reply(503, b"Retry-After: 9\r\n"), connection(snapshot(ENTRY))]
    case.reserve.side_effect = [201, 0, 201, 0, 201, 201, 201]
    with pytest.raises(SecDeadlineError):
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    assert case.waits == [0.201, 9, 0.201, 0.201, 0.201]
    assert case.factory.call_count == 2


def test_late_service_result_rejected_even_on_cache_hit(case: Scenario) -> None:
    case.redis.getrange.return_value = json.dumps(DIRECTORY).encode()
    with patch("investment_research.modules.sec.application.search_companies") as search:
        search.side_effect = lambda *_: setattr(case, "now", 10)
        with pytest.raises(SecDeadlineError):
            SecCompanyService(case.client).search_companies(SecCompanyQuery(term="Example"))
    search.assert_called_once()
    case.reserve.assert_not_called()


def test_individual_timeout_can_be_shorter_than_operation(case: Scenario) -> None:
    settings = SecClientSettings(contact_email=CONTACT, total_timeout_seconds=2)
    case.factory.return_value = connection(snapshot())
    service = SecFilingService(SecHttpClient(settings, redis=case.redis))
    assert service.list_filings(SecFilingQuery(cik=CIK)).items
    case.factory.assert_called_once_with("data.sec.gov", timeout=2)


@pytest.mark.parametrize("seconds,requests", [(0, 1), (121, 1), (1, 0), (1, 101)])
def test_invalid_operation_limits(seconds: int, requests: int) -> None:
    with pytest.raises(ValidationError):
        SecClientSettings(
            contact_email=CONTACT,
            operation_timeout_seconds=seconds,
            max_operation_requests=requests,
        )
