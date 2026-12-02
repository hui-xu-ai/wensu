"""Where do the missing ~8.5 seconds live? The audit only sees the actions.

With the WoS login wall up, `service.search()` returns `RiskBlocked` after ~12 s while the audit
log records a single 3.5 s `goto` for it. So ~8.5 s is spent outside every audited action — and it
is paid per search (two runs in one process: 13.6 s and 11.7 s). This wraps the pieces a search
goes through and prints their real durations, longest first.

Costs one network action (the `goto` that hits the wall). Nothing is retried.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))
QUERY = "TS=(ionogel AND actuator*) AND PY=(2022)"


def copy_endpoints() -> None:
    target = HOME / "host"
    (target / "hosts").mkdir(parents=True, exist_ok=True)
    for item in sorted((REAL / "host").glob("*.json")):
        shutil.copy2(item, target / item.name)
    for item in sorted((REAL / "host" / "hosts").glob("*.json")):
        shutil.copy2(item, target / "hosts" / item.name)


def main() -> int:
    copy_endpoints()
    import scholar_search.core.service as service_mod
    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import SearchQuery
    from scholar_search.core.errors import ScholarSearchError
    from scholar_search.core.planner import Planner
    from scholar_search.core.policy import PolicyEngine
    from scholar_search.core.risk import RiskGuard

    spans: list[tuple[str, int]] = []

    def wrap(owner: object, name: str, label: str) -> None:
        original = getattr(owner, name)

        def inner(*args: object, **kwargs: object) -> object:
            began = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                spans.append((label, round((time.perf_counter() - began) * 1000)))

        setattr(owner, name, inner)

    service_cls = service_mod.ScholarService
    wrap(service_cls, "_resolve", "ScholarService._resolve")
    wrap(service_cls, "_ensure_ready", "ScholarService._ensure_ready")
    wrap(service_cls, "_browser_transaction", "ScholarService._browser_transaction")
    wrap(service_cls, "_search_locked", "ScholarService._search_locked")
    wrap(service_mod._BrowserTransaction, "__enter__", "  browser_transaction.__enter__")
    wrap(service_mod._BrowserTransaction, "__exit__", "  browser_transaction.__exit__")
    wrap(service_cls, "_run", "    ScholarService._run")
    wrap(Planner, "run", "      Planner.run")
    wrap(PolicyEngine, "wait_turn", "        PolicyEngine.wait_turn")
    wrap(RiskGuard, "ensure_ready", "        RiskGuard.ensure_ready")
    wrap(BridgeAdapter, "execute", "        BridgeAdapter.execute")

    svc = build_service()
    began = time.perf_counter()
    outcome: dict[str, object]
    try:
        page = svc.search(SearchQuery(text=QUERY, channel="webofscience", limit=2))
        outcome = {"ok": True, "returned": len(page.records)}
    except ScholarSearchError as error:
        outcome = {"ok": False, "code": getattr(error, "code", type(error).__name__)}
    total = round((time.perf_counter() - began) * 1000)
    print(json.dumps({"total_ms": total, **outcome}, ensure_ascii=False))
    for label, ms in sorted(spans, key=lambda item: -item[1]):
        print(f"{ms:>6} ms  {label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
