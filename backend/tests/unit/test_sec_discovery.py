"""Step 4 acceptance across public services, HTTP parsing and cache with synthetic I/O."""

from datetime import date
from unittest.mock import Mock

import pytest

from investment_research.infrastructure.generation.openai import OpenAIAnswerGenerator
from investment_research.infrastructure.search.openai import OpenAIEmbeddingProvider
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.sec import (
    SecAccessError,
    SecHttpError,
    SecRateLimitedError,
    SecRequestLimitError,
)
from investment_research.modules.sec.application import (
    SecCompanyService,
    SecFilingService,
    SecSelectionError,
)
from investment_research.modules.sec.contracts import (
    SecCompanyQuery,
    SecDocumentSelection,
    SecFilingQuery,
)
from tests.unit.test_sec_filing_index import FIRST, PRIMARY, ROOT, SECOND, index, row
from tests.unit.test_sec_history import CIK, ENTRY, columns, connection
from tests.unit.test_sec_http import DIRECTORY, respond
from tests.unit.test_sec_operation_budget import limited
from tests.unit.test_sec_retries import Scenario, reply

RECENT = {
    "cik": CIK,
    "filings": {
        "recent": {
            "form": ["10-K", "10-Q", "8-K", "20-F"],
            "filingDate": ["2026-03-04", "2026-03-03", "2026-03-02", "2026-03-01"],
            "accessionNumber": [f"0000000077-26-{n:06d}" for n in (4, 1, 2, 3)],
            "primaryDocument": ["annual.htm", "report.htm", "event.htm", "foreign.htm"],
        },
        "files": [ENTRY],
    },
}
HISTORY_ROOT = "/Archives/edgar/data/42/000000007724000001/"
QUARTER = index(row(1, "report.htm", "10-Q", prefix="/ix?doc="), row(2, "cert.htm", "EX-31.1"))
HISTORICAL_INDEX = index(PRIMARY, FIRST, SECOND).replace(ROOT.encode(), HISTORY_ROOT.encode())


def html(body: bytes) -> Mock:
    conn = Mock()
    respond(conn, body, b"Content-Type: text/html; charset=UTF-8\r\n")
    return conn


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Scenario:
    scenario = Scenario(monkeypatch)
    entries: dict[str, bytes] = {}

    def write(key: str, ttl: int, raw: bytes) -> None:
        entries[key] = raw

    def read(key: str, start: int, end: int) -> bytes:
        return entries.get(key, b"")[start : end + 1]

    scenario.redis.getrange.side_effect = read
    scenario.redis.setex.side_effect = write
    blocked = Mock(side_effect=AssertionError("Unexpected write or AI call during discovery"))
    monkeypatch.setattr(CaptureDocumentService, "capture_pdf", blocked)
    monkeypatch.setattr(CaptureDocumentService, "capture_text", blocked)
    monkeypatch.setattr(OpenAIEmbeddingProvider, "embed", blocked)
    monkeypatch.setattr(OpenAIAnswerGenerator, "generate", blocked)
    return scenario


@pytest.mark.parametrize(
    ("historical", "sequence", "expected"),
    [(False, 1, "10-Q"), (True, 2, "EX-99.1"), (True, 3, "EX-99.2")],
)
def test_ticker_to_independent_selection(
    case: Scenario, historical: bool, sequence: int, expected: str
) -> None:
    body = HISTORICAL_INDEX if historical else QUARTER
    requests = [connection(DIRECTORY), connection(RECENT)]
    paths = ["/files/company_tickers_exchange.json", f"/submissions/CIK{CIK}.json"]
    if historical:
        requests.append(connection(columns(1)))
        paths.append(f"/submissions/CIK{CIK}-submissions-001.json")
    requests.extend([html(body), html(body)])
    case.factory.side_effect = requests
    companies = SecCompanyService(case.client)
    assert companies.search_companies(SecCompanyQuery(term="Example")).total == 1
    issuer = companies.resolve_company(SecCompanyQuery(term="TEST"))
    assert issuer.status == "RESOLVED"
    service = SecFilingService(case.client)
    query = SecFilingQuery(
        cik=issuer.company.cik,
        forms=("10-Q", "6-K"),
        filed_from=date(2024, 3, 1),
        filed_to=date(2026, 3, 3),
        limit=1,
    )
    if not historical:
        query = SecFilingQuery(cik=issuer.company.cik, forms=("10-Q",), filed_from=date(2026, 1, 1))
    first = service.list_filings(query)
    assert [item.form for item in first.items] == ["10-Q"]
    page = first
    if historical:
        assert first.next_cursor is not None
        page = service.list_filings(
            SecFilingQuery(**query.model_dump(exclude={"after"}), after=first.next_cursor)
        )
        assert [item.form for item in page.items] == ["6-K"]
    assert page.next_cursor is None
    filing = page.items[0]
    docs = service.list_filing_documents(filing)
    chosen = docs[sequence - 1]
    assert chosen.document_type == expected
    selection = SecDocumentSelection(
        cik=filing.cik,
        accession_number=filing.accession_number,
        filing_date=filing.filing_date,
        sequence=chosen.sequence,
        filename=chosen.filename,
        document_type=chosen.document_type,
    )
    resolved = service.resolve_document(selection)
    assert resolved.filing == filing and resolved.document == chosen
    root = HISTORY_ROOT if historical else ROOT
    paths.extend([f"{root}{filing.accession_number}-index.htm"] * 2)
    assert [conn.request.call_args.args for conn in requests] == [("GET", path) for path in paths]
    assert case.reserve.call_count == case.factory.call_count == len(paths)
    assert case.redis.setex.call_count + len(case.fields) == len(paths) - 2


