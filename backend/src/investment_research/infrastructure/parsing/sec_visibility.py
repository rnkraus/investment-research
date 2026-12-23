"""Conservative SEC text visibility hints, not a CSS renderer or sanitizer."""

import re
from dataclasses import dataclass
from decimal import Decimal

_TECHNICAL = {
    "head",
    "style",
    "template",
    "title",
    "meta",
    "link",
    "noscript",
    "ix:header",
    "ix:hidden",
    "ix:references",
    "ix:resources",
    "ix:relationship",
    "xbrli:context",
    "xbrli:unit",
    "link:schemaref",
    "link:footnotelink",
}
_ZERO = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)(?:%|[a-z]+)?")
_ALPHA = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?%?", re.ASCII)
_COMMENTS = re.compile(r"/\*.*?\*/", re.S)
_IMPORTANT = re.compile(r"!\s*important\s*$")
_TRACKED = {"visibility", "display", "opacity", "font-size", "color", "vertical-align"}
_LAYOUT = {
    "position",
    "top",
    "bottom",
    "left",
    "right",
    "height",
    "max-height",
    "overflow",
    "overflow-y",
    "text-decoration",
    "text-decoration-line",
}
_INLINE_RISK = re.compile(
    r"(?:^|;)\s*(clip(?:-path)?|filter|content-visibility|"
    r"text-indent|transform|mask|all)\s*:"
)
_LENGTH = re.compile(r"([+-]?(?:[0-9]{1,3}(?:\.[0-9]{1,6})?|\.[0-9]{1,6}))(pt|px|in|em|rem)?")
_INDENT_LIMIT = {"pt": 72, "px": 96, "in": 1, "em": 6, "rem": 6}


_FONT = re.compile(
    r"(?:(?:italic|normal|bold|[1-9]00) +)?"
    r"(?P<size>(?:[0-9]{1,3}(?:\.[0-9]{1,3})?|\.[0-9]{1,3})(?:pt|px))"
    r"(?: */ *[1-9][0-9]{0,2}(?:pt|px))? +"
    r"(?P<families>.+)",
    re.ASCII,
)
_FAMILY = re.compile(
    r"""(?:[a-z][a-z0-9_-]*(?: [a-z][a-z0-9_-]*)*|'[a-z0-9 _-]+'|"[a-z0-9 _-]+")"""
)
_RESERVED = {"inherit", "initial", "unset", "revert", "revert-layer", "default"}


def _font_size(value: str) -> str | None:
    """Absolute size and literal families, with optional integer pt/px line height."""
    if len(value) > 512 or not value.isascii():
        return None
    match = _FONT.fullmatch(re.sub(r"[ \f\t\r\n]+", " ", value))
    if not match:
        return None
    families = match["families"].split(",")
    if len(families) > 12:
        return None
    for family in families:
        name = family.strip()
        if not _FAMILY.fullmatch(name) or _RESERVED.intersection(name.split()):
            return None
    return match["size"]


def _centered_indent(tag: str, style: str, spacing: dict[str, str]) -> bool:
    """Only symmetric, explicitly centered blocks with exact point compensation."""
    if tag != "div" or set(spacing) - {
        "text-indent",
        "padding-left",
        "padding-right",
        "margin-top",
        "margin-bottom",
    }:
        return False
    align = []
    for rule in style.split(";"):
        key, _, value = rule.partition(":")
        key = key.strip()
        if key == "text-align":
            align.append(value.strip())
        if key.startswith(
            ("overflow", "clip", "width", "max-width", "text-align-last", "white-space")
        ):
            return False
    if align != ["center"]:
        return False
    left = spacing.get("padding-left", "")
    if not left.endswith("pt") or not _LENGTH.fullmatch(left):
        return False
    return left == spacing.get("padding-right") and Decimal(left[:-2]) * 2 == -Decimal(
        spacing["text-indent"][:-2]
    )


