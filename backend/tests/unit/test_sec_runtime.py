"""Offline composition checks for SEC configuration, transport and Redis lifecycle."""

from unittest.mock import patch

import pytest
from pydantic import SecretStr, ValidationError
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from investment_research.infrastructure import sec
from investment_research.modules.sec import SecAccessError
from investment_research.settings import ROOT_ENV_FILE, QueueSettings, load_sec_client_settings
from tests.unit.test_sec_http import CONTACT, DIRECTORY
from tests.unit.test_sec_retries import reply

CONTACT_KEY = "INVESTMENT_RESEARCH_SEC_CONTACT_EMAIL"
QUEUE = QueueSettings(redis_url=SecretStr("redis://:synthetic@127.0.0.1:6379/0"))


@pytest.mark.parametrize("contact", [None, "", "invalid", "a@b.test\r\nUnexpected: header"])
def test_contact_required_only_for_sec(
    monkeypatch: pytest.MonkeyPatch, contact: str | None
) -> None:
    if contact is None:
        monkeypatch.delenv(CONTACT_KEY, raising=False)
    else:
        monkeypatch.setenv(CONTACT_KEY, contact)
    with pytest.raises(ValidationError) as error:
        load_sec_client_settings(env_file=None)
    if contact:
        assert contact not in str(error.value)


def test_missing_broker_prevents_client_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTACT_KEY, CONTACT)
    with (
        patch.object(Redis, "from_url") as factory,
        pytest.raises(RuntimeError, match="Redis"),
        sec.open_sec_client(QueueSettings(), load_sec_client_settings(env_file=None)),
    ):
        pytest.fail("unexpected SEC client")
    factory.assert_not_called()


def test_runtime_retry_cache_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTACT_KEY, CONTACT)
    settings = load_sec_client_settings(env_file=None)
    assert CONTACT not in repr(settings)
    unavailable, success = reply(503), reply(200)
    with (
        patch.object(Redis, "from_url") as factory,
        patch.object(sec, "HTTPSConnection", side_effect=[unavailable, success]) as https,
        patch.object(sec, "sleep") as sleep,
    ):
        redis = factory.return_value.__enter__.return_value
        redis.eval.side_effect = [0, b"OK", 0]
        redis.getrange.return_value = b""
        with sec.open_sec_client(QUEUE, settings) as reader:
            assert reader.company_tickers() == DIRECTORY
            redis.getrange.return_value = redis.setex.call_args.args[2]
            assert reader.company_tickers() == DIRECTORY
        options = factory.call_args.kwargs
        assert options["socket_connect_timeout"] == options["socket_timeout"] == 2
        assert options["max_connections"] == 8
        assert https.call_count == 2
        assert redis.getrange.call_count == 3
        assert success.request.call_args.kwargs["headers"]["User-Agent"].endswith(CONTACT)
        sleep.assert_called_once_with(1)
        assert [c.args[0] for c in redis.eval.call_args_list] == [
            sec._RESERVE_SLOT,
            sec._EXTEND_SLOT,
            sec._RESERVE_SLOT,
        ]
        redis.setex.assert_called_once()
        factory.return_value.__exit__.assert_called_once()


def test_broker_failure_closes_pool_without_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTACT_KEY, CONTACT)
    with (
        patch.object(Redis, "from_url") as factory,
        patch.object(sec, "HTTPSConnection") as https,
    ):
        redis = factory.return_value.__enter__.return_value
        redis.getrange.side_effect = RedisConnectionError("synthetic broker failure")
        redis.eval.side_effect = RedisConnectionError("synthetic broker failure")
        with (
            pytest.raises(SecAccessError, match="admission"),
            sec.open_sec_client(QUEUE, load_sec_client_settings(env_file=None)) as reader,
        ):
            reader.submissions("42")
        https.assert_not_called()
        factory.return_value.__exit__.assert_called_once()


def test_local_contact_and_process_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CONTACT_KEY, raising=False)
    with patch(
        "investment_research.settings._read_local_values",
        return_value={CONTACT_KEY: "local@example.test"},
    ) as read:
        settings = load_sec_client_settings()
        read.assert_called_once_with(ROOT_ENV_FILE)
        assert settings.contact_email == "local@example.test"
        monkeypatch.setenv(CONTACT_KEY, CONTACT)
        assert load_sec_client_settings().contact_email == CONTACT
        read.assert_called_once()
