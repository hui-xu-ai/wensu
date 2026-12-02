"""Does any capture in the local corpus hold a Wiley figure part?

If a scrolled capture carries `pen23634-fig-0001-m.png` as a part, then the gap is scrolling,
not the capture method — and the corpus already proves it without spending a navigation.
"""

from __future__ import annotations

import email
import re
from email import policy
from pathlib import Path

HOME = Path.home() / "AppData/Local/scholar-search/pages"
TEST = Path(r"D:\Python\DeepSeek\DateWork\wensu-test-home\pages")
FIGURE = re.compile(r"fig[-_]?0*\d{2,3}[-_.]", re.IGNORECASE)

heavy = []
for root in (HOME, TEST):
    for path in root.glob("*/page.mhtml"):
        try:
            message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
        except Exception:  # noqa: BLE001 - a broken capture is not what this probe is about
            continue
        locations = [
            (part.get("Content-Location") or "").strip()
            for part in message.walk()
            if part.get_content_maintype() == "image"
        ]
        hits = [loc for loc in locations if FIGURE.search(loc.rsplit("/", 1)[-1])]
        if hits:
            heavy.append((path.parent.name, len(locations), len(hits), hits[0][-58:]))

heavy.sort(key=lambda row: row[2], reverse=True)
print(f"{len(heavy)} captures carry figure-named image parts\n")
for name, total, hit, example in heavy[:15]:
    print(f"{hit:3d}/{total:<3d} {name[:52]:52s} {example}")
