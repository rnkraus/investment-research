"""One renderer per offline test container. Only the pinned B.1 PDFs are accepted."""

import argparse
import json
import platform
import signal
import subprocess
import sys
import zlib
from collections.abc import Iterator
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from struct import pack
from time import perf_counter_ns
from typing import IO

MANIFEST = "c8a31d02cd95d8820ba0fe09800a7bed08c62232e19979ff4eb2e34b83d3905d"
SCALE = 2
WIDTH, HEIGHT = 960 * SCALE, 540 * SCALE
CGROUP = Path("/sys/fs/cgroup")


def pdfium(path: Path) -> Iterator[bytes]:
    module = import_module("pypdfium2")
    with module.PdfDocument(str(path)) as doc:
        for i in range(len(doc)):
            page = doc[i]
            try:
                bitmap = page.render(scale=SCALE, rev_byteorder=True)
                try:
                    if (bitmap.width, bitmap.height, bitmap.stride) != (WIDTH, HEIGHT, 3 * WIDTH):
                        raise ValueError("Unexpected PDFium bitmap")
                    yield bytes(bitmap.buffer)
                finally:
                    bitmap.close()
            finally:
                page.close()


def mupdf(path: Path) -> Iterator[bytes]:
    module = import_module("pymupdf")
    with module.open(str(path)) as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=72 * SCALE, colorspace=module.csRGB, alpha=False)
            if (pix.width, pix.height, pix.stride) != (WIDTH, HEIGHT, 3 * WIDTH):
                raise ValueError("Unexpected MuPDF bitmap")
            yield pix.samples
            del pix


def read_ppm(stream: IO[bytes]) -> Iterator[bytes]:
    """Accept only the expected binary RGB frames from pdftoppm."""
    while magic := stream.readline(16):
        if (
            magic != b"P6\n"
            or stream.readline(32).split() != [str(WIDTH).encode(), str(HEIGHT).encode()]
            or stream.readline(16) != b"255\n"
        ):
            raise ValueError("Unexpected Poppler bitmap")
        pixels = stream.read(WIDTH * HEIGHT * 3)
        if len(pixels) != WIDTH * HEIGHT * 3:
            raise ValueError("Truncated Poppler bitmap")
        yield pixels
        del pixels


def poppler(path: Path) -> Iterator[bytes]:
    command = ["pdftoppm", "-r", str(72 * SCALE), "-cropbox", str(path)]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        if process.stdout is None:
            raise RuntimeError("Missing Poppler pipe")
        yield from read_ppm(process.stdout)
        if process.wait():
            raise RuntimeError("Poppler failed")


RENDERERS = {"pypdfium2": pdfium, "pymupdf": mupdf, "poppler": poppler}


def crop(rgb: bytes, x: int, y: int, width: int, height: int) -> list[bytes]:
    """Extract B.1 display coordinates after rotation, at the full render resolution."""
    if len(rgb) != 3 * WIDTH * HEIGHT:
        raise ValueError("Invalid raster length")
    left = x * SCALE * 3
    right = (x + width) * SCALE * 3
    return [
        rgb[row * WIDTH * 3 + left : row * WIDTH * 3 + right]
        for row in range(y * SCALE, (y + height) * SCALE)
    ]


def has_contrast(rows: list[bytes]) -> bool:
    # The fixture has dark type on light backgrounds. This cannot identify glyphs.
    green = b"".join(rows)[1::3]
    return min(green) < 150 and max(green) > 200


def proof_sheet(crops: list[list[bytes]]) -> bytes:
    """Stack actual crops in manifest order without adding the expected labels."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return pack(">I", len(data)) + tag + data + pack(">I", zlib.crc32(tag + data))

    stride = max(len(row) for rows in crops for row in rows)
    raster = bytearray()
    for rows in crops:
        for row in rows:
            raster.extend(b"\0" + row.ljust(stride, b"\xff"))
        raster.extend((b"\0" + b"\xdb" * stride) * 4)
    header = pack(">IIBBBBB", stride // 3, len(raster) // (stride + 1), 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raster))
        + chunk(b"IEND", b"")
    )


def engine_version(engine: str) -> str:
    if engine == "poppler":
        return subprocess.check_output(
            ["dpkg-query", "-W", "-f=${Version}", "poppler-utils"], text=True
        )
    if engine == "pypdfium2":
        return f"{version(engine)} (PDFium {import_module(engine).PDFIUM_INFO})"
    return f"{version(engine)} (MuPDF {import_module(engine).VersionFitz})"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=RENDERERS)
    parser.add_argument("--proof", action="store_true", help="Write synthetic PNG crops to stdout")
    args = parser.parse_args()
    signal.alarm(20)
    raw = Path("visual-v1.json").read_bytes()
    if sha256(raw).hexdigest() != MANIFEST:
        raise ValueError("Wrong B.1 manifest")
    manifest = json.loads(raw)
    paths = [Path(name) for name in manifest["sha256"] if name.endswith(".pdf")]
    for path in paths:
        if sha256(path.read_bytes()).hexdigest() != manifest["sha256"][path.name]:
            raise ValueError("Wrong B.1 PDF")

    crops = []
    failures = []
    pages = 0
    elapsed = 0
    for path in paths:
        surfaces = [s for s in manifest["surfaces"] if s["file"] == path.name]
        frames = RENDERERS[args.engine](path)
        start = perf_counter_ns()
        for surface, rgb in zip(surfaces, frames, strict=True):
            elapsed += perf_counter_ns() - start
            for key, (_, x, y, w, h) in surface["regions"].items():
                rows = crop(rgb, x, y, w, h)
                if not has_contrast(rows):
                    failures.append([path.name, surface["page"], key])
                crops.append(rows)
            pages += 1
            del rgb
            start = perf_counter_ns()
        elapsed += perf_counter_ns() - start
    peak = int((CGROUP / "memory.peak").read_text())
    cpu = int((CGROUP / "cpu.stat").read_text().splitlines()[0].split()[1])
    report = {
        "corpus": manifest["id"],
        "engine": args.engine,
        "version": engine_version(args.engine),
        "python": platform.python_version(),
        "machine": platform.machine(),
        "size": [WIDTH, HEIGHT],
        "pages": pages,
        "regions": len(crops),
        "low_contrast": failures,
        "render_ms": round(elapsed / 1e6, 2),
        "container_cpu_ms": round(cpu / 1000, 2),
        "peak_mib": round(peak / 1024**2, 2),
    }
    print(json.dumps(report), file=sys.stderr if args.proof else sys.stdout, flush=True)
    if args.proof:
        sys.stdout.buffer.write(proof_sheet(crops))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
