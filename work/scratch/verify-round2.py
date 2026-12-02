"""One browser round over everything this release touched: the way a user would drive it.

Runs the repository code against the browser the user already has open (via the live native
host, through an isolated home), and prints one JSON line per case plus a final ledger summary.

    A  WoS happy path            records + the new quota ledger line for it (P7)
    B  WoS zero hit              empty_reason "no_match" in seconds (P1, P3)
    C  WoS refused expression    the site's own sentence in seconds (P1, P3)
    D  CNKI search               the other channel still works (no regression)
    E  detail + export           cached detail is free, RIS lands on disk (0 quota)
    F  page_read -> page2md      the capture chain end to end (P9-3: hashed directory)
    G  bogus DOI                 reason "doi_not_found", 1 unit, nothing kept (P6)

Nothing is retried. Every case is timed, and the ledger is read at the end: a total that the
round can be reconciled against is the point of P7.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))
OUT = Path(os.environ.get("WENSU_ROUND_OUT") or HOME / "round")


def copy_endpoints() -> None:
    target = HOME / "host"
    (target / "hosts").mkdir(parents=True, exist_ok=True)
    for item in sorted((REAL / "host").glob("*.json")):
        shutil.copy2(item, target / item.name)
    for item in sorted((REAL / "host" / "hosts").glob("*.json")):
        shutil.copy2(item, target / "hosts" / item.name)


def park_tab() -> str:
    """Leave the shared tab on a plain page before the round starts.

    A tab left on a publisher's challenge page makes the next `goto` look like a redirect: the
    first run of this round reported `verify_redirect` for the WoS search because the tab was
    still on Wiley's wall from an earlier probe. One navigation, one unit, and the round starts
    from a state a user could also be in.
    """

    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.core.contracts import Action
    from scholar_search.core.registry import ChannelRegistry

    spec = ChannelRegistry().select("webofscience")
    adapter = BridgeAdapter()
    adapter.domains = tuple(spec.manifest.domains)
    try:
        outcome = adapter.execute(
            Action("goto", {"url": "https://www.webofscience.com/wos/woscc/advanced-search"}),
            timeout_ms=15_000,
        )
    finally:
        adapter.close()
    return str((outcome.data or {}).get("title") or outcome.url or "")


def main() -> int:
    copy_endpoints()
    OUT.mkdir(parents=True, exist_ok=True)

    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import SearchQuery
    from scholar_search.core.errors import ScholarSearchError

    service = build_service()
    rows: list[dict[str, object]] = []
    print(json.dumps({"case": "parked_tab", "title": park_tab()[:60]}, ensure_ascii=False), flush=True)

    def emit(row: dict[str, object]) -> None:
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)

    def timed(name: str) -> float:
        return time.perf_counter()

    def search(name: str, text: str, channel: str = "webofscience", limit: int = 5) -> object | None:
        began = timed(name)
        try:
            page = service.search(SearchQuery(text=text, channel=channel, limit=limit))
        except (ScholarSearchError, RuntimeError) as error:
            emit({"case": name, "ms": round((time.perf_counter() - began) * 1000),
                  "raised": type(error).__name__, "message": str(error)[:300]})
            return None
        emit(
            {
                "case": name,
                "ms": round((time.perf_counter() - began) * 1000),
                "records": len(page.records),
                "total": page.total,
                "empty_reason": page.empty_reason,
                "cache_hit": page.cache_hit,
            }
        )
        return page

    # A -- happy path
    happy = search("A_wos_happy", "TS=(ionogel AND actuator*) AND PY=(2026)")

    # B -- zero hit
    search("B_zero_hit", "TS=(ionogel AND actuator*) AND PY=(2001)")

    # C -- refused expression
    search("C_refused", "TS=(ionic OR electroactive) AND actuator")

    # D -- the other channel
    cnki = search("D_cnki", "离子 柔性 驱动器", channel="cnki", limit=5)

    # E -- detail (cached after the WoS search) + export
    if happy is not None and happy.records:
        url = str(happy.records[0].url)
        began = timed("E")
        try:
            record = service.detail(url, channel="webofscience")
            ris = OUT / "round.ris"
            text = service.export([record], fmt="ris")
            ris.write_text(text, encoding="utf-8")
            emit(
                {
                    "case": "E_detail_export",
                    "ms": round((time.perf_counter() - began) * 1000),
                    "title": (record.title or "")[:70],
                    "ris_bytes": ris.stat().st_size if ris.is_file() else 0,
                    "ris_exists": ris.is_file(),
                }
            )
        except (ScholarSearchError, RuntimeError, OSError) as error:
            emit({"case": "E_detail_export", "raised": type(error).__name__,
                  "message": str(error)[:300]})

    # F -- capture chain, and the directory name it lands in
    began = timed("F")
    try:
        page = service.read_page(doi="10.1002/adma.74981")
        mhtml = str(page.get("mhtml_path") or "")
        markdown = service.page2md(mhtml_path=mhtml) if page.get("status") == "ok" else {}
        emit(
            {
                "case": "F_page_read_page2md",
                "ms": round((time.perf_counter() - began) * 1000),
                "status": page.get("status"),
                "reason": page.get("reason"),
                "quota_charged": page.get("quota_charged"),
                "page_dir": Path(mhtml).parent.name if mhtml else "",
                "has_hash_suffix": bool(mhtml) and "-" in Path(mhtml).parent.name[-9:],
                "md_bytes": markdown.get("bytes_md"),
                "warnings": markdown.get("warnings"),
            }
        )
    except (ScholarSearchError, RuntimeError, OSError) as error:
        emit({"case": "F_page_read_page2md", "raised": type(error).__name__,
              "message": str(error)[:300]})

    # G -- bogus DOI
    began = timed("G")
    try:
        answer = service.read_page(doi="10.1016/j.snb.2026.000001")
        emit(
            {
                "case": "G_bogus_doi",
                "ms": round((time.perf_counter() - began) * 1000),
                "status": answer.get("status"),
                "reason": answer.get("reason"),
                "quota_charged": answer.get("quota_charged"),
                "kept_file": bool(answer.get("mhtml_path")),
            }
        )
    except (ScholarSearchError, RuntimeError, OSError) as error:
        emit({"case": "G_bogus_doi", "raised": type(error).__name__, "message": str(error)[:300]})

    # The reconciliation the ledger exists for.
    ledger_files = sorted((HOME / "state").glob("quota-ledger-*.jsonl"))
    if ledger_files:
        lines = [json.loads(line) for line in
                 ledger_files[-1].read_text(encoding="utf-8").splitlines() if line.strip()]
        emit(
            {
                "case": "ledger",
                "file": ledger_files[-1].name,
                "entries": len(lines),
                "charges": sum(1 for line in lines if line["op"] == "charge"),
                "this_round": sum(
                    1 for line in lines if line["op"] == "charge" and line["ts"] > _round_start()
                ),
                "channels": sorted({str(line["channel"]) for line in lines}),
                "verbs": sorted({str(line["verb"]) for line in lines}),
                "privacy_keys": sorted(lines[-1]),
            }
        )
    else:
        emit({"case": "ledger", "file": None})
    emit({"case": "quota", "remaining": service.status().get("quota_remaining")})
    return 0


_STARTED = time.time()


def _round_start() -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(_STARTED, timezone.utc).isoformat()


if __name__ == "__main__":
    raise SystemExit(main())
