"""Export or verify the deterministic FastAPI OpenAPI contract."""

import argparse
import json
from pathlib import Path

from fastapi.openapi.utils import get_openapi

from investment_research import __version__
from investment_research.api.routes.processing import html_router
from investment_research.api.routes.sec import router as sec_router
from investment_research.api.routes.sec_evidence import archive_reader, create_sec_evidence_router
from investment_research.main import create_app
from investment_research.settings import ApiSettings

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = REPOSITORY_ROOT / "frontend/src/lib/api/generated/openapi.json"
SEC_OUTPUT = DEFAULT_OUTPUT.with_name("sec-openapi.json")


def render_sec_openapi() -> str:
    """Describe optional capabilities without constructing clients or starting a runtime."""
    schema = get_openapi(
        title="Investment Research Archive - optional SEC endpoints",
        version=__version__,
        description=(
            "Discovery and import require SEC configuration. HTML evidence routes require "
            "HTML research capability. Check runtime availability before submitting imports."
        ),
        routes=[
            *sec_router.routes,
            *archive_reader.routes,
            *create_sec_evidence_router().routes,
            *html_router.routes,
        ],
    )
    return f"{json.dumps(schema, indent=2, sort_keys=True)}\n"


def render_openapi() -> str:
    """Render a stable JSON representation of the application contract."""

    schema = create_app(ApiSettings(environment="test")).openapi()
    return f"{json.dumps(schema, indent=2, sort_keys=True)}\n"


def main() -> int:
    """Write the schema or fail when the committed schema is stale."""

    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--sec", action="store_true", help="Export only optional SEC routes")
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()

    output = arguments.output or (SEC_OUTPUT if arguments.sec else DEFAULT_OUTPUT)
    rendered = render_sec_openapi() if arguments.sec else render_openapi()
    if arguments.check:
        if not output.is_file() or output.read_text() != rendered:
            parser.error("the committed OpenAPI contract is missing or out of date")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
