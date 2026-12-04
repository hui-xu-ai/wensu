"""The local library on disk: what is there, and what removing it would do.

One DOI is one directory under `pages/` (`_page_slug_for` in `core.service` builds the
name: DOI lowercased, `/` → `_`). Listing is a plain read; removing is the only
destructive operation this project has, so it is split into a dry plan and an explicit
apply that needs the literal confirmation string and writes an audit line.

The GUI and any future `wensu library prune` share these functions, so the confirmation
rule cannot drift between them.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .core.audit import AuditLog
from .core.config import app_home

CONFIRMATION = "DELETE"
SLUG_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MAX_ITEMS = 500


@dataclass(frozen=True, slots=True)
class Removal:
    slug: str
    path: Path
    bytes: int


@dataclass(frozen=True, slots=True)
class Plan:
    items: list[Removal] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)

    @property
    def bytes(self) -> int:
        return sum(item.bytes for item in self.items)

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": [
                {"slug": item.slug, "path": str(item.path), "bytes": item.bytes}
                for item in self.items
            ],
            "rejected": [{"slug": slug, "reason": reason} for slug, reason in self.rejected],
            "bytes": self.bytes,
            "count": len(self.items),
        }


def pages_root(home: Path | None = None) -> Path:
    return (home or app_home()) / "pages"


def _directory_bytes(path: Path) -> int:
    total = 0
    for entry in path.rglob("*"):
        if entry.is_file():
            try:
                total += entry.stat().st_size
            except OSError:
                continue
    return total


def _safe_target(root: Path, slug: str) -> tuple[Path | None, str | None]:
    """`pages/<slug>` when the slug is a plain directory name inside the root."""

    if not SLUG_PATTERN.match(slug) or slug.startswith("."):
        return None, "名称不像一个文献目录"
    target = (root / slug).resolve()
    if target.parent != root.resolve():
        return None, "路径越出了 pages 目录"
    if not target.is_dir():
        return None, "目录不存在"
    return target, None


def plan(slugs: Sequence[str], home: Path | None = None) -> Plan:
    """What a removal would touch. Never mutates anything."""

    root = pages_root(home)
    items: list[Removal] = []
    rejected: list[tuple[str, str]] = []
    for slug in list(dict.fromkeys(slugs))[:MAX_ITEMS]:
        target, reason = _safe_target(root, slug)
        if target is None:
            rejected.append((slug, reason or "无法解析"))
            continue
        items.append(Removal(slug=slug, path=target, bytes=_directory_bytes(target)))
    return Plan(items=items, rejected=rejected)


def remove(slugs: Sequence[str], confirm: str, home: Path | None = None) -> dict[str, Any]:
    """Delete the planned directories. `confirm` must be exactly `DELETE`.

    Returns `{removed: [...], failed: [...], rejected: [...], bytes}`; a partial failure
    reports both halves instead of raising, so the caller can show what actually happened.
    """

    if confirm != CONFIRMATION:
        raise PermissionError(f"confirmation required: send confirm: {CONFIRMATION!r}")

    planned = plan(slugs, home)
    removed: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for item in planned.items:
        try:
            shutil.rmtree(item.path)
        except OSError as error:
            failed.append({"slug": item.slug, "reason": str(error)})
            continue
        removed.append({"slug": item.slug, "path": str(item.path), "bytes": item.bytes})

    AuditLog().write(
        "library_pruned",
        removed=[entry["slug"] for entry in removed],
        failed=[entry["slug"] for entry in failed],
        bytes=sum(entry["bytes"] for entry in removed),
        # The paths are the only thing that makes a later "where did it go" answerable.
        paths=[entry["path"] for entry in removed],
    )
    return {
        "removed": removed,
        "failed": failed,
        "rejected": [{"slug": slug, "reason": reason} for slug, reason in planned.rejected],
        "bytes": sum(entry["bytes"] for entry in removed),
    }


def duplicates(home: Path | None = None) -> list[dict[str, Any]]:
    """Copies of a capture that already exists one level up.

    Until 2026-12-04 `page2md` copied the capture it read into its own output folder, so
    every article on disk carried the same MHTML twice (`page.mhtml` and `md/page.mhtml`).
    The copy is gone for new conversions; this finds the old ones. Only byte-identical
    pairs are reported, because anything else is not a duplicate.
    """

    root = pages_root(home)
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for folder in sorted(entry for entry in root.iterdir() if entry.is_dir()):
        original = folder / "page.mhtml"
        copy = folder / "md" / "page.mhtml"
        if not original.is_file() or not copy.is_file():
            continue
        try:
            if original.stat().st_size != copy.stat().st_size:
                continue
            if (
                hashlib.sha256(original.read_bytes()).digest()
                != hashlib.sha256(copy.read_bytes()).digest()
            ):
                continue
        except OSError:
            continue
        found.append(
            {
                "slug": folder.name,
                "path": str(copy),
                "keep": str(original),
                "bytes": copy.stat().st_size,
            }
        )
    return found


def dedupe(confirm: str, home: Path | None = None) -> dict[str, Any]:
    """Remove the duplicates `duplicates()` proves identical. `confirm` must be `DELETE`."""

    if confirm != CONFIRMATION:
        raise PermissionError(f"confirmation required: send confirm: {CONFIRMATION!r}")
    removed: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for entry in duplicates(home):
        try:
            Path(str(entry["path"])).unlink()
        except OSError as error:
            failed.append({"slug": str(entry["slug"]), "reason": str(error)})
            continue
        removed.append(entry)
    AuditLog().write(
        "library_deduped",
        removed=[entry["slug"] for entry in removed],
        failed=[entry["slug"] for entry in failed],
        bytes=sum(int(entry["bytes"]) for entry in removed),
        paths=[entry["path"] for entry in removed],
    )
    return {
        "removed": removed,
        "failed": failed,
        "bytes": sum(int(entry["bytes"]) for entry in removed),
    }
