"""S0-4 probe: is the MDPI gap a capture gap or a matching gap?

For each sample, print the image URLs the page references and the Content-Locations the
MHTML carries, then how many match exactly, by stem, and not at all.

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\probe-figures-match.py
"""

from __future__ import annotations

import email
from email import policy
from pathlib import Path
from urllib.parse import unquote, urlsplit

import lxml.html

HOME = Path.home() / "AppData" / "Local" / "scholar-search"
SAMPLES = {
    "MDPI": "pages/10.3390_s26041303/page.mhtml",
    "Elsevier": "pages/10.1016_j.cej.2023.144222/page.mhtml",
    "ACS": "pages/10.1021_jacs.6c13448/page.mhtml",
    "Wiley": "pages/10.1002_pen.23634/page.mhtml",
    "Springer": "pages/10.1007_s11468-024-02246-z/page.mhtml",
}


def stem(text: str) -> str:
    name = unquote(urlsplit(text).path.rsplit("/", 1)[-1])
    return name.rsplit(".", 1)[0].lower() if "." in name else name.lower()


def split(path: Path) -> tuple[str, list[str]]:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    markup = ""
    locations: list[str] = []
    for part in message.walk():
        location = (part.get("Content-Location") or "").strip()
        if location and part.get_content_maintype() == "image":
            locations.append(location)
        elif part.get_content_type() == "text/html" and not markup:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                markup = payload.decode(part.get_content_charset() or "utf-8", "replace")
    return markup, locations


def main() -> int:
    for name, relative in SAMPLES.items():
        path = HOME / relative
        if not path.is_file():
            print(f"{name}: missing")
            continue
        markup, locations = split(path)
        doc = lxml.html.fromstring(markup or "<html></html>")
        sources = [(image.get("src") or "").strip() for image in doc.xpath("//img")]
        sources = [src for src in sources if src and not src.startswith("data:")]
        exact = [src for src in sources if src in locations]
        by_stem = [src for src in sources if src not in locations and stem(src) in {stem(loc) for loc in locations}]
        unmatched = [src for src in sources if src not in locations and stem(src) not in {stem(loc) for loc in locations}]
        print(f"\n===== {name}: {len(sources)} img src, {len(locations)} image parts =====")
        print(f"  exact match {len(exact)} | stem match {len(by_stem)} | no part {len(unmatched)}")
        for src in by_stem[:5]:
            print(f"  stem-only: {src.rsplit('/', 1)[-1][:55]}")
        for src in unmatched[:6]:
            print(f"  no part  : {src.rsplit('/', 1)[-1][:55]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
