"""Operation-wide EDGAR limits with a simulated clock, Redis and HTTP transport."""

import json
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from investment_research.infrastructure.sec import SecAdmissionError, SecHttpClient
from investment_research.modules.sec import (
    SecAccessError,
    SecDeadlineError,
    SecHttpError,
    SecOperationBudgetError,
    SecOperationDeadlineError,
    SecRateLimitedError,
    SecRequestLimitError,
    SecTransportError,
)
from investment_research.modules.sec.application import SecCompanyService, SecFilingService
from investment_research.modules.sec.contracts import SecCompanyQuery, SecFilingQuery
from investment_research.modules.sec.submissions import parse_submissions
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
    with pytest.raises(SecRequestLimitError) as error:
        service.list_filings(SecFilingQuery(cik=CIK, forms=("10-K",)))
    assert isinstance(error.value, SecOperationBudgetError)
    assert error.value.reason == "request_budget"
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
    with limited(case, 1).operation() as reader:
        assert reader.submissions(CIK) == parse_submissions(snapshot(), CIK)
        with reader.operation() as nested:
            assert nested.submissions(CIK) == parse_submissions(snapshot(), CIK)
            with pytest.raises(SecRequestLimitError):
                nested.company_tickers()
    case.reserve.assert_called_once()
    case.factory.assert_called_once()


def test_independent_scopes_have_separate_counters(case: Scenario) -> None:
    client = limited(case, 1)
    case.factory.side_effect = [connection(snapshot()), connection(snapshot())]
    with client.operation() as first, client.operation() as second:
        assert first.submissions(CIK) == parse_submissions(snapshot(), CIK)
        case.fields.clear()
        assert second.submissions(CIK) == parse_submissions(snapshot(), CIK)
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
    case.now += 901  # Require another cold revalidation for the independent operation.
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
    with pytest.raises(SecOperationDeadlineError):
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    case.factory.assert_called_with("data.sec.gov", timeout=2)
    second.sock.settimeout.assert_called_with(2)
    second.close.assert_called_once()


def test_retry_delay_and_slot_wait_share_deadline(case: Scenario) -> None:
    case.factory.side_effect = [reply(503, b"Retry-After: 9\r\n"), connection(snapshot(ENTRY))]
    case.reserve.side_effect = [201, 0, 201, 0, 201, 201, 201]
    with pytest.raises(SecOperationDeadlineError):
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    assert case.waits == [0.201, 9, 0.201, 0.201, 0.201]
    assert case.factory.call_count == 2


def test_late_service_result_rejected_even_on_cache_hit(case: Scenario) -> None:
    case.redis.getrange.return_value = json.dumps(DIRECTORY).encode()
    with patch("investment_research.modules.sec.application.search_companies") as search:
        search.side_effect = lambda *_: setattr(case, "now", 10)
        with pytest.raises(SecOperationDeadlineError):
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


@pytest.mark.parametrize("resource_seconds", [2, 10, 15])
def test_first_deadline_controls_classification_even_after_both_expire(
    case: Scenario, resource_seconds: int
) -> None:
    settings = SecClientSettings(contact_email=CONTACT, total_timeout_seconds=resource_seconds)
    service = SecFilingService(SecHttpClient(settings, redis=case.redis))

    def slow_cache(*args: object) -> bytes:
        case.now = 20
        return b""

    case.issuer.side_effect = slow_cache
    with pytest.raises(SecDeadlineError) as error:
        service.list_filings(SecFilingQuery(cik=CIK))
    if resource_seconds > settings.operation_timeout_seconds:
        assert isinstance(error.value, SecOperationBudgetError)
        assert error.value.reason == "time_budget"
    else:
        assert not isinstance(error.value, SecOperationBudgetError)
    case.reserve.assert_not_called()


@pytest.mark.parametrize("status", [403, 404, 429, 500, 503])
def test_http_failure_at_deadline_retains_status(case: Scenario, status: int) -> None:
    conn = reply(status)
    response = conn.getresponse.return_value

    def late_error() -> object:
        case.now = 10
        return response

    conn.getresponse.side_effect = late_error
    case.factory.return_value = conn
    with pytest.raises(SecHttpError) as error:
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    assert error.value.status == status
    assert not case.waits
    if status == 429:
        assert case.extend.call_args.args[-1] == "600000"


def test_backoff_write_crossing_deadline_preserves_http_error(case: Scenario) -> None:
    def slow_backoff(*args: object) -> bytes:
        case.now = 11
        return b"OK"

    case.extend.side_effect = slow_backoff
    case.factory.return_value = reply(429)
    with pytest.raises(SecHttpError) as error:
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    assert error.value.status == 429
    case.extend.assert_called_once()
    assert not case.waits


def test_transport_timeout_at_deadline_is_not_a_search_limit(case: Scenario) -> None:
    def timeout() -> None:
        case.now = 10
        raise TimeoutError

    case.factory.return_value.connect.side_effect = timeout
    with pytest.raises(SecTransportError):
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    case.factory.assert_called_once()
    assert not case.waits


def test_retry_sleep_overrun_keeps_original_failure(case: Scenario) -> None:
    case.factory.return_value = reply(503)
    with (
        patch(
            "investment_research.infrastructure.sec.sleep",
            side_effect=lambda _: setattr(case, "now", 11),
        ),
        pytest.raises(SecHttpError) as error,
    ):
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    assert error.value.status == 503
    case.factory.assert_called_once()


@pytest.mark.parametrize("ttl,expected", [(-1, SecAdmissionError), (600000, SecRateLimitedError)])
def test_gate_failures_are_not_budget_exhaustion(
    case: Scenario, ttl: int, expected: type[SecAccessError]
) -> None:
    case.reserve.return_value = ttl
    with pytest.raises(expected) as error:
        SecFilingService(case.client).list_filings(SecFilingQuery(cik=CIK))
    assert not isinstance(error.value, SecOperationBudgetError)
    case.factory.assert_not_called()


def test_invalid_history_on_last_attempt_fails_entire_search(case: Scenario) -> None:
    case.factory.side_effect = [connection(snapshot(ENTRY)), connection({"form": []})]
    with pytest.raises(SecAccessError, match="structure") as error:
        SecFilingService(limited(case, 2)).list_filings(SecFilingQuery(cik=CIK))
    assert not isinstance(error.value, SecOperationBudgetError)
    assert case.factory.call_count == 2


def test_truncated_body_at_deadline_is_a_transport_failure(case: Scenario) -> None:
    conn = reply(200, b"Content-Length: 1024\r\n")
    response = conn.getresponse.return_value
    read = response.read1

    def truncated(size: int) -> bytes:
        block = read(size)
        if not block:
            case.now = 10
        return bytes(block)

    response.read1 = truncated
    case.factory.return_value = conn
    with pytest.raises(SecTransportError, match="Incomplete"):
        SecCompanyService(case.client).search_companies(SecCompanyQuery(term="Example"))
    assert case.now == 10
    case.factory.assert_called_once()


def test_conflicting_last_row_cannot_yield_an_incomplete_page(case: Scenario) -> None:
    changed = {**columns(1), "primaryDocument": ["different.htm"]}
    case.factory.side_effect = [connection(snapshot(ENTRY)), connection(changed)]
    with pytest.raises(SecAccessError, match="Conflicting") as error:
        SecFilingService(limited(case, 2)).list_filings(SecFilingQuery(cik=CIK))
    assert not isinstance(error.value, SecOperationBudgetError)
