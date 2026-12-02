"""Does a verify-marked URL really stop the navigation early, in a real browser?

The fake-chrome probe pins the mechanism (12.1 s → 1.5 s), but it proves nothing about a real
`chrome.tabs` and a real document. This drives the same URL twice through the installed extension:

  A. with the kernel's own `halt_url_markers` / `halt_titles` — what `page_read` sends;
  B. without them — what a plain `goto` sends.

A socket-shaped gate (`/verify/home`) is what the URL markers exist for: a Cloudflare interstitial
keeps the marker in the URL while the document never finishes loading, so the URL alone is the tell.

Costs one network action per run (2 units total); the second run hits the same URL, so the browser
serves it from cache where it can.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))
URL = "https://www.webofscience.com/wos/woscc/advanced-search?captcha=probe"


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
    from scholar_search.core.registry import ChannelRegistry
    from scholar_search.core.risk import RISK_TITLE_MARKERS, VERIFY_URL_MARKERS

    spec = ChannelRegistry().select("webofscience")
    guard = {
        "halt_url_markers": list(VERIFY_URL_MARKERS),
        "halt_titles": list(RISK_TITLE_MARKERS),
    }
    runs = [("A_with_markers", {**guard}), ("B_plain", {})]
    for label, extra in runs:
        adapter = BridgeAdapter()
        adapter.domains = tuple(spec.manifest.domains)
        began = time.perf_counter()
        try:
            outcome = adapter.execute(
                Action("goto", {"url": URL, **extra}), timeout_ms=20_000
            )
            data = dict(outcome.data or {})
            print(
                json.dumps(
                    {
                        "run": label,
                        "ms": round((time.perf_counter() - began) * 1000),
                        "ok": outcome.ok,
                        "error": outcome.error,
                        "halted": data.get("halted"),
                        "url": data.get("url"),
                        "title": data.get("title"),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        except Exception as error:  # noqa: BLE001 - the failure mode is the measurement
            print(
                json.dumps(
                    {
                        "run": label,
                        "ms": round((time.perf_counter() - began) * 1000),
                        "raised": type(error).__name__,
                        "message": str(error)[:200],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        finally:
            adapter.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
