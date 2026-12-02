"""抓一次 WoS 导出对话框的真实 DOM，找"记录来自 X 到 Y"控件。

一次真实链路（隔离家目录借桥）：检索 → 结果页 → 导出 → BibTeX → 把对话框 HTML 存盘打印。
选择器不许猜（AGENTS.md），所以先观测。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from scholar_search.bootstrap import build_service
from scholar_search.channels.webofscience.v2026_11 import plan_search, selectors
from scholar_search.core.contracts import Action, Plan, SearchQuery


def main() -> int:
    query = SearchQuery(text="TS=(soft actuator) AND PY=(2024-2026)", channel="webofscience", limit=10)
    head = plan_search.build_until_click(query, today=None)
    probe_actions = head.actions + (
        Action(
            "wait_for",
            {"selector": selectors.RESULT_READY, "state": "visible"},
            timeout_ms=plan_search.RESULT_TIMEOUT_MS,
        ),
        plan_search.settle(1_500),
        Action("click", {"selector": selectors.EXPORT_TRIGGER}, timeout_ms=plan_search.CLICK_TIMEOUT_MS),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_BIBTEX, "state": "visible"},
            timeout_ms=plan_search.WAIT_TIMEOUT_MS,
        ),
        plan_search.settle(600),
        Action("click", {"selector": selectors.EXPORT_BIBTEX}, timeout_ms=plan_search.CLICK_TIMEOUT_MS),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_DIALOG, "state": "visible"},
            timeout_ms=plan_search.WAIT_TIMEOUT_MS,
        ),
        plan_search.settle(800),
        Action("read_html", {}),
    )
    plan = Plan(channel="webofscience", purpose="search", actions=probe_actions)

    service = build_service()
    spec = service._registry.select(query.channel)  # type: ignore[attr-defined]
    with service._browser_transaction():  # type: ignore[attr-defined]
        outcomes = service._run(plan, spec)  # type: ignore[attr-defined]

    html = ""
    for outcome in outcomes:
        if outcome.action.verb == "read_html" and isinstance(outcome.data, dict):
            html = str(outcome.data.get("html") or outcome.data.get("text") or "")
    print(f"dialog html: {len(html)} chars")
    out = Path("work/scratch/wos-export-dialog.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"wrote {out}")

    lowered = html.casefold()
    for needle in ("记录来自", "records from", "1 到", "to 1000", "range", "input", "wos-select"):
        print(f"  {needle!r}: {lowered.count(needle.casefold())}")
    print("--- inputs/text 片段 ---")
    for chunk in html.split("<input")[1:6]:
        print("  <input" + chunk[:160].replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
