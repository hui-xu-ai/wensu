"""Which endpoint file costs 8.5 seconds?

`BridgeAdapter.pin()` pings every candidate endpoint. A constant ~8.5 s per transaction with the
lock free means one of those candidates is dead and the ping waits out a connect timeout — on every
single search. This prints every candidate with its age, and how long its ping takes. Zero quota:
a ping is not a network action against a site.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))


def describe(path: Path) -> str:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - an unreadable file is the finding
        return "unreadable"
    keys = {key: payload.get(key) for key in ("pid", "port", "profile", "profile_dir", "host") if key in payload}
    age = ""
    try:
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        age = f" mtime={modified.strftime('%H:%M:%S')}Z"
    except OSError:
        pass
    return f"{keys}{age}"


def main() -> int:
    from scholar_search.adapters.bridge import BridgeAdapter

    adapter = BridgeAdapter()
    print("real home endpoints:", flush=True)
    for path in sorted((REAL / "host").glob("*.json")) + sorted((REAL / "host" / "hosts").glob("*.json")):
        print(f"  {path.name:28} {describe(path)}", flush=True)
    candidates = list(adapter._candidates())
    print(f"candidates seen by pin(): {len(candidates)}", flush=True)
    for path in candidates:
        began = time.perf_counter()
        found = adapter._ping(path)
        elapsed = round((time.perf_counter() - began) * 1000)
        state = "LIVE" if found is not None else "dead"
        print(f"  ping {elapsed:>5} ms  {state:6}  {path.name}  {describe(path)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
