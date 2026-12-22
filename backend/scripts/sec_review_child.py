"""One offline CSS inventory inside the isolated parser. No raw HTML output."""

import json
import signal
import sys
from collections import Counter
from hashlib import sha256

from selectolax.lexbor import LexborNode

from investment_research.infrastructure.parsing.sec_html import VERSION, _Reader
from investment_research.infrastructure.parsing.sec_patterns import Path, layer
from investment_research.infrastructure.parsing.sec_visibility import Visibility
from investment_research.modules.sec.html_transfer import MAX_HTML


class Probe(_Reader):
    """Observe direct review decisions separately from discarded local exclusions."""

    def __init__(self) -> None:
        super().__init__()
        self.groups: Counter[str] = Counter()
        self.causes: Counter[str] = Counter()
        self.local = 0
        self.frame: tuple[LexborNode, Visibility, Path, int] | None = None

    def walk(
        self,
        node: LexborNode,
        parent: Visibility,
        depth: int,
        in_table: bool,
        ancestor: Path = (),
        scope: set[str] | None = None,
    ) -> None:
        previous = self.frame
        self.frame = node, parent, ancestor, self.visible_chars
        super().walk(node, parent, depth, in_table, ancestor, scope)
        self.frame = previous

    def warn(self, reason: str, *, review: bool = True) -> None:
        if review:
            self.causes[reason] += 1
        if reason == "unsupported_css" and self.frame:
            node, parent, ancestors, before = self.frame
            tag = node.tag or ""
            _, reasons = parent.child(tag, node.attributes)
            issue = next(iter(reasons)) if len(reasons) == 1 else "mixed"
            element = (
                tag if tag in {"p", "div", "span", "td", "th", "li", "table", "body"} else "other"
            )
            context = (*ancestors, layer(tag, node.attributes))
            props = {key for _, pairs in context for key, _ in pairs}
            geometry = bool(
                props & {"height", "max-height", "overflow", "overflow-y", "transform", "position"}
            )
            spacing = any(k.startswith(("margin", "padding")) for k in props)
            key = "/".join(
                (
                    issue,
                    element,
                    "text" if self.visible_chars > before else "empty",
                    "geometry" if geometry else "plain",
                    "spacing" if spacing else "unspaced",
                )
            )
            self.groups[key] += 1
        super().warn(reason, review=review)

    def clear_local(self) -> None:
        self.local = len(self.withheld)
        if not self.review:
            self.causes["no_eligible_blocks"] += 1
        super().clear_local()


def main() -> None:
    signal.alarm(20)
    body = sys.stdin.buffer.read(MAX_HTML + 1)
    reader = Probe()
    status = reader.parse(body)
    print(
        json.dumps(
            dict(
                digest=sha256(body).hexdigest(),
                version=VERSION,
                status=status,
                local_blocks=reader.local,
                causes=reader.causes,
                groups=reader.groups,
            )
        )
    )


if __name__ == "__main__":
    main()
