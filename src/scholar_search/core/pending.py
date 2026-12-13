"""未认领区（ADR 0045）：抓到了正文、但文献库里没有它 bib 题录的那些篇目。

为什么单独一个区，而不是"入库再打标记"：用户要的是**抓取过程零打断**。有 bib 的直接进库里，
没有 bib 的放这里，谁也不必在 AI 干活的中途被拉去回答"这篇要不要补题录"。等活干完了，
AI 一次性把这里的清单问一遍，用户点头才搬进文献库并补题录。

这一层刻意**不建索引**：目录 + 每项 `meta.json` 就是全部事实。没有索引就没有"索引说有待认领、
目录里没有"的第二真相；条目量是个位数到几十，扫目录足够。

三条边界：
* slug 与文献库同一套规则（`librarydb.slug_for_doi`），且不许带路径分隔符；
* `claim` 只往空目录搬，绝不覆盖文献库里已有的同一篇；
* `clear` 必须显式确认——清理权归用户，程序不替人做决定。
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import app_home

PENDING_DIR = Path("pending")
META_NAME = "meta.json"
MAX_ITEMS = 500

# Same shape as `library.SLUG_PATTERN`: a plain directory name, no separators, no leading dot.
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")


class PendingError(RuntimeError):
    """The unclaimed area cannot do what was asked."""


def root(home: Path | None = None) -> Path:
    return (home or app_home()) / PENDING_DIR


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_slug(slug: str) -> str:
    name = (slug or "").strip()
    if not _SLUG.match(name):
        raise PendingError(f"不是合法的文献目录名：{slug!r}")
    return name


def item_dir(home: Path | None, slug: str) -> Path:
    return root(home) / validate_slug(slug)


def save(home: Path | None, slug: str, meta: Mapping[str, Any]) -> dict[str, Any]:
    """Record (or refresh) one unclaimed item's metadata beside its captured files."""

    directory = item_dir(home, slug)
    directory.mkdir(parents=True, exist_ok=True)
    payload = dict(meta)
    payload.setdefault("slug", validate_slug(slug))
    payload.setdefault("saved_at", _now())
    (directory / META_NAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return payload


def _directory_bytes(path: Path) -> int:
    total = 0
    for entry in path.rglob("*"):
        if entry.is_file():
            try:
                total += entry.stat().st_size
            except OSError:
                continue
    return total


def _load(directory: Path) -> dict[str, Any]:
    meta_path = directory / META_NAME
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    return payload if isinstance(payload, dict) else {}


def items(home: Path | None = None) -> list[dict[str, Any]]:
    """Every unclaimed item, newest first. A folder without `meta.json` is still reported."""

    base = root(home)
    if not base.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for directory in sorted(base.iterdir()):
        if not directory.is_dir() or not _SLUG.match(directory.name):
            continue
        payload = _load(directory)
        found.append(
            {
                "slug": directory.name,
                "doi": str(payload.get("doi") or ""),
                "page_title": str(payload.get("page_title") or ""),
                "captured_at": str(payload.get("captured_at") or ""),
                "has_md": (directory / "md" / "page.md").is_file(),
                "path": str(directory),
                "bytes": _directory_bytes(directory),
            }
        )
    found.sort(key=lambda entry: str(entry["captured_at"]), reverse=True)
    return found[:MAX_ITEMS]


def count(home: Path | None = None) -> int:
    base = root(home)
    if not base.is_dir():
        return 0
    return sum(
        1 for directory in base.iterdir() if directory.is_dir() and _SLUG.match(directory.name)
    )


def get(home: Path | None, slug: str) -> dict[str, Any] | None:
    for entry in items(home):
        if entry["slug"] == slug:
            return entry
    return None


def meta(home: Path | None, slug: str) -> dict[str, Any]:
    """Everything `save()` recorded for one item — `items()` keeps only what a list needs."""

    directory = item_dir(home, slug)
    if not directory.is_dir():
        return {}
    return _load(directory)


def claim(home: Path | None, slug: str, library_root: Path) -> Path:
    """Move one item into `<library_root>/papers/<slug>`; refuse to overwrite anything."""

    source = item_dir(home, slug)
    if not source.is_dir():
        raise PendingError(f"未认领区没有这一项：{slug}")
    target = library_root / "papers" / validate_slug(slug)
    if target.exists():
        raise PendingError(f"文献库里已经有这一篇，拒绝覆盖：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # `meta.json` belongs to the unclaimed area: once claimed, the library row is the record.
    with_meta = source / META_NAME
    with_meta.unlink(missing_ok=True)
    shutil.move(str(source), str(target))
    return target


def clear(home: Path | None = None, *, confirm: bool = False) -> dict[str, Any]:
    """Delete every unclaimed item. Explicit confirmation only — never on a timer."""

    if not confirm:
        raise PendingError("清理未认领区需要显式确认（confirm=True）")
    base = root(home)
    removed = 0
    freed = 0
    if base.is_dir():
        for directory in sorted(base.iterdir()):
            if not directory.is_dir() or not _SLUG.match(directory.name):
                continue
            freed += _directory_bytes(directory)
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return {"removed": removed, "bytes": freed}
