"""Split the 8.5 s: the lock, or pinning the host?

`_BrowserTransaction.__enter__` is `lock.__enter__()` then `_pin_transaction_host()`. This mirrors
it step by step, timing each half, with no network action. Zero quota.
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
    from scholar_search.core.locking import interprocess_lock
    from scholar_search.bootstrap import build_service

    service = build_service()
    state_dir = service._policy.state_dir
    for round_index in (1, 2, 3):
        lock = interprocess_lock(state_dir / "browser.lock", timeout_s=180.0)
        began = time.perf_counter()
        lock.__enter__()
        lock_ms = round((time.perf_counter() - began) * 1000)
        began = time.perf_counter()
        pinned = None
        try:
            if hasattr(service, "_pin_transaction_host"):
                service._pin_transaction_host()
                pinned = "ok"
            else:
                pinned = "no such method"
        except Exception as error:  # noqa: BLE001 - the failure is the measurement
            pinned = f"{type(error).__name__}: {error}"
        pin_ms = round((time.perf_counter() - began) * 1000)
        try:
            if hasattr(service, "_transaction_depth"):
                service._transaction_depth = 0
            if hasattr(service, "_close_pinned"):
                service._close_pinned()
        except Exception:  # noqa: BLE001 - cleanup is best effort here
            pass
        lock.__exit__(None, None, None)
        print(f"round {round_index}: lock={lock_ms} ms  pin={pin_ms} ms ({pinned})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
