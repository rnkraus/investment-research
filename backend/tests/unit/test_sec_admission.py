"""Shared SEC admission, using a synthetic Redis clock and no network."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from unittest.mock import Mock, patch

import pytest
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from investment_research.infrastructure import sec
from investment_research.infrastructure.sec import SecHttpClient
from investment_research.infrastructure.sec_issuer_cache import _ISSUER
from investment_research.modules.sec import SecAccessError, SecRateLimitedError
from investment_research.settings_models import SecClientSettings

SETTINGS = SecClientSettings(contact_email="research@example.test", max_retries=0)


class SlotStore:
    """Model Redis SET NX PX with one shared clock across independent clients."""

    def __init__(self) -> None:
        self.now_ms = 0
        self.expires: dict[str, int] = {}
        self.lock = Lock()

    def reserve(self, script: str, count: int, key: str, px: str) -> int:
        assert (script, count, key, px) == (sec._RESERVE_SLOT, 1, sec._ADMISSION_KEY, "201")
        with self.lock:
            if self.expires.get(key, 0) > self.now_ms:
                return self.expires[key] - self.now_ms
            self.expires[key] = self.now_ms + int(px)
            return 0

    def client(self) -> Redis:
        redis = Mock(spec=Redis)
        redis.eval.side_effect = lambda script, *args: (
            [b"", b""] if script == _ISSUER else self.reserve(script, *args)
        )
        return redis


def test_shared_slots_survive_failed_attempts_and_cross_second_boundaries() -> None:
    store = SlotStore()
    first, second = store.client(), store.client()
    with patch.object(sec, "HTTPSConnection") as factory:
        factory.return_value.connect.side_effect = TimeoutError()
        for start in (950, 1151, 1352, 1553, 1754):
            store.now_ms = start
            with pytest.raises(SecAccessError, match="transport"):
                SecHttpClient(SETTINGS, redis=first).company_tickers()
            store.now_ms = start + 200
            with pytest.raises(sec._SlotBusyError) as busy:
                sec._require_admission(second)
            assert busy.value.milliseconds == 1
        assert factory.call_count == 5
        store.now_ms = 1955
        with pytest.raises(SecAccessError, match="transport"):
            SecHttpClient(SETTINGS, redis=second).submissions("42")
        assert factory.call_count == 6
        assert len(store.expires) == 1


def test_parallel_callers_share_one_slot() -> None:
    store = SlotStore()
    barrier = Barrier(8)

    def attempt(index: int) -> bool:
        client = store.client()
        barrier.wait(timeout=5)
        try:
            sec._require_admission(client)
        except SecRateLimitedError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1


def test_short_wait_with_retries_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    store = SlotStore()
    first, second = store.client(), store.client()
    sec._require_admission(first)
    store.now_ms = 80
    waits: list[float] = []

    def advance(delay: float) -> None:
        waits.append(delay)
        store.now_ms += round(delay * 1000)

    monkeypatch.setattr(sec, "sleep", advance)
    with patch.object(sec, "HTTPSConnection") as factory:
        factory.return_value.connect.side_effect = TimeoutError()
        with pytest.raises(SecAccessError, match="transport"):
            SecHttpClient(SETTINGS, redis=second).submissions("42")
        assert waits == [0.121]
        assert store.now_ms == 201
        factory.assert_called_once()


@pytest.mark.parametrize(
    "reply",
    [
        RedisConnectionError("internal detail"),
        RedisTimeoutError(),
        OSError(),
        False,
        True,
        None,
        -1,
        -2,
        0.0,
        b"OK",
    ],
)
def test_admission_failures_never_connect(reply: object) -> None:
    redis = Mock(spec=Redis)
    if isinstance(reply, Exception):
        redis.eval.side_effect = reply
    else:
        redis.eval.return_value = reply
    client = SecHttpClient(SETTINGS, redis=redis)
    with patch("investment_research.infrastructure.sec.HTTPSConnection") as factory:
        with pytest.raises(SecAccessError, match="admission") as error:
            client.company_tickers()
        assert not isinstance(error.value, SecRateLimitedError)
        assert "internal detail" not in str(error.value)
        factory.assert_not_called()
        redis.eval.assert_called_once()


def test_invalid_input_consumes_no_slot() -> None:
    redis = Mock(spec=Redis)
    with pytest.raises(ValueError, match="CIK"):
        SecHttpClient(SETTINGS, redis=redis).submissions("../")
    redis.eval.assert_not_called()
