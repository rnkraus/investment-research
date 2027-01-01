"""SEC HTML extraction candidate for the isolated child. No admission or I/O."""

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Literal

from selectolax import __version__
from selectolax.lexbor import LexborHTMLParser, LexborNode

from investment_research.modules.processing.domain import StructureBlockType as Kind
from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest
from investment_research.modules.sec.html_transfer import HTML_LIMITS, HtmlLimits

from .sec_patterns import Path, fingerprint, layer
from .sec_visibility import Visibility, bounded_translation, stylesheet_risk

VERSION = f"sec-text-v3.12/selectolax-{__version__}"
_BLOCK_LIMIT = 4000
_SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_PARENTHESIZED = re.compile(r"\([0-9]+\)")
MAX_BYTES = HTML_LIMITS.size
_META_DIRECTIVES = {
    "content-type",
    "refresh",
    "content-security-policy",
    "content-language",
    "default-style",
    "x-ua-compatible",
    "set-cookie",
}


def _media_shape(content: str) -> str:
    """Report only fixed forms. No detected encoding changes the decoder."""
    media, separator, params = content.lower().partition(";")
    if media.strip() != "text/html":
        return "missing_media" if not media.strip() else "other_media"
    if not separator:
        return "html_no_charset"
    key, _, value = params.partition("=")
    if key.strip() != "charset":
        return "html_other_parameters"
    charset = value.strip()
    if charset == "utf-8":
        return "html_utf8"
    if charset in {"ascii", "us-ascii"}:
        return "html_ascii"
    if charset in {"'utf-8'", '"utf-8"', "utf8", "utf-8;"}:
        return "html_utf8_variant"
    return "html_other_charset"


def _directive(tag: str, value: str | None) -> str:
    """Classify a DOM attribute without retaining its value or meta content."""
    if tag != "meta":
        return "non_meta"
    name = (value or "").strip(" \t\r\n\f").lower()
    if not name:
        return "empty"
    return name if name in _META_DIRECTIVES else "other"


_SPACE = re.compile(r"[ \f\t\r\n\u00a0]+")
_ENVELOPE = re.compile(
    rb"\s*<document>\s*"
    rb"(?:<type>[A-Z0-9./-]{1,32}\r?\n<sequence>[0-9]{1,10}\r?\n"
    rb"<filename>[A-Z0-9_.-]{1,255}\r?\n(?:<description>[^\x00-\x1f<>\x7f-\xff]{1,512}\r?\n)?)?"
    rb"<text>\s*",
    re.I,
)
_TRAILER = re.compile(rb"</html>(\s*</text>\s*</document>\s*)\Z", re.I)
_BLOCKS = set(
    [
        "p",
        "div",
        "section",
        "article",
        "aside",
        "header",
        "footer",
        "address",
        "center",
        "blockquote",
        "pre",
        "main",
        "hr",
        "ul",
        "ol",
        "dl",
        "dt",
        "dd",
        "figure",
        "figcaption",
        "caption",
        "table",
        "tr",
        "td",
        "th",
    ]
)
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_INLINE = set(
    [
        "html",
        "head",
        "body",
        "span",
        "a",
        "em",
        "b",
        "strong",
        "i",
        "u",
        "s",
        "small",
        "sup",
        "sub",
        "font",
        "br",
        "wbr",
        "label",
        "tbody",
        "thead",
        "tfoot",
        "col",
        "colgroup",
        "style",
        "title",
        "link",
        "meta",
        "template",
        "noscript",
        "img",
        "ix:header",
        "ix:hidden",
        "ix:references",
        "ix:resources",
        "ix:nonfraction",
        "ix:nonnumeric",
        "ix:exclude",
        "ix:continuation",
        "ix:footnote",
        "ix:fraction",
    ]
)
type Position = tuple[int, int, int]
type Status = Literal["SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED", "FAILED"]


@dataclass(frozen=True, slots=True)
class TextBlock:
    ordinal: int
    kind: Kind
    start_character: int
    end_character: int
    text: str = field(repr=False)
    cell: Position | None
    continues_paragraph: bool
    grid: Position | None = None


