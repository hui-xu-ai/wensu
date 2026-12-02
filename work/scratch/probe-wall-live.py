"""Live check: does `page_read` stop at a wall, and what does it leave behind?

Run against the real bridge (the user's browser) with the repo code, so the answer is about
what `main` does rather than what the installed 0.14.3 does.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

DOI = sys.argv[1] if len(sys.argv) > 1 else "10.1002/pen.23634"


def main() -> int:
    from scholar_search.bootstrap import build_service

    home = Path.home() / "AppData/Local/scholar-search"
    pages = home / "pages"
    before = sorted(p.name for p in pages.iterdir()) if pages.is_dir() else []

    service = build_service()
    result = service.read_page(doi=DOI)

    after = sorted(p.name for p in pages.iterdir()) if pages.is_dir() else []
    print("--- result ---")
    for key in (
        "status",
        "reason",
        "signal",
        "cooldown_until",
        "quota_charged",
        "bytes",
        "discarded_bytes",
        "mhtml_path",
        "title",
        "url",
        "final_url",
    ):
        if key in result:
            print(f"{key:16} = {result[key]!r}")
    print("--- next ---")
    print(result.get("next", ""))
    print("--- advice ---")
    print(result.get("advice", ""))
    print("--- side effects ---")
    print("pages/ 新增目录:", sorted(set(after) - set(before)) or "无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
