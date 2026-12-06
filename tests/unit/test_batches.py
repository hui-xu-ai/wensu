"""批次落盘与本地筛选（ADR 0037 第一步）。

抓取与筛选分开的意义是"筛几次都不用再花额度"，所以这两件事的正确性靠单测守住：批次能存能读、
缺字段被排除且计数、渠道不适用的筛选如实报告且不排除、排序覆盖范围如实报告。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scholar_search.core import batches

RECORDS = [
    {
        "title": "A",
        "year": 2025,
        "impact_factor": 9.1,
        "citations": 12,
        "source": "Nature",
        "url": "u1",
    },
    {
        "title": "B",
        "year": 2024,
        "impact_factor": None,
        "citations": 3,
        "source": "Sensors",
        "url": "u2",
    },
    {
        "title": "C",
        "year": None,
        "impact_factor": 4.0,
        "citations": None,
        "source": "",
        "url": "u3",
    },
]


def test_save_then_load_round_trips_a_batch(tmp_path: Path) -> None:
    stored = batches.save(RECORDS, {"channel": "webofscience", "mode": "export"}, home=tmp_path)

    batch_id, payload = batches.load(stored["batch"], home=tmp_path)

    assert batch_id == stored["batch"]
    assert payload["schemaVersion"] == batches.SCHEMA_VERSION
    assert payload["meta"]["mode"] == "export"
    assert len(payload["records"]) == 3
    assert batches.load("latest", home=tmp_path)[0] == stored["batch"]


def test_missing_field_is_excluded_and_counted(tmp_path: Path) -> None:
    result = batches.select(RECORDS, min_impact_factor=8.0, include_abstract=False)

    assert [record["title"] for record in result["records"]] == ["A"]
    assert result["skipped_missing_field"]["impact_factor"] == 1
    assert result["matched"] == 1


def test_sort_reports_what_it_covered() -> None:
    result = batches.select(RECORDS, sort="citations", limit=2)

    assert [record["title"] for record in result["records"]] == ["A", "B"]
    assert result["sorted_within"]["records"] == 3


def test_abstract_is_dropped_unless_asked_for() -> None:
    records = [{"title": "X", "abstract": "long text", "url": "u"}]

    assert "abstract" not in batches.select(records)["records"][0]
    assert batches.select(records, include_abstract=True)["records"][0]["abstract"] == "long text"


def test_unknown_schema_version_is_an_error_not_an_empty_batch(tmp_path: Path) -> None:
    directory = tmp_path / batches.BATCH_DIR
    directory.mkdir(parents=True)
    (directory / "b_old.json").write_text('{"schemaVersion": 0, "records": []}', encoding="utf-8")

    with pytest.raises(ValueError):
        batches.load("b_old", home=tmp_path)


def test_cnki_impact_filter_is_not_applicable_and_keeps_records() -> None:
    """R6（2026-12-06）：cnki 记录永远没有影响因子，min_impact_factor 属渠道不适用，
    报 filter_not_applicable 且不排除任何记录、不为它计 skipped。"""
    records = [
        {"title": "甲", "year": 2025, "url": "u1"},  # cnki 记录根本没有该字段
        {"title": "乙", "year": 2024, "impact_factor": None, "url": "u2"},  # 实测形态：全 null
    ]

    result = batches.select(records, channel="cnki", min_impact_factor=10.0)

    assert result["filter_not_applicable"] == ["min_impact_factor"]
    assert result["matched"] == 2
    assert result["skipped_missing_field"] == {}


def test_wos_all_null_impact_is_still_missing_data_not_not_applicable() -> None:
    """回归锁：适用性是渠道属性而非数据属性——webofscience 批里全 null 的影响因子
    仍是"缺数据"，维持 skipped+排除语义（2026-12-06 验收 R6）。"""
    records = [{"title": "A", "impact_factor": None, "url": "u1"}] * 2

    result = batches.select(records, channel="webofscience", min_impact_factor=10.0)

    assert result["filter_not_applicable"] == []
    assert result["skipped_missing_field"]["impact_factor"] == 2
    assert result["matched"] == 0


def test_cnki_other_filters_still_apply() -> None:
    """其余筛选（year/journal/citations/sort）两渠道都适用：cnki 缺 citations 仍排除计数。"""
    records = [
        {"title": "甲", "citations": 10, "url": "u1"},
        {"title": "乙", "citations": None, "url": "u2"},
    ]

    result = batches.select(records, channel="cnki", min_citations=5)

    assert result["filter_not_applicable"] == []
    assert result["skipped_missing_field"]["citations"] == 1
    assert result["matched"] == 1
