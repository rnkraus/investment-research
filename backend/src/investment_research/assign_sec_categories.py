"""Explicit local command that sorts SEC documents of earlier imports into categories.

New imports need no command. Without an option it only lists the changes. It reads stored text
and never downloads a filing, processes a document again or calls a provider.
"""

import argparse
import sys
from collections.abc import Sequence

from investment_research.infrastructure.database.sec_categories import PostgresSecCategoryStore
from investment_research.infrastructure.database.session import (
    create_database_engine,
    create_session_factory,
)
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.settings import load_database_settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--apply", action="store_true", help="save the listed categories")
    choice.add_argument(
        "--restore-legacy",
        action="store_true",
        help="set all newer categories back before starting an older application version",
    )
    arguments = parser.parse_args(argv)
    try:
        engine = create_database_engine(load_database_settings())
        try:
            store = PostgresSecCategoryStore(create_session_factory(engine))
            context = FixedLocalIdentityContextProvider().resolve()
            if arguments.restore_legacy:
                print(f"{store.restore_legacy(context)} documents set back.")
                return 0
            changes = store.apply(context) if arguments.apply else store.preview(context)
        finally:
            engine.dispose()
    except Exception as error:
        # Database errors may contain connection details.
        print(f"Category assignment stopped ({type(error).__name__}).", file=sys.stderr)
        return 1
    for change in changes:
        print(f"{change.category.value:22} {change.title}")
    print(f"{len(changes)} documents {'changed' if arguments.apply else 'would change'}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
