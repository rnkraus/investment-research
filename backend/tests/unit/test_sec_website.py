"""Website configuration and delivery checks without live connections."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError

from investment_research.infrastructure.sec_readiness import KEY, TTL, SecDeliverySignal
from investment_research.main import create_app
from investment_research.settings import (
    ApiSettings,
    SecClientSettings,
    SecRuntimeSettings,
    WorkerSettings,
    load_api_settings,
    load_worker_settings,
)
from tests.unit.test_sec_http import CONTACT

MODE = "INVESTMENT_RESEARCH_SEC_MODE"
EMAIL = "INVESTMENT_RESEARCH_SEC_CONTACT_EMAIL"


def test_contact_alone_does_not_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setenv(EMAIL, CONTACT)
    assert load_api_settings(env_file=None).sec is None
    assert load_worker_settings(env_file=None).sec is None


@pytest.mark.parametrize("mode", ["browse", "pdf"])
def test_explicit_mode_and_private_contact(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv(MODE, mode)
    monkeypatch.setenv(EMAIL, CONTACT)
    monkeypatch.setenv("INVESTMENT_RESEARCH_SEC_CATEGORY", "earnings_brief")
    api = load_api_settings(env_file=None)
    worker = load_worker_settings(env_file=None)
    assert api.sec == worker.sec and api.sec is not None and api.sec.mode == mode
    assert worker.sec_category == ("earnings_brief" if mode == "pdf" else None)
    assert CONTACT not in repr(api) + repr(worker)
    paths = create_app(api).openapi()["paths"]
    assert "/api/v1/sec/limits" in paths and CONTACT not in str(paths)


@pytest.mark.parametrize(
    "mode,email", [("html", CONTACT), ("test_html", CONTACT), ("pdf", ""), ("browse", "invalid")]
)
def test_invalid_opt_in_fails_closed(
    monkeypatch: pytest.MonkeyPatch, mode: str, email: str
) -> None:
    monkeypatch.setenv(MODE, mode)
    monkeypatch.setenv(EMAIL, email)
    for load in (load_api_settings, load_worker_settings):
        with pytest.raises(ValueError):
            load(env_file=None)


def test_local_html_requires_live_containers_and_keeps_chat_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(MODE, "local_html")
    monkeypatch.setenv(EMAIL, CONTACT)
    for name, value in {
        "ENVIRONMENT": "development",
        "RUNTIME_LOCATION": "container",
        "API_HOST": "0.0.0.0",
        "SEC_CATEGORY": "earnings_brief",
        "PARSER_ENDPOINT_URL": "http://parser:8100",
        "PROVIDER_MONTHLY_BUDGET_MICRO_USD": "5000000",
        "PINECONE_INDEX_HOST": "synthetic-index.example.svc.pinecone.io",
        "OPENAI_QUERY_API_KEY": "synthetic",
        "OPENAI_GENERATION_API_KEY": "synthetic",
        "OPENAI_DOCUMENT_API_KEY": "synthetic",
        "PINECONE_QUERY_API_KEY": "synthetic",
        "PINECONE_INDEX_API_KEY": "synthetic",
    }.items():
        monkeypatch.setenv(f"INVESTMENT_RESEARCH_{name}", value)
    api = load_api_settings(env_file=None)
    worker = load_worker_settings(env_file=None)
    runtime = api.sec
    assert runtime is not None and runtime == worker.sec
    assert worker.sec_category == "earnings_brief"
    for settings in (api, worker):
        assert runtime.permits_html(settings)
        assert not runtime.permits_html_research(settings)
        for override in (
            {"runtime_location": "host"},
            {"environment": "test"},
            {"processing_profile": "m0-regression"},
            {"provider_monthly_budget_micro_usd": None},
            {"acceptance_dense_index_path": Path("test-only")},
        ):
            with pytest.raises(ValueError, match="Local SEC HTML"):
                runtime.permits_html(settings.model_copy(update=override))
    for field in ("indexing_providers", "sec_category", "parser_endpoint_url"):
        with pytest.raises(ValueError, match="Local SEC HTML"):
            runtime.permits_html(worker.model_copy(update={field: None}))
    paths = create_app(api).openapi()["paths"]
    assert "/api/v1/sec/limits" in paths
    assert "/api/v1/evidence-spans/{evidence_span_id}" in paths
    assert "/api/v1/answers/{answer_id}/evidence-spans/{span_id}" not in paths
    assert "/api/v1/incognito/evidence-spans/{reference}" not in paths
    monkeypatch.setenv(MODE, "local_html_chat")
    monkeypatch.setenv("INVESTMENT_RESEARCH_RESEARCH_PROFILE", "m1-5-citable-units")
    chat = load_api_settings(env_file=None)
    assert chat.sec and chat.sec.permits_html_research(chat)
    with pytest.raises(ValueError, match=r"M1\.5"):
        chat.sec.permits_html_research(chat.model_copy(update={"research_profile": "m1"}))
    with pytest.raises(ValueError, match=r"M1\.5"):
        chat.sec.permits_html_research(worker)
    paths = create_app(chat).openapi()["paths"]
    assert "/api/v1/incognito/evidence-spans/{reference}" in paths
    assert "/api/v1/answers/{answer_id}/evidence-spans/{span_id}" in paths


def test_programmatic_html_requires_isolated_index() -> None:
    client = SecClientSettings(contact_email=CONTACT)
    runtime = SecRuntimeSettings(mode="test_html", client=client)
    for settings in (
        ApiSettings(),
        WorkerSettings(),
        ApiSettings(environment="test"),
        WorkerSettings(environment="test"),
    ):
        with pytest.raises(ValueError, match="isolated M1"):
            runtime.permits_html(settings)


def test_delivery_requires_recent_matching_worker() -> None:
    redis = Mock()
    client = SecClientSettings(contact_email=CONTACT)
    signal = SecDeliverySignal(redis, client, 4096)
    redis.get.return_value = None
    assert not signal.ready()
    signal.renew()
    key, value = redis.set.call_args.args
    assert key == KEY and CONTACT.encode() not in value
    assert redis.set.call_args.kwargs == {"ex": TTL} and TTL == 60
    redis.get.return_value = value
    assert signal.ready()
    html = SecDeliverySignal(redis, client, 4096, html=True)
    assert not html.ready() and html.html_max_bytes == 4096
    assert SecDeliverySignal(redis, client, 2**25, html=True).html_max_bytes == 4 * 1024 * 1024
    assert not SecDeliverySignal(redis, client, 8192).ready()
    other = SecClientSettings(contact_email="other@example.test")
    assert not SecDeliverySignal(redis, other, 4096).ready()
    redis.get.return_value = None
    assert not signal.ready()
    redis.get.side_effect = redis.set.side_effect = RedisError()
    signal.renew()
    assert not signal.ready()


def test_html_evidence_routes_only_in_isolated_composition(tmp_path: Path) -> None:
    client = SecClientSettings(contact_email=CONTACT)
    routes = {
        "/api/v1/answers/{answer_id}/evidence-spans/{span_id}",
        "/api/v1/incognito/evidence-spans/{reference}",
    }
    for mode in ("pdf", "browse", "test_html"):
        settings = ApiSettings(
            environment="test",
            processing_profile="m1",
            acceptance_dense_index_path=tmp_path / "isolated-test-index",
            provider_monthly_budget_micro_usd=1000000,
            sec=SecRuntimeSettings(mode=mode, client=client),
        )
        paths = set(create_app(settings).openapi()["paths"])
        assert paths & routes == (routes if mode == "test_html" else set())
