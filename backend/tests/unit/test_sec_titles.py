"""Title rules with synthetic filings. Real filings stay outside of the repository."""

from datetime import date
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from investment_research import assign_sec_titles
from investment_research.infrastructure.database.document_titles import (
    display_title,
    graded_title,
    original_title,
)
from investment_research.infrastructure.database.sec_titles import SecTitleChange
from investment_research.modules.documents.persistence import DocumentVersionRow
from investment_research.modules.sec.titles import (
    MAX_TITLE_CHARACTERS,
    sec_document_title,
)

NAMES = ("Cedar Grove Inc.", "CDRG")
PARAGRAPH = (
    "DALLAS, Nov. 2, 2026 (GLOBE NEWSWIRE) -- Cedar Grove Inc. today announced the following."
)


def exhibit(*texts: str, names: tuple[str, ...] = NAMES) -> str | None:
    return sec_document_title("EX-99.1", texts=("Exhibit 99.1", *texts), company_names=names)


@pytest.mark.parametrize(
    ("form", "expected"),
    [
        ("10-Q", "Quarterly Report · quarter ended Oct 25, 2026"),
        ("10-K", "Annual Report · fiscal year ended Oct 25, 2026"),
        ("20-F", "Annual Report · fiscal year ended Oct 25, 2026"),
    ],
)
def test_reports_use_the_period_of_the_filing_data(form: str, expected: str) -> None:
    assert sec_document_title(form, report_date=date(2026, 10, 25)) == expected
    assert sec_document_title(form, texts=["For the period ended June 30, 2026"]) is None


def quarterly(ended: date, *texts: str) -> str | None:
    return sec_document_title("10-Q", report_date=ended, cell_texts=texts)


@pytest.mark.parametrize(
    ("ended", "spans", "expected"),
    [
        (date(2026, 9, 30), ("Three Months Ended", "Nine Months Ended"), "Q3 2026"),
        (date(2026, 6, 30), ("Three Months Ended", "Six Months Ended"), "Q2 2026"),
        (date(2026, 3, 31), ("Three Months Ended",), "Q1 2026"),
        # The same month is another quarter when the fiscal year starts in July.
        (date(2026, 9, 30), ("Three Months Ended",), "Q1 FY2027"),
        (date(2026, 11, 22), ("12 Weeks Ended",), "Q1 FY2027"),
        (date(2026, 8, 2), ("Three Fiscal Quarters Ended",), "Q3 FY2026"),
        # A quarter of 13 weeks can end in the first days of the next month.
        (date(2026, 10, 2), ("Thirteen Weeks Ended", "Thirty-Nine Weeks Ended"), "Q3 2026"),
    ],
)
def test_a_quarterly_report_names_the_quarter_of_the_company(
    ended: date, spans: tuple[str, ...], expected: str
) -> None:
    assert quarterly(ended, *spans * 9) == f"{expected} Quarterly Report"


@pytest.mark.parametrize(
    ("year", "expected"),
    [
        (2027, "Q3 FY2027 Quarterly Report"),
        (2026, "Q3 FY2026 Quarterly Report"),
        (None, "Quarterly Report · quarter ended Oct 31, 2026"),
    ],
)
def test_a_year_that_ends_in_january_needs_the_name_the_company_uses(
    year: int | None, expected: str
) -> None:
    named = [f"third quarter of fiscal {y}" for y in (year, year - 1)] if year else []
    assert quarterly(date(2026, 10, 31), *["Nine Months Ended"] * 9, *named) == expected


@pytest.mark.parametrize(
    "texts",
    [
        ("Nine Months Ended",) * 4,
        ("Three Months Ended",) * 10 + ("Six Months Ended",) * 2,
        ("Six Months Ended",) * 9 + ("Nine Months Ended",) * 9,
    ],
)
def test_an_unclear_quarter_keeps_the_date_of_its_end(texts: tuple[str, ...]) -> None:
    expected = "Quarterly Report · quarter ended Sep 30, 2026"
    assert quarterly(date(2026, 9, 30), *texts) == expected


