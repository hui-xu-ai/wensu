"""The last link of "read the paper" must not depend on a shell — and must not be a second call.

`page2md` shipped as a command line only, so a session whose shell could not be provisioned
lost the whole chain *after* the page had been captured (2026-11-24 report, D3 + D7). It then
became a tool of its own, which turned out to be the wrong shape: the caller could skip it, or
point it at a directory outside the library, and either way nothing recorded that the paper had
been read (§12.4). Since 0.19.23 the conversion runs *inside* `page_read`, so the converter is
still reachable in-process — it just no longer owns a tool slot.
"""

from __future__ import annotations

import asyncio
import base64
from email.message import EmailMessage
from pathlib import Path

import pytest

from scholar_search.bootstrap import build_service
from scholar_search.server import build_server

_HTML = (
    "<html><body><article>"
    "<h1>A paper</h1>"
    '<section id="sec1"><h2>1. Introduction</h2>'
    "<p>The body text a reader came for.</p></section>"
    "</article></body></html>"
)


def _saved_page(path: Path) -> Path:
    outer = EmailMessage()
    outer["MIME-Version"] = "1.0"
    outer.set_type("multipart/related")
    part = EmailMessage()
    part["Content-Type"] = 'text/html; charset="utf-8"'
    part["Content-Location"] = "https://example.org/paper"
    part.set_payload(base64.b64encode(_HTML.encode("utf-8")).decode("ascii"))
    part["Content-Transfer-Encoding"] = "base64"
    outer.attach(part)
    path.write_bytes(outer.as_bytes())
    return path


def test_a_saved_page_is_converted_without_a_shell(tmp_path: Path) -> None:
    page = _saved_page(tmp_path / "page.mhtml")

    result = build_service().page2md(mhtml_path=str(page), out_dir=str(tmp_path / "md"))

    assert result["status"] == "ok", result
    markdown = Path(result["page_md"])
    assert markdown.is_file(), result
    text = markdown.read_text(encoding="utf-8")
    assert "1. Introduction" in text
    assert isinstance(result["warnings"], list)
    assert result["engine"], result
    # 调用方要能自己判断"读全没有"：coverage / 分节数以前只在 meta.json 里
    # （2026-12-10 核查：44 次调用全部拿不到这两个数）。
    assert result["complete"] is True, result
    assert result["sections_total"] >= 1, result
    assert isinstance(result["coverage"], dict), result
    assert result["coverage"]["ratio"] is not None, result


def test_a_missing_page_is_an_error_rather_than_a_blank_markdown(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_service().page2md(mhtml_path=str(tmp_path / "nothing.mhtml"))


def test_something_that_is_not_a_page_is_refused(tmp_path: Path) -> None:
    other = tmp_path / "notes.txt"
    other.write_text("not a page", encoding="utf-8")

    with pytest.raises(ValueError):
        build_service().page2md(mhtml_path=str(other))


def test_the_server_no_longer_offers_page2md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Conversion belongs to `page_read`; `page2md` must not cost a tool slot any more."""

    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    service = build_service()
    tools = asyncio.run(build_server(service).list_tools())

    names = {tool.name for tool in tools}
    assert "page2md" not in names
    assert "library" in names, "the maintenance tool has to be reachable"
