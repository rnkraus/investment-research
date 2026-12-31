"""Convert a few pages with Docling, without OCR. Runs offline in the test container.

The answer contains Docling's own document. The trial on the host reads the cells from it,
so another reading needs no second conversion.
"""

import json
import signal
import sys
from contextlib import redirect_stdout
from importlib import import_module
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from time import perf_counter
from typing import Any

MAX_BYTES = 25 * 1024**2
THREADS = 4
PACKAGES = ("docling-slim", "docling-core", "docling-ibm-models", "docling-parse", "pypdfium2")


def converter(models: Path) -> Any:
    """Load the local layout and table models."""
    base: Any = import_module("docling.datamodel.base_models")
    options: Any = import_module("docling.datamodel.pipeline_options")
    accelerator: Any = import_module("docling.datamodel.accelerator_options")
    docling: Any = import_module("docling.document_converter")
    pipeline = options.PdfPipelineOptions(
        artifacts_path=models,
        accelerator_options=accelerator.AcceleratorOptions(num_threads=THREADS, device="cpu"),
        do_ocr=False,
        do_table_structure=True,
        enable_remote_services=False,
        allow_external_plugins=False,
    )
    pdf = base.InputFormat.PDF
    result = docling.DocumentConverter(
        allowed_formats=[pdf],
        format_options={pdf: docling.PdfFormatOption(pipeline_options=pipeline)},
    )
    result.initialize_pipeline(pdf)
    return result


def read_pages(models: Path, data: bytes, first: int, last: int) -> dict[str, Any]:
    started = perf_counter()
    tool = converter(models)
    loaded = perf_counter()
    base: Any = import_module("docling.datamodel.base_models")
    source = base.DocumentStream(name="document.pdf", stream=BytesIO(data))
    result = tool.convert(source, page_range=(first, last))
    document = result.document
    wanted = list(range(first, last + 1))
    # Docling can also return an incomplete document without an error.
    if result.status.value != "success" or sorted(document.pages) != wanted:
        raise RuntimeError("not all pages were converted")
    return {
        "document": document.export_to_dict(),
        "html": {number: document.export_to_html(page_no=number) for number in wanted},
        "seconds": {
            "load": round(loaded - started, 2),
            "convert": round(perf_counter() - loaded, 2),
        },
    }


def main() -> None:
    """Read one request and the PDF from the input. Emit the pages to a private pipe."""
    request = json.loads(sys.stdin.buffer.readline(1_000))
    data = sys.stdin.buffer.read(MAX_BYTES + 1)
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError("invalid conversion request")
    # Libraries may print hints to the output pipe.
    with redirect_stdout(sys.stderr):
        answer = read_pages(Path(sys.argv[1]), data, request["first"], request["last"])
    peak = round(getrusage(RUSAGE_SELF).ru_maxrss / 1024)
    versions = {name: version(name) for name in PACKAGES}
    print(json.dumps(answer | {"peak_mib": peak, "versions": versions}))


if __name__ == "__main__":
    signal.alarm(540)
    main()
