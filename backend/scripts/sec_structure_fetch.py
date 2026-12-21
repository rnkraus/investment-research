"""Private pipe producer for three pinned selections. Never run as a standalone report."""

import os
import signal
import sys
from contextlib import redirect_stdout
from dataclasses import replace
from http.client import HTTPResponse
from time import monotonic

from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure.sec import open_sec_redis
from investment_research.infrastructure.sec_download import SecOriginalDownloader, _SuffixProbe
from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.downloads import SecTransferBudget
from investment_research.modules.sec.filing_index import original_path
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.settings import load_scheduler_settings, load_sec_client_settings
from investment_research.settings_models import SecClientSettings
from scripts.verify_sec_transfer import CASES, COMPARISONS, Case, FreshMetadata, select

TARGETS = {
    **{
        c.name: (replace(c, preferred=COMPARISONS[c.name][0]), COMPARISONS[c.name][1])
        for c in CASES
    },
    "IREN-8-K-EX-99.1": (
        Case("IREN-8-K-EX-99.1", "0001878848", "8-K", "EX-99.1", "0001878848-26-000014"),
        2,
    ),
}


class _Buffer(_SuffixProbe):
    """Reuse the bounded transport callback without modifying product downloads."""

    def reset(self, response: HTTPResponse) -> None:
        self.body = bytearray()

    def observe(self, block: bytes) -> None:
        self.body.extend(block)


def fetch(settings: SecClientSettings, redis: Redis, case: Case, sequence: int) -> bytes | None:
    settings = settings.model_copy(update={"max_retries": 0})
    metadata = FreshMetadata(settings, redis)
    with metadata.operation() as reader, redirect_stdout(None):
        target = select(reader, case, pinned=True)
    if not target or target.document.sequence != sequence:
        return None
    size = target.document.size_bytes
    if not size or size > MAX_HTML:
        return None
    budget = SecTransferBudget(
        reserved_bytes=MAX_HTML, upload_limit=MAX_HTML, parser_limit=MAX_HTML
    )
    sink = _Buffer()
    downloader = SecOriginalDownloader(settings, redis=redis)
    received, _ = downloader._transfer(
        original_path(target), None, budget, monotonic() + 30, None, sink
    )
    if received != len(sink.body) or received != budget.charged_bytes:
        return None
    return size.to_bytes(4) + sink.body


def main() -> int:
    if os.environ.get("CI") or sys.stdout.isatty() or sys.stdin.isatty():
        return 2
    signal.alarm(75)
    command = sys.stdin.buffer.read(64)
    try:
        settings = load_sec_client_settings(env_file=None)
        with open_sec_redis(load_scheduler_settings()) as redis:
            if command == b"check":
                return 0 if redis.ping() else 2
            for name, (case, sequence) in TARGETS.items():
                if command == f"pair:{name}".encode():
                    frame = fetch(settings, redis, case, sequence)
                    if frame is None:
                        return 3
                    sys.stdout.buffer.write(frame)
                    return 0
    except SecAccessError, RedisError, OSError, ValueError, RuntimeError:
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
