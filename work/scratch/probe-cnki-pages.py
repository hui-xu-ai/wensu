"""知网能不能在一次调用里连读三页（每页 50 条 = 150 条）？

一次真实检索：读第 1 页 HTML → 点下一页 → 读第 2 页 → 再点 → 读第 3 页，分别数行数并检查
是否有重复（用来判断"一次调用读一段"在知网是否可行）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from scholar_search.bootstrap import build_service
from scholar_search.channels.cnki.v2026_10 import plan_search as cnki_plan
from scholar_search.channels.cnki.v2026_10 import selectors as cnki_selectors
from scholar_search.core.contracts import Action, Plan, SearchQuery

ROW = re.compile(r"<tr[^>]*>.*?</tr>", re.S)
TITLE = re.compile(r'<a[^>]*class="fz14"[^>]*>(.*?)</a>', re.S)


def titles_of(html: str) -> list[str]:
    found = []
    for block in ROW.findall(html):
        match = TITLE.search(block)
        if match:
            found.append(re.sub(r"<[^>]+>", "", match.group(1)).strip())
    return found


def main() -> int:
    query = SearchQuery(text="钙钛矿太阳能电池", channel="cnki", limit=50)
    base = cnki_plan.build(query)
    turn = (
        cnki_plan.settle(800),
        Action("click", {"selector": cnki_selectors.SEARCH["next_page"]}, timeout_ms=4_000),
        cnki_plan.settle(2_500),
        Action(
            "wait_for",
            {"selector": cnki_selectors.SEARCH_READY},
            timeout_ms=8_000,
        ),
    )
    plan = Plan(
        channel="cnki",
        purpose="search",
        actions=base.actions
        + (Action("read_html", {}),)
        + turn
        + (Action("read_html", {}),)
        + turn
        + (Action("read_html", {}),),
    )
    service = build_service()
    spec = service._registry.select("cnki")  # type: ignore[attr-defined]
    with service._browser_transaction():  # type: ignore[attr-defined]
        outcomes = service._run(plan, spec)  # type: ignore[attr-defined]

    htmls = [
        str(outcome.data.get("html") or "")
        for outcome in outcomes
        if outcome.action.verb == "read_html" and isinstance(outcome.data, dict)
    ]
    print(f"reads: {len(htmls)}")
    seen: dict[str, int] = {}
    for index, html in enumerate(htmls, start=1):
        found = titles_of(html)
        print(f"  page {index}: {len(found)} rows  e.g. {found[:1]}")
        for title in found:
            seen[title] = seen.get(title, 0) + 1
    print(f"distinct titles: {len(seen)}  duplicated: {sum(1 for v in seen.values() if v > 1)}")
    Path("work/scratch/cnki-pages").mkdir(parents=True, exist_ok=True)
    for index, html in enumerate(htmls, start=1):
        Path(f"work/scratch/cnki-pages/page{index}.html").write_text(html, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
