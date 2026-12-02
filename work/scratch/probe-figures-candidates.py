"""Which captioned containers MDPI yields, in document order, and which image each one picks."""

from __future__ import annotations

import email
import sys
from email import policy
from pathlib import Path

sys.path.insert(0, "src")

import lxml.html  # noqa: E402

from scholar_search import page2md  # noqa: E402

PATH = Path.home() / "AppData/Local/scholar-search/pages/10.3390_s26041303/page.mhtml"


def html_of(path: Path) -> str:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode("utf-8", "replace")
    return ""


doc = lxml.html.fromstring(html_of(PATH))
for index, container in enumerate(page2md._captioned_figures(doc, 40), 1):
    caption = container.xpath('.//*[contains(@class, "caption")]')
    caption_text = page2md._text(caption[0])[:38] if caption else "-"
    chain = []
    node = container
    for _ in range(3):
        node = node.getparent()
        if node is None or not isinstance(node.tag, str):
            break
        chain.append(f"{node.tag}.{(node.get('class') or '')[:18]}")
    print(
        f"[{index:2d}] {container.tag}.{(container.get('class') or '')[:22]:22s} "
        f"imgs={len(container.xpath('.//img'))} cap={caption_text!r:42s} up={' < '.join(chain)}"
    )
