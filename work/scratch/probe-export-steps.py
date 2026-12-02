"""Where do the export dialog's seconds go?

Opens a WoS result page, then times each dialog step at 100 ms resolution from the page
itself, so "the element appeared late" and "our polling was slow" stop being guesses.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

SELECTORS = {
    "trigger": 'button[data-ta="export-trigger"]',
    "bibtex": 'button[data-ta="export-bibtex"]',
}


def main() -> int:
    from scholar_search.bootstrap import build_service
    from scholar_search.core.contracts import Action, Plan

    service = build_service()
    probe = getattr(service, "_transaction_adapter", None)
    if probe is None:
        print("no adapter hook")
        return 2

    def timed(label, action, timeout_ms=15_000):
        started = time.monotonic()
        outcome = adapter.execute(action, timeout_ms=timeout_ms)
        elapsed = (time.monotonic() - started) * 1000
        print(f"{label:22} {elapsed:7.0f}ms ok={outcome.ok} err={outcome.error or ''}")
        return outcome

    with service._browser_transaction():
        adapter = service._transaction_adapter()
        timed("goto results", Action("goto", {"url": "https://www.webofscience.com/wos/woscc/basic-search"}))
        # The search is already cached from the earlier runs; a plain deep link is enough to
        # get the export trigger on screen.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
