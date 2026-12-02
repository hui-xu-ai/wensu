"""Probe 2: file-name number vs caption number, for <figure>-based sites too."""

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
    "Nature": Path(
        r"D:\Python\DeepSeek\DateWork\wensu-test-home\pages"
        r"\Array-programming-with-NumPy-Nature\page.mhtml"
    ),
}

PATTERNS = [
    ("gNNN", re.compile(r"(?:^|[-_.\s])g0*(\d{1,3})(?:[-_.\s]|$)")),
    ("grN", re.compile(r"(?:^|[-_.\s])gr0*(\d{1,3})(?:[-_.\s]|$)")),
    ("gaN", re.compile(r"(?:^|[-_.\s])ga0*(\d{1,3})(?:[-_.\s]|$)")),
    ("fig-N", re.compile(r"fig(?:ure)?[-_.]?0*(\d{1,3})(?:[-_.]|$)", re.IGNORECASE)),
    ("tNNN", re.compile(r"(?:^|[-_.\s])t0*(\d{1,3})(?:[-_.\s]|$)")),
    ("trail", re.compile(r"_(\d{3,4})$")),
]
CAPTION = re.compile(r"(figure|fig\.?|scheme|table|图|表)\s*0*(\d{1,3})", re.IGNORECASE)


def html_of(path: Path) -> str:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode("utf-8", "replace")
    return ""


def number_of(stem: str) -> tuple[str, str]:
    for label, pattern in PATTERNS:
        match = pattern.search(stem)
        if match:
            return match.group(1).lstrip("0") or "0", label
    return "", ""


for name, path in SAMPLES.items():
    if not path.is_file():
        continue
    doc = lxml.html.fromstring(html_of(path))
    print(f"\n===== {name} =====")
    rows = 0
    agree = 0
    for figure in doc.xpath("//figure")[:10]:
        image = figure.xpath(".//img")
        if not image:
            continue
        stem = page2md._stem((image[0].get("src") or "").strip())
        text = " ".join(figure.text_content().split())[:60]
        caption = CAPTION.search(text)
        file_number, kind = number_of(stem)
        same = bool(caption and file_number and caption.group(2).lstrip("0") == file_number)
        rows += 1
        agree += int(same)
        print(
            f"  cap={caption.group(0) if caption else '-':12s} file={file_number or '-':>4s} "
            f"[{kind:6s}] {stem[:44]:44s} {'OK' if same else ('~' if caption and file_number else '')}"
        )
    # images with no figure ancestor at all: the lazy / never-loaded ones
    loose = [img for img in doc.xpath("//img[not(ancestor::figure)]")]
    numbered = [(page2md._stem((img.get('src') or '')), number_of(page2md._stem((img.get('src') or '')))) for img in loose]
    numbered = [(stem, parsed) for stem, parsed in numbered if parsed[0]]
    print(f"  figures: {rows}, caption==file: {agree}; loose numbered imgs: {len(numbered)}")
    for stem, parsed in numbered[:6]:
        print(f"    loose {parsed} {stem[:50]}")
