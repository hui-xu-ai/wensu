"""Corpus-wide: how many figures does each capture declare vs actually carry?

`declared` = <img> inside a <figure> (or in a caption-anchored container); `carried` = a part
whose file name matches the image's stem. The difference is what a scroll would buy.
"""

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


def split(path: Path) -> tuple[str, list[str]]:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    markup, locations = "", []
    for part in message.walk():
        location = (part.get("Content-Location") or "").strip()
        if location and part.get_content_maintype() == "image":
            locations.append(page2md._stem(location))
        elif part.get_content_type() == "text/html" and not markup:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                markup = payload.decode(part.get_content_charset() or "utf-8", "replace")
    return markup, locations


rows = []
for root in ROOTS:
    for path in root.glob("*/page.mhtml"):
        try:
            markup, parts = split(path)
        except Exception:  # noqa: BLE001
            continue
        if not markup:
            continue
        doc = lxml.html.fromstring(markup)
        declared: list[str] = []
        lazy = 0
        for figure in doc.xpath("//figure"):
            image = figure.xpath(".//img")
            if image:
                stem = page2md._stem((image[0].get("src") or "").strip())
                if stem:
                    declared.append(stem)
                    lazy += int(image[0].get("loading") == "lazy")
        available = set(parts)

        def carried_of(stem: str) -> bool:
            if stem in available:
                return True
            # the size variant the browser actually downloaded (`…-g001` → `…-g001-550`)
            return any(candidate.startswith(stem + "-") for candidate in available)

        carried = sum(1 for stem in declared if carried_of(stem))
        if declared:
            rows.append((carried, len(declared), lazy, path.parent.name))

rows.sort(key=lambda row: row[0] - row[1])
print(f"{len(rows)} captures declare figures")
full = sum(1 for carried, declared, _lazy, _ in rows if carried == declared)
partial = sum(1 for carried, declared, _lazy, _ in rows if 0 < carried < declared)
empty = sum(1 for carried, declared, _lazy, _ in rows if carried == 0)
print(f"  all carried: {full} | some carried: {partial} | none carried: {empty}")
missing = sum(declared - carried for carried, declared, _lazy, _ in rows)
total = sum(declared for _, declared, _lazy, _ in rows)
print(f"  figures declared {total}, carried {total - missing}, missing {missing}")
print("\nworst 8 (carried/declared, lazily-declared):")
for carried, declared, lazy, name in rows[:8]:
    print(f"  {carried}/{declared}  lazy={lazy:<2d} {name[:56]}")
