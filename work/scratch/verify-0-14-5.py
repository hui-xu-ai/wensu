"""Live check of the 0.14.5 fixes: repository code, real browser, real sites.

Run from the repository with an isolated home so *this* source tree is what executes, while the
browser and native host stay the ones the user already has open:

    $env:SCHOLAR_SEARCH_HOME = "...\\wensu-test-home"
    python work\\scratch\\verify-0-14-5.py

The endpoint files are copied in first: the native host rewrites `host/bridge.json` (and
`host/hosts/bridge-<pid>.json`) on every reconnect, so a stale copy just fails to ping and the
reason is printed.

Four cases, one JSON line each:

    A  zero-hit search      TS=(ionogel AND actuator*) AND PY=(2001)
    B  refused expression   TS=(ionic OR electroactive) AND actuator
    C  bogus DOI            page_read 10.1016/j.snb.2026.000001
    D  walled article       page_read 10.1002/adma.75384   (extension side: ADR 0025)

Every case is timed. Nothing is retried: a failure here is a result, not a reason to spend more
of the site's traffic.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))


def copy_endpoints() -> list[str]:
    """Copy the live host's endpoint files into the isolated home."""

    source = REAL / "host"
    target = HOME / "host"
    (target / "hosts").mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for item in sorted(source.glob("*.json")):
        shutil.copy2(item, target / item.name)
        copied.append(item.name)
    for item in sorted((source / "hosts").glob("*.json")):
        shutil.copy2(item, target / "hosts" / item.name)
        copied.append(f"hosts/{item.name}")
    return copied


def main() -> int:
    copied = copy_endpoints()
    import scholar_search

    print(
        json.dumps(
            {
                "module": scholar_search.__file__,
                "version": scholar_search.__version__,
                "endpoints": copied,
                "home": str(HOME),
                "real_home": str(REAL),
            }
        )
    )

    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import SearchQuery
    from scholar_search.core.errors import ScholarSearchError

    service = build_service()
    results: list[dict[str, object]] = []

    def record(name: str, began: float, payload: dict[str, object]) -> None:
        results.append({"case": name, "ms": round((time.perf_counter() - began) * 1000), **payload})
        print(json.dumps(results[-1], ensure_ascii=False))

    def search(name: str, text: str) -> None:
        began = time.perf_counter()
        try:
            page = service.search(SearchQuery(text=text, channel="webofscience", limit=5))
        except ScholarSearchError as error:
            record(name, began, {"raised": type(error).__name__, "message": str(error)})
            return
        record(
            name,
            began,
            {
                "records": len(page.records),
                "total": page.total,
                "empty_reason": page.empty_reason,
                "query_effective": page.query_effective,
                "cache_hit": page.cache_hit,
            },
        )

    def page_read(name: str, doi: str) -> None:
        began = time.perf_counter()
        try:
            answer = service.read_page(doi=doi)
        except ScholarSearchError as error:
            record(name, began, {"raised": type(error).__name__, "message": str(error)})
            return
        kept = answer.get("mhtml_path")
        record(
            name,
            began,
            {
                "status": answer.get("status"),
                "reason": answer.get("reason"),
                "signal": answer.get("signal"),
                "title": answer.get("title"),
                "quota_charged": answer.get("quota_charged"),
                "mhtml_path": kept,
                "file_exists": bool(kept) and Path(str(kept)).is_file(),
                "next": answer.get("next"),
            },
        )

    wanted = {arg.upper() for arg in sys.argv[1:]}

    def run(case: str) -> bool:
        return not wanted or case in wanted

    if run("A"):
        search("A_zero_hit", "TS=(ionogel AND actuator*) AND PY=(2001)")
    if run("B"):
        search("B_refused", "TS=(ionic OR electroactive) AND actuator")
    if run("C"):
        page_read("C_bogus_doi", "10.1016/j.snb.2026.000001")
    if run("D"):
        page_read("D_walled_doi", "10.1002/adma.75384")
    if run("E"):
        # The happy path: the slicing must not make a real search slower or worse.
        search("E_happy_path", "TS=(ionogel AND actuator*) AND PY=(2026)")

    print(json.dumps({"quota_remaining": service.status().get("quota_remaining")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
