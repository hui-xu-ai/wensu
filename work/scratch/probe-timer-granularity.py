"""How coarse are timers on the work tab? The answer decides whether minimizing is safe.

ADR 0023 already hit this: a page in an unfocused window aligns `setTimeout` to about a second,
so a 40–200 ms pause in a click sequence became ~1 s each and a whole dialog flow went from 3 s to
14 s. Minimizing makes the page *hidden*, which is the state Chromium throttles hardest.

Five `sleep(150)` calls on the work tab cost nothing (a sleep is not a network verb) and measure it
directly: ask for 150 ms, see what the page actually sleeps. Run it twice — once as the work window
is today (visible, unfocused) and once with it minimized.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

HOME = Path(os.environ["SCHOLAR_SEARCH_HOME"]).resolve()
REAL = Path(os.environ.get("WENSU_REAL_HOME") or (Path(os.environ["LOCALAPPDATA"]) / "scholar-search"))
REQUEST_MS = 150
ROUNDS = 5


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
    adapter = BridgeAdapter()
    adapter.domains = tuple(spec.manifest.domains)
    measured: list[dict[str, object]] = []
    try:
        # One navigation first so the work tab holds a real page: a blank tab has no content
        # script and the sleeps would be answered by the background worker instead.
        adapter.execute(
            Action("goto", {"url": "https://www.webofscience.com/wos/woscc/advanced-search"}),
            timeout_ms=15_000,
        )
        for index in range(ROUNDS):
            began = time.perf_counter()
            try:
                adapter.execute(Action("sleep", {"ms": REQUEST_MS}), timeout_ms=8_000)
                elapsed = round((time.perf_counter() - began) * 1000)
                measured.append({"round": index + 1, "ms": elapsed})
            except Exception as error:  # noqa: BLE001 - a failure is a measurement too
                measured.append({"round": index + 1, "error": str(error)[:120]})
    finally:
        adapter.close()
    durations = [int(item["ms"]) for item in measured if "ms" in item]
    summary = {
        "requested_ms": REQUEST_MS,
        "measured": measured,
        "median_ms": sorted(durations)[len(durations) // 2] if durations else None,
        "overhead_ms": (sorted(durations)[len(durations) // 2] - REQUEST_MS) if durations else None,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
