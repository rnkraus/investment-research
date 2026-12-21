"""Local manual-import policy. SEC admission and metadata budgets stay in the reader."""

from typing import Final

MAX_IMPORT_ITEMS: Final = 100
MAX_MANIFEST_BYTES: Final = 128 * 1024
MAX_IMPORT_BYTES: Final = 100 * 1024 * 1024
MAX_OPEN_IMPORTS_PER_WORKSPACE: Final = 2
DOWNLOAD_TIMEOUT_SECONDS: Final = 30
MAX_AUTOMATIC_ATTEMPTS: Final = 3
MAX_MANUAL_RECOVERIES: Final = 1


def download_allowance(
    *, upload_limit: int, parser_limit: int, charged_bytes: int, reserved_bytes: int
) -> int:
    """Upper bound for a new reservation under the job lock, before opening HTTPS."""
    for value in (upload_limit, parser_limit, charged_bytes, reserved_bytes):
        if type(value) is not int or value < 0:
            raise ValueError("Invalid SEC import byte budget")
    remaining = MAX_IMPORT_BYTES - charged_bytes - reserved_bytes
    if remaining < 0:
        raise ValueError("SEC import byte budget exceeded")
    return min(upload_limit, parser_limit, remaining)
