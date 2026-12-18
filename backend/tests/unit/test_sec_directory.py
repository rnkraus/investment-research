"""Public issuer identities and SEC directory validation without live access."""

import json
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError
from redis import Redis

from investment_research.infrastructure import sec
from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import SecIssuer, SecListing, normalize_cik
from investment_research.modules.sec.directory import parse_company_directory
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_http import CONTACT, DIRECTORY, respond


@pytest.mark.parametrize("value", [42, "42", "0000000042"])
def test_cik_normalization(value: object) -> None:
    assert normalize_cik(value) == "0000000042"
    assert normalize_cik(9999999999) == "9999999999"


@pytest.mark.parametrize(
    "value",
    [
        None,
        False,
        True,
        0,
        "0",
        "0000000000",
        -1,
        42.0,
        10**10,
        "",
        " 42",
        "42\n",
        "+42",
        "00000000042",
        "\uff14\uff12",
        "../42",
        "1_2",
        "CIK42",
    ],
)
def test_invalid_cik(value: object) -> None:
    with pytest.raises(ValueError, match="CIK"):
        normalize_cik(value)
    with pytest.raises(ValidationError):
        SecIssuer.model_validate({"cik": value, "name": "Example"})


def test_reordered_fields_preserve_each_listing_and_distinct_issuers() -> None:
    rows = parse_company_directory(
        {
            "fields": ["exchange", "ticker", "new", "name", "cik"],
            "data": [
                ["Test Exchange", "test-a", 1, "  Cafe\u0301    Inc. ", 42],
                [None, "TEST.B", 2, "Café Inc.", "0000000042"],
                ["Other Exchange", "TEST.B", 3, "Café Inc.", 43],
            ],
        }
    )
    first, second, third = rows
    assert first.issuer == second.issuer == SecIssuer(cik="42", name="Café Inc.")
    assert first.listing == SecListing(ticker="TEST-A", exchange="Test Exchange")
    assert second.listing == SecListing(ticker="TEST.B", exchange=None)
    assert third.issuer.cik == "0000000043"
    assert third.listing.ticker == second.listing.ticker
    with pytest.raises(ValidationError, match="frozen"):
        first.issuer.name = "Changed"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"fields": DIRECTORY["fields"], "data": []},
        {"fields": ["cik", "name", "ticker"], "data": [[42, "Test", "T"]]},
        {
            "fields": ["cik", "name", "ticker", "exchange", "name"],
            "data": [[42, "A", "B", "C", "D"]],
        },
        {"fields": ["cik", "name", "ticker", "exchange", []], "data": [[]]},
        {"fields": DIRECTORY["fields"], "data": [[42, "Test", "T"]]},
        {"fields": DIRECTORY["fields"], "data": ["ABCD"]},
    ],
)
def test_bad_structure(payload: dict[str, object]) -> None:
    with pytest.raises(SecAccessError):
        parse_company_directory(payload)


@pytest.mark.parametrize(
    ("column", "bad"),
    [
        (0, True),
        (1, " "),
        (1, "x\u200by"),
        (1, "x" * 201),
        (2, None),
        (2, "BAD/TICKER"),
        (2, "A B"),
        (3, 42),
        (3, "invalid\nexchange"),
    ],
)
def test_bad_row_invalidates_whole_response(column: int, bad: object) -> None:
    row: list[object] = [43, "Untrusted Name", "OTHER", "Test"]
    row[column] = bad
    with pytest.raises(SecAccessError, match="entry") as error:
        parse_company_directory(
            {
                "fields": DIRECTORY["fields"],
                "data": [[42, "Valid", "TEST", None], row],
            }
        )
    assert "Untrusted Name" not in str(error.value)
    assert error.value.__suppress_context__


def test_bad_cache_entry_revalidated_and_bad_http_response_never_stored() -> None:
    redis = Mock(spec=Redis)
    invalid = json.dumps({"fields": DIRECTORY["fields"], "data": [[False, "A", "B", "C"]]}).encode()
    redis.getrange.return_value = invalid
    redis.set.return_value = True
    client = sec.SecHttpClient(SecClientSettings(contact_email=CONTACT), redis=redis)
    with patch.object(sec, "HTTPSConnection") as factory:
        respond(factory.return_value, invalid, b"Content-Type: application/json\r\n")
        with pytest.raises(SecAccessError, match="entry"):
            client.company_tickers()
        factory.assert_called_once()
    redis.set.assert_called_once()
    redis.setex.assert_not_called()
