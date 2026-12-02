"""Which article is this capture, and how many lazy figures does it declare?"""

from __future__ import annotations

import email
import re
from email import policy
from pathlib import Path

PATH = (
    Path.home()
    / "AppData/Local/scholar-search/pages/10.1002_pen.23634/page.mhtml"
)

message = email.message_from_bytes(PATH.read_bytes(), policy=policy.default)
markup = ""
for part in message.walk():
    if part.get_content_type() == "text/html":
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            markup = payload.decode("utf-8", "replace")
            break

canonical = re.findall(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"', markup)
doi = re.findall(r'name="citation_doi"[^>]+content="([^"]+)"', markup)
title = re.findall(r'name="citation_title"[^>]+content="([^"]+)"', markup)

print(f"file      : {PATH} ({PATH.stat().st_size // 1024} KB)")
print(f"canonical : {canonical[:1]}")
print(f"doi       : {doi[:1]}")
print(f"title     : {title[:1]}")
print(f"figures   : {len(re.findall(r'<figure', markup))}")
print(f"lazy imgs : {len(re.findall(r'loading=.lazy', markup))}")
print(f"figure img: {len(re.findall(r'figure__image', markup))}")
