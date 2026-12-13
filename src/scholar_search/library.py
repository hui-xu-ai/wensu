"""The local library on disk: what is there, and what removing it would do.

One DOI is one directory under `pages/` (`_page_slug_for` in `core.service` builds the
name: DOI lowercased, `/` → `_`). Listing is a plain read; removing is the only
destructive operation this project has, so it is split into a dry plan and an explicit
apply that needs the literal confirmation string and writes an audit line.

The GUI and any future `wensu library prune` share these functions, so the confirmation
rule cannot drift between them.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import settings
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
    """Where the per-DOI folders live.

    `settings.libraryRoot` wins when set, so the page can move the library without an
    environment variable. The MCP server reads the same settings file, which is what makes
    "change it in the page" work for the next capture instead of only for the UI.
    """

    base = home or app_home()
    try:
        configured = settings.load(base).settings.library_root
    except OSError:
        configured = ""
    if configured:
        return Path(configured).expanduser()
    return base / "pages"


def library_root(home: Path | None = None) -> Path:
    """The library root (ADR 0043): the directory holding `papers/`, `.db/` and `wiki/`.

    `settings.libraryRoot` names this root since ADR 0043; when it is unset the library lives at
    `<home>/library`. `pages_root()` above keeps its old meaning (the pre-0043 capture directory)
    only so the GUI can still show and prune what earlier builds left behind.
    """

    base = home or app_home()
    try:
        configured = settings.load(base).settings.library_root
    except OSError:
        configured = ""
    if configured:
        return Path(configured).expanduser()
    return base / "library"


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


MAX_RECORDS = 2000
DOI_IN_TEXT = re.compile(r"10\.\d{4,9}/[^\s,;\"')\]]+")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _human_title(meta: dict[str, Any]) -> str:
    title = meta.get("title") or meta.get("name") or ""
    return title.strip() if isinstance(title, str) else ""


def records(home: Path | None = None) -> list[dict[str, Any]]:
    """One record per `pages/<slug>` directory, newest first.

    Shared by the local UI and by `search`'s local-first answer, so both agree on what
    the library contains.
    """

    root = pages_root(home)
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    directories = sorted(
        (entry for entry in root.iterdir() if entry.is_dir() and not entry.name.startswith(".")),
        key=lambda entry: entry.name,
    )
    for directory in directories[:MAX_RECORDS]:
        meta = _read_json(directory / "meta.json") or _read_json(directory / "md" / "meta.json")
        doi = meta.get("doi")
        slug = directory.name
        figures_dir = directory / "assets"
        figures = 0
        if figures_dir.is_dir():
            figures = sum(
                1 for entry in figures_dir.iterdir() if entry.is_file() and entry.suffix != ".json"
            )
        try:
            captured = datetime.fromtimestamp(directory.stat().st_mtime, timezone.utc)
        except OSError:
            captured = None
        found.append(
            {
                "slug": slug,
                "doi": doi if isinstance(doi, str) else (slug if slug.startswith("10.") else ""),
                "title": _human_title(meta),
                "year": meta.get("year") or meta.get("publication_year") or "",
                "channel": meta.get("channel") or "",
                "bytes": _directory_bytes(directory),
                "figures": figures,
                "hasMd": (directory / "md" / "page.md").is_file(),
                "hasMhtml": (directory / "page.mhtml").is_file(),
                "capturedAt": captured.isoformat() if captured else "",
                "path": str(directory),
            }
        )
    found.sort(key=lambda record: str(record["capturedAt"]), reverse=True)
    return found


def _normalise_doi(text: str) -> str:
    return text.strip().rstrip(".,;)").lower().replace("/", "_")


def match(query: str, home: Path | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Local records the query already names.

    Two decidable cases, nothing fuzzy: a DOI that appears verbatim in the query, or a
    title fragment (≥ 12 characters) contained in a stored title. Anything else is left to
    the channel — guessing would answer the wrong paper without spending a request, which
    is worse than spending one.
    """

    records_here = records(home)
    if not records_here:
        return []
    by_slug = {record["slug"]: record for record in records_here}
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in DOI_IN_TEXT.findall(query):
        record = by_slug.get(_normalise_doi(raw))
        if record is not None and record["slug"] not in seen:
            seen.add(record["slug"])
            hits.append(record)
    if hits:
        return hits[:limit]
    needle = " ".join(query.split()).strip().casefold()
    if len(needle) < 12:
        return []
    for record in records_here:
        title = str(record["title"]).casefold()
        if title and needle in title and record["slug"] not in seen:
            seen.add(record["slug"])
            hits.append(record)
            if len(hits) >= limit:
                break
    return hits
