"""Validate content-free v3 metrics before printing anything from a child."""

import json
from hashlib import sha256
from typing import Any

from investment_research.modules.sec.html_transfer import PARSER

FAILURES = frozenset(
    [
        "size",
        "encoding",
        "envelope",
        "unsafe_framing",
        "declaration",
        "span",
        "block_characters",
        "blocks",
        "output_characters",
        "characters",
        "nested_table",
        "tables",
        "cells",
        "nodes",
        "depth",
        "attributes",
        "style",
        "active",
        "candidates",
        "missing_body",
        "parser",
        "patterns",
    ]
)
WARNINGS = frozenset(
    [
        "stylesheet",
        "ambiguous_position",
        "unsupported_css",
        "withheld_indent",
        "withheld_css",
        "text_free_indent",
        "text_free_translation",
        "translated_text",
        "white_text",
        "unknown_tag",
        "image_omitted",
        "external_stylesheet",
        "empty",
        "mostly_excluded",
        "sparse_text",
    ]
)
EXCLUSIONS = frozenset(
    [
        "head",
        "style",
        "template",
        "title",
        "meta",
        "link",
        "noscript",
        "ix_header",
        "ix_hidden",
        "ix_references",
        "ix_resources",
        "ix_relationship",
        "xbrli_context",
        "xbrli_unit",
        "link_schemaref",
        "link_footnotelink",
        "visibility_hidden",
        "zero_font",
        "transparent",
        "hidden_attribute",
        "display_none",
        "opacity_zero",
    ]
)
COUNTS = frozenset(
    [
        "input_bytes",
        "utf8_head_meta",
        "nodes",
        "text_nodes",
        "included_nodes",
        "candidates",
        "output_characters",
        "output_blocks",
    ]
)


# Keep this boundary independent of the parser. Never echo arbitrary keys.
CSS_REASONS = {
    "strikethrough",
    "position",
    "tiny_font",
    "clipped_height",
    "clip",
    "clip-path",
    "filter",
    "content-visibility",
    "text-indent",
    "transform",
    "mask",
    "font",
    "all",
    "escape",
    "unfinished_comment",
    "opacity:unresolved",
    "color:unresolved",
} | {
    f"{prop}:{reason}"
    for prop in ("display", "visibility", "font-size", "opacity", "color")
    for reason in ("empty", "var", "calc", "env")
}
HTTP_EQUIV = {
    "content-type",
    "refresh",
    "content-security-policy",
    "content-language",
    "default-style",
    "x-ua-compatible",
    "set-cookie",
    "non_meta",
    "empty",
    "other",
}
META_FIELDS = (
    {"head", "outside_head"},
    {"exact_attributes", "other_attributes"},
    {
        "missing_media",
        "other_media",
        "html_no_charset",
        "html_other_parameters",
        "html_utf8",
        "html_ascii",
        "html_utf8_variant",
        "html_other_charset",
    },
)
REASON_GROUPS = {
    "content_types": frozenset().union(*META_FIELDS),
    "warnings": WARNINGS,
    "excluded": EXCLUSIONS,
    "css_reasons": frozenset(CSS_REASONS),
    "http_equiv": frozenset(HTTP_EQUIV),
}


def unique_counts(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("invalid counts")
    return result


def validate_candidate(payload: bytes, source: bytes) -> dict[str, Any]:
    """Only return allowlisted codes, bounded counters and the checked digest."""
    items = json.loads(payload, object_pairs_hook=unique_counts)
    if not isinstance(items, list) or len(items) != 1:
        raise ValueError("case count")
    item = items[0]
    digest = sha256(source).hexdigest()
    if item["digest"] != digest or item["version"] != PARSER:
        raise ValueError("parser binding")
    [row] = item["versions"]
    status = row["status"]
    data = item["diagnostics"]
    if set(data) != COUNTS | set(REASON_GROUPS) | {"failure"} or any(
        type(data[key]) is not int or not 0 <= data[key] <= 4194304 for key in COUNTS
    ):
        raise ValueError("invalid counts")
    for group, allowed in REASON_GROUPS.items():
        entries = data[group]
        if (
            not isinstance(entries, list)
            or len(entries) > len(allowed)
            or any(
                not isinstance(entry, list)
                or len(entry) != 2
                or entry[0] not in allowed
                or type(entry[1]) is not int
                or not 1 <= entry[1] <= 100000
                for entry in entries
            )
            or len(dict(entries)) != len(entries)
        ):
            raise ValueError("invalid reasons")
    types = dict(data["content_types"])
    count = dict(data["http_equiv"]).get("content-type", 0)
    if any(sum(types.get(key, 0) for key in group) != count for group in META_FIELDS) or any(
        types.get(key, 0) < data["utf8_head_meta"]
        for key in ("head", "exact_attributes", "html_utf8")
    ):
        raise ValueError("inconsistent element counts")
    warnings = dict(data["warnings"])
    local = warnings.get("withheld_indent", 0)
    if local and (
        local != dict(data["css_reasons"]).get("text-indent") or status != "SUCCESS_WITH_WARNINGS"
    ):
        raise ValueError("invalid local review")
    affected = warnings.get("unsupported_css", 0) + local + warnings.get("withheld_css", 0)
    reasons = dict(data["css_reasons"]).values()
    if (
        not max(reasons, default=0) <= affected <= sum(reasons)
        or data["utf8_head_meta"] > dict(data["http_equiv"]).get("content-type", 0)
        or max(affected, sum(dict(data["http_equiv"]).values()))
        > data["nodes"] - data["text_nodes"]
    ):
        raise ValueError("inconsistent element counts")
    failed = status == "FAILED"
    failure = data["failure"]
    if (
        status not in {"SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED", "FAILED"}
        or (failure not in FAILURES if failed else failure != "")
        or data["input_bytes"] != len(source)
        or data["output_blocks"] != len(row["blocks"])
        or data["output_characters"] != sum(len(block["text"]) for block in row["blocks"])
        or (failed and row["blocks"])
        or (
            not failed
            and data["included_nodes"] + sum(dict(data["excluded"]).values()) != data["text_nodes"]
        )
        or (status.startswith("SUCCESS") and not row["blocks"])
        or (status == "SUCCESS" and data["warnings"])
        or (
            status.startswith("SUCCESS")
            and set(dict(data["warnings"]))
            - {
                "image_omitted",
                "white_text",
                "unknown_tag",
                "text_free_translation",
                "withheld_indent",
                "withheld_css",
                "text_free_indent",
            }
        )
        or item["original"] != (None if failure == "encoding" else source.decode())
    ):
        raise ValueError("inconsistent extraction")
    return dict(digest=digest, status=status, version=item["version"], **data)


def passed(row: dict[str, Any]) -> bool:
    return bool(
        row["status"] in {"SUCCESS", "SUCCESS_WITH_WARNINGS"}
        and row["narrative"]["pass"]
        and not row["tables"]["extra"]
        and row["narrative_numbers"]
        and row["table_numbers"]
    )
