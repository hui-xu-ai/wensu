"""Split the browser transaction's cost: the lock, or pinning the host?

The span probe put **8,527 ms** in `_BrowserTransaction.__enter__` while the search itself ran
5,414 ms. `__enter__` does exactly two things: take `state/browser.lock`, and pin the native host
for the transaction. This measures them apart, three times, with no network action at all — the
transaction is entered and left, nothing is searched, nothing is charged.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))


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

    service = build_service()
    for round_index in (1, 2, 3):
        began = time.perf_counter()
        try:
            with service._browser_transaction():
                inside = round((time.perf_counter() - began) * 1000)
                print(f"round {round_index}: enter={inside} ms", flush=True)
        except Exception as error:  # noqa: BLE001 - the failure is the measurement
            print(
                f"round {round_index}: raised {type(error).__name__}: {error} "
                f"after {round((time.perf_counter() - began) * 1000)} ms",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