@pytest.mark.parametrize("budget", [3, 4])
def test_interleaved_selection_shares_budget_and_reads_one_index_per_filing(
    case: Scenario, budget: int
) -> None:
    history = {
        "cik": CIK,
        "accession_number": "0000000077-24-000001",
        "filing_date": date(2024, 3, 1),
    }
    selections = (
        SecDocumentSelection.model_validate(
            {**history, "sequence": 3, "filename": "letter.pdf", "document_type": "EX-99.2"}
        ),
        SecDocumentSelection(
            cik=CIK,
            accession_number="0000000077-26-000001",
            filing_date=date(2026, 3, 3),
            sequence=1,
            filename="report.htm",
            document_type="10-Q",
        ),
        SecDocumentSelection.model_validate(
            {**history, "sequence": 2, "filename": "release.htm", "document_type": "EX-99.1"}
        ),
    )
    requests = [connection(RECENT), connection(columns(1)), html(HISTORICAL_INDEX)]
    if budget == 4:
        requests.append(html(QUARTER))
    case.factory.side_effect = requests
    service = SecFilingService(limited(case, budget))
    if budget == 3:
        with pytest.raises(SecRequestLimitError):
            service.resolve_documents(selections)
    else:
        result = service.resolve_documents(selections)
        assert [item.document.document_type for item in result] == ["EX-99.2", "10-Q", "EX-99.1"]
        assert [item.filing.accession_number for item in result] == [
            item.accession_number for item in selections
        ]
    paths = [
        f"/submissions/CIK{CIK}.json",
        f"/submissions/CIK{CIK}-submissions-001.json",
        f"{HISTORY_ROOT}0000000077-24-000001-index.htm",
        f"{ROOT}0000000077-26-000001-index.htm",
    ]
    assert case.reserve.call_count == case.factory.call_count == budget
    assert [conn.request.call_args.args for conn in requests] == [
        ("GET", path) for path in paths[:budget]
    ]


def test_all_forms_then_cancel_without_an_original_request(case: Scenario) -> None:
    case.factory.side_effect = [connection(RECENT), connection(columns(1)), html(HISTORICAL_INDEX)]
    service = SecFilingService(case.client)
    page = service.list_filings(SecFilingQuery(cik=CIK))
    assert [item.form for item in page.items] == ["10-K", "10-Q", "8-K", "20-F", "6-K"]
    docs = service.list_filing_documents(page.items[-1])
    assert [doc.document_type for doc in docs if doc.is_selectable] == ["6-K", "EX-99.1", "EX-99.2"]
    assert case.factory.call_count == 3


def test_cache_hits_during_backoff_cannot_authorize_an_index_request(case: Scenario) -> None:
    case.factory.side_effect = [connection(RECENT), reply(429)]
    service = SecFilingService(case.client)
    query = SecFilingQuery(cik=CIK, filed_from=date(2026, 1, 1))
    page = service.list_filings(query)
    with pytest.raises(SecHttpError) as error:
        service.list_filing_documents(page.items[1])
    assert error.value.status == 429
    assert int(case.extend.call_args.args[-1]) >= 600000
    case.reserve.return_value = 600000
    assert service.list_filings(query) == page
    with pytest.raises(SecRateLimitedError):
        service.list_filing_documents(page.items[1])
    assert case.factory.call_count == 2


def test_changed_index_cannot_substitute_another_filing(case: Scenario) -> None:
    case.factory.side_effect = [
        connection(RECENT),
        connection(columns(1)),
        html(HISTORICAL_INDEX),
        html(index(PRIMARY, FIRST, SECOND)),
    ]
    service = SecFilingService(case.client)
    filing = service.list_filings(SecFilingQuery(cik=CIK, forms=("6-K",))).items[0]
    assert service.list_filing_documents(filing)[2].is_selectable
    selection = SecDocumentSelection(
        cik=CIK,
        accession_number=filing.accession_number,
        filing_date=filing.filing_date,
        sequence=3,
        filename="letter.pdf",
        document_type="EX-99.2",
    )
    with pytest.raises(SecAccessError, match="link"):
        service.resolve_document(selection)


def test_unsupported_exhibit_cannot_resolve(case: Scenario) -> None:
    body = index(row(1, "report.htm", "10-Q"), row(2, "other.txt", "EX-99.1"))
    case.factory.side_effect = [connection(RECENT), html(body), html(body)]
    service = SecFilingService(case.client)
    filing = service.list_filings(
        SecFilingQuery(cik=CIK, forms=("10-Q",), filed_from=date(2026, 1, 1))
    ).items[0]
    assert not service.list_filing_documents(filing)[1].is_selectable
    with pytest.raises(SecSelectionError):
        service.resolve_document(
            SecDocumentSelection(
                cik=CIK,
                accession_number=filing.accession_number,
                filing_date=filing.filing_date,
                sequence=2,
                filename="other.txt",
                document_type="EX-99.1",
            )
        )
