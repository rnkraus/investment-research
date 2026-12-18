"""Issuer-level grouping independent of provider order."""

import pytest

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.directory import group_listings, parse_company_directory
from tests.unit.test_sec_http import DIRECTORY


def test_group_by_cik_only() -> None:
    rows = [
        [42, "Example Inc.", "TEST.B", None],
        ["0000000042", "example inc.", "test-a", "X"],
        [42, "Example Inc.", "TEST-A", "X"],
        [42, "Example Inc.", "TEST-A", "Y"],
        [43, "Example Inc.", "TEST-A", "X"],
    ]
    entries = parse_company_directory({**DIRECTORY, "data": rows})
    companies = group_listings(entries)
    assert companies == group_listings(entries[::-1])
    first, second = companies
    assert (first.cik, second.cik) == ("0000000042", "0000000043")
    assert [(item.ticker, item.exchange) for item in first.listings] == [
        ("TEST-A", "X"),
        ("TEST-A", "Y"),
        ("TEST.B", None),
    ]
    assert second.listings == (first.listings[0],)


def test_same_cik_with_conflicting_names_rejects_snapshot() -> None:
    rows = [[42, "Example", "ONE", None], ["0000000042", "Different", "TWO", None]]
    with pytest.raises(SecAccessError, match="Conflicting"):
        parse_company_directory({**DIRECTORY, "data": rows})