@pytest.mark.parametrize(
    ("headline", "expected"),
    [
        ("Cedar Grove Reports Third Quarter 2026 Financial Results", "Q3 2026 Results"),
        ("Cedar Grove Reports Results for Third Quarter of Fiscal 2027", "Q3 FY2027 Results"),
        ("CEDAR GROVE REPORTS FISCAL 2027 SECOND QUARTER RESULTS", "Q2 FY2027 Results"),
        ("Cedar Grove Delivers Record Third Quarter Fiscal 2027 Results", "Q3 FY2027 Results"),
        ("1 Cedar Grove Reports Q1 FY27 Results Revenue Nearly Triples", "Q1 FY2027 Results"),
        ("Cedar Grove Reports Q3\u201926 Results", "Q3 2026 Results"),
        ("3Q 2026 Earnings Release", "Q3 2026 Results"),
        (
            "Cedar Grove Announces Fourth Quarter and Fiscal Year 2026 Results and Dividend",
            "Q4 FY2026 Results",
        ),
        ("Cedar Grove Reports Fourth Quarter and Full Year 2026 Results", "Q4 2026 Results"),
        (
            "Cedar Grove Announces Preliminary Third Quarter 2026 Results",
            "Preliminary Q3 2026 Results",
        ),
        (
            "Cedar Grove Provides Third Quarter 2026 Business Update",
            "Q3 2026 Business Update",
        ),
    ],
)
def test_results_name_their_quarter(headline: str, expected: str) -> None:
    lead = "DALLAS, Nov. 2, 2026 -- Cedar Grove today reported financial results for the period."
    assert exhibit("Investor contact: ir@example.com", headline, lead) == expected


def test_a_quarter_without_a_year_needs_the_calendar() -> None:
    headline = "Cedar Grove Announces Third Quarter Results"
    lead = "DALLAS, Oct. 29, 2026 -- Cedar Grove today announced financial results for its"
    calendar = f"{lead} third quarter ended September 30, 2026."
    shifted = f"{lead} third quarter ended October 31, 2026."
    assert exhibit(headline, calendar) == "Q3 2026 Results"
    # The fiscal year of another quarter end is not known, so the title names none.
    assert exhibit(headline, shifted) == "Third Quarter Results"


@pytest.mark.parametrize(
    ("cover", "expected"),
    [
        ("Grove Campus Q3 2026 Investor Update November 6, 2026", "Q3 2026 Investor Presentation"),
        ("Project Birch October 2026 1", "Investor Presentation"),
        ("Project Birch", "Investor Presentation"),
    ],
)
def test_slides_use_the_quarter_on_the_cover(cover: str, expected: str) -> None:
    notice = "This presentation contains forward-looking statements."
    assert exhibit(cover, "Results for Q1 2025", notice) == expected


@pytest.mark.parametrize(
    ("headline", "expected"),
    [
        ("Cedar Grove Expands Capacity to 1 GW", "Expands Capacity to 1 GW"),
        ("The Cedar Grove Company Board Appoints a Director", "Board Appoints a Director"),
        ("CEDAR GROVE, INC. OPENS AI CAMPUS IN OHIO", "Opens AI Campus in Ohio"),
        ("CDRG evolves its leadership structure", "Evolves its leadership structure"),
        (
            "Ana Birch to Join the Board of Cedar Grove",
            "Ana Birch to Join the Board of Cedar Grove",
        ),
        # Without the name these lines would say something else.
        ("Cedar Grove\u2019s Board Approves a Plan", "Cedar Grove\u2019s Board Approves a Plan"),
        ("Cedar Grove and Birch Sign a Lease", "Cedar Grove and Birch Sign a Lease"),
        ("Cedar Groves Win a Prize", "Cedar Groves Win a Prize"),
    ],
)
def test_press_releases_keep_their_headline_without_the_company(
    headline: str, expected: str
) -> None:
    opening = ("Media Contact", "Ana Birch", "press@example.com", "FOR IMMEDIATE RELEASE")
    assert exhibit(*opening, headline, PARAGRAPH) == expected


@pytest.mark.parametrize(
    ("headline", "expected"),
    [
        (
            "Cedar Grove Announces Pricing of Private Offering of $850.0 Million of 0.00% "
            "Convertible Senior Notes Due 2032 and Concurrent Exchange of Notes Due 2030",
            "Pricing of Private Offering of $850.0 Million of Convertible Senior Notes",
        ),
        (
            "Cedar Grove Secures Credit Backstop for Project Financing in Support of $19 Billion "
            "Lease; Executes Definitive Building Agreement",
            "Secures Credit Backstop for Project Financing",
        ),
        (
            "Cedar Grove Prices $5.25 Billion of Senior Secured Notes to Finance Its New Campus "
            "in Dallas",
            "Prices $5.25 Billion of Senior Secured Notes",
        ),
        ("Cedar Grove Announces Board Changes", "Board Changes"),
        ("Cedar Grove Announces Layoffs", "Announces Layoffs"),
        ("Cedar Grove Sells Notes Due 2032 to Fund a Site", "Sells Notes Due 2032 to Fund a Site"),
        (
            "Cedar Grove Opens the Largest Campus of Its Kind in the Northern Part of Texas With "
            "Room for $12 Billion of Equipment",
            "Opens the Largest Campus of Its Kind in the Northern Part of Texas With Room…",
        ),
    ],
)
def test_a_long_headline_keeps_its_main_statement(headline: str, expected: str) -> None:
    assert exhibit(headline, PARAGRAPH) == expected


