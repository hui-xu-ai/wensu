"""诊断：范围的每页读到了多少行、是不是读到了同一页。

用发布版渠道自己生成的计划（含范围），逐次解析每个 read_html 的载荷，打印每页行数、首标题、
以及 pager 的每页条数与总页数，判断 150 条为什么只剩 120 条。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from scholar_search.bootstrap import build_service
from scholar_search.channels.cnki.v2026_10 import plan_search as cnki_plan
from scholar_search.core.contracts import SearchQuery

TITLE = re.compile(r'<a[^>]*class="fz14[^"]*"[^>]*>(.*?)</a>', re.S)
PAGE_COUNT = re.compile(r'id="pageCount"[^>]*>([^<]*)<')
DISPLAY_NUM = re.compile(r"共\s*([\d,]+)\s*条")


def titles_of(html: str) -> list[str]:
    return [re.sub(r"<[^>]+>", "", item).strip() for item in TITLE.findall(html)]


def main() -> int:
    query = SearchQuery(
        text="钙钛矿太阳能电池", channel="cnki", limit=50, records_from=1, records_to=150
    )
    plan = cnki_plan.build(query)
    print("plan verbs:", [action.verb for action in plan.actions])
    service = build_service()
    spec = service._registry.select("cnki")  # type: ignore[attr-defined]
    with service._browser_transaction():  # type: ignore[attr-defined]
        outcomes = service._run(plan, spec)  # type: ignore[attr-defined]

    payloads = [
        str(outcome.data.get("html") or "")
        for outcome in outcomes
        if outcome.action.verb == "read_html" and isinstance(outcome.data, dict)
    ]
    print(f"reads: {len(payloads)}")
    seen: dict[str, int] = {}
    for index, html in enumerate(payloads, start=1):
        found = titles_of(html)
        pages = PAGE_COUNT.search(html)
        print(f"  read {index}: {len(found)} rows  pager_pages={pages.group(1) if pages else '?'}")
        print(f"           first={found[:1]}")
        for title in found:
            seen[title] = seen.get(title, 0) + 1
    print(f"distinct titles: {len(seen)}  duplicated: {sum(1 for v in seen.values() if v > 1)}")
    Path("work/scratch/cnki-range").mkdir(parents=True, exist_ok=True)
    for index, html in enumerate(payloads, start=1):
        Path(f"work/scratch/cnki-range/read{index}.html").write_text(html, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
