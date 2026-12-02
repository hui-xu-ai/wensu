"""What does a WoS navigation cost when the wall is up, right now?

The user put the browser on Clarivate's own page (window title 「Clarivate」 — a login or
verification wall, `access.clarivate.com`, outside the channel's allowlist). P4's claim is that the
navigation stops as soon as the page *is* a wall instead of waiting out its own budget, so this
measures, in order, with fresh timings:

  1. a raw `goto` **without** halt markers — what a search's first action does;
  2. a raw `goto` **with** the kernel's `halt_url_markers` / `halt_titles` — what `page_read` does;
  3. a real `search()` through the kernel — the user-visible path, and the one whose result code
     (`blocked` / `verify_redirect` / ok) matters.

Each `goto` is one network action; the search costs whatever its plan costs. Nothing is retried.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))
WOS_SEARCH = "https://www.webofscience.com/wos/woscc/advanced-search"


def copy_endpoints() -> None:
    target = HOME / "host"
    (target / "hosts").mkdir(parents=True, exist_ok=True)
    for item in sorted((REAL / "host").glob("*.json")):
        shutil.copy2(item, target / item.name)
    for item in sorted((REAL / "host" / "hosts").glob("*.json")):
        shutil.copy2(item, target / "hosts" / item.name)


def line(**payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def raw_goto(label: str, extra: dict[str, object]) -> None:
    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.core.contracts import Action
    from scholar_search.core.registry import ChannelRegistry

    spec = ChannelRegistry().select("webofscience")
    adapter = BridgeAdapter()
    adapter.domains = tuple(spec.manifest.domains)
    began = time.perf_counter()
    try:
        outcome = adapter.execute(Action("goto", {"url": WOS_SEARCH, **extra}), timeout_ms=25_000)
        data = dict(outcome.data or {})
        line(
            case=label,
            ms=round((time.perf_counter() - began) * 1000),
            ok=outcome.ok,
            error=outcome.error,
            halted=data.get("halted"),
            url=data.get("url"),
            title=data.get("title"),
        )
    except Exception as error:  # noqa: BLE001 - the failure is the measurement
        line(
            case=label,
            ms=round((time.perf_counter() - began) * 1000),
            raised=type(error).__name__,
            message=str(error)[:200],
        )
    finally:
        adapter.close()


def real_search() -> None:
    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import SearchQuery
    from scholar_search.core.errors import ScholarSearchError

    service = build_service()
    began = time.perf_counter()
    try:
        page = service.search(
            SearchQuery(text="TS=(ionogel AND actuator*) AND PY=(2022)", channel="webofscience", limit=2)
        )
        line(
            case="kernel_search",
            ms=round((time.perf_counter() - began) * 1000),
            ok=True,
            returned=len(getattr(page, "records", []) or []),
            total=getattr(page, "total", None),
        )
    except ScholarSearchError as error:
        line(
            case="kernel_search",
            ms=round((time.perf_counter() - began) * 1000),
            ok=False,
            code=getattr(error, "code", type(error).__name__),
            message=str(error)[:200],
            retryable=getattr(error, "retryable", None),
        )
    finally:
        close = getattr(service, "close", None)
        if callable(close):
            close()


def main() -> int:
    copy_endpoints()
    from scholar_search.core.risk import RISK_TITLE_MARKERS, VERIFY_URL_MARKERS

    raw_goto("plain_goto", {})
    raw_goto(
        "goto_with_markers",
        {
            "halt_url_markers": list(VERIFY_URL_MARKERS),
            "halt_titles": list(RISK_TITLE_MARKERS),
        },
    )
    real_search()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