def test_a_headline_continues_on_the_next_line() -> None:
    assert (
        exhibit("Cedar Grove Announces Offering of Notes Due", "2032 and Exchange", PARAGRAPH)
        == "Offering of Notes Due 2032 and Exchange"
    )
    assert exhibit("Cedar Grove Announces Offering of", PARAGRAPH) is None


@pytest.mark.parametrize(
    "texts",
    [
        (),
        ("", "2", "Table of Contents", "November 2, 2026"),
        ("Cedar Grove Inc.", PARAGRAPH),
        ("Fellow shareholders,", "We had a good quarter."),
        ("• Sales increased", "Margins increased"),
        ("The Company sold its campus in Ohio.", PARAGRAPH),
        ("Announcement", PARAGRAPH),
        (f"Cedar Grove Announces {'very ' * 60}long news", PARAGRAPH),
        (PARAGRAPH, "Forward-Looking Statements"),
    ],
)
def test_an_unclear_exhibit_gets_no_title(texts: tuple[str, ...]) -> None:
    assert exhibit(*texts) is None


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (["1.01", "9.01"], "Material Agreement"),
        (["2.02", "7.01", "9.01"], "Results and Company Update"),
        (["9.01"], "Financial Statements and Exhibits"),
        (["8.01", "1.01", "2.03"], "Material Agreement, New Financial Obligation and Other Event"),
        (
            ["1.01", "2.03", "3.02", "8.01"],
            "Material Agreement, New Financial Obligation and Other Topics",
        ),
        (["6.66"], None),
        ([], None),
    ],
)
def test_current_reports_use_their_item_numbers(items: list[str], expected: str | None) -> None:
    lines = [f"Item {number}. Heading" for number in items]
    mention = "The information in Item 5.02 is not filed."
    assert sec_document_title("8-K", texts=[mention, *lines, *lines]) == expected
    # Some issuers print the numbers in a table, with a special space.
    cells = [f"Item\u2009{number}" for number in items]
    assert sec_document_title("8-K", texts=[mention], cell_texts=cells) == expected


def test_contracts_use_the_name_of_the_contract() -> None:
    texts = (
        "Exhibit 4.1",
        "CEDAR GROVE INC.",
        "4.75% NOTES DUE 2032",
        "FIRST SUPPLEMENTAL INDENTURE",
    )
    assert sec_document_title("EX-4.1", texts=texts) == "First Supplemental Indenture"
    assert sec_document_title("EX-4.1", texts=texts[:3]) is None


def test_other_forms_keep_their_present_title() -> None:
    assert sec_document_title("6-K", texts=["Cedar Grove Announces a New Campus"]) is None


def test_a_title_fits_next_to_a_company_name() -> None:
    headline = ("Cedar Grove Announces " + "a new campus " * 30)[: MAX_TITLE_CHARACTERS - 1] + "s"
    title = exhibit(headline, PARAGRAPH, names=("Birch",))
    assert title is not None and len(title) <= MAX_TITLE_CHARACTERS


def test_only_people_see_the_short_title() -> None:
    def sql(title: object) -> str:
        statement = select(title).select_from(DocumentVersionRow)  # type: ignore[call-overload]
        return str(statement.compile(dialect=postgresql.dialect()))  # type: ignore[no-untyped-call]

    assert "sec_document_sources.title" in sql(display_title())
    # The answer model, the evidence check and the grading of passages keep the earlier name.
    assert "sec_document_sources.title" not in sql(original_title())
    assert "sec_document_sources.title" not in sql(graded_title())


@pytest.mark.parametrize(
    ("arguments", "ending", "called"),
    [
        ([], "2 documents would change.\n", "preview"),
        (["--apply"], "2 documents changed.\n", "apply"),
    ],
)
def test_command_writes_only_when_asked(
    arguments: list[str],
    ending: str,
    called: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Mock()
    store.preview.return_value = store.apply.return_value = (
        SecTitleChange(uuid4(), uuid4(), "Old name", "Merger", "New name"),
        SecTitleChange(uuid4(), uuid4(), "Cedar · Old", None, "Cedar · Form"),
    )
    monkeypatch.setattr(assign_sec_titles, "load_database_settings", Mock())
    monkeypatch.setattr(assign_sec_titles, "create_database_engine", Mock())
    monkeypatch.setattr(assign_sec_titles, "PostgresSecTitleStore", lambda _: store)
    assert assign_sec_titles.main(arguments) == 0
    assert capsys.readouterr().out == (
        "Old name\n  in the list:      Merger\n  on the document:  New name\n"
        "Cedar · Old\n  in the list:      form and date\n  on the document:  Cedar · Form\n"
        f"{ending}"
    )
    assert [call[0] for call in store.method_calls] == [called]


def test_command_hides_database_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        assign_sec_titles, "load_database_settings", Mock(side_effect=ValueError("secret"))
    )
    assert assign_sec_titles.main([]) == 1
    assert "secret" not in capsys.readouterr().err
