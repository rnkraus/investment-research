"""Render one representative numeric disagreement per page inside the offline test image."""

import base64
import json
import re
import sys
import zlib
from importlib import import_module
from typing import Any

WIDTH, HEIGHT = 960, 56
NUMBER = re.compile(r"[+\u2212-]?\$?\d+(?:[.,]\d+)*%?")


def snippet(module: Any, page: Any, label: str, values: list[str]) -> bytes:
    words = page.get_text("words")
    candidates = []
    for word in words:
        tokens = NUMBER.findall(word[4])
        for token in tokens:
            if token in values:
                candidates.append((len(token), word[:4]))
    with module.open() as sheet:
        row = sheet.new_page(width=WIDTH, height=HEIGHT)
        row.insert_text((4, 33), label.replace("\u2212", "-"), fontsize=14, fontname="cour")
        if candidates:
            _, coords = max(candidates)
            box = module.Rect(coords) * page.rotation_matrix
            scale = min(3.0, 40 / max(1, box.height))
            x, y = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
            region = (
                module.Rect(x - 255 / scale, y - 27 / scale, x + 255 / scale, y + 27 / scale)
                & page.rect
            )
            if not region.is_empty:
                crop = page.get_pixmap(matrix=module.Matrix(scale, scale), clip=region, alpha=False)
                row.insert_image(module.Rect(440, 0, WIDTH, HEIGHT), pixmap=crop)
        else:
            row.insert_text((460, 33), "No matching word box", fontsize=12)
        return bytes(row.get_pixmap(alpha=False).samples)


def render(max_bytes: int) -> None:
    module = import_module("pymupdf")
    requests = json.loads(sys.stdin.buffer.readline(256_000))
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes or not 1 <= len(requests) <= 32:
        raise ValueError("invalid proof request")
    with module.open(stream=data, filetype="pdf") as doc:
        for index, label, values in requests:
            page = doc[index - 1]
            third = NUMBER.findall(page.get_text("text"))
            rgb = snippet(module, page, label, values)
            print(json.dumps([index, third, base64.b64encode(zlib.compress(rgb)).decode()]))
