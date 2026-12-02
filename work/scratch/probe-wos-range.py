"""真实链路：用一次导出读一段记录（默认 1–100），只打印统计，不打印正文。"""

from __future__ import annotations

import sys

from scholar_search.bootstrap import build_service
from scholar_search.core.contracts import SearchQuery


def main() -> int:
    start = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    end = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    query = SearchQuery(
        text="TS=(soft actuator) AND PY=(2024-2026)",
        channel="webofscience",
        limit=10,
        records_from=start,
        records_to=end,
        include_abstract=False,
    )
    service = build_service()
    import time
    began = time.monotonic()
    page = service.search(query)
    print(f"elapsed : {time.monotonic() - began:.1f} s")
    print(f"asked   : {start}..{end}")
    print(f"returned: {len(page.records)} records")
    print(f"total   : {page.total}  page: {page.page}  page_count: {page.page_count}")
    if page.records:
        first, last = page.records[0], page.records[-1]
        print(f"first   : {first.title[:70]!r}  ut={first.url}")
        print(f"last    : {last.title[:70]!r}  ut={last.url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
