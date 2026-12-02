"""One raw `goto` at the WoS search page, right after a browser start.

`page_read`'s plan was not the one failing: a search's first action is this `goto`, and the kernel
turned it into `goto failed: policy.domain (step 1/7)`. This asks the extension directly, bypassing
the kernel's own risk/policy wrapper, and prints what the extension answered — the URL it read back
is the whole question.

Run it immediately after `wensu browser start`; the second invocation shows whether the state has
settled (the live symptom was "first attempt fails, retry works").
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
TARGET = "https://www.webofscience.com/wos/woscc/advanced-search"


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

    spec = ChannelRegistry().select("webofscience")
    for attempt in (1, 2):
        adapter = BridgeAdapter()
        adapter.domains = tuple(spec.manifest.domains)
        began = time.perf_counter()
        try:
            outcome = adapter.execute(Action("goto", {"url": TARGET}), timeout_ms=15_000)
            data = dict(outcome.data or {})
            print(
                json.dumps(
                    {
                        "attempt": attempt,
                        "ms": round((time.perf_counter() - began) * 1000),
                        "ok": outcome.ok,
                        "error": outcome.error,
                        "url": outcome.url,
                        "data_url": data.get("url"),
                        "title": data.get("title"),
                        "status": data.get("status"),
                        "halted": data.get("halted"),
                        "navigation": data.get("navigation"),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        except Exception as error:  # noqa: BLE001 - the point is to see what happened
            print(
                json.dumps(
                    {
                        "attempt": attempt,
                        "raised": type(error).__name__,
                        "message": str(error)[:300],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        finally:
            adapter.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
