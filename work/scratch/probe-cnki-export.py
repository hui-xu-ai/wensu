"""观测知网结果页有没有「导出 / 全选 / 记录范围」的入口，以及它的条数上限。

一次真实检索（隔离家目录借桥），把整页 HTML 抓下来在本地找关键字，只打印命中统计与片段。
"""

from __future__ import annotations

import sys

from scholar_search.bootstrap import build_service
from scholar_search.channels.cnki.v2026_10 import plan_search as cnki_plan
from scholar_search.core.contracts import Action, Plan, SearchQuery


def main() -> int:
    query = SearchQuery(text="钙钛矿太阳能电池", channel="cnki", limit=20)
    base = cnki_plan.build(query)
    plan = Plan(
        channel="cnki",
        purpose="search",
        actions=base.actions + (Action("read_html", {}),),
    )
    service = build_service()
    spec = service._registry.select("cnki")  # type: ignore[attr-defined]
    with service._browser_transaction():  # type: ignore[attr-defined]
        outcomes = service._run(plan, spec)  # type: ignore[attr-defined]

    html = ""
    for outcome in outcomes:
        if outcome.action.verb == "read_html" and isinstance(outcome.data, dict):
            html = str(outcome.data.get("html") or outcome.data.get("text") or "")
    print(f"html: {len(html)} chars")
    from pathlib import Path as _P
    out = _P("work/scratch/cnki-results.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"wrote {out}")
    lowered = html.casefold()
    for needle in ("导出", "参考文献", "全选", "批量", "已选", "export", "选择", "50", "500", "1000"):
        print(f"  {needle!r}: {lowered.count(needle.casefold())}")

    for needle in ("导出/参考文献", "全选", "已选"):
        idx = html.find(needle)
        if idx >= 0:
            print(f"--- {needle} 附近 ---")
            print(html[max(0, idx - 300) : idx + 260].replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
