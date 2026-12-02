"""One raw `goto`, to see whether the extension ended the wait early (`data.halted`).

`page_read` does not surface the field, and the timing alone is an inference: a wall that
happened to finish loading would also come back fast. This prints the outcome the extension
actually sent, for the same DOI that hit a Wiley wall on 2026-11-25 (report D2, 12.12 s).

Costs one navigation. Run with SCHOLAR_SEARCH_HOME set to the isolated home.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
DOI = "10.1002/adma.75384"


def copy_endpoints() -> None:
    target = HOME / "host"
    (target / "hosts").mkdir(parents=True, exist_ok=True)
    for item in sorted((REAL / "host").glob("*.json")):
        shutil.copy2(item, target / item.name)
    for item in sorted((REAL / "host" / "hosts").glob("*.json")):
        shutil.copy2(item, target / "hosts" / item.name)


def main() -> int:
    copy_endpoints()
    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.core.contracts import Action
    from scholar_search.core.publishers import publisher_for_doi
    from scholar_search.core.service import ScholarService, _page_spec

    # Straight to the adapter: the kernel's own `RiskGuard` would stop the plan on the wall
    # before the outcome could be printed, and the outcome is the point of this probe.
    publisher = publisher_for_doi(DOI)
    assert publisher is not None
    adapter = BridgeAdapter()
    # The host fails closed on an empty domain set, so hand it the same scope the kernel would.
    adapter.domains = tuple(_page_spec(publisher).manifest.domains)
    action = Action("goto", ScholarService._page_goto_params(f"https://doi.org/{DOI}"))
    began = time.perf_counter()
    try:
        outcome = adapter.execute(action, timeout_ms=15_000)
    finally:
        adapter.close()
    data = dict(outcome.data or {})
    print(
        json.dumps(
            {
                "ms": round((time.perf_counter() - began) * 1000),
                "ok": outcome.ok,
                "error": outcome.error,
                "action_duration_ms": outcome.duration_ms,
                "url": outcome.url,
                "title": data.get("title"),
                "halted": data.get("halted"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
