"""SEC HTML structural admission, imported only by the restricted parser child."""

import re
from html.parser import HTMLParser

from selectolax.lexbor import LexborHTMLParser

from investment_research.modules.sec.html_transfer import HtmlAdmission, HtmlReceipt, candidate

from .sec_html import VERSION, _html_bytes, _payload, extract_html


class _Structure(HTMLParser):
    """Check explicit framing and active markup before DOM repair."""

    def __init__(self) -> None:
        super().__init__()
        self.frames: list[str] = []
        self.characters = 0
        self.in_head = False
        self.seen_head = False
        self.seen_directive = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "head":
            if self.seen_head or self.frames != ["html"]:
                raise ValueError("ambiguous head")
            self.in_head = self.seen_head = True
        if tag in {"html", "body"}:
            if self.in_head:
                raise ValueError("unclosed head")
            self.frames.append(tag)
        elif tag in {
            "script",
            "iframe",
            "frame",
            "frameset",
            "object",
            "embed",
            "applet",
            "form",
            "base",
            "svg",
            "math",
            "link",
            "template",
            "textarea",
            "plaintext",
            "xmp",
            "noscript",
            "noembed",
            "noframes",
            "xml",
        }:
            raise ValueError("active or ambiguous markup")
        if len(attrs) > 64 or len(dict(attrs)) != len(attrs):
            raise ValueError("ambiguous attributes")
        for key, value in attrs:
            val = (value or "").strip().lower()
            if key.startswith("on") or key in {"srcdoc", "action", "formaction"}:
                raise ValueError("active attribute")
            if key == "http-equiv":
                if (
                    tag != "meta"
                    or val != "content-type"
                    or self.seen_directive
                    or not self.in_head
                    or set(dict(attrs)) != {"http-equiv", "content"}
                ):
                    raise ValueError("active or ambiguous directive")
                self.seen_directive = True
            if key == "charset" and val != "utf-8":
                raise ValueError("charset")
            if key in {"href", "src", "xlink:href"} and re.match(
                r"(?:javascript|vbscript|data|file):", "".join(val.split())
            ):
                raise ValueError("active reference")
        if (
            tag == "meta"
            and "http-equiv" in dict(attrs)
            and not re.fullmatch(
                r"text/html(?:\s*;\s*charset\s*=\s*utf-8)?",
                (dict(attrs).get("content") or "").strip(),
                re.I | re.ASCII,
            )
        ):
            raise ValueError("media declaration")

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            if not self.in_head:
                raise ValueError("unexpected head closure")
            self.in_head = False
        if tag in {"body", "html"}:
            self.frames.append("/" + tag)

    def handle_data(self, data: str) -> None:
        self.characters += len(data)
        if data.strip() and len(self.frames) in {0, 4}:
            raise ValueError("outside html")

    def handle_decl(self, decl: str) -> None:
        if self.frames or not re.fullmatch("doctype\\s+html", decl, re.I):
            raise ValueError("declaration")

    def handle_pi(self, data: str) -> None:
        raise ValueError("instruction")


def admit_html(body: bytes, request: HtmlAdmission) -> HtmlReceipt:
    original, receipt = candidate(body, request)
    if request.parser != VERSION:
        raise ValueError("version")
    if receipt.start is not None:
        # A terminal-looking byte pattern in a comment or attribute is not a script.
        transfer = LexborHTMLParser(_html_bytes(body).decode("utf-8-sig"))
        scripts = transfer.tags("script")
        if len(scripts) != 1 or scripts[0].parent is None or scripts[0].parent.tag != "body":
            raise ValueError("delivery element")
        del scripts, transfer
    markup = _payload(original)
    if not re.search(r"</html>\s*\Z", markup, re.I) or re.search(
        r"<!\[|@import\b|expression\s*\(|url\s*\(|request rate threshold exceeded|"
        r"your request originates from an undeclared automated tool|"
        r"<title[^>]*>\s*(?:access denied|error\b|sec\.gov\s*\||ixviewer|inline xbrl viewer)",
        markup,
        re.I,
    ):
        raise ValueError("unexpected page")
    check = _Structure()
    check.feed(markup)
    check.close()
    if (
        check.frames != ["html", "body", "/body", "/html"]
        or check.rawdata
        or check.characters > request.character_limit
    ):
        raise ValueError("framing")
    result = extract_html(original)
    if result.status == "FAILED" or not result.blocks:
        raise ValueError("invalid original")
    return receipt
