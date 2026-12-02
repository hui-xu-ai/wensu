"""One capture, end to end, on a publisher that is not currently walling this browser.

The full round got `blocked` twice in a row on Wiley (the wall follows that host for a while), so
this finds a DOI from a live search instead of guessing one: a record the site just returned is a
DOI that exists. MDPI (`10.3390`) and the other OA prefixes are the ones that carry full text in
HTML, which is what `page_read` needs to capture.

Prints: the search, the DOI chosen, the `page_read` answer, and the `page2md` result — including
the directory the capture landed in, because P9-3 is about that name.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))
OA_PREFIXES = ("10.3390", "10.3389", "10.1371", "10.1038", "10.1073")


def copy_endpoints() -> None:
    target = HOME / "host"
    (target / "hosts").mkdir(parents=True, exist_ok=True)
    for item in sorted((REAL / "host").glob("*.json")):
        shutil.copy2(item, target / item.name)
    for item in sorted((REAL / "host" / "hosts").glob("*.json")):
        shutil.copy2(item, target / "hosts" / item.name)


def main() -> int:
    copy_endpoints()
    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import SearchQuery
    from scholar_search.core.errors import ScholarSearchError

    service = build_service()
    # Put the shared tab back on a trusted host first. A tab left on `doi.org` (which is where a
    # failed `page_read` ends) makes the next channel's first `goto` come back `policy.domain`,
    # because the extension reads the tab back before the new navigation has committed. A live
    # CNKI search moves it to `kns.cnki.net`, which every scope allows.
    park = time.perf_counter()
    try:
        service.search(SearchQuery(text="离子 柔性 驱动器", channel="cnki", limit=3))
        parked = "cnki"
    except (ScholarSearchError, RuntimeError) as error:
        parked = f"{type(error).__name__}: {str(error)[:120]}"
    print(json.dumps({"case": "park", "via": parked,
                      "ms": round((time.perf_counter() - park) * 1000)}, ensure_ascii=False),
          flush=True)

    began = time.perf_counter()
    query = SearchQuery(
        text="SO=(Sensors OR Actuators) AND PY=(2026) AND TS=(ionogel OR hydrogel)",
        channel="webofscience",
        limit=10,
    )
    try:
        page = service.search(query)
    except (ScholarSearchError, RuntimeError) as error:
        print(json.dumps({"case": "search", "raised": type(error).__name__, "message": str(error)[:300]}))
        return 1
    print(
        json.dumps(
            {
                "case": "search",
                "ms": round((time.perf_counter() - began) * 1000),
                "records": len(page.records),
                "total": page.total,
                "cache_hit": page.cache_hit,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    candidates = [
        record
        for record in page.records
        if record.doi and str(record.doi).startswith(OA_PREFIXES)
    ]
    if not candidates:
        print(json.dumps({"case": "pick", "dois": [record.doi for record in page.records]}))
        return 1
    record = candidates[0]
    doi = str(record.doi)
    print(json.dumps({"case": "pick", "doi": doi, "title": (record.title or "")[:60]},
                     ensure_ascii=False), flush=True)

    began = time.perf_counter()
    answer = service.read_page(doi=doi)
    mhtml = str(answer.get("mhtml_path") or "")
    directory = Path(mhtml).parent.name if mhtml else ""
    print(
        json.dumps(
            {
                "case": "page_read",
                "ms": round((time.perf_counter() - began) * 1000),
                "status": answer.get("status"),
                "reason": answer.get("reason"),
                "signal": answer.get("signal"),
                "quota_charged": answer.get("quota_charged"),
                "page_dir": directory,
                "has_hash_suffix": "-" in directory[-9:] if directory else False,
                "bytes": answer.get("bytes"),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if answer.get("status") != "ok":
        return 0

    began = time.perf_counter()
    markdown = service.page2md(mhtml_path=mhtml)
    md_path = Path(str(markdown.get("page_md") or ""))
    print(
        json.dumps(
            {
                "case": "page2md",
                "ms": round((time.perf_counter() - began) * 1000),
                "bytes_md": markdown.get("bytes_md"),
                "engine": markdown.get("engine"),
                "warnings": markdown.get("warnings"),
                "md_exists": md_path.is_file(),
                "md_dir": md_path.parent.name if md_path.parent.name else "",
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
