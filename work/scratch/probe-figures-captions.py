"""Why RSC/PNAS/Duplicate cases lose their captions: print the alt text and the DOM captions."""

from __future__ import annotations

import email
import re
import sys
from email import policy
from pathlib import Path

sys.path.insert(0, "src")

import lxml.html  # noqa: E402

from scholar_search import page2md  # noqa: E402

ROOTS = [
    Path.home() / "AppData/Local/scholar-search/pages",
    Path(r"D:\Python\DeepSeek\DateWork\wensu-test-home\pages"),
]
PREFIXES = ["A-chloride-doped-silver", "Rational-construction-of-a-library", "Flexible-and-Electrically"]


def find(prefix: str) -> Path | None:
    for root in ROOTS:
        for path in root.glob(f"{prefix}*/page.mhtml"):
            return path
    return None


def html_of(path: Path) -> str:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


for prefix in PREFIXES:
    path = find(prefix)
    if path is None:
        print(f"{prefix}: not found")
        continue
    markup = html_of(path)
    doc = lxml.html.fromstring(markup or "<html></html>")
    print(f"\n===== {path.parent.name[:50]} =====")
    figures = doc.xpath("//figure")
    print(f"  <figure>: {len(figures)}")
    for figure in figures[:2]:
        captions = figure.xpath('.//*[contains(@class, "caption") or self::figcaption]')
        print(f"    figure class={figure.get('class')!r}")
        for node in captions[:2]:
            print(f"      caption <{node.tag} class={node.get('class')!r}> {page2md._text(node)[:70]!r}")
        print(f"      figure text: {' '.join(figure.text_content().split())[:70]!r}")
    lines = [line for line in page2md._figure_markdown(markup).split("\n\n") if line]
    print(f"  rendered lines: {len(lines)}")
    for line in lines[:3]:
        print(f"    {line[:100]}")
