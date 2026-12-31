"""Bounds and failure mapping of the Redis adapter.

`scripts.page_view_store_check` runs the slot script itself against a real Redis.
"""

from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError

from investment_research.infrastructure import page_view_store
from investment_research.infrastructure.page_view_store import (
    PAGE_VIEW_BYTES,
    PAGE_VIEW_SLOTS,
    RedisPageViewStore,
)
from investment_research.modules.evidence.page_view import (
    ClaimOutcome,
    PageViewKey,
    PageViewStoreError,
)
from tests.unit.test_evidence_resolution import SPAN_ID, VERSION_ID, WORKSPACE_ID
from tests.unit.test_page_view_service import make_view

KEY = PageViewKey(
    workspace_id=WORKSPACE_ID, document_version_id=VERSION_ID, evidence_span_id=SPAN_ID
)


def test_every_call_names_only_the_fixed_keys_and_identifiers() -> None:
    redis = Mock()
    redis.eval.return_value = [b"CLAIMED", b""]
    store = RedisPageViewStore(redis)

    assert store.claim(KEY) == (ClaimOutcome.CLAIMED, None)

    _, count, *arguments = redis.eval.call_args.args
    assert count == PAGE_VIEW_SLOTS + 1
    assert tuple(arguments[:count]) == store.keys
    assert arguments[count:] == [
        "claim",
        f"pypdfium2-5.16.1-page-view-v1:{WORKSPACE_ID}:{VERSION_ID}:{SPAN_ID}",
        "120",
        "",
    ]


def test_published_view_round_trips() -> None:
    redis = Mock()
    redis.eval.return_value = [b"OK", b""]
    store = RedisPageViewStore(redis)
    store.publish(KEY, make_view())
    *_, op, _, seconds, value = redis.eval.call_args.args
    assert (op, seconds) == ("READY", "600")

    redis.eval.return_value = [b"READY", value.encode()]
    assert store.claim(KEY) == (ClaimOutcome.READY, make_view())


def test_oversized_view_is_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_view_store, "PAGE_VIEW_BYTES", 10)
    redis = Mock()
    redis.eval.return_value = [b"OK", b""]
    RedisPageViewStore(redis).publish(KEY, make_view())
    *_, op, _, _, value = redis.eval.call_args.args
    assert (op, value) == ("FAILED", "")


@pytest.mark.parametrize(
    "result",
    [
        None,
        [b"READY"],
        ["READY", b""],
        [b"READY", b"{}"],
        [b"UNKNOWN", b""],
        [b"READY", b"x" * (PAGE_VIEW_BYTES + 1)],
    ],
)
def test_invalid_results_fail_closed(result: object) -> None:
    redis = Mock()
    redis.eval.return_value = result
    with pytest.raises(PageViewStoreError):
        RedisPageViewStore(redis).claim(KEY)


@pytest.mark.parametrize("error", [RedisError("synthetic-secret"), OSError("synthetic-secret")])
def test_unavailable_redis_is_reported_without_details(error: Exception) -> None:
    redis = Mock()
    redis.eval.side_effect = error
    with pytest.raises(PageViewStoreError) as raised:
        RedisPageViewStore(redis).begin(KEY)
    assert "synthetic-secret" not in str(raised.value)
