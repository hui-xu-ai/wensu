"""最小探针：只跑一次 goto（工作标签页），看扩展侧的 chrome.storage 问题是否与参数无关。"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import Action, Plan
    from scholar_search.core.publishers import publisher_for_doi
    from scholar_search.core.service import _page_spec

    service = build_service()
    publisher = publisher_for_doi("10.1016/j.cej.2023.145123")
    assert publisher is not None
    spec = _page_spec(publisher)

    cases = {
        "plain goto (work tab)": Plan(
            channel="page:elsevier",
            purpose="detail",
            actions=(Action("goto", {"url": "https://www.sciencedirect.com/"}),),
        ),
        "goto open=new": Plan(
            channel="page:elsevier",
            purpose="detail",
            actions=(
                Action("goto", {"url": "https://www.sciencedirect.com/", "open": "new", "dwell_ms": 200}),
            ),
        ),
    }
    for name, plan in cases.items():
        try:
            outcomes = service._run(plan, spec)
        except Exception as error:  # noqa: BLE001 - 探针要看原文
            print(f"{name}: {type(error).__name__}: {error}")
        else:
            print(f"{name}: ok, url={outcomes[-1].url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
