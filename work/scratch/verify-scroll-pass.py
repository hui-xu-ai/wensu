"""Real-link check for ADR 0032: does `assets=True` actually bring the figures into the capture?

Runs the repository's own kernel against the live bridge (no MCP server in the way, because the
running one still has the previous code in memory). Costs 2 quota units (one navigation).

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\verify-scroll-pass.py [DOI]
"""

from __future__ import annotations

import email
import json
import os
import re
import sys
from email import policy
from pathlib import Path

if os.environ.get("WENSU_REPO") == "1":
    sys.path.insert(0, "src")

from scholar_search.bootstrap import build_service  # noqa: E402

DOI = sys.argv[1] if len(sys.argv) > 1 else "10.1002/pen.23634"


def count_figure_parts(path: Path) -> tuple[int, list[str]]:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    parts = [
        (part.get("Content-Location") or "").strip()
        for part in message.walk()
        if part.get_content_maintype() == "image"
    ]
    figures = [loc for loc in parts if re.search(r"fig[-_]?0*\d{1,3}[-_.]", loc, re.I)]
    return len(parts), figures


service = build_service()
answer = service.read_page(doi=DOI, refresh=True, assets=True)

print(json.dumps({key: answer.get(key) for key in ("status", "full_text", "doi", "publisher", "mhtml_path", "quota_charged", "bytes", "readiness")}, ensure_ascii=False, indent=2))

path = Path(str(answer.get("mhtml_path") or ""))
if path.is_file():
    total, figures = count_figure_parts(path)
    print(f"\ncapture: {path}")
    print(f"image parts: {total} | figure parts: {len(figures)}")
    for location in figures[:14]:
        print(f"  {location.rsplit('/', 1)[-1]}")
else:
    print("\nno capture on disk")
