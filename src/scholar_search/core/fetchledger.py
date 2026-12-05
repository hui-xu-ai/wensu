"""Cumulative fetch accounting per query (ADR 0037).

One search may read up to 5000 records in total, in batches of at most 500. The cap is ours,
not the site's (Clarivate will hand over 100,000): the reason is that a scripted run which
exports again and again is exactly the traffic pattern that gets an account limited, and a
result set that large is a sign the query itself needs narrowing.

The ledger is deliberately small and disposable: `state/fetch-ledger.json` maps a query
fingerprint to the number of records read today. It is not a quota — `state/quota.json` is —
so a lost or edited file only resets how much this run thinks it has read.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

from .config import app_home

MAX_FETCH_TOTAL = 5000
LEDGER = Path("state") / "fetch-ledger.json"


def _ledger_path(home: Path | None = None) -> Path:
    return (home or app_home()) / LEDGER


def _fingerprint(mode: str | int, query: str) -> str:
    return hashlib.sha256(f"{mode}\x00{query}".encode()).hexdigest()[:16]


def read(home: Path | None = None) -> dict[str, object]:
    path = _ledger_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def charge(
    mode: str | int, query: str, count: int, cap: int = MAX_FETCH_TOTAL, home: Path | None = None
) -> tuple[int, bool]:
    """Add `count` to this query's total; return the new total and whether the cap is spent.

    A new day resets everything, because the number exists to describe one run of reading, not
    to ration a user's library. A write failure is ignored on purpose: accounting must never be
    the reason a search fails.
    """

    today = date.today().isoformat()
    path = _ledger_path(home)
    data = read(home)
    key = _fingerprint(mode, query)
    entry = data.get(key)
    if not isinstance(entry, dict) or entry.get("date") != today:
        entry = {"date": today, "total": 0}
    reported = entry.get("total")
    total = (int(reported) if isinstance(reported, int) else 0) + max(0, count)
    entry["total"] = total
    entry["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data[key] = entry
    trimmed = {key: entry} if len(data) > 64 else data
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass
    return total, total >= cap