@dataclass(frozen=True, slots=True)
class Diagnostics:
    input_bytes: int
    nodes: int
    text_nodes: int
    included_nodes: int
    excluded: tuple[tuple[str, int], ...]
    warnings: tuple[tuple[str, int], ...]
    css_reasons: tuple[tuple[str, int], ...]
    http_equiv: tuple[tuple[str, int], ...]
    utf8_head_meta: int
    content_types: tuple[tuple[str, int], ...]
    candidates: int
    output_characters: int
    output_blocks: int
    failure: str = ""


@dataclass(frozen=True, slots=True)
class Extraction:
    status: Status
    original_sha256: str
    blocks: tuple[TextBlock, ...]
    diagnostics: Diagnostics
    patterns: tuple[tuple[str, tuple[int, ...]], ...] = ()
    patterns_truncated: bool = False
    version: str = VERSION
    withheld_ordinals: tuple[int, ...] = ()


class _RejectedError(Exception):
    """Only fixed, non-content reason codes may leave the child."""


def _check(valid: bool, code: str) -> None:
    if not valid:
        raise _RejectedError(code)


def _html_bytes(source: bytes, limits: HtmlLimits = HTML_LIMITS) -> bytes:
    """Unwrap only a complete, bounded SEC envelope before HTML interpretation."""
    _check(0 < len(source) <= limits.size, "size")
    _check(b"\x00" not in source, "encoding")
    header = _ENVELOPE.match(source, 0, 4096)
    if header:
        trailer = _TRAILER.search(source, max(0, len(source) - 4096))
        if not trailer:
            raise _RejectedError("envelope")
        source = source[header.end() : trailer.start(1)]
    return source


def _payload(source: bytes, limits: HtmlLimits = HTML_LIMITS) -> str:
    source = _html_bytes(source, limits)
    text = source.decode("utf-8-sig")
    _check(
        not re.search(
            r"<(?:/?document\b|script\b|!entity\b|!doctype\b(?!\s+html\s*>))", text, re.I
        ),
        "unsafe_framing",
    )
    if text.lstrip().startswith("<?"):
        declaration = re.match(
            r"""\s*<\?xml\s+version\s*=\s*['"]1\.0['"]"""
            r"""(?:\s+encoding\s*=\s*['"](utf-?8|(?:us-)?ascii)['"])?"""
            r"""(?:\s+standalone\s*=\s*['"](?:yes|no)['"])?\s*\?>""",
            text[:512],
            re.I,
        )
        if not declaration or ("ascii" in declaration[0].lower() and not source.isascii()):
            raise _RejectedError("declaration")
        text = text[declaration.end() :]
    return text


def _span(value: str | None) -> int:
    if not value or not re.fullmatch(r"[1-9][0-9]?", value):
        raise _RejectedError("span")
    return int(value)


def _lifted_marker(value: str, previous: str, ancestor: Path) -> bool:
    """Only exempt the local upward shift, never a separate layout warning."""
    item = value.strip()
    if item not in {"®", "™", "©"} and not (
        item in {"st", "nd", "rd", "th"} and previous.isdecimal() and value == value.lstrip()
    ):
        return False
    return not any(
        prop in {"overflow", "overflow-y", "height", "max-height", "transform"}
        for _, properties in ancestor
        for prop, _ in properties
    )


