"""Category rules with synthetic filings, and the command for earlier imports."""

from unittest.mock import Mock
from uuid import uuid4

import pytest

from investment_research import assign_sec_categories
from investment_research.infrastructure.database.sec_categories import SecCategoryChange
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.processing.preview_layout import preview_config
from investment_research.modules.sec.categories import sec_document_category


@pytest.mark.parametrize(
    ("document_type", "expected"),
    [
        ("10-K", DocumentCategory.ANNUAL_REPORT),
        ("20-F", DocumentCategory.ANNUAL_REPORT),
        ("10-Q", DocumentCategory.QUARTERLY_REPORT),
        ("8-K", DocumentCategory.REGULATORY_FILING),
        ("6-K", DocumentCategory.REGULATORY_FILING),
        ("EX-4.1", DocumentCategory.REGULATORY_FILING),
        ("EX-10.1", DocumentCategory.REGULATORY_FILING),
        ("EX-991", DocumentCategory.REGULATORY_FILING),
    ],
)
def test_form_decides_without_reading_text(document_type: str, expected: DocumentCategory) -> None:
    text = "Cedar Reports Third Quarter 2026 Results in a press release"
    assert sec_document_category(document_type, [text]) is expected


@pytest.mark.parametrize(
    "title",
    [
        "Cedar Reports Third Quarter 2026 Financial Results",
        "Cedar Provides Third Quarter 2026 Business Update",
        "1 Cedar Reports Q1 FY27 Results Revenue Nearly Triples",
        "CEDAR ANNOUNCES FINANCIAL RESULTS FOR THIRD QUARTER FISCAL 2027",
        "Cedar Announces Preliminary Fourth-Quarter and Full-Year Results",
        "Cedar Reports Third Quarter 2026 Results; Conference Call Today",
        "Cedar today reported unaudited financial results for the period ended June 30.",
    ],
)
def test_results_become_an_earnings_release(title: str) -> None:
    contact = "Investor contact: investors@example.com"
    non_gaap = "We believe this presentation provides useful information to investors."
    for document_type in ("EX-99", "EX-99.1"):
        assert (
            sec_document_category(document_type, ["Exhibit 99.1", contact, title, non_gaap])
            is DocumentCategory.EARNINGS_BRIEF
        )


@pytest.mark.parametrize(
    "title",
    [
        "Cedar Announces Date for Third Quarter 2026 Results",
        "Cedar Announces Third Quarter 2026 Earnings Release Date",
        "Cedar to Report Third Quarter 2026 Results on November 5",
        "Cedar Schedules Third Quarter 2026 Results Conference Call",
        "Cedar Announces Pricing of $500 Million of Senior Notes",
        "Cedar Expands Capacity at Its Birch Campus",
    ],
)
def test_other_announcements_become_a_press_release(title: str) -> None:
    body = "DALLAS, Nov. 2, 2026 (GLOBE NEWSWIRE) -- Cedar today announced the following."
    assert sec_document_category("EX-99.1", [title, body]) is DocumentCategory.PRESS_RELEASE


@pytest.mark.parametrize(
    "notice",
    [
        "This presentation contains forward-looking statements. See our press release.",
        "This investor presentation is for informational purposes only.",
        "Cedar assumes no obligation to update statements made in this presentation.",
    ],
)
def test_slides_become_an_investor_presentation(notice: str) -> None:
    texts = ["Q3 Business Update November 2, 2026", *["Slide"] * 30, notice]
    assert sec_document_category("EX-99.2", texts) is DocumentCategory.INVESTOR_PRESENTATION


@pytest.mark.parametrize(
    "texts",
    [
        [],
        ["NOTICE OF CHANGE IN DEFAULT SETTLEMENT METHOD", "To the holders of the notes"],
        ["Unaudited pro forma statements", "Management believes this presentation is fair."],
        # The wording counts only in the heading, not anywhere in a long document.
        [*["Terms of the agreement"] * 12, "Cedar reports third quarter results each November."],
    ],
)
def test_unclear_exhibit_stays_a_regulatory_filing(texts: list[str]) -> None:
    assert sec_document_category("EX-99.3", texts) is DocumentCategory.REGULATORY_FILING


def test_only_transcripts_change_the_text_layout() -> None:
    assert {c for c in DocumentCategory if "transcript" in preview_config(c)} == {
        DocumentCategory.TRANSCRIPT
    }
    assert len({preview_config(c) for c in DocumentCategory}) == 2


@pytest.mark.parametrize(
    ("arguments", "expected", "called"),
    [
        ([], "press_release          Cedar 8-K\n1 documents would change.\n", "preview"),
        (["--apply"], "press_release          Cedar 8-K\n1 documents changed.\n", "apply"),
        (["--restore-legacy"], "3 documents set back.\n", "restore_legacy"),
    ],
)
def test_command_writes_only_when_asked(
    arguments: list[str],
    expected: str,
    called: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Mock()
    change = SecCategoryChange(uuid4(), "Cedar 8-K", DocumentCategory.PRESS_RELEASE)
    store.preview.return_value = store.apply.return_value = (change,)
    store.restore_legacy.return_value = 3
    monkeypatch.setattr(assign_sec_categories, "load_database_settings", Mock())
    monkeypatch.setattr(assign_sec_categories, "create_database_engine", Mock())
    monkeypatch.setattr(assign_sec_categories, "PostgresSecCategoryStore", lambda _: store)
    assert assign_sec_categories.main(arguments) == 0
    assert capsys.readouterr().out == expected
    assert [call[0] for call in store.method_calls] == [called]


def test_command_hides_database_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        assign_sec_categories, "load_database_settings", Mock(side_effect=ValueError("secret"))
    )
    assert assign_sec_categories.main([]) == 1
    assert "secret" not in capsys.readouterr().err
