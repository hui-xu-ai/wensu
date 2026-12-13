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


def test_the_grouped_day_and_the_shown_time_come_from_the_same_clock(tmp_path: Path) -> None:
    """日期分组与行内时间必须是同一个时区：UTC 时间配本地日期每天都在差 8 小时。"""

    from datetime import datetime

    stored = inbox.save(RECORDS, {"query": "q"}, home=tmp_path)
    created = datetime.fromisoformat(str(inbox.entries(home=tmp_path)[0]["created_at"]))

    assert created.utcoffset() is not None, "created_at 必须带时区偏移"
    assert created.strftime("%Y-%m-%d") == stored["day"], (created, stored["day"])
    assert created.utcoffset() == datetime.now().astimezone().utcoffset()


def test_latest_is_the_newest_fetch(tmp_path: Path) -> None:
    """两次立刻保存也必须是确定的顺序：id 里带进程内序号，不靠时钟（0.20.1）。"""

    first = inbox.save(RECORDS, {"query": "old"}, home=tmp_path)
    second = inbox.save(RECORDS, {"query": "new"}, home=tmp_path)

    records_id, payload = inbox.load("latest", home=tmp_path)

    assert records_id == second["records_id"]
    assert payload["meta"]["query"] == "new"
    assert records_id != first["records_id"]
    assert [entry["records_id"] for entry in inbox.entries(home=tmp_path)] == [
        second["records_id"],
        first["records_id"],
    ]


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


def test_an_inbox_id_resolves_through_the_old_batch_parameter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧 schema 的客户端只会把 id 塞进 `batch`：新 id 走那条路也必须读得到（0.20.1）。"""

    from scholar_search import server

    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    stored = inbox.save(RECORDS, {"channel": "webofscience", "query": "q"}, home=tmp_path)

    loaded_id, payload, source = server._load_selected("", stored["records_id"])

    assert loaded_id == stored["records_id"]
    assert source == "inbox"
    assert payload["records"] == RECORDS


def test_a_legacy_batch_id_still_resolves_from_the_old_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scholar_search import server

    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    directory = tmp_path / "state" / "batches"
    directory.mkdir(parents=True)
    (directory / "b_20261206010101_abcdef.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "batch": "b_20261206010101_abcdef",
                "created_at": "2026-12-06T01:01:01+00:00",
                "meta": {"channel": "cnki", "query": "old"},
                "records": RECORDS,
            }
        ),
        encoding="utf-8",
    )

    loaded_id, payload, source = server._load_selected("", "b_20261206010101_abcdef")

    assert loaded_id == "b_20261206010101_abcdef"
    assert source == "legacy-batch"
    assert payload["meta"]["query"] == "old"