class _Reader:
    def __init__(self, limits: HtmlLimits = HTML_LIMITS) -> None:
        self.limits = limits
        self.nodes = self.text_nodes = self.included = self.characters = self.candidates = 0
        self.tables = self.cells = self.slots = self.row = self.column = 0
        self.excluded: Counter[str] = Counter()
        self.warnings: Counter[str] = Counter()
        self.css_reasons: Counter[str] = Counter()
        self.http_equiv: Counter[str] = Counter()
        self.utf8_head_meta = 0
        self.content_types: Counter[str] = Counter()
        self.blocks: list[TextBlock] = []
        self.parts: list[str] = []
        self.kind = Kind.PARAGRAPH
        self.cell: Position | None = None
        # Displayed columns of the current table. A row span occupies its columns in later rows.
        self.grid: Position | None = None
        self.grid_column = 1
        self.occupied: dict[int, int] = {}
        self.irregular: set[int] = set()
        self.review = False
        self.withheld: set[int] = set()
        self.patterns: dict[str, set[int]] = {}
        self.memberships = 0
        self.pattern_overflow = False
        self.visible_chars = 0
        self.excluded_chars = 0

    def warn(self, reason: str, *, review: bool = True) -> None:
        self.warnings[reason] += 1
        self.review |= review

    def flush(self) -> None:
        if not self.parts:
            return
        text = _SPACE.sub(" ", "".join(self.parts)).strip(" ")
        self.parts.clear()
        if not text.strip():
            return
        # A continuation replaces one normalized space with the block separator.
        # Search bounded windows in the same string, without copying its entire tail.
        pos = 0
        while len(text) - pos > _BLOCK_LIMIT:
            _check(self.kind in {Kind.PARAGRAPH, Kind.TABLE, Kind.LIST_ITEM}, "block_characters")
            end = text.rfind(" ", pos, pos + _BLOCK_LIMIT + 1)
            _check(end > pos, "block_characters")
            self.append_block(text[pos:end], continued=pos > 0)
            pos = end + 1
        self.append_block(text[pos:], continued=pos > 0)

    def append_block(self, text: str, *, continued: bool) -> None:
        _check(bool(text.strip()) and len(text) <= _BLOCK_LIMIT, "block_characters")
        _check(len(self.blocks) < self.limits.blocks, "blocks")
        start = self.blocks[-1].end_character + 1 if self.blocks else 0
        _check(start + len(text) <= self.limits.characters, "output_characters")
        self.blocks.append(
            TextBlock(
                len(self.blocks),
                self.kind,
                start,
                start + len(text),
                text,
                self.cell,
                continued,
                self.grid if self.cell else None,
            )
        )

    def text(
        self, value: str, visibility: Visibility, scope: set[str] | None, ancestor: Path
    ) -> None:
        self.text_nodes += 1
        self.characters += len(value)
        _check(self.characters <= self.limits.characters, "characters")
        reason = visibility.reason
        if reason:
            self.excluded[reason] += 1
            if reason in {
                "hidden_attribute",
                "display_none",
                "opacity_zero",
                "visibility_hidden",
                "zero_font",
                "transparent",
            }:
                self.excluded_chars += len(value.strip())
            if value.strip():
                self.flush()
            return
        if value.strip() and visibility.white:
            self.warn("white_text", review=False)
        if visibility.lifted and not visibility.raised and value.strip():
            if (
                re.fullmatch(r"[0-9]{1,3}", value.strip())
                and self.parts
                and self.parts[-1].endswith(tuple("0123456789%⁰¹²³⁴⁵⁶⁷⁸⁹"))
            ):
                value = value.translate(_SUPERSCRIPT)
            elif not _PARENTHESIZED.fullmatch(value.strip()) and not (
                scope is not None
                and _lifted_marker(value, self.parts[-1][-1:] if self.parts else "", ancestor)
            ):
                if scope is None:
                    self.warn("ambiguous_position")
                else:
                    self.css_reasons["position"] += 1
                    self.warnings["withheld_css"] += 1
                    scope.add(
                        fingerprint(
                            ancestor,
                            {"ambiguous_position"},
                            adjacent=bool(self.parts and self.parts[-1][-1:].isdigit()),
                        )
                    )
                    self.limit_patterns(scope)
        self.included += 1
        self.visible_chars += len(value.strip())
        # Preserve typography without deciding whether a marker is a note or
        # an exponent. Parentheses already separate a reference from the amount.
        if visibility.raised and not _PARENTHESIZED.fullmatch(value.strip()):
            value = value.translate(_SUPERSCRIPT)
        self.parts.append(value)

    def place(self, columns: int, rows: int) -> None:
        """Find the displayed columns of a cell behind earlier cells and row spans."""
        while self.occupied.get(self.grid_column):
            self.grid_column += 1
        end = self.grid_column + columns
        if any(self.occupied.get(column) for column in range(self.grid_column, end)):
            self.irregular.add(self.tables)
        if rows > 1:
            # The current row still has to end before the span reaches its first later row.
            self.occupied.update(dict.fromkeys(range(self.grid_column, end), rows))
        self.grid = (self.grid_column, end, rows)
        self.grid_column = end

    def start_row(self, *, hidden: bool) -> None:
        self.grid_column = 1
        self.occupied = {column: left - 1 for column, left in self.occupied.items() if left > 1}
        if hidden and self.occupied:
            self.irregular.add(self.tables)

    def end_row_group(self) -> None:
        """A row span ends with its row group, so a longer one has no certain end."""
        if any(left > 1 for left in self.occupied.values()):
            self.irregular.add(self.tables)
        self.occupied.clear()

    def structure(
        self, tag: str, attrs: dict[str, str | None], in_table: bool, *, hidden: bool = False
    ) -> None:
        if tag == "table":
            _check(not in_table, "nested_table")
            self.tables += 1
            _check(self.tables <= self.limits.tables, "tables")
            self.row = 0
            self.occupied.clear()
        if tag == "tr":
            self.row += 1
            self.column = 0
            self.start_row(hidden=hidden)
        if tag in {"td", "th"}:
            self.cells += 1
            self.column += 1
            rows, columns = _span(attrs.get("rowspan", "1")), _span(attrs.get("colspan", "1"))
            self.slots += rows * columns
            _check(self.cells <= self.limits.cells and self.slots <= self.limits.slots, "cells")
            self.cell = (self.tables, self.row, self.column)
            self.grid = None
            if not hidden:
                self.place(columns, rows)
            self.kind = Kind.TABLE
        elif tag in _HEADINGS:
            self.kind = Kind.HEADING
        elif tag == "li":
            self.kind = Kind.LIST_ITEM
        elif tag in _BLOCKS and self.kind != Kind.LIST_ITEM:
            self.kind = Kind.PARAGRAPH

    def walk(
        self,
        node: LexborNode,
        parent: Visibility,
        depth: int,
        in_table: bool,
        ancestor: Path = (),
        scope: set[str] | None = None,
    ) -> None:
        self.nodes += 1
        _check(self.nodes <= self.limits.nodes, "nodes")
        _check(depth <= 64, "depth")
        tag = node.tag or ""
        if tag == "-text":
            self.text(node.text_content or "", parent, scope, ancestor)
            return
        if tag == "-comment":
            return
        attrs = node.attributes
        _check(len(attrs) <= 64, "attributes")
        _check(len((attrs.get("style") or "").encode()) <= 1024, "style")
        if "http-equiv" in attrs:
            directive = _directive(tag, attrs["http-equiv"])
            self.http_equiv[directive] += 1
            if directive == "content-type":
                head = node.parent is not None and node.parent.tag == "head"
                exact = set(attrs) == {"http-equiv", "content"}
                content = attrs.get("content") or ""
                self.content_types["head" if head else "outside_head"] += 1
                self.content_types["exact_attributes" if exact else "other_attributes"] += 1
                self.content_types[_media_shape(content)] += 1
                if (
                    head
                    and exact
                    and re.fullmatch(
                        r"\s*text/html\s*;\s*charset\s*=\s*utf-8\s*",
                        content,
                        re.I | re.ASCII,
                    )
                ):
                    self.utf8_head_meta += 1
        _check(
            tag not in {"script", "iframe", "frame", "object", "embed", "document"}
            and not any(k.startswith("on") for k in attrs),
            "active",
        )
        if tag == "style" and stylesheet_risk(node.text() or ""):
            self.warn("stylesheet")
        visibility, reasons = parent.child(tag, attrs)
        before_children = self.visible_chars
        boundary = tag in _BLOCKS or tag in _HEADINGS or tag == "li"
        if not boundary and tag not in _INLINE and not visibility.subtree:
            self.warn("unknown_tag", review=False)
        old_kind, old_cell = self.kind, self.cell
        if boundary:
            if not self.cell or tag == "table":
                self.flush()
                self.structure(
                    tag,
                    attrs,
                    in_table,
                    hidden=visibility.reason in {"display_none", "hidden_attribute"},
                )
            else:
                self.parts.append(" ")
        if tag in {"thead", "tbody", "tfoot"}:
            self.end_row_group()
        first = len(self.blocks)
        if tag in _HEADINGS or tag in {"li", "p", "td", "th", "div", "pre", "blockquote"}:
            self.candidates += 1
            _check(self.candidates <= self.limits.blocks, "candidates")
        if tag == "br" and not visibility.reason:
            self.parts.append(" ")
        if tag == "img" and not visibility.reason:
            self.flush()
            self.warn("image_omitted", review=False)
        if tag == "link" and "stylesheet" in (attrs.get("rel") or "").lower().split():
            self.warn("external_stylesheet")
        context = (*ancestor, layer(tag, attrs))
        owns_scope = old_cell is None and (
            tag in _HEADINGS or tag in {"p", "li", "div", "td", "th", "pre", "blockquote"}
        )
        if owns_scope:
            scope = set()
        child = node.first_child
        while child is not None:
            self.walk(child, visibility, depth + 1, in_table or tag == "table", context, scope)
            child = child.next
        if tag in {"thead", "tbody", "tfoot", "table"}:
            self.end_row_group()
        if "transform" in reasons and bounded_translation(attrs.get("style") or ""):
            if self.visible_chars == before_children:
                reasons.remove("transform")
                self.warn("text_free_translation", review=False)
            else:
                self.warn("translated_text")
        if boundary:
            if old_cell:
                self.parts.append(" ")
            else:
                self.flush()
            self.kind, self.cell = old_kind, old_cell
        if (
            reasons == {"text-indent"}
            and tag in {"td", "th", "p", "div"}
            and old_cell is None
            and first == len(self.blocks)
            and self.visible_chars == before_children
        ):
            self.warn("text_free_indent", review=False)
            reasons.clear()
        if reasons:
            self.css_reasons.update(reasons)
            indent = reasons == {"text-indent"} and (
                tag in _HEADINGS or tag in {"p", "div", "td", "th"}
            )
            local = reasons <= {"font", "position", "strikethrough", "tiny_font", "clipped_height"}
            if scope is not None and (indent or local) and self.visible_chars > before_children:
                self.warnings["withheld_indent" if indent else "withheld_css"] += 1
                scope.add(fingerprint(context, reasons))
                self.limit_patterns(scope)
            else:
                self.warn("unsupported_css")
        if owns_scope and scope:
            # Exclusion is authoritative even when no diagnostic detail fits.
            indices = range(first, len(self.blocks))
            self.withheld.update(indices)
            for digest in sorted(scope):
                if len(self.patterns) >= 64 and digest not in self.patterns:
                    self.pattern_overflow = True
                    continue
                remaining = 20000 - self.memberships
                if not remaining:
                    self.pattern_overflow = True
                    break
                if indices:
                    group = self.patterns.setdefault(digest, set())
                    for index in indices:
                        if index in group:
                            continue
                        if self.memberships == 20000:
                            self.pattern_overflow = True
                            break
                        group.add(index)
                        self.memberships += 1

    def limit_patterns(self, scope: set[str]) -> None:
        if len(scope) > 64:
            self.pattern_overflow = True
            scope.remove(max(scope))

    def clear_local(self) -> None:
        self.pattern_overflow = False
        self.patterns.clear()
        self.withheld.clear()
        for key in ("withheld_css", "withheld_indent"):
            if key in self.warnings:
                self.warnings["unsupported_css"] += self.warnings.pop(key)

    def parse(self, source: bytes) -> Status:
        tree = LexborHTMLParser(_payload(source, self.limits))
        root = tree.root
        if root is None or tree.body is None:
            raise _RejectedError("missing_body")
        self.walk(root, Visibility(), 1, False)
        self.flush()
        if not self.blocks:
            self.warn("empty")
        elif self.excluded_chars > self.visible_chars:
            self.warn("mostly_excluded")
        elif len(source) >= 4096 and self.visible_chars * 1000 < len(source):
            self.warn("sparse_text")
        if (self.warnings["withheld_indent"] or self.warnings["withheld_css"]) and (
            self.review or not self.withheld or len(self.withheld) == len(self.blocks)
        ):
            self.clear_local()
            self.review = True
        if self.review:
            return "REVIEW_REQUIRED"
        return "SUCCESS_WITH_WARNINGS" if self.warnings else "SUCCESS"


