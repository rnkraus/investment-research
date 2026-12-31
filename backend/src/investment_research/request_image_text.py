"""Explicit local command that requests the image text of PDFs already in the archive.

New documents need no command. Without an option it only counts. The worker reads the requested
documents one page at a time if its setting for image text is on.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from investment_research.infrastructure.database.image_text import PostgresImageTextStore
from investment_research.infrastructure.database.session import (
    create_database_engine,
    create_session_factory,
)
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.settings import load_database_settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--apply", action="store_true", help="request all missing documents")
    choice.add_argument("--retry-failed", action="store_true", help="read failed pages again")
    arguments = parser.parse_args(argv)
    try:
        engine = create_database_engine(load_database_settings())
        try:
            store = PostgresImageTextStore(create_session_factory(engine))
            context = FixedLocalIdentityContextProvider().resolve()
            result = {"missing": store.count_missing(context)}
            now = datetime.now(UTC)
            if arguments.retry_failed:
                result["reopened"] = store.retry_failed(context, now=now)
            elif arguments.apply:
                result["requested"] = 0
                while added := store.request_missing(context, captured_since=None, now=now):
                    result["requested"] += added
        finally:
            engine.dispose()
    except Exception as error:
        # Database errors may contain connection details.
        print(f"Image text request stopped ({type(error).__name__}).", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
