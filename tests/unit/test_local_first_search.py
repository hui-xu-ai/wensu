"""Local-first search: a query the library already answers must not spend quota."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scholar_search import library


def _page(home: Path, slug: str, doi: str, title: str) -> Path:
    folder = home / "pages" / slug
    (folder / "md").mkdir(parents=True)
    (folder / "page.mhtml").write_text("<html></html>", encoding="utf-8")
    (folder / "md" / "page.md").write_text("# t\n", encoding="utf-8")
    (folder / "meta.json").write_text(
        json.dumps({"doi": doi, "title": title}, ensure_ascii=False), encoding="utf-8"
    )
    return folder


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    _page(
        tmp_path,
        "10.1002_anie.202100006",
        "10.1002/anie.202100006",
        "Ultrafast Size Expansion and Turn-On Luminescence of Atomically Precise Silver Clusters",
    )
    _page(
        tmp_path,
        "10.3390_s26041303",
        "10.3390/s26041303",
        "Flexible and Electrically Conductive 3D-Printed Ti3C2Tx MXene Hydrogel Copolymers",
    )
    return tmp_path


def test_a_doi_in_the_query_hits_the_library(home: Path) -> None:
    hits = library.match("10.1002/anie.202100006", home)

    assert [hit["slug"] for hit in hits] == ["10.1002_anie.202100006"]
    assert hits[0]["hasMd"] is True


def test_a_title_fragment_hits_the_library(home: Path) -> None:
    hits = library.match("Ti3C2Tx MXene Hydrogel", home)

    assert [hit["slug"] for hit in hits] == ["10.3390_s26041303"]


def test_a_short_or_unrelated_query_is_left_to_the_channel(home: Path) -> None:
    assert library.match("MXene", home) == []
    assert library.match("perovskite solar cell stability", home) == []


def test_records_carry_what_the_page_needs(home: Path) -> None:
    record = library.records(home)[0]

    assert set(record) >= {"slug", "doi", "title", "path", "hasMd", "hasMhtml", "bytes"}


def test_the_search_payload_marks_local_records_and_costs_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scholar_search import server

    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(home))
    payload = server._local_records("10.1002/anie.202100006")

    assert payload[0]["source"] == "local"
    assert payload[0]["quota_charged"] == 0
    assert payload[0]["md"].endswith("page.md")
