"""文献库工具面：未认领区、认领、以及"抓取后到底去了哪"（ADR 0043 / 0045）。

这层最容易悄悄坏掉的地方是**落点**：抓到了但没有 bib 的篇目一旦被写进 `library.db`，
文献库就不再等于"用户确认过的收藏"，而这件事从列表上看不出来。所以这里两条路径各测一次，
并盯住一个细节：未认领的抓取**不许**顺手把库建出来。
"""

from __future__ import annotations

import base64
import hashlib
from email.message import EmailMessage
from pathlib import Path

from scholar_search.bootstrap import build_service
from scholar_search.core import librarydb, pending

_HTML = (
    "<html><body><article>"
    "<h1>A paper</h1>"
    '<section id="sec1"><h2>1. Introduction</h2>'
    "<p>The body text a reader came for.</p></section>"
    "</article></body></html>"
)


def _mhtml(path: Path) -> Path:
    outer = EmailMessage()
    outer["MIME-Version"] = "1.0"
    outer.set_type("multipart/related")
    part = EmailMessage()
    part["Content-Type"] = 'text/html; charset="utf-8"'
    part["Content-Location"] = "https://example.org/paper"
    part.set_payload(base64.b64encode(_HTML.encode("utf-8")).decode("ascii"))
    part["Content-Transfer-Encoding"] = "base64"
    outer.attach(part)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(outer.as_bytes())
    return path


def test_a_capture_without_bib_lands_in_the_unclaimed_area(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))  # type: ignore[attr-defined]
    service = build_service()
    published = _mhtml(tmp_path / "pending" / "10.9999_x.1" / "page.mhtml")

    result = service._record_capture(published, "10.9999/x.1", "sha-x", "A page title")

    assert result["pending"] is True
    assert result["library"] is None
    assert result["md"] is not None and str(result["md"]["page_md"]).endswith("page.md")
    assert result["pending_total"] == 1
    assert pending.count(tmp_path) == 1
    assert not librarydb.db_path(tmp_path / "library").is_file(), "未认领的抓取不许建库"


def test_a_capture_with_bib_goes_straight_into_the_library(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))  # type: ignore[attr-defined]
    service = build_service()
    written = service.remember_bib(
        [{"doi": "10.9999/x.1", "title": "T", "year": 2024, "source": "Journal"}]
    )
    assert written == 1
    published = _mhtml(tmp_path / "library" / "papers" / "10.9999_x.1" / "page.mhtml")

    result = service._record_capture(published, "10.9999/x.1", "sha-x", "page title")

    assert result["pending"] is False
    assert result["library"] is not None
    assert result["library"]["status"] == "ok"
    assert pending.count(tmp_path) == 0
    listed = service.library_list()
    assert [row["doi"] for row in listed["records"]] == ["10.9999/x.1"]
    assert listed["records"][0]["title"] == "T", "题录来自 bib，不来自页面标题"


def test_pending_then_claim_moves_the_folder_and_the_row(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))  # type: ignore[attr-defined]
    service = build_service()
    published = _mhtml(tmp_path / "pending" / "10.9999_x.1" / "page.mhtml")
    service._record_capture(published, "10.9999/x.1", "sha-x", "A page title")

    waiting = service.library_pending()
    assert waiting["count"] == 1
    assert waiting["items"][0]["page_title"] == "A page title"
    assert waiting["items"][0]["doi"] == "10.9999/x.1"

    # 还没有 bib：认领必须如实拒绝，并把"缺题录"单独报出来，而不是悄悄丢件。
    refused = service.library_claim(["10.9999/x.1"])
    assert refused["claimed"] == []
    assert refused["missing_metadata"] == ["10.9999/x.1"]
    assert pending.count(tmp_path) == 1

    service.remember_bib([{"doi": "10.9999/x.1", "title": "T", "year": 2024, "source": "J"}])
    claimed = service.library_claim(["10.9999/x.1"])

    assert [entry["doi"] for entry in claimed["claimed"]] == ["10.9999/x.1"]
    assert claimed["unclaimed_remaining"] == 0
    assert not (tmp_path / "pending" / "10.9999_x.1").exists()
    assert (tmp_path / "library" / "papers" / "10.9999_x.1" / "page.mhtml").is_file()


def test_claiming_something_that_was_never_captured_is_reported(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))  # type: ignore[attr-defined]
    service = build_service()

    result = service.library_claim(["10.9999/never"])

    assert result["claimed"] == []
    assert result["skipped"] == [{"doi": "10.9999/never", "reason": "not in the unclaimed area"}]


def test_a_library_copy_answers_without_navigating(tmp_path: Path, monkeypatch: object) -> None:
    """复抓短路：库里已有这一篇时，`page_read` 不许再开浏览器、不许花额度（§3.4）。"""

    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))  # type: ignore[attr-defined]
    service = build_service()
    service.remember_bib([{"doi": "10.9999/x.1", "title": "T", "year": 2024, "source": "J"}])
    published = _mhtml(tmp_path / "library" / "papers" / "10.9999_x.1" / "page.mhtml")
    digest = hashlib.sha256(published.read_bytes()).hexdigest()
    service._record_capture(published, "10.9999/x.1", digest, "page title")

    answer = service.read_page(doi="10.9999/x.1")

    assert answer["status"] == "ok", answer
    assert answer["source"] == "library"
    assert answer["quota_charged"] == 0
    assert answer["quota_reason"] == "library_hit"
    assert answer["full_text"] is True
    assert answer["md"] is not None and str(answer["md"]["page_md"]).endswith("page.md")
    assert answer["title"] == "T", "题录来自 bib，不来自页面标题"


def test_an_unclaimed_copy_answers_without_navigating(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))  # type: ignore[attr-defined]
    service = build_service()
    published = _mhtml(tmp_path / "pending" / "10.9999_x.1" / "page.mhtml")
    digest = hashlib.sha256(published.read_bytes()).hexdigest()
    service._record_capture(published, "10.9999/x.1", digest, "A page title")

    answer = service.read_page(doi="10.9999/x.1")

    assert answer["source"] == "pending"
    assert answer["quota_charged"] == 0
    assert answer["pending"] is True
    assert answer["pending_total"] == 1


def test_import_brings_the_old_pages_layout_in_as_unclaimed(
    tmp_path: Path, monkeypatch: object
) -> None:
    """0.19.23 之前抓的东西都在 `pages/`：导入必须变成未认领项，不能直接进库。"""

    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path / "home"))  # type: ignore[attr-defined]
    service = build_service()
    legacy = tmp_path / "home" / "pages" / "10.9999_x.2"
    _mhtml(legacy / "page.mhtml")
    (tmp_path / "home" / "pages" / ".probe").mkdir(parents=True)

    report = service.library_import(tmp_path / "home" / "pages")

    assert [entry["slug"] for entry in report["imported"]] == ["10.9999_x.2"]
    assert report["imported"][0]["doi"] == "10.9999/x.2", "题录来自页面自己声明的 DOI"
    assert report["md_built"] == 1
    assert pending.count(tmp_path / "home") == 1
    assert service.library_list()["records"] == [], "导入不是认领，库必须还是空的"
    assert (legacy / "page.mhtml").is_file(), "默认不删源目录"


def test_import_with_move_clears_the_source(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path / "home"))  # type: ignore[attr-defined]
    service = build_service()
    legacy = tmp_path / "home" / "pages" / "10.9999_x.3"
    _mhtml(legacy / "page.mhtml")

    service.library_import(tmp_path / "home" / "pages", move=True)

    assert not legacy.exists()
    assert pending.count(tmp_path / "home") == 1
