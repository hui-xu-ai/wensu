"""文献库的根与索引库（ADR 0043 / 0044）。

一个库 = 一个可以随时搬走的目录：

    <root>/papers/<slug>/   page.mhtml + assets/（源文件，不可再生）+ md/（可重转）
    <root>/.db/library.db   题录/索引（随库走）
    <root>/wiki/            AI 维护的知识层（本模块只碰它的存在性）

三条不变量，全部靠这里守：

* **库内只存相对路径**——`rel_dir` 是 `papers/<slug>`，读的时候 `root / rel`。所以任何进库的相对串
  都要过 :func:`validate_relative`：绝对路径、盘符、`..`、`.` 一律拒。少挡一个，库根就能被绕出去。
* **根可换**——迁移是"拷目录 + 改一个设置"，不重写库；换根后必须能定位，由 :func:`check` 逐行验。
* **题录只有一个来源**（ADR 0044）——本模块不认识 bib，也不从正文推题录；题录列与抓取列由
  :func:`upsert_bib` / :func:`attach_capture` 两个函数**分别**写入，互不收对方的键。
  `status` 只允许 `known`（有题录未抓）` | ok`（已抓全文）` | partial`（抓到但转换不全）。
"""

from __future__ import annotations

import contextlib
import re
import shutil
import sqlite3
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2

DB_DIR = Path(".db")
DB_NAME = "library.db"
PAPERS_DIR = "papers"
WIKI_DIR = "wiki"

# ADR 0044 修订 2：无 bib 的抓取不再留在库里（ADR 0045 把它们放进未认领区），
# 于是 `metadata_missing` 从库内状态里消失，取而代之的是"有题录、未抓"的 `known`。
STATUSES = ("known", "ok", "partial")

# Which columns each write path owns. Two disjoint sets, asserted at the call site: a抓取 path
# that fills in a title is exactly how "题录只来自 bib" quietly stops being true.
BIB_COLUMNS = (
    "title",
    "year",
    "journal",
    "issn",
    "impact_factor",
    "jcr_quartile",
    "authors",
    "bib_key",
    "bib_source",
    "bib_imported_at",
)
CAPTURE_COLUMNS = ("rel_dir", "captured_at", "capture_sha256", "has_md", "status")

# ADR 0043 决策 3：slug 规则沿用既有实现，不在库里另造一套。
_SLUG_ALLOWED = re.compile(r"[^a-z0-9._-]+")
_MAX_SLUG = 120

