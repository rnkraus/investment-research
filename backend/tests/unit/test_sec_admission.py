"""Shared SEC admission, using a synthetic Redis clock and no network."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from unittest.mock import Mock, patch

import pytest
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from investment_research.infrastructure.sec import SecHttpClient
from investment_research.modules.sec import SecAccessError, SecRateLimitedError
from investment_research.settings_models import SecClientSettings

SETTINGS = SecClientSettings(contact_email="research@example.test", max_retries=0)


class SlotStore:
    """Model Redis SET NX PX with one shared clock across independent clients."""

    def __init__(self) -> None:
        self.now_ms = 0
        self.expires: dict[str, int] = {}
        self.lock = Lock()

    def reserve(self, key: str, value: str, *, nx: bool, px: int) -> bool | None:
        assert nx and value == "1" and px == 201
        with self.lock:
            if self.expires.get(key, 0) > self.now_ms:
                return None
            self.expires[key] = self.now_ms + px
            return True

    def client(self) -> SecHttpClient:
        redis = Mock(spec=Redis)
        redis.set.side_effect = self.reserve
        return SecHttpClient(SETTINGS, redis=redis)


def test_shared_slots_survive_failed_attempts_and_cross_second_boundaries() -> None:
    store = SlotStore()
    first, second = store.client(), store.client()
    with patch("investment_research.infrastructure.sec.HTTPSConnection") as factory:
        factory.return_value.connect.side_effect = TimeoutError()
        for start in (950, 1151, 1352, 1553, 1754):
            store.now_ms = start
            with pytest.raises(SecAccessError, match="transport"):
                first.company_tickers()
            store.now_ms = start + 200
            with pytest.raises(SecRateLimitedError):
                second.submissions("42")
        assert factory.call_count == 5
        store.now_ms = 1955
        with pytest.raises(SecAccessError, match="transport"):
            second.submissions("42")
        assert factory.call_count == 6
        assert len(store.expires) == 1


def test_parallel_callers_share_one_slot() -> None:
    store = SlotStore()
    barrier = Barrier(8)

    def attempt(index: int) -> bool:
        client = store.client()
        barrier.wait(timeout=5)
        try:
            client.submissions(str(index + 1))
        except SecRateLimitedError:
            return False
        except SecAccessError as error:
            assert "transport" in str(error)
            return True
        pytest.fail("unexpected SEC response")

    with patch("investment_research.infrastructure.sec.HTTPSConnection") as factory:
        factory.return_value.connect.side_effect = TimeoutError()
        with ThreadPoolExecutor(max_workers=8) as pool:
            assert sum(pool.map(attempt, range(8))) == 1
        factory.assert_called_once()


@pytest.mark.parametrize(
    "reply",
    [RedisConnectionError("internal detail"), RedisTimeoutError(), OSError(), False, 1, b"OK"],
)
def test_admission_failures_never_connect(reply: object) -> None:
    redis = Mock(spec=Redis)
    if isinstance(reply, Exception):
        redis.set.side_effect = reply
    else:
        redis.set.return_value = reply
    client = SecHttpClient(SETTINGS, redis=redis)
    with patch("investment_research.infrastructure.sec.HTTPSConnection") as factory:
        with pytest.raises(SecAccessError, match="admission") as error:
            client.company_tickers()
        assert not isinstance(error.value, SecRateLimitedError)
        assert "internal detail" not in str(error.value)
        factory.assert_not_called()
        redis.set.assert_called_once()


def test_invalid_input_consumes_no_slot() -> None:
    redis = Mock(spec=Redis)
    with pytest.raises(ValueError, match="CIK"):
        SecHttpClient(SETTINGS, redis=redis).submissions("../")
    redis.set.assert_not_called()
