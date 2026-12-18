"""Public company discovery through the real SEC adapter with synthetic I/O."""

import json
from contextlib import nullcontext
from unittest.mock import Mock, patch

import pytest
from redis import Redis

from investment_research.infrastructure.sec import SecHttpClient
from investment_research.modules.sec import SecAccessError, SecHttpError, SecMetadataReader
from investment_research.modules.sec.application import SecCompanyService
from investment_research.modules.sec.contracts import SecCompanyQuery
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_http import CONTACT, DIRECTORY, respond


def test_search_then_resolve_from_shared_directory_without_submissions() -> None:
    redis = Mock(spec=Redis)
    redis.getrange.return_value = b""
    redis.eval.return_value = 0
    settings = SecClientSettings(contact_email=CONTACT)
    service = SecCompanyService(SecHttpClient(settings, redis=redis))
    rows = [
        [42, "Example Inc.", "TEST-A", "X"],
        [42, "Example Inc.", "TEST-B", "X"],
        [43, "Example Holdings", "OTHER", "Y"],
    ]
    with patch("investment_research.infrastructure.sec.HTTPSConnection") as https:
        respond(
            https.return_value,
            json.dumps({**DIRECTORY, "data": rows}).encode(),
            b"Content-Type: application/json\r\n",
        )
        page = service.search_companies(SecCompanyQuery(term="example"))
        assert page.total == 2
        redis.getrange.return_value = redis.setex.call_args.args[2]
        other = SecCompanyService(SecHttpClient(settings, redis=redis))
        result = other.resolve_company(SecCompanyQuery(term="test-b"))
        assert result.status == "RESOLVED"
        assert result.company.cik == "0000000042"
        assert len(result.company.listings) == 2
        assert other.resolve_company(SecCompanyQuery(term="absent")).status == "NOT_FOUND"
        assert redis.getrange.call_count == 3
        redis.eval.assert_called_once()
        redis.setex.assert_called_once()
        https.assert_called_once()
        assert https.return_value.request.call_args.args == (
            "GET",
            "/files/company_tickers_exchange.json",
        )


def test_service_preserves_provider_failures() -> None:
    reader = Mock(spec=SecMetadataReader)
    reader.operation.side_effect = lambda: nullcontext(reader)
    reader.company_tickers.side_effect = [SecHttpError(503), {"fields": [], "data": []}]
    service = SecCompanyService(reader)
    query = SecCompanyQuery(term="Example")
    with pytest.raises(SecHttpError) as error:
        service.resolve_company(query)
    assert error.value.status == 503
    with pytest.raises(SecAccessError, match="structure"):
        service.search_companies(query)
    reader.submissions.assert_not_called()


def test_conflicting_names_never_reach_cache_or_resolution() -> None:
    redis = Mock(spec=Redis)
    redis.getrange.return_value = b""
    redis.eval.return_value = 0
    service = SecCompanyService(
        SecHttpClient(SecClientSettings(contact_email=CONTACT), redis=redis)
    )
    payload = {**DIRECTORY, "data": [[42, "First", "A", None], [42, "Second", "B", None]]}
    with patch("investment_research.infrastructure.sec.HTTPSConnection") as https:
        respond(
            https.return_value, json.dumps(payload).encode(), b"Content-Type: application/json\r\n"
        )
        with pytest.raises(SecAccessError, match="Conflicting"):
            service.resolve_company(SecCompanyQuery(term="First"))
        redis.setex.assert_not_called()
