"""Wiley: was the figure ever downloaded into the page, or only declared in the DOM?

Answers three things from the captured MHTML: the <img> attributes (lazy? srcset?),
whether any part carries a `cms/asset` location, and whether the figure hosts appear at all.
"""

from __future__ import annotations

import email
import sys
from email import policy
from pathlib import Path

sys.path.insert(0, "src")

import lxml.html  # noqa: E402

from scholar_search import page2md  # noqa: E402

HOME = Path.home() / "AppData/Local/scholar-search/pages"
SAMPLES = sorted(HOME.glob("*pen*23634*/page.mhtml")) + sorted(
    HOME.glob("*wiley*/page.mhtml")
)
for path in SAMPLES:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    markup, parts = "", []
    for part in message.walk():
        location = (part.get("Content-Location") or "").strip()
        if location and part.get_content_maintype() != "text":
            parts.append(location)
        elif part.get_content_type() == "text/html" and not markup:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                markup = payload.decode(part.get_content_charset() or "utf-8", "replace")
    doc = lxml.html.fromstring(markup or "<html></html>")
    figures = [img for img in doc.xpath("//img") if "fig-" in (img.get("src") or "")]
    assets = [loc for loc in parts if "cms/asset" in loc]
    print(f"\n=== {path.parent.name} ({path.stat().st_size // 1024} KB, {len(doc.xpath('//img'))} img) ===")
    print(f"  parts: {len(parts)} total, {len(assets)} with cms/asset")
    print(f"  figure imgs in DOM: {len(figures)}")
    for img in figures[:4]:
        attrs = {k: v for k, v in img.attrib.items() if k in {"src", "srcset", "loading", "data-src", "class"}}
        print(f"    {attrs}")
    lazy = doc.xpath("//img[@loading='lazy']")
    print(f"  lazy imgs: {len(lazy)}")
    print(f"  count of 'fig-0001' anywhere in markup: {markup.count('fig-0001')}")
