"""检索历史（inbox）：按日期分批、0 配额反复筛选、清理由人发起（§12.1–§12.3）。

这层只管"这一轮检索的题录放在哪、怎么读、怎么清"。三条不能松的：
* 落盘按日期分批，id 由它返回（`records_select` 靠它找回，不靠顺序猜）；
* 清理必须显式确认，`before` 之前的删、其余一律不动；
* 文件坏了仍要出现在列表里并带错误——"它消失了"比"它坏了"更难查。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scholar_search.core import inbox

RECORDS = [{"title": "A", "year": 2025}, {"title": "B", "year": 2024}]


def test_a_fetch_is_stored_under_its_day_and_read_back(tmp_path: Path) -> None:
    stored = inbox.save(RECORDS, {"channel": "webofscience", "query": "TS=(x)"}, home=tmp_path)

    assert stored["records_id"].startswith("r_")
    assert stored["count"] == 2
    path = Path(stored["path"])
    assert path.parent.name == stored["day"]
    assert path.is_file()

    records_id, payload = inbox.load(stored["records_id"], home=tmp_path)

    assert records_id == stored["records_id"]
    assert payload["meta"]["channel"] == "webofscience"


def test_latest_is_the_newest_fetch(tmp_path: Path) -> None:
    first = inbox.save(RECORDS, {"query": "old"}, home=tmp_path)
    second = inbox.save(RECORDS, {"query": "new"}, home=tmp_path)

    records_id, payload = inbox.load("latest", home=tmp_path)

    assert records_id == second["records_id"]
    assert payload["meta"]["query"] == "new"
    assert records_id != first["records_id"]


def test_an_unknown_id_is_an_error_not_an_empty_list(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        inbox.load("r_nope", home=tmp_path)


def test_entries_group_by_day_with_a_total_size(tmp_path: Path) -> None:
    first = inbox.save(RECORDS, {"channel": "cnki", "query": "q1"}, home=tmp_path)
    second = inbox.save(RECORDS, {"channel": "cnki", "query": "q2"}, home=tmp_path)

    groups = inbox.groups(home=tmp_path)

    assert len(groups) == 1
    group = groups[0]
    assert group["count"] == 2
    assert group["bytes"] == sum(Path(item["path"]).stat().st_size for item in group["items"])
    assert {item["records_id"] for item in group["items"]} == {
        first["records_id"],
        second["records_id"],
    }


def test_a_broken_file_is_listed_with_its_error(tmp_path: Path) -> None:
    stored = inbox.save(RECORDS, {"query": "q"}, home=tmp_path)
    Path(stored["path"]).write_text("{not json", encoding="utf-8")

    entries = inbox.entries(home=tmp_path)

    assert len(entries) == 1
    assert "error" in entries[0], entries[0]


def test_clear_needs_confirmation(tmp_path: Path) -> None:
    inbox.save(RECORDS, {"query": "q"}, home=tmp_path)

    with pytest.raises(inbox.InboxError):
        inbox.clear(tmp_path, confirm=False)

    assert inbox.entries(home=tmp_path), "拒绝之后不许把东西弄丢"


def test_clear_before_a_date_keeps_that_day(tmp_path: Path) -> None:
    today = inbox.save(RECORDS, {"query": "today"}, home=tmp_path)
    old_dir = Path(stored_dir := Path(today["path"]).parent.parent) / "2020-01-01"
    old_dir.mkdir(parents=True)
    old_payload = json.loads(Path(today["path"]).read_text(encoding="utf-8"))
    old_payload["day"] = "2020-01-01"
    old_payload["records_id"] = "r_20200101000000_aaaaaa"
    (old_dir / "r_20200101000000_aaaaaa.json").write_text(json.dumps(old_payload), encoding="utf-8")

    report = inbox.clear(tmp_path, before=today["day"], confirm=True)

    assert report["removed"] == 1
    assert [entry["records_id"] for entry in inbox.entries(home=tmp_path)] == [today["records_id"]]
    assert not old_dir.exists(), "清空的日期目录要一起收掉"
    assert stored_dir.is_dir()


def test_clear_all_empties_the_inbox(tmp_path: Path) -> None:
    inbox.save(RECORDS, {"query": "q1"}, home=tmp_path)
    inbox.save(RECORDS, {"query": "q2"}, home=tmp_path)

    report = inbox.clear(tmp_path, confirm=True)

    assert report["removed"] == 2
    assert inbox.entries(home=tmp_path) == []
    assert inbox.groups(home=tmp_path) == []