def extract_html(source: bytes, *, character_limit: int = 2000000) -> Extraction:
    """Return candidate blocks for diagnostics. Never publish review or failed output."""
    reader = _Reader()
    failure = ""
    try:
        status = reader.parse(source)
        _check(reader.characters <= character_limit, "characters")
    except _RejectedError as exc:
        failure = str(exc)
    except UnicodeError:
        failure = "encoding"
    except ValueError, RuntimeError, OverflowError, MemoryError:
        failure = "parser"
    if failure:
        status = "FAILED"
        reader.blocks.clear()
        reader.clear_local()
    diagnostics = Diagnostics(
        len(source),
        reader.nodes,
        reader.text_nodes,
        reader.included,
        tuple(sorted(reader.excluded.items())),
        tuple(sorted(reader.warnings.items())),
        tuple(sorted(reader.css_reasons.items())),
        tuple(sorted(reader.http_equiv.items())),
        reader.utf8_head_meta,
        tuple(sorted(reader.content_types.items())),
        reader.candidates,
        sum(len(b.text) for b in reader.blocks),
        len(reader.blocks),
        failure,
    )
    return Extraction(
        status,
        sha256(source).hexdigest() if len(source) <= MAX_BYTES else "",
        tuple(
            replace(block, grid=None) if block.cell and block.cell[0] in reader.irregular else block
            for block in reader.blocks
        ),
        diagnostics,
        patterns_truncated=reader.pattern_overflow,
        patterns=tuple((key, tuple(sorted(v))) for key, v in sorted(reader.patterns.items())),
        withheld_ordinals=tuple(sorted(reader.withheld)),
    )


