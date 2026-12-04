"""Removing library entries: the only destructive path in this project.

The rules under test are the ones that make it safe to expose behind a button:
nothing happens without the literal `DELETE`, a slug can never escape `pages/`, a
partial failure reports both halves, and every removal leaves an audit line.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scholar_search import library


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    for slug in ("10.1234_one", "10.1234_two"):
        page = tmp_path / "pages" / slug / "md"
        page.mkdir(parents=True)
        (page / "page.md").write_text(f"# {slug}\n", encoding="utf-8")
    return tmp_path


def test_a_plan_lists_absolute_paths_and_sizes(home: Path) -> None:
    planned = library.plan(["10.1234_one"])
    assert planned.as_dict()["count"] == 1
    assert planned.items[0].path.is_absolute()
    assert planned.bytes > 0


def test_a_plan_never_deletes_anything(home: Path) -> None:
    library.plan(["10.1234_one"])
    assert (home / "pages" / "10.1234_one").is_dir()


def test_removal_requires_the_confirmation_string(home: Path) -> None:
    with pytest.raises(PermissionError):
        library.remove(["10.1234_one"], "delete")
    assert (home / "pages" / "10.1234_one").is_dir()


def test_removal_deletes_only_what_was_named(home: Path) -> None:
    result = library.remove(["10.1234_one"], library.CONFIRMATION)
    assert [entry["slug"] for entry in result["removed"]] == ["10.1234_one"]
    assert not (home / "pages" / "10.1234_one").exists()
    assert (home / "pages" / "10.1234_two").is_dir()


def test_a_path_traversal_slug_is_rejected(home: Path) -> None:
    planned = library.plan(["../etc", "10.1234_one/../10.1234_two", ".hidden"])
    assert planned.items == []
    assert len(planned.rejected) == 3


def test_removal_writes_an_audit_line(home: Path) -> None:
    library.remove(["10.1234_one"], library.CONFIRMATION)
    audit = home / "audit" / "audit.jsonl"
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["event"] == "library_pruned"
    assert records[-1]["removed"] == ["10.1234_one"]
    assert records[-1]["paths"]


def test_a_missing_directory_is_reported_not_raised(home: Path) -> None:
    result = library.remove(["10.9999_nope"], library.CONFIRMATION)
    assert result["removed"] == []
    assert result["rejected"][0]["slug"] == "10.9999_nope"
