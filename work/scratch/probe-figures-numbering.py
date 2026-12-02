"""Probe: does the image file name carry the figure number, publisher by publisher?

If it does, a captionless figure can still be labelled and ordered, and a figure that was
never downloaded can be named in the warning instead of counted anonymously.

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\probe-figures-numbering.py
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

HOME = Path.home() / "AppData/Local/scholar-search/pages"
SAMPLES = {
    "MDPI": HOME / "10.3390_s26041303/page.mhtml",
    "Elsevier": HOME / "10.1016_j.cej.2023.144222/page.mhtml",
    "ACS": HOME / "10.1021_jacs.6c13448/page.mhtml",
    "Wiley": HOME / "10.1002_pen.23634/page.mhtml",
    "Springer": HOME / "10.1007_s11468-024-02246-z/page.mhtml",
    "Nature": Path(r"D:\Python\DeepSeek\DateWork\wensu-test-home\pages\Array-programming-with-NumPy-Nature\page.mhtml"),
}

PATTERNS = [
    ("gNNN", re.compile(r"(?:^|[-_.\s])g0*(\d{1,3})(?:[-_.\s]|$)")),
    ("grN", re.compile(r"(?:^|[-_.\s])gr0*(\d{1,3})(?:[-_.\s]|$)")),
    ("fig-N", re.compile(r"(?:^|[-_.\s])fig(?:ure)?[-_.\s]?0*(\d{1,3})(?:[-_.\s]|$)", re.IGNORECASE)),
    ("FigN", re.compile(r"fig(?:ure)?0*(\d{1,3})", re.IGNORECASE)),
    ("tNNN", re.compile(r"(?:^|[-_.\s])t0*(\d{1,3})(?:[-_.\s]|$)")),
    ("trail-0011", re.compile(r"_(\d{3,4})(?:\.[a-z]+)?$")),
]


def html_of(path: Path) -> str:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode("utf-8", "replace")
    return ""


print(f"{'publisher':10s} {'figure':>6s} {'cap#':>5s} {'file#':>6s} {'kind':>10s}  file")
for name, path in SAMPLES.items():
    if not path.is_file():
        continue
    doc = lxml.html.fromstring(html_of(path))
    pairs = 0
    agree = 0
    for container in page2md._captioned_figures(doc, 40)[:8]:
        image = container.xpath(".//img")
        if not image:
            continue
        src = (image[0].get("src") or "").strip()
        stem = page2md._stem(src)
        caption = container.xpath('.//*[contains(@class, "caption") or self::figcaption]')
        cap_text = page2md._text(caption[0]) if caption else ""
        cap_number = page2md._FIGURE_CAPTION_RE.match(cap_text)
        file_number, kind = "", ""
        for label, pattern in PATTERNS:
            match = pattern.search(stem)
            if match:
                file_number, kind = match.group(1), label
                break
        pairs += 1
        if cap_number and file_number and file_number.lstrip("0") == re.sub(r"\D", "", cap_number.group(0)):
            agree += 1
        print(
            f"{name:10s} {pairs:6d} {str(cap_number.group(0) if cap_number else '-'):>5s} "
            f"{file_number:>6s} {kind:>10s}  {stem[:46]}"
        )
    print(f"{name:10s} -> {agree}/{pairs} caption number == file number")
