"""Reliability audit: run the converter over the whole local corpus and measure figure output.

For every distinct capture: how many figures the page declares, how many the Markdown shows,
how many ended up as local files, how many stayed links, and how the lines were labelled
(caption vs file-name vs nothing). Offline: no quota, no browser.

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\audit-figures-corpus.py
"""

from __future__ import annotations

import email
import hashlib
import json
import re
import sys
import tempfile
from email import policy
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, "src")

import lxml.html  # noqa: E402

from scholar_search import page2md  # noqa: E402

ROOTS = [
    Path.home() / "AppData/Local/scholar-search/pages",
    Path(r"D:\Python\DeepSeek\DateWork\wensu-test-home\pages"),
]
OUT_ROOT = Path(r"D:\Python\DeepSeek\DateWork\.tmp\figure-audit")
FIGURE_LINE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)", re.MULTILINE)
LABELLED = re.compile(r"^\s*(figure|fig\.?|scheme|table|图|表)\s*\d+", re.IGNORECASE)


def host_of(markup: str) -> str:
    match = re.search(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"', markup, re.IGNORECASE)
    if not match:
        match = re.search(r'<meta[^>]+property="og:url"[^>]+content="([^"]+)"', markup, re.IGNORECASE)
    return urlsplit(match.group(1)).hostname or "" if match else ""


def publisher_of(host: str) -> str:
    host = host.lower()
    for needle, name in (
        ("sciencedirect", "Elsevier"),
        ("elsevier", "Elsevier"),
        ("mdpi", "MDPI"),
        ("wiley", "Wiley"),
        ("nature", "Nature/Springer"),
        ("springer", "Nature/Springer"),
        ("acs.org", "ACS"),
        ("pnas", "PNAS"),
        ("rsc.org", "RSC"),
        ("tandfonline", "T&F"),
        ("sagepub", "Sage"),
        ("springeropen", "SpringerOpen"),
        ("science.org", "Science"),
    ):
        if needle in host:
            return name
    return host or "unknown"


def load(path: Path) -> tuple[str, dict[str, str]]:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    markup = ""
    parts: dict[str, str] = {}
    for part in message.walk():
        location = (part.get("Content-Location") or "").strip()
        if location and part.get_content_maintype() == "image":
            parts[page2md._stem(location)] = location
        elif part.get_content_type() == "text/html" and not markup:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                markup = payload.decode(part.get_content_charset() or "utf-8", "replace")
    return markup, parts


def declared_figures(markup: str) -> tuple[int, int]:
    """(figures with an image, how many of them are lazily declared)."""

    doc = lxml.html.fromstring(markup or "<html></html>")
    total = lazy = 0
    for figure in doc.xpath("//figure"):
        image = figure.xpath(".//img")
        if image:
            total += 1
            lazy += int(image[0].get("loading") == "lazy")
    for container in page2md._captioned_figures(doc, 40):
        image = container.xpath(".//img")
        if image:
            total += 1
            lazy += int(image[0].get("loading") == "lazy")
    return total, lazy


def main() -> int:
    seen: set[str] = set()
    rows: list[dict[str, object]] = []
    for root in ROOTS:
        for path in sorted(root.glob("*/page.mhtml")):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            if digest in seen:
                continue
            seen.add(digest)
            try:
                markup, parts = load(path)
            except Exception as error:  # noqa: BLE001
                print(f"skip {path.parent.name}: {error}")
                continue
            if not markup:
                continue
            declared, lazy = declared_figures(markup)
            publisher = publisher_of(host_of(markup))
            try:
                meta = page2md.convert(path, OUT_ROOT / digest)
            except Exception as error:  # noqa: BLE001
                rows.append({"id": path.parent.name[:40], "publisher": publisher, "error": str(error)})
                continue
            markdown = (OUT_ROOT / digest / "page.md").read_text(encoding="utf-8")
            lines = FIGURE_LINE.findall(markdown)
            labelled = sum(1 for alt, _src in lines if LABELLED.match(alt))
            rows.append(
                {
                    "id": path.parent.name[:40],
                    "publisher": publisher,
                    "declared": declared,
                    "lazy": lazy,
                    "extracted": len(lines),
                    "labelled": labelled,
                    "local": int(meta.get("images_copied") or 0),
                    "missing": int(meta.get("images_missing") or 0),
                    "remote": int(meta.get("images_remote") or 0),
                    "numbers": meta.get("images_remote_numbers") or [],
                    "carried": len(parts),
                }
            )

    print(json.dumps(rows, ensure_ascii=False))
    (OUT_ROOT / "rows.json").parent.mkdir(parents=True, exist_ok=True)
    try:
        (OUT_ROOT / "rows.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
