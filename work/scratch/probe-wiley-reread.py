"""Compare the old and the fresh capture of the same Wiley article: is the figure inside?"""

from __future__ import annotations

import email
import re
from email import policy
from pathlib import Path

FILES = {
    "before (2026-11-26)": Path(r"D:\Python\DeepSeek\DateWork\.tmp\pen23634-before.mhtml"),
    "after  (2026-12-01)": Path.home()
    / "AppData/Local/scholar-search/pages/10.1002_pen.23634/page.mhtml",
}

for label, path in FILES.items():
    if not path.is_file():
        print(f"{label}: missing {path}")
        continue
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    parts = [
        (part.get("Content-Location") or "").strip()
        for part in message.walk()
        if part.get_content_maintype() == "image"
    ]
    markup = ""
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                markup = payload.decode("utf-8", "replace")
                break
    figures = [loc for loc in parts if re.search(r"fig-0*\d{1,3}[-_.]", loc.rsplit("/", 1)[-1], re.I)]
    print(f"\n=== {label}: {path.stat().st_size // 1024} KB ===")
    print(f"  image parts     : {len(parts)}")
    print(f"  figure parts    : {len(figures)}")
    for loc in figures[:4]:
        print(f"    {loc.rsplit('/', 1)[-1]}")
    print(f"  lazy attrs      : {len(re.findall(r'loading=.lazy', markup))}")
    print(f"  figure__image   : {len(re.findall(r'figure__image', markup))}")
    print(f"  <figure>        : {len(re.findall(r'<figure', markup))}")
