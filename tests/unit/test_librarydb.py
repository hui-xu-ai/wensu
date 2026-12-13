"""文献库根与索引库（ADR 0043 / 0044）。

这一层管三件互相咬合的事，任何一件松了口，库就会变成"文件在、索引找不到"的幽灵：

1. **库内只存相对路径**：`papers.rel_dir = 'papers/<slug>'`，读的时候 `root / rel`。
   所以校验必须挡住 `..`、盘符、前导 `/`——否则一次写入就能把库根绕出去。
2. **根可以换**：同一份库拷到别处、改一个设置就该能定位。这里用"拷目录 + 换根 + 自检"
   来证明，而不是靠读写代码里没有绝对路径。
3. **备份可打开**：`VACUUM INTO` 产出的文件必须能被普通 sqlite3 客户端打开且内容一致，
   这是迁移可回滚的前提。

顺带守住 ADR 0044 的边界：题录列只由 bib 侧写入，`status` 只有三个取值。
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from scholar_search.core import librarydb


def test_a_new_library_gets_the_two_tables_and_a_schema_version(tmp_path: Path) -> None:
    root = tmp_path / "lib"

    librarydb.init(root)

    assert (root / ".db" / "library.db").is_file()
    with sqlite3.connect(librarydb.db_path(root)) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"papers", "doi_aliases"} <= tables
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == librarydb.SCHEMA_VERSION


def test_init_is_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "lib"

    librarydb.init(root)
    librarydb.init(root)

    with sqlite3.connect(librarydb.db_path(root)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 0


def test_relative_paths_survive_a_root_switch(tmp_path: Path) -> None:
    """换根 = 拷目录 + 改指向；库里存的是相对串，所以一行都不用改。"""

    first = tmp_path / "lib-a"
    librarydb.init(first)
    (first / "papers" / "10.1002_adma.1").mkdir(parents=True)
    (first / "papers" / "10.1002_adma.1" / "page.mhtml").write_text("x", encoding="utf-8")

    with librarydb.open_db(first) as connection:
        librarydb.upsert_paper(
            connection,
            {
                "doi": "10.1002/adma.1",
                "slug": "10.1002_adma.1",
                "rel_dir": "papers/10.1002_adma.1",
                "title": "T",
                "status": "ok",
            },
        )

    second = tmp_path / "lib-b"
    shutil.copytree(first, second)

    with librarydb.open_db(second) as connection:
        paper = librarydb.get_paper(connection, "10.1002/adma.1")
        assert paper is not None
        assert paper["rel_dir"] == "papers/10.1002_adma.1"
        assert librarydb.resolve(second, paper["rel_dir"]).is_dir()
        assert librarydb.check(connection, second)["missing"] == []


@pytest.mark.parametrize(
    "rel",
    [
        "../etc/passwd",
        "papers/../../outside",
        "C:/windows/system32",
        "/abs/papers/x",
        "",
        "papers/./x",
    ],
)
def test_escaping_relative_paths_are_refused(rel: str) -> None:
    with pytest.raises(librarydb.LibraryPathError):
        librarydb.validate_relative(rel)


def test_a_plain_relative_path_is_accepted() -> None:
    assert librarydb.validate_relative("papers/10.1002_adma.1") == "papers/10.1002_adma.1"


def test_backup_is_a_readable_copy(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    librarydb.init(root)
    with librarydb.open_db(root) as connection:
        librarydb.upsert_paper(
            connection,
            {
                "doi": "10.1/a",
                "slug": "10.1_a",
                "rel_dir": "papers/10.1_a",
                "title": "A",
                "status": "ok",
            },
        )

    target = librarydb.backup(root, tmp_path / "snapshot.db")

    assert target.is_file()
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1


def test_migrate_copies_papers_and_wiki_then_self_checks(tmp_path: Path) -> None:
    source = tmp_path / "old"
    librarydb.init(source)
    (source / "papers" / "10.1_a").mkdir(parents=True)
    (source / "papers" / "10.1_a" / "page.mhtml").write_text("x", encoding="utf-8")
    (source / "wiki" / "concepts").mkdir(parents=True)
    (source / "wiki" / "index.md").write_text("# index\n", encoding="utf-8")
    with librarydb.open_db(source) as connection:
        librarydb.upsert_paper(
            connection,
            {
                "doi": "10.1/a",
                "slug": "10.1_a",
                "rel_dir": "papers/10.1_a",
                "title": "A",
                "status": "ok",
            },
        )

    target = tmp_path / "new"
    report = librarydb.migrate(source, target)

    assert report["papers"] == 1
    assert (target / "papers" / "10.1_a" / "page.mhtml").is_file()
    assert (target / "wiki" / "index.md").is_file()
    assert list((target / ".db").glob("library.db.bak-*")), "迁移前要留一份快照"
    assert source.is_dir(), "旧根不自动删"
    with librarydb.open_db(target) as connection:
        assert librarydb.check(connection, target)["missing"] == []


def test_migrate_refuses_a_non_empty_target(tmp_path: Path) -> None:
    source = tmp_path / "old"
    librarydb.init(source)
    target = tmp_path / "new"
    target.mkdir()
    (target / "keep.txt").write_text("busy", encoding="utf-8")

    with pytest.raises(librarydb.LibraryError):
        librarydb.migrate(source, target)

    assert (target / "keep.txt").read_text(encoding="utf-8") == "busy"


def test_check_reports_rows_whose_files_are_gone(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    librarydb.init(root)
    with librarydb.open_db(root) as connection:
        librarydb.upsert_paper(
            connection,
            {
                "doi": "10.1/gone",
                "slug": "10.1_gone",
                "rel_dir": "papers/10.1_gone",
                "title": "G",
                "status": "ok",
            },
        )

    with librarydb.open_db(root) as connection:
        report = librarydb.check(connection, root)

    assert report["missing"] == ["10.1/gone"]


def test_status_is_limited_to_the_three_known_values(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    librarydb.init(root)

    for rejected in ("metadata_missing", "failed"):
        with (
            librarydb.open_db(root) as connection,
            pytest.raises(librarydb.LibraryError),
        ):
            librarydb.upsert_paper(
                connection,
                {
                    "doi": "10.1/bad",
                    "slug": "10.1_bad",
                    "rel_dir": "papers/10.1_bad",
                    "title": "",
                    "status": rejected,
                },
            )


def test_a_bib_row_holds_metadata_before_the_paper_is_captured(tmp_path: Path) -> None:
    """`wos_fetch` 写题录、`page_read` 写抓取：两套列分开写，谁也不覆盖谁（ADR 0044 修订 2）。"""

    root = tmp_path / "lib"
    librarydb.init(root)

    with librarydb.open_db(root) as connection:
        librarydb.upsert_bib(
            connection,
            {
                "doi": "10.1002/adma.1",
                "slug": "10.1002_adma.1",
                "title": "T",
                "year": 2024,
                "journal": "Advanced Materials",
                "impact_factor": 27.4,
                "bib_key": "Perera2024",
                "bib_source": "savedrecs (51).bib",
            },
        )
        known = librarydb.get_paper(connection, "10.1002/adma.1")
        assert known is not None
        assert known["status"] == "known"
        assert known["rel_dir"] is None
        assert known["has_md"] == 0
        assert librarydb.check(connection, root)["missing"] == [], "没抓的行不该算缺文件"

        librarydb.attach_capture(
            connection,
            "10.1002/adma.1",
            rel_dir="papers/10.1002_adma.1",
            captured_at="2026-12-13T10:00:00+00:00",
            capture_sha256="abc",
            has_md=True,
        )
        captured = librarydb.get_paper(connection, "10.1002/adma.1")

    assert captured is not None
    assert captured["status"] == "ok"
    assert captured["rel_dir"] == "papers/10.1002_adma.1"
    assert captured["has_md"] == 1
    assert captured["title"] == "T", "抓取不许覆盖题录"
    assert captured["journal"] == "Advanced Materials"
    assert captured["impact_factor"] == 27.4


def test_attach_capture_refuses_a_doi_the_library_does_not_know(tmp_path: Path) -> None:
    """没有 bib 的抓取不进文献库（ADR 0045）：先去未认领区，认领之后才有行。"""

    root = tmp_path / "lib"
    librarydb.init(root)

    with (
        librarydb.open_db(root) as connection,
        pytest.raises(librarydb.LibraryError),
    ):
        librarydb.attach_capture(
            connection,
            "10.1/unknown",
            rel_dir="papers/10.1_unknown",
            captured_at="2026-12-13T10:00:00+00:00",
            capture_sha256="abc",
            has_md=True,
        )


def test_doi_aliases_resolve_to_the_same_paper(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    librarydb.init(root)

    with librarydb.open_db(root) as connection:
        librarydb.upsert_paper(
            connection,
            {
                "doi": "10.1002/adma.1",
                "slug": "10.1002_adma.1",
                "rel_dir": "papers/10.1002_adma.1",
                "title": "T",
                "status": "ok",
            },
        )
        librarydb.add_alias(connection, "10.1002/adma.1", "10.1002/adma.0001")

        assert librarydb.get_paper(connection, "10.1002/adma.0001")["doi"] == "10.1002/adma.1"


def test_slug_and_doi_rules_match_the_ones_already_in_use() -> None:
    """库里不许出现第二套 DOI/slug 规则（ADR 0043 决策 3）。"""

    from scholar_search.core import service

    for raw in (
        "10.1021/jacs.6c13448",
        "https://doi.org/10.1002/ADMA.202407106",
        "doi:10.3390/s26041303",
    ):
        assert librarydb.normalise_doi(raw) == service.normalise_doi(raw)
        assert librarydb.slug_for_doi(raw) == service._page_slug_for(
            service.normalise_doi(raw) or raw, {}
        )
