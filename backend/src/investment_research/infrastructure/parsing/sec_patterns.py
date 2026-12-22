"""Bounded diagnostic keys only. Never infer visibility from group membership."""

import re
from hashlib import sha256

from .sec_visibility import _COMMENTS, _IMPORTANT

_COMMON = {
    "display",
    "visibility",
    "opacity",
    "font-size",
    "font",
    "overflow",
    "overflow-y",
    "height",
    "max-height",
    "width",
    "max-width",
    "white-space",
}
_PLACEMENT = {
    "position",
    "top",
    "bottom",
    "left",
    "right",
    "vertical-align",
    "line-height",
    "transform",
}
_DECORATION = {"text-decoration", "text-decoration-line"}
_NUMBER = re.compile(r"([+-]?)([0-9]*)(?:\.([0-9]+))?([a-z%]*)")
type Layer = tuple[str, tuple[tuple[str, str], ...]]
type Path = tuple[Layer, ...]


def _canonical(value: str) -> str:
    match = _NUMBER.fullmatch(value)
    if not match or not (match[2] or match[3]):
        return value
    sign, whole, fraction, unit = match.groups("")
    whole = whole.lstrip("0") or "0"
    fraction = fraction.rstrip("0")
    prefix = "-" if sign == "-" and (whole != "0" or fraction) else ""
    return prefix + whole + ("." + fraction if fraction else "") + unit


def layer(tag: str, attrs: dict[str, str | None]) -> Layer:
    style = _COMMENTS.sub("", (attrs.get("style") or "").lower())
    values: dict[str, str] = {}
    important = set()
    for declaration in style.split(";"):
        prop, sep, value = declaration.partition(":")
        prop = prop.strip()
        if not sep or not (
            prop in _COMMON
            or prop in _PLACEMENT
            or prop in _DECORATION
            or prop in {"text-align", "text-indent", "color", "direction"}
            or prop.startswith(("margin", "padding"))
        ):
            continue
        if _IMPORTANT.search(value):
            important.add(prop)
        elif prop in important:
            continue
        values[prop] = _canonical(_IMPORTANT.sub("", value).strip())
    if attrs.get("align"):
        values.setdefault("text-align", str(attrs["align"]).lower().strip())
    return tag, tuple(sorted(values.items()))


def fingerprint(path: Path, reasons: set[str], *, adjacent: bool = False) -> str:
    """Preserve ancestry and relevant layout properties without serializing source text."""
    relevant = set(_COMMON)
    if reasons & {"position", "ambiguous_position", "text-indent", "clipped_height"}:
        relevant.update(_PLACEMENT)
    if "strikethrough" in reasons:
        relevant.update(_DECORATION)
    if reasons & {"tiny_font", "font"}:
        relevant.add("color")
    indent = "text-indent" in reasons
    projected = [
        (
            tag,
            [
                (key, val)
                for key, val in props
                if key in relevant
                or (indent and key.startswith(("margin", "padding", "text-", "direction")))
            ],
        )
        for tag, props in path
    ]
    return sha256(repr((sorted(reasons), adjacent, projected)).encode()).hexdigest()