def _bounded_indent(tag: str, style: str) -> bool:
    """Recognize simple indentation and same-unit hanging list indents only."""
    spacing: dict[str, str] = {}
    for rule in style.split(";"):
        prop, _, value = rule.partition(":")
        prop = prop.strip()
        if prop == "text-indent" or prop.startswith(("padding", "margin")):
            if prop in spacing:
                return False
            spacing[prop] = value.strip()
    match = _LENGTH.fullmatch(spacing.get("text-indent", ""))
    if not match:
        return False
    amount, unit = float(match[1]), match[2]
    if amount == 0:
        return True
    if not unit or abs(amount) > _INDENT_LIMIT[unit]:
        return False
    if amount > 0:
        return True
    if unit == "pt" and _centered_indent(tag, style, spacing):
        return True
    if any(key.startswith(("margin-inline", "padding-inline")) for key in spacing):
        return False
    compensated = False
    for prop in ("padding", "margin"):
        if prop in spacing and prop + "-left" in spacing:
            return False
        if prop in spacing:
            parts = spacing[prop].split()
            if not 1 <= len(parts) <= 4 or any(not _LENGTH.fullmatch(p) for p in parts):
                return False
            value = parts[1] if len(parts) == 3 else parts[-1]
        else:
            value = spacing.get(prop + "-left", "0")
        offset = _LENGTH.fullmatch(value)
        if not offset or float(offset[1]) < 0:
            return False
        if offset[2] == unit and -amount <= float(offset[1]) <= _INDENT_LIMIT[unit]:
            compensated = True
    return compensated


_RISK = re.compile(
    r"(?:display|visibility|opacity|font-size|color|clip(?:-path)?|filter|"
    r"position|overflow(?:-y)?|text-decoration(?:-line)?|vertical-align|"
    r"content-visibility|text-indent|transform|mask|font|all)\s*:"
)


def bounded_translation(style: str) -> bool:
    """Only a single two-axis translate is eligible for the text-free check."""
    declarations = [
        rule.partition(":")[2].strip()
        for rule in style.lower().split(";")
        if rule.partition(":")[0].strip() == "transform"
    ]
    if len(declarations) != 1:
        return False
    axis = r"([+-]?(?:[0-9]{1,3}(?:\.[0-9]{1,6})?|\.[0-9]{1,6}))(px|pt|em|in|cm|mm|%)?"
    match = re.fullmatch(rf"translate\(\s*{axis}\s*,\s*{axis}\s*\)", declarations[0])
    if not match:
        return False
    maxima = {"px": 96, "pt": 72, "em": 6, "in": 1, "cm": 2.54, "mm": 25.4, "%": 100}
    return all(abs(float(match[i])) <= maxima.get(match[i + 1], 0) for i in (1, 3))


def _transparent(value: str) -> bool | None:
    if not _ALPHA.fullmatch(value):
        return None
    return float(value.removesuffix("%")) <= 0


def stylesheet_risk(text: str) -> bool:
    # Do not scan arbitrarily long stylesheets with inline declaration rules.
    if len(text) > 1024:
        return True
    css = _COMMENTS.sub("", text.lower())
    return "\\" in css or "@import" in css or bool(_RISK.search(css))


