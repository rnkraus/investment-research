"""Explicit local command that gives short titles to SEC documents of earlier imports.

New imports need no command. Without an option it only lists the changes. It reads stored text
and never downloads a filing, processes a document again or calls a provider.
"""

import argparse
import sys
from collections.abc import Sequence

from investment_research.infrastructure.database.sec_titles import PostgresSecTitleStore
from investment_research.infrastructure.database.session import (
    create_database_engine,
    create_session_factory,
)
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.settings import load_database_settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="save the listed titles")
    arguments = parser.parse_args(argv)
    try:
        engine = create_database_engine(load_database_settings())
        try:
            store = PostgresSecTitleStore(create_session_factory(engine))
            context = FixedLocalIdentityContextProvider().resolve()
            changes = store.apply(context) if arguments.apply else store.preview(context)
        finally:
            engine.dispose()
    except Exception as error:
        # Database errors may contain connection details.
        print(f"Title assignment stopped ({type(error).__name__}).", file=sys.stderr)
        return 1
    for change in changes:
        print(change.shown)
        print(f"  in the list:      {change.title or 'form and date'}")
        print(f"  on the document:  {change.named}")
    print(f"{len(changes)} documents {'changed' if arguments.apply else 'would change'}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
