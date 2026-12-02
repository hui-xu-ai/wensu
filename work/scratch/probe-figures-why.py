"""Why only one MDPI figure survives: print what each <img> resolves to."""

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
for image in doc.xpath("//img"):
    src = (image.get("src") or "").strip()
    if "g00" not in src:
        continue
    container = page2md._captioned_figure(image)
    kind = "none" if container is None else f"{container.tag}.{(container.get('class') or '')[:20]}"
    print(f"{src.rsplit('/', 1)[-1][:45]:45s} -> {kind}")
