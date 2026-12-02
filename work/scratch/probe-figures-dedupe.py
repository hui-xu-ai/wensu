"""Why the de-duplication dropped figures: print each candidate block and its dedupe keys."""

from __future__ import annotations

import email
import re
import sys
from email import policy
from pathlib import Path

sys.path.insert(0, "src")

import lxml.html  # noqa: E402

from scholar_search import page2md  # noqa: E402

HOME = Path.home() / "AppData/Local/scholar-search/pages"
SAMPLES = {
    "ACS": HOME / "10.1021_jacs.6c13448/page.mhtml",
    "Elsevier": HOME / "10.1016_j.cej.2023.144222/page.mhtml",
    "MDPI": HOME / "10.3390_s26041303/page.mhtml",
}


def html_of(path: Path) -> str:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode("utf-8", "replace")
    return ""


for name, path in SAMPLES.items():
    doc = lxml.html.fromstring(html_of(path))
    print(f"\n===== {name}: {len(doc.xpath('//figure'))} figure, {len(doc.xpath('//img'))} img =====")
    count = 0
    for figure in doc.xpath("//figure[not(ancestor::section[@id])]"):
        markdown = page2md._figure_block(figure)
        if not markdown:
            continue
        count += 1
        caption = markdown[2 : markdown.find("]")][:40]
        stem = page2md._figure_stem(markdown)
        numbered = page2md._FIGURE_CAPTION_RE.match(markdown[2 : markdown.find("]")])
        print(f"  [{count:2d}] cap={caption!r:45s} stem={stem[:38]!r:40s} n={numbered.group(0) if numbered else '-'}")
    result = page2md._figure_markdown(html_of(path))
    print(f"  -> _figure_markdown: {result.count('![')} blocks")
