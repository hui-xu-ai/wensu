"""Row-level open actions on the rendered pages (plain form posts, no JavaScript).

Acceptance gap G3a/P6 (wensu acceptance round): the /do/open-md, /do/open-mhtml and
/do/open-folder routes existed in `ui/server.py::_form`, but no page ever posted to
them, so opening a file meant copying a path by hand. These tests pin the forms so a
page rework cannot silently drop the buttons again.
"""

from __future__ import annotations

from typing import Any

from scholar_search.ui import render


def _record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "slug": "10.1234_demo.2026.001",
        "doi": "10.1234/demo.2026.001",
        "title": "Demo paper",
        "year": "2026",
        "channel": "cnki",
        "bytes": 2048,
        "figures": 0,
        "capturedAt": "2026-12-01T00:00:00+00:00",
        "hasMd": True,
        "hasMhtml": True,
        "path": r"C:\pages\10.1234_demo.2026.001",
    }
    record.update(overrides)
    return record


def test_library_rows_post_to_the_open_routes() -> None:
    html = render.render_library([_record()], r"C:\pages")
    assert 'action="/do/open-md"' in html
    assert 'action="/do/open-mhtml"' in html
    assert 'action="/do/open-folder"' in html
    # File actions post the slug back; the folder action posts the absolute path.
    assert 'name="slug" value="10.1234_demo.2026.001"' in html
    assert 'name="path" value="C:\\pages\\10.1234_demo.2026.001"' in html


def test_library_hides_open_buttons_for_files_it_does_not_have() -> None:
    """Same gating as 阅读/快照: a missing file offers nothing to click."""

    html = render.render_library([_record(hasMd=False, hasMhtml=False)], r"C:\pages")
    assert 'action="/do/open-md"' not in html
    assert 'action="/do/open-mhtml"' not in html
    assert 'action="/do/open-folder"' in html  # the entry directory itself always exists


def test_document_page_posts_to_the_same_open_routes() -> None:
    html = render.render_document(
        "Demo paper",
        "10.1234_demo.2026.001",
        "<p>body</p>",
        r"C:\pages\10.1234_demo.2026.001\md\page.md",
        False,
        True,
        r"C:\pages\10.1234_demo.2026.001",
    )
    assert 'action="/do/open-md"' in html
    assert 'action="/do/open-mhtml"' in html
    assert 'action="/do/open-folder"' in html
    assert 'name="path" value="C:\\pages\\10.1234_demo.2026.001"' in html


def test_document_page_without_mhtml_omits_its_open_button() -> None:
    html = render.render_document(
        "Demo paper",
        "10.1234_demo.2026.001",
        "<p>body</p>",
        r"C:\pages\10.1234_demo.2026.001\md\page.md",
        False,
        False,
        r"C:\pages\10.1234_demo.2026.001",
    )
    assert 'action="/do/open-mhtml"' not in html
    assert 'action="/do/open-md"' in html  # the page renders only when md/page.md exists


def test_tools_page_offers_one_click_restore_of_the_recommended_set() -> None:
    tools = [
        {"name": "wos_fetch", "purpose": "fetch a batch", "tokens": 800, "enabled": False},
        {"name": "records_select", "purpose": "filter locally", "tokens": 300, "enabled": True},
    ]
    html = render.render_tools(tools, ["wos_fetch", "records_select"], [])
    assert "恢复推荐组合" in html
    for name in ("wos_fetch", "records_select"):
        assert f'<input type="hidden" name="tools" value="{name}">' in html
    # The restore form is a sibling of the checkbox form, not nested inside it.
    assert html.index("</form>") < html.index("恢复推荐组合")
