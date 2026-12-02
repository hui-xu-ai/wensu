"""S0-3c probe: which image parts the MHTML already carries, and what page2md did with them.

The question this answers: is the figure the reader sees already inside the capture (so
`page2md` could localise it today), or is it only reachable through CDP?

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\probe-figures-parts.py
"""

from __future__ import annotations

import email
import re
from email import policy
from pathlib import Path

HOME = Path.home() / "AppData" / "Local" / "scholar-search"
SAMPLES = {
    "MDPI": ("pages/10.3390_s26041303", "page.mhtml"),
    "Elsevier": ("pages/10.1016_j.cej.2023.144222", "page.mhtml"),
    "ACS": ("pages/10.1021_jacs.6c13448", "page.mhtml"),
    "Wiley": ("pages/10.1002_pen.23634", "page.mhtml"),
    "Springer": ("pages/10.1007_s11468-024-02246-z", "page.mhtml"),
}


def parts_of(path: Path) -> list[tuple[str, int, str]]:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    found: list[tuple[str, int, str]] = []
    for part in message.walk():
        location = (part.get("Content-Location") or "").strip()
        payload = part.get_payload(decode=True)
        if not location or not isinstance(payload, bytes):
            continue
        found.append((location[-70:], len(payload), part.get_content_type()))
    return found


def main() -> int:
    for name, (folder, filename) in SAMPLES.items():
        path = HOME / folder / filename
        if not path.is_file():
            print(f"{name}: missing {path}")
            continue
        found = parts_of(path)
        images = [entry for entry in found if entry[2].startswith("image/")]
        print(f"\n===== {name}: {len(found)} parts, {len(images)} images =====")
        for location, size, mime in images[:12]:
            print(f"  {size:>8,} B  {mime:12s} {location}")
        markdown = HOME / folder / "md" / "page.md"
        if markdown.is_file():
            text = markdown.read_text(encoding="utf-8", errors="replace")
            local = re.findall(r"!\[[^\]]*\]\((assets/[^)]+)\)", text)
            remote = re.findall(r"!\[[^\]]*\]\((https?://[^)]+)\)", text)
            print(f"  page.md: {len(local)} local asset links, {len(remote)} remote links")
            for link in remote[:4]:
                print(f"    remote: {link[-70:]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
