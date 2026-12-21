"""Private, networkless child. Pipe only to the isolated browser reference."""

import json
import resource
import signal
import sys
from dataclasses import asdict
from time import monotonic

from investment_research.infrastructure.sec_download import _TAIL_LIMIT
from investment_research.modules.sec.html_transfer import _TERMINAL, MAX_HTML


def original(frame: bytes) -> bytes:
    size = int.from_bytes(frame[:4])
    body = frame[4:]
    if not 0 < size <= len(body) <= MAX_HTML:
        raise ValueError("size")
    count = body.lower().count(b"<script")
    if len(body) == size and not count:
        return body
    match = _TERMINAL.search(body, max(0, len(body) - _TAIL_LIMIT))
    if not match or count != 1 or len(body) - len(match[1]) != size:
        raise ValueError("delivery")
    return body[: match.start(1)] + body[match.end(1) :]


def main() -> None:
    if sys.stdin.isatty() or sys.stdout.isatty():
        raise SystemExit(2)
    signal.alarm(20)
    frame = sys.stdin.buffer.read(MAX_HTML + 5)
    if sys.argv[1:] == ["frame-v3"]:
        cases = [v3_case(original(frame), control=False)]
    elif not sys.argv[1:] and frame == b"check-v3":
        cases = v3_controls()
    else:
        raise ValueError("invalid reference mode")
    payload = json.dumps(cases, ensure_ascii=False).encode()
    if len(payload) > 48 * 1024 * 1024:
        raise ValueError("output")
    sys.stdout.buffer.write(payload)


def v3_controls() -> list[dict[str, object]]:
    """Keep candidate text on the private parser-to-browser pipe."""
    cases: list[dict[str, object]] = []
    for markup in (
        '<html xmlns:ix="urn:test"><body><div style="width:100%">'
        '<ix:header style="display:none"><ix:hidden>999</ix:hidden></ix:header>'
        'Revenue&nbsp;<span style="-sec-ix-hidden:f">$</span>'
        "<ix:nonFraction>1,200</ix:nonFraction><ix:exclude> million</ix:exclude></div>"
        "<table><tr><th>Revenue</th><td>($12.5)</td></tr></table></body></html>",
        "<center><font>Q2 🚀</font></center><p>Growth &amp; sales</p>"
        "<div hidden>999</div><div>Growth &amp; sales</div>",
        '<div style="visibility:hidden">999<span style="visibility:visible">Net</span>'
        "</div><p>Margin <span>12</span>%</p><table><tr><td>2026<td>10.9%</table>",
    ):
        cases.append(v3_case(markup.encode(), control=True))
    return cases


def v3_case(source: bytes, *, control: bool) -> dict[str, object]:
    from investment_research.infrastructure.parsing.sec_html import extract_html

    started = monotonic()
    result = extract_html(source)
    if control and result.status not in {"SUCCESS", "SUCCESS_WITH_WARNINGS"}:
        raise ValueError("invalid control")
    row = dict(
        policy="sec-text-v3",
        status="ok" if control else result.status,
        ms=round(1000 * (monotonic() - started)),
        peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        blocks=[
            dict(
                start=b.start_character,
                end=b.end_character,
                tag="td" if b.cell else "p",
                text=b.text,
            )
            for b in result.blocks
        ],
    )
    return dict(
        original=source.decode() if result.diagnostics.failure != "encoding" else None,
        digest=result.original_sha256,
        versions=[row],
        diagnostics=asdict(result.diagnostics),
        version=result.version,
    )


if __name__ == "__main__":
    main()
