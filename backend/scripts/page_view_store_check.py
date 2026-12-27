"""Check the page view slot script against an empty, disposable Redis on this computer."""

import argparse
from typing import cast
from uuid import UUID, uuid4

from redis import Redis

from investment_research.infrastructure.page_view_store import (
    FAILED_SECONDS,
    PAGE_VIEW_BYTES,
    PAGE_VIEW_SLOTS,
    READY_SECONDS,
    RENDERING_SECONDS,
    WAITING_SECONDS,
    RedisPageViewStore,
)
from investment_research.modules.evidence.page_view import ClaimOutcome, PageViewKey
from investment_research.modules.processing.page_view import PNG_SIGNATURE, PageRegion, PageView

MAX_USED_BYTES = 24 * 1024**2


def _key() -> PageViewKey:
    return PageViewKey(
        workspace_id=UUID(int=2), document_version_id=uuid4(), evidence_span_id=uuid4()
    )


def _view(image_bytes: int) -> PageView:
    size = (100).to_bytes(4, "big") * 2
    return PageView(
        page_number=1,
        width=100,
        height=100,
        passage="LOCATED",
        regions=(PageRegion(left=0.1, top=0.1, right=0.2, bottom=0.2),),
        image_png=(PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + size).ljust(image_bytes, b"\xff"),
    )


def _require(condition: bool, rule: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {rule}")
    print(f"ok: {rule}")


def check(redis: Redis) -> None:
    """Exercise every slot transition. The caller guarantees an empty database."""

    store = RedisPageViewStore(redis)

    def lifetime(key: PageViewKey) -> int:
        for name in store.keys[:-1]:
            if cast(bytes | None, redis.hget(name, "id")) == str(key).encode():
                return cast(int, redis.ttl(name))
        return 0

    def within(key: PageViewKey, seconds: int) -> bool:
        return seconds - 5 <= lifetime(key) <= seconds

    keys = [_key() for _ in range(PAGE_VIEW_SLOTS)]
    view = _view(PAGE_VIEW_BYTES * 3 // 4 - 1024)
    _require(
        all(store.claim(key) == (ClaimOutcome.CLAIMED, None) for key in keys),
        "every slot can be reserved",
    )
    _require(within(keys[0], WAITING_SECONDS), "a waiting slot expires")
    _require(store.claim(keys[0])[0] is ClaimOutcome.PENDING, "a second request waits")
    _require(store.claim(_key())[0] is ClaimOutcome.FULL, "waiting slots are never replaced")

    _require(store.begin(keys[0]), "rendering keeps a reserved slot")
    _require(within(keys[0], RENDERING_SECONDS), "a rendering slot expires")
    for key in keys:
        store.publish(key, view)
    _require(
        all(store.claim(key) == (ClaimOutcome.READY, view) for key in keys),
        "large views round-trip unchanged",
    )
    _require(within(keys[0], READY_SECONDS), "a stored view expires")
    used = cast(dict[str, int], redis.info("memory"))["used_memory"]
    _require(used <= MAX_USED_BYTES, f"full store stays small ({used / 1024**2:.1f} MiB used)")
    _require(not store.begin(keys[0]), "a finished view is not rendered again")

    newest = _key()
    _require(store.claim(newest)[0] is ClaimOutcome.CLAIMED, "a finished view makes room")
    _require(lifetime(keys[0]) == 0, "the oldest finished view is replaced")
    _require(
        store.claim(keys[1]) == (ClaimOutcome.READY, view), "newer finished views stay in place"
    )
    store.publish(keys[0], view)
    _require(lifetime(keys[0]) == 0, "a late result cannot take a slot")

    store.fail(newest)
    _require(store.claim(newest) == (ClaimOutcome.FAILED, None), "a failure ends the wait")
    _require(within(newest, FAILED_SECONDS), "a failure expires")

    released, oversized = _key(), _key()
    store.claim(released)
    store.release(released)
    _require(lifetime(released) == 0, "a refused job frees its slot")
    store.claim(oversized)
    store.publish(oversized, _view(PAGE_VIEW_BYTES))
    _require(store.claim(oversized) == (ClaimOutcome.FAILED, None), "a too large view is dropped")

    names = {name.decode() for name in cast(list[bytes], redis.keys("*"))}
    _require(names <= set(store.keys), "only the fixed keys exist")
    _require(all(cast(int, redis.ttl(name)) > 0 for name in names), "every key expires")


def main() -> None:
    """Refuse a Redis that holds anything, so application jobs stay untouched."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    port = parser.parse_args().port
    if port == 6379:
        raise SystemExit("use a disposable Redis on another port")
    with Redis(host="127.0.0.1", port=port, socket_timeout=5) as redis:
        if redis.dbsize():
            raise SystemExit("this Redis is not empty")
        check(redis)
    print("page view store: all checks passed")


if __name__ == "__main__":
    main()