@dataclass(frozen=True, slots=True)
class Visibility:
    subtree: str = ""
    hidden: bool = False
    zero: bool = False
    transparent: bool = False
    raised: bool = False
    lifted: bool = False
    white: bool = False

    @property
    def reason(self) -> str:
        if self.subtree:
            return self.subtree
        if self.hidden:
            return "visibility_hidden"
        if self.zero:
            return "zero_font"
        return "transparent" if self.transparent else ""

    def child(self, tag: str, attrs: dict[str, str | None]) -> tuple[Visibility, set[str]]:
        """Return each uncertainty reason at most once for this element."""
        if self.subtree:
            return self, set()
        # HTML mode preserves the prefix literally. Withhold technical
        # subtrees even when a filing uses a nonstandard namespace prefix.
        if ":" in tag and "ix:" + tag.rsplit(":", 1)[1] in _TECHNICAL:
            tag = "ix:" + tag.rsplit(":", 1)[1]
        if tag in _TECHNICAL:
            return Visibility(tag.replace(":", "_")), set()
        if "hidden" in attrs:
            return Visibility("hidden_attribute"), set()
        style = _COMMENTS.sub("", (attrs.get("style") or "").lower())
        reasons = {match[1] for match in _INLINE_RISK.finditer(style)}
        if "text-indent" in reasons and _bounded_indent(tag, style):
            reasons.remove("text-indent")
        if "\\" in style:
            reasons.add("escape")
        if "/*" in style:
            reasons.add("unfinished_comment")
        values: dict[str, str] = {}
        important: set[str] = set()
        for rule in style.split(";"):
            prop, _, value = rule.partition(":")
            prop = prop.strip()
            if prop not in _TRACKED and prop not in _LAYOUT and prop != "font":
                continue
            priority = _IMPORTANT.search(value)
            value = _IMPORTANT.sub("", value).strip()
            if prop == "font":
                # Shorthand and longhand compete for the same size, including !important.
                size_value = _font_size(value)
                if size_value is None:
                    reasons.add("font")
                    continue
                prop, value = "font-size", size_value
            if priority:
                important.add(prop)
            elif prop in important:
                continue
            values[prop] = value
            if prop == "vertical-align" or prop in _LAYOUT:
                # Evaluate these together after the cascade.
                continue
            if not value:
                reasons.add(f"{prop}:empty")
            for function in ("var", "calc", "env"):
                if function + "(" in value:
                    reasons.add(f"{prop}:{function}")
        if values.get("display") == "none":
            return Visibility("display_none"), reasons
        opacity = _transparent(values.get("opacity", "1"))
        if opacity is None:
            reasons.add("opacity:unresolved")
        if opacity:
            return Visibility("opacity_zero"), reasons
        hidden, zero, transparent = self.hidden, self.zero, self.transparent
        visibility = values.get("visibility")
        if visibility in ("hidden", "collapse"):
            hidden = True
        elif visibility == "visible":
            hidden = False
        size = values.get("font-size", "")
        if _ZERO.fullmatch(size):
            zero = True
        elif re.fullmatch(r"\d*\.?\d+(?:pt|px|rem|in|cm|mm|pc)", size):
            zero = False
        color = values.get("color", "")
        if color == "transparent" or re.fullmatch(r"#(?:[a-f0-9]{3}0|[a-f0-9]{6}00)", color):
            transparent = True
        elif color.startswith(("rgb", "hsl")):
            channels = color.partition("(")[2].removesuffix(")")
            alpha = "1"
            if "/" in channels:
                alpha = channels.rsplit("/", 1)[1]
            elif channels.count(",") == 3:
                alpha = channels.rsplit(",", 1)[1]
            parsed = _transparent(alpha.strip())
            if parsed is None or not color.endswith(")"):
                reasons.add("color:unresolved")
            if parsed is not None:
                transparent = parsed
        elif color and color not in ("inherit", "unset", "currentcolor"):
            transparent = False
        if tag in {"s", "strike", "del"} or any(
            "line-through" in values.get(key, "").split()
            for key in ("text-decoration", "text-decoration-line")
        ):
            reasons.add("strikethrough")
        lifted = False
        if values.get("position") in {"absolute", "fixed", "relative", "sticky"}:
            for axis in ("top", "bottom", "left", "right"):
                value = values.get(axis, "")
                if not value.startswith("-"):
                    continue
                shift = _LENGTH.fullmatch(value)
                if (
                    axis == "top"
                    and values["position"] == "relative"
                    and tag in {"span", "a", "b", "font", "sup"}
                    and shift
                    and shift[2] in {"pt", "px"}
                    and -8 <= float(shift[1]) < 0
                ):
                    lifted = True
                elif not _ZERO.fullmatch(value):
                    reasons.add("position")
        if any(_ZERO.fullmatch(values.get(k, "")) for k in ("height", "max-height")) and any(
            values.get(k) in {"hidden", "clip"} for k in ("overflow", "overflow-y")
        ):
            reasons.add("clipped_height")
        if re.fullmatch(r"[0-9]*\.?[0-9]+(?:px|pt)", size) and 0 < float(size[:-2]) < 1:
            reasons.add("tiny_font")
        white = (
            self.white
            if color in {"", "inherit", "unset", "currentcolor"}
            else (
                re.sub(r"\s+", "", color)
                in {"white", "#fff", "#ffffff", "rgb(255,255,255)", "rgba(255,255,255,1)"}
            )
        )
        # A raised inline box moves its descendants together. Cell alignment
        # and block positioning do not make a whole financial value superscript.
        raised = self.raised
        if tag in {
            "sup",
            "span",
            "a",
            "b",
            "strong",
            "em",
            "i",
            "u",
            "small",
            "font",
        } or tag.startswith("ix:"):
            raised |= values.get("vertical-align", "super" if tag == "sup" else "") == "super"
        return Visibility(
            "", hidden, zero, transparent, raised, self.lifted or lifted, white
        ), reasons
