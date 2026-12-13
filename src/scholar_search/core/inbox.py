"""检索结果的临时工作区：按日期分批，清理权归用户（§12.1 / §12.2）。

为什么把「抓到的一批题录」从 `state/batches/` 挪到这里：批次以前是一份**长期**文件（本机积到
62 份、几十 MB），而它的全部用途只是"这一轮检索完，先在本地反复筛选换阈值"——那是一次会话内的
活，不需要永久保存。现在的规则：

* 落 `state/inbox/<YYYY-MM-DD>/<records_id>.json`，与文献库、与未认领区都无关；
* **不设 TTL、不自动清理**：自动删除要审批、会打断工作流，清理一律由人发起
  （GUI 的两个按钮或 `wensu clean inbox`）；
* `records_select` 用 `records_id` 读它，**0 配额**，换阈值不重新花钱。

旧 `state/batches/` 不再写入；`records_select` 仍能按旧 batch id 读老文件（一次迁移窗口），
但界面只把旧目录当"遗留"，并给出人肉删除的路径。
"""

from __future__ import annotations

import json
import secrets
import shutil
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from typing import Any

from .config import app_home

SCHEMA_VERSION = 1
INBOX_DIR = Path("state") / "inbox"
MAX_ITEMS = 500

# A tie-breaker that does not depend on the clock. Windows' `datetime.now()` can hand the same
# microsecond to two saves in a row, and then two ids differed only by their random suffix —
# so `latest` was decided by a coin flip (measured 2026-12-13: the full suite hit it, the test
# alone never did). The counter is per process; across processes the timestamp still orders them.
_SEQUENCE = count()


class InboxError(RuntimeError):
    """The inbox cannot do what was asked."""


def _root(home: Path | None = None) -> Path:
    return (home or app_home()) / INBOX_DIR


def root(home: Path | None = None) -> Path:
    return _root(home)


def save(
    records: list[dict[str, Any]], meta: dict[str, Any], home: Path | None = None
) -> dict[str, Any]:
    """Store one fetch. Answers the id the caller passes to `records_select`."""

    # The day a user sees and the time a user reads must come from the same clock. Storing UTC
    # while grouping by the local date put a 00:14 fetch in the "2026-12-14" group with a
    # "16:14" time beside it (measured 2026-12-14, UTC+8). Local time with an explicit offset
    # keeps both coherent and still says which zone wrote it.
    created = datetime.now().astimezone()
    day = created.strftime("%Y-%m-%d")
    directory = _root(home) / day
    directory.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}"
    records_id = f"r_{stamp}_{next(_SEQUENCE):06d}_{secrets.token_hex(2)}"
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "records_id": records_id,
        "day": day,
        "created_at": created.isoformat(timespec="seconds"),
        "meta": meta,
        "records": records,
    }
    path = directory / f"{records_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {
        "records_id": records_id,
        "path": str(path),
        "count": len(records),
        "bytes": path.stat().st_size,
        "day": day,
    }


def _files(home: Path | None = None) -> list[Path]:
    base = _root(home)
    if not base.is_dir():
        return []
    found = [path for path in base.glob("*/r_*.json") if path.is_file()]
    return sorted(found, reverse=True)


def load(records_id: str | None = None, home: Path | None = None) -> tuple[str, dict[str, Any]]:
    """Read one stored fetch by id, or the newest one when the id is `latest`/empty."""

    wanted = (records_id or "").strip()
    if wanted in ("", "latest"):
        files = _files(home)
        if not files:
            raise FileNotFoundError(f"inbox 里还没有抓取：{_root(home)}")
        path = files[0]
    else:
        path = _root(home) / "unknown" / f"{wanted}.json"
        for candidate in _files(home):
            if candidate.stem == wanted:
                path = candidate
                break
        if not path.is_file():
            raise FileNotFoundError(f"找不到这一批：{wanted}（inbox：{_root(home)}）")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"{path.name} 的 schemaVersion 不是 {SCHEMA_VERSION}")
    return str(data.get("records_id") or path.stem), data


def entries(home: Path | None = None) -> list[dict[str, Any]]:
    """One line per stored fetch, newest first. A file that cannot be read is still listed."""

    found: list[dict[str, Any]] = []
    for path in _files(home)[:MAX_ITEMS]:
        entry: dict[str, Any] = {
            "records_id": path.stem,
            "day": path.parent.name,
            "path": str(path),
            "bytes": path.stat().st_size,
        }
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            entry["error"] = f"{error.__class__.__name__}: {error}"
            found.append(entry)
            continue
        if not isinstance(payload, dict):
            entry["error"] = "payload is not an object"
            found.append(entry)
            continue
        meta = payload.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        records = payload.get("records")
        entry.update(
            {
                "created_at": payload.get("created_at"),
                "channel": meta.get("channel"),
                "mode": meta.get("mode"),
                "query": meta.get("query"),
                "records": len(records) if isinstance(records, list) else None,
                "total": meta.get("total"),
            }
        )
        found.append(entry)
    return found


def groups(home: Path | None = None) -> list[dict[str, Any]]:
    """The inbox grouped by day — `日期 · 批次数 · 总大小`, then one row per fetch (§12.3)."""

    by_day: dict[str, dict[str, Any]] = {}
    for entry in entries(home):
        day = str(entry["day"])
        group = by_day.setdefault(day, {"day": day, "items": [], "bytes": 0})
        group["items"].append(entry)
        group["bytes"] += int(entry.get("bytes") or 0)
    ordered = sorted(by_day.values(), key=lambda item: str(item["day"]), reverse=True)
    for group in ordered:
        group["count"] = len(group["items"])
    return ordered


def clear(home: Path | None = None, *, before: str = "", confirm: bool = False) -> dict[str, Any]:
    """Delete stored fetches: everything before `before` (YYYY-MM-DD), or all of it.

    Explicit confirmation only: this is somebody's paid quota, and §12.2 says cleanup is a
    human decision — no TTL, no automatic sweep.
    """

    if not confirm:
        raise InboxError("清理检索历史需要显式确认（confirm=True）")
    base = _root(home)
    removed = 0
    freed = 0
    days: list[str] = []
    for path in _files(home):
        day = path.parent.name
        if before and day >= before:
            continue
        freed += path.stat().st_size
        path.unlink(missing_ok=True)
        removed += 1
        if day not in days:
            days.append(day)
    for day in days:
        directory = base / day
        if directory.is_dir() and not any(directory.iterdir()):
            shutil.rmtree(directory, ignore_errors=True)
    return {"removed": removed, "bytes": freed, "days": sorted(days)}