_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    doi            TEXT PRIMARY KEY,
    slug           TEXT NOT NULL UNIQUE,
    rel_dir        TEXT,
    title          TEXT NOT NULL DEFAULT '',
    year           INTEGER,
    journal        TEXT,
    issn           TEXT,
    impact_factor  REAL,
    jcr_quartile   TEXT,
    authors        TEXT,
    bib_key        TEXT,
    bib_source     TEXT,
    bib_imported_at TEXT,
    captured_at    TEXT,
    capture_sha256 TEXT,
    has_md         INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL,
    judge          TEXT,
    wiki_page      TEXT,
    wiki_sha       TEXT,
    CHECK (status IN ('known', 'ok', 'partial')),
    CHECK (has_md IN (0, 1))
);
CREATE TABLE IF NOT EXISTS doi_aliases (
    doi   TEXT NOT NULL,
    alias TEXT NOT NULL,
    PRIMARY KEY (doi, alias)
);
CREATE INDEX IF NOT EXISTS papers_year ON papers(year);
CREATE INDEX IF NOT EXISTS papers_journal ON papers(journal);
"""

_COLUMNS = (
    "doi",
    "slug",
    "rel_dir",
    "title",
    "year",
    "journal",
    "issn",
    "impact_factor",
    "jcr_quartile",
    "authors",
    "bib_key",
    "bib_source",
    "bib_imported_at",
    "captured_at",
    "capture_sha256",
    "has_md",
    "status",
    "judge",
    "wiki_page",
    "wiki_sha",
)


class LibraryError(RuntimeError):
    """The library cannot do what was asked (bad path, busy target, broken rows)."""


class LibraryPathError(LibraryError):
    """A relative path tried to leave the library root."""


def db_path(root: Path) -> Path:
    return root / DB_DIR / DB_NAME


def papers_root(root: Path) -> Path:
    return root / PAPERS_DIR


def wiki_root(root: Path) -> Path:
    return root / WIKI_DIR


def normalise_doi(value: str) -> str | None:
    """The bare DOI inside whatever the caller typed, or None.

    Same rule as `core.service.normalise_doi`; duplicated here only because this module must not
    import the 4k-line service. A test pins the two together.
    """

    text = (value or "").strip()
    lowered = text.lower()
    for prefix in _DOI_PREFIXES:
        if lowered.startswith(prefix):
            text = text[len(prefix) :]
            break
    else:
        if lowered.startswith("doi:"):
            text = text[4:]
    text = text.strip()
    if text.lower().startswith("10.") and "/" in text:
        return text
    return None


def slug_for_doi(value: str) -> str | None:
    """`10.1021/jacs.6c13448` → `10.1021_jacs.6c13448`; None when it is not a DOI."""

    doi = normalise_doi(value)
    if doi is None:
        return None
    slug = _SLUG_ALLOWED.sub("_", doi.casefold().replace("/", "_")).strip("_")
    return slug[:_MAX_SLUG] or None


def relative_dir(slug: str) -> str:
    return f"{PAPERS_DIR}/{slug}"


def validate_relative(rel: str) -> str:
    """Accept a plain relative path inside the library; refuse everything else."""

    candidate = (rel or "").strip().replace("\\", "/")
    if not candidate:
        raise LibraryPathError("库内相对路径不能为空")
    if candidate.startswith("/"):
        raise LibraryPathError(f"库内路径必须是相对路径：{rel!r}")
    if re.match(r"^[A-Za-z]:", candidate):
        raise LibraryPathError(f"库内路径不能带盘符：{rel!r}")
    parts = candidate.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise LibraryPathError(f"库内路径不能含 '.'、'..' 或空段：{rel!r}")
    return candidate


def resolve(root: Path, rel: str) -> Path:
    """`root / rel`, after proving `rel` stays inside `root`."""

    return root / validate_relative(rel)


def connect(root: Path, *, create: bool = True) -> sqlite3.Connection:
    """Open the index. `create` also makes the directories and applies the schema."""

    if create:
        (root / DB_DIR).mkdir(parents=True, exist_ok=True)
        papers_root(root).mkdir(parents=True, exist_ok=True)
    path = db_path(root)
    if not create and not path.is_file():
        raise LibraryError(f"库里还没有索引：{path}")
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    if create:
        _apply_schema(connection)
    return connection


@contextlib.contextmanager
def open_db(root: Path, *, create: bool = True) -> Iterator[sqlite3.Connection]:
    connection = connect(root, create=create)
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def _apply_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(_SCHEMA)
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    elif version < SCHEMA_VERSION:
        # v1 → v2: the verdict rule set travels with the row, so a library hit can quote the same
        # evidence a live read did instead of silently dropping it.
        columns = {row[1] for row in connection.execute("PRAGMA table_info(papers)")}
        if "judge" not in columns:
            connection.execute("ALTER TABLE papers ADD COLUMN judge TEXT")
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    elif version > SCHEMA_VERSION:
        raise LibraryError(
            f"索引是更新的版本建的（user_version={version} > {SCHEMA_VERSION}），请升级 wensu"
        )


def init(root: Path) -> Path:
    """Create (or confirm) a library at `root`; idempotent."""

    (root / DB_DIR).mkdir(parents=True, exist_ok=True)
    papers_root(root).mkdir(parents=True, exist_ok=True)
    wiki_root(root).mkdir(parents=True, exist_ok=True)
    with open_db(root) as connection:
        _apply_schema(connection)
    return db_path(root)


def upsert_paper(connection: sqlite3.Connection, paper: Mapping[str, Any]) -> None:
    """Insert or replace one row. Refuses anything the invariants cannot vouch for."""

    status = str(paper.get("status") or "")
    if status not in STATUSES:
        raise LibraryError(f"status 只能是 {' / '.join(STATUSES)}，收到 {status!r}")

    doi = normalise_doi(str(paper.get("doi") or ""))
    if doi is None:
        raise LibraryError(f"不是 DOI：{paper.get('doi')!r}")

    slug = str(paper.get("slug") or "")
    if not slug:
        raise LibraryError("slug 不能为空")
    expected = relative_dir(slug)
    raw_rel = paper.get("rel_dir")
    if status == "known":
        if raw_rel:
            raise LibraryError("known（有题录未抓）的行不该有 rel_dir")
        rel_dir: str | None = None
    else:
        rel_dir = validate_relative(str(raw_rel or expected))
        if rel_dir != expected:
            raise LibraryError(f"rel_dir 必须等于 {expected!r}，收到 {rel_dir!r}")

    values: dict[str, Any] = {column: paper.get(column) for column in _COLUMNS}
    values.update(
        {
            "doi": doi,
            "slug": slug,
            "rel_dir": rel_dir,
            "title": str(paper.get("title") or ""),
            "has_md": 1 if paper.get("has_md") else 0,
            "status": status,
        }
    )
    placeholders = ", ".join("?" for _ in _COLUMNS)
    updates = ", ".join(f"{column} = excluded.{column}" for column in _COLUMNS if column != "doi")
    connection.execute(
        f"INSERT INTO papers ({', '.join(_COLUMNS)}) VALUES ({placeholders}) "
        f"ON CONFLICT(doi) DO UPDATE SET {updates}",
        [values[column] for column in _COLUMNS],
    )


def upsert_bib(connection: sqlite3.Connection, bib: Mapping[str, Any]) -> None:
    """Write the bib side of a paper. Never touches capture columns.

    Creates the row as `known` (题录有了、正文还没抓) when it is new. An existing row keeps its
    `status` / `rel_dir` / `captured_at`: re-importing a bib must not undo a capture.
    """

    for column in CAPTURE_COLUMNS:
        if column in bib:
            raise LibraryError(f"upsert_bib 不许写抓取列 {column!r}（ADR 0044）")

    doi = normalise_doi(str(bib.get("doi") or ""))
    if doi is None:
        raise LibraryError(f"不是 DOI：{bib.get('doi')!r}")
    slug = str(bib.get("slug") or "") or (slug_for_doi(doi) or "")
    if not slug:
        raise LibraryError(f"算不出目录名：{doi!r}")

    connection.execute(
        "INSERT OR IGNORE INTO papers (doi, slug, title, status, has_md) "
        "VALUES (?, ?, '', 'known', 0)",
        (doi, slug),
    )
    values: dict[str, Any] = {column: bib.get(column) for column in BIB_COLUMNS}
    values["title"] = str(bib.get("title") or "")
    values["bib_imported_at"] = values["bib_imported_at"] or datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    assignments = ", ".join(f"{column} = ?" for column in BIB_COLUMNS)
    connection.execute(
        f"UPDATE papers SET {assignments} WHERE doi = ?",
        [values[column] for column in BIB_COLUMNS] + [doi],
    )


def attach_capture(
    connection: sqlite3.Connection,
    doi: str,
    *,
    rel_dir: str,
    captured_at: str,
    capture_sha256: str,
    has_md: bool,
    status: str = "ok",
    judge: str = "",
) -> None:
    """Record the capture of a paper the library already knows. Never touches bib columns."""

    if status not in ("ok", "partial"):
        raise LibraryError(f"attach_capture 的 status 只能是 ok / partial，收到 {status!r}")
    canonical = normalise_doi(doi)
    if canonical is None:
        raise LibraryError(f"不是 DOI：{doi!r}")
    row = connection.execute("SELECT slug FROM papers WHERE doi = ?", (canonical,)).fetchone()
    if row is None:
        raise LibraryError(
            f"文献库里没有这篇的 bib 题录：{canonical}。没有 bib 的抓取不进文献库（ADR 0045），"
            "请先让调用方决定是否认领。"
        )
    expected = relative_dir(str(row["slug"]))
    if validate_relative(rel_dir) != expected:
        raise LibraryError(f"rel_dir 必须等于 {expected!r}，收到 {rel_dir!r}")
    connection.execute(
        "UPDATE papers SET rel_dir = ?, captured_at = ?, capture_sha256 = ?, has_md = ?, "
        "status = ?, judge = ? WHERE doi = ?",
        (
            expected,
            captured_at,
            capture_sha256,
            1 if has_md else 0,
            status,
            judge or None,
            canonical,
        ),
    )


def add_alias(connection: sqlite3.Connection, doi: str, alias: str) -> None:
    """Remember another spelling of the same DOI (lookup goes through this table)."""

    canonical = normalise_doi(doi)
    other = (alias or "").strip()
    if canonical is None or not other:
        raise LibraryError("别名需要两个非空 DOI")
    connection.execute(
        "INSERT OR IGNORE INTO doi_aliases (doi, alias) VALUES (?, ?)", (canonical, other)
    )


def _canonical(connection: sqlite3.Connection, doi: str) -> str:
    wanted = normalise_doi(doi) or doi
    row = connection.execute("SELECT doi FROM papers WHERE doi = ?", (wanted,)).fetchone()
    if row is not None:
        return str(row["doi"])
    row = connection.execute("SELECT doi FROM doi_aliases WHERE alias = ?", (wanted,)).fetchone()
    return str(row["doi"]) if row is not None else wanted


def get_paper(connection: sqlite3.Connection, doi: str) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM papers WHERE doi = ?", (_canonical(connection, doi),)
    ).fetchone()
    return dict(row) if row is not None else None


def list_papers(
    connection: sqlite3.Connection, *, limit: int = 200, offset: int = 0
) -> list[dict[str, Any]]:
    rows = connection.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM papers ORDER BY year DESC, doi LIMIT ? OFFSET ?",
        (max(1, min(limit, 2000)), max(0, offset)),
    ).fetchall()
    return [dict(row) for row in rows]


def check(connection: sqlite3.Connection, root: Path) -> dict[str, Any]:
    """Self-check: does every row still point at a directory that exists under `root`?"""

    missing: list[str] = []
    total = 0
    for row in connection.execute("SELECT doi, rel_dir FROM papers"):
        if row["rel_dir"] is None:
            # 有题录、还没抓：没有目录可验，不算缺文件（ADR 0044 修订 2）。
            continue
        total += 1
        try:
            target = resolve(root, str(row["rel_dir"]))
        except LibraryPathError:
            missing.append(str(row["doi"]))
            continue
        if not target.is_dir():
            missing.append(str(row["doi"]))
    return {"papers": total, "missing": missing, "root": str(root)}


def backup(root: Path, destination: Path) -> Path:
    """`VACUUM INTO` — a consistent copy that any sqlite3 client can open."""

    if destination.exists():
        raise LibraryError(f"备份目标已存在：{destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = db_path(root)
    if not source.is_file():
        raise LibraryError(f"库里还没有索引：{source}")
    with sqlite3.connect(source) as connection:
        connection.execute("VACUUM INTO ?", (str(destination),))
    return destination


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def migrate(source: Path, target: Path) -> dict[str, Any]:
    """Copy the library to `target` and only report success once the copy locates every row.

    The old root is never deleted. The new root must not already hold anything: a half-copied
    library that later reads as "missing files" is worse than refusing.
    """

    if not db_path(source).is_file():
        raise LibraryError(f"源库没有索引：{db_path(source)}")
    if target.exists() and any(target.iterdir()):
        raise LibraryError(f"目标目录不是空的，拒绝覆盖：{target}")
    target.mkdir(parents=True, exist_ok=True)
    (target / DB_DIR).mkdir(parents=True, exist_ok=True)

    # A consistent copy first: if the file copy below fails, this is still openable.
    backup(source, db_path(target))
    snapshot = target / DB_DIR / f"{DB_NAME}.bak-{_stamp()}"
    shutil.copy2(db_path(target), snapshot)

    for name in (PAPERS_DIR, WIKI_DIR):
        origin = source / name
        if origin.is_dir():
            shutil.copytree(origin, target / name, symlinks=False)

    with open_db(target) as connection:
        report = check(connection, target)
    if report["missing"]:
        raise LibraryError(
            "迁移后自检失败，未切换库根；缺文件的行："
            + ", ".join(report["missing"][:10])
            + (f"（共 {len(report['missing'])} 条）" if len(report["missing"]) > 10 else "")
        )
    report["snapshot"] = str(snapshot)
    report["target"] = str(target)
    return report
