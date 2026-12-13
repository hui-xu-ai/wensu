"""未认领区（ADR 0045）：无 bib 的抓取先落这里，认领是一次显式搬迁。

这一层只做四件事：落盘、列举、搬迁、清理。它刻意**不建索引**——目录 + 每项 `meta.json` 就是全部
事实，这样不会出现"索引说有待认领、目录里没有"的第二真相。

守住的边界：
* slug 与文献库同一套规则，且不许带路径分隔符（否则一次 `save` 就能写到根外）；
* `claim` 只往空目录搬，绝不覆盖文献库里已有的同一篇；
* `clear` 必须显式确认——清理权归用户，程序不替人做决定。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scholar_search.core import pending


def _item(home: Path, slug: str = "10.1002_adma.1", **extra: object) -> Path:
    directory = pending.item_dir(home, slug)
    directory.mkdir(parents=True)
    (directory / "page.mhtml").write_bytes(b"x" * 10)
    meta = {"doi": "10.1002/adma.1", "page_title": "A paper", "captured_at": "2026-12-13T10:00"}
    meta.update(extra)
    pending.save(home, slug, meta)
    return directory


def test_an_item_shows_up_after_it_is_saved(tmp_path: Path) -> None:
    _item(tmp_path)

    listed = pending.items(tmp_path)

    assert [entry["slug"] for entry in listed] == ["10.1002_adma.1"]
    assert listed[0]["doi"] == "10.1002/adma.1"
    assert listed[0]["page_title"] == "A paper"
    assert listed[0]["has_md"] is False
    assert pending.count(tmp_path) == 1


def test_saving_the_same_slug_again_updates_the_metadata(tmp_path: Path) -> None:
    _item(tmp_path)
    pending.save(
        tmp_path,
        "10.1002_adma.1",
        {"doi": "10.1002/adma.1", "page_title": "Newer", "captured_at": "2026-12-13T11:00"},
    )

    listed = pending.items(tmp_path)

    assert len(listed) == 1
    assert listed[0]["page_title"] == "Newer"


@pytest.mark.parametrize("slug", ["../escape", "a/b", "C:x", "", ".hidden"])
def test_a_slug_cannot_point_outside_the_pending_root(tmp_path: Path, slug: str) -> None:
    with pytest.raises(pending.PendingError):
        pending.save(tmp_path, slug, {"doi": "10.1/a"})


def test_claim_moves_the_folder_into_the_library(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    library = tmp_path / "lib"
    (library / "papers").mkdir(parents=True)
    source = _item(home)

    target = pending.claim(home, "10.1002_adma.1", library)

    assert target == library / "papers" / "10.1002_adma.1"
    assert (target / "page.mhtml").is_file()
    assert not (target / "meta.json").exists(), "meta.json 只属于未认领区"
    assert not source.exists(), "认领后未认领区的目录必须消失"
    assert pending.items(home) == []


def test_claim_refuses_to_overwrite_a_paper_already_in_the_library(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    library = tmp_path / "lib"
    (library / "papers" / "10.1002_adma.1").mkdir(parents=True)
    (library / "papers" / "10.1002_adma.1" / "page.mhtml").write_bytes(b"already")
    _item(home)

    with pytest.raises(pending.PendingError):
        pending.claim(home, "10.1002_adma.1", library)

    assert (library / "papers" / "10.1002_adma.1" / "page.mhtml").read_bytes() == b"already"
    assert pending.count(home) == 1, "拒绝之后不许把未认领项弄丢"


def test_claim_of_an_unknown_slug_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    library = tmp_path / "lib"
    library.mkdir()

    with pytest.raises(pending.PendingError):
        pending.claim(home, "10.1/none", library)


def test_clear_needs_confirmation(tmp_path: Path) -> None:
    _item(tmp_path)

    with pytest.raises(pending.PendingError):
        pending.clear(tmp_path, confirm=False)

    removed = pending.clear(tmp_path, confirm=True)

    assert removed["removed"] == 1
    assert pending.count(tmp_path) == 0