def extract_original(source: bytes, request: ExtractRequest) -> bytes:
    """Run on already admitted original bytes. Never repeat transfer normalization."""
    request.verify(source)
    if request.parser != VERSION:
        raise ValueError("parser version")
    result = extract_html(source, character_limit=request.character_limit)
    d = result.diagnostics
    if result.status == "FAILED" or result.original_sha256 != request.original_sha256:
        raise ValueError("failed extraction")
    wire = ExtractionResult.model_validate(
        dict(
            request=request,
            status=result.status,
            diagnostics=dict(
                input_bytes=d.input_bytes,
                nodes=d.nodes,
                text_nodes=d.text_nodes,
                included_nodes=d.included_nodes,
                excluded=dict(d.excluded),
                warnings=dict(d.warnings),
                candidates=d.candidates,
                output_characters=d.output_characters,
                output_blocks=d.output_blocks,
                patterns_truncated=result.patterns_truncated,
                patterns={k: list(v) for k, v in result.patterns},
                withheld_ordinals=list(result.withheld_ordinals),
            ),
            blocks=[
                dict(
                    ordinal=b.ordinal,
                    kind=b.kind.value,
                    text=b.text,
                    digest=sha256(b.text.encode()).hexdigest(),
                    start_character=b.start_character,
                    end_character=b.end_character,
                    cell=list(b.cell) if b.cell else None,
                    continues_paragraph=b.continues_paragraph,
                    grid=list(b.grid) if b.grid else None,
                )
                for b in result.blocks
            ],
        )
    )
    raw = wire.model_dump_json().encode()
    if len(raw) > request.response_limit:
        raise ValueError("extraction exceeds limit")
    return raw
