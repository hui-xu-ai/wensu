"""The local UI: one page on loopback, JSON endpoints, same-origin guard, safe cleanup.

These tests run the real HTTP server on an ephemeral port against a temporary home, so
they cover the wiring the browser sees. There is deliberately **no token**: the entry
point a normal user must be able to remember is `http://127.0.0.1:19872/`, and the guard
is the `Origin`/`Referer` check that only a browser sets.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scholar_search import __version__, settings
from scholar_search.ui import server as ui


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    # Since 0.19.23 captures land in the library (`papers/`) or the unclaimed area (`pending/`),
    # not in the retired `pages/`: the page now reads the index, so the fixture seeds the index.
    from scholar_search.core import librarydb

    root = tmp_path / "library"
    librarydb.init(root)
    with librarydb.open_db(root) as connection:
        librarydb.upsert_paper(
            connection,
            {
                "doi": "10.1234/demo.2026.001",
                "slug": "10.1234_demo.2026.001",
                "rel_dir": "papers/10.1234_demo.2026.001",
                "title": "Demo paper",
                "year": 2026,
                "journal": "Demo Journal",
                "impact_factor": 3.5,
                "status": "ok",
                "has_md": 1,
                "captured_at": "2026-12-13T10:00:00+00:00",
            },
        )
    paper = root / "papers" / "10.1234_demo.2026.001"
    (paper / "md").mkdir(parents=True)
    (paper / "md" / "page.md").write_text("# demo\n", encoding="utf-8")

    # One folder left by an older build, so the page's "import this" notice has something to count.
    page = tmp_path / "pages" / "10.1234_demo.2026.001"
    (page / "md").mkdir(parents=True)
    (page / "md" / "page.md").write_text("# demo\n", encoding="utf-8")
    (page / "meta.json").write_text(
        json.dumps(
            {
                "doi": "10.1234/demo.2026.001",
                "title": "Demo paper",
                "year": "2026",
                "channel": "cnki",
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture()
def server(home: Path) -> ui.UiServer:
    running = ui.create_server(0, home=home)
    running.start()
    yield running
    running.stop()


def _request(
    server: ui.UiServer,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.port}{path}",
        data=data,
        method=method,
        headers={"content-type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read()


def test_the_page_opens_without_any_token(server: ui.UiServer) -> None:
    status, body = _request(server, "/")
    assert status == 200
    assert "文溯".encode() in body


def test_the_library_lists_the_retrieval_history(server: ui.UiServer, home: Path) -> None:
    """A fetch is what `records_select` reads, so the page must show it — inbox first (§12.3).

    Since 0.20.0 fetches land in `state/inbox/<day>/`; the retired `state/batches/` is shown as a
    legacy notice, because its files still resolve for old ids but nothing new is written there.
    """

    from scholar_search.core import inbox

    stored = inbox.save(
        [{"title": "a"}, {"title": "b"}],
        {"channel": "cnki", "mode": "capture", "query": "离子凝胶", "total": 1195},
        home=home,
    )

    directory = home / "state" / "batches"
    directory.mkdir(parents=True)
    (directory / "b_20261206010101_abcdef.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "batch": "b_20261206010101_abcdef",
                "created_at": "2026-12-06T01:01:01+00:00",
                "meta": {"channel": "cnki", "mode": "capture", "query": "离子凝胶", "total": 1195},
                "records": [{"title": "a"}, {"title": "b"}],
            }
        ),
        encoding="utf-8",
    )

    status, body = _request(server, "/api/library")
    payload = json.loads(body)
    assert status == 200
    assert [group["day"] for group in payload["inbox"]] == [stored["day"]]
    assert payload["inbox"][0]["count"] == 1
    assert payload["inbox"][0]["items"][0]["records"] == 2
    assert payload["inbox_root"].endswith("inbox")
    assert [entry["batch"] for entry in payload["batches"]] == ["b_20261206010101_abcdef"]

    status, page = _request(server, "/?tab=library")
    html = page.decode()
    assert status == 200
    assert "检索历史" in html
    assert "清理今天以前" in html and "清理全部" in html
    assert "离子凝胶" in html
    assert "旧批次目录还有 1 份" in html


def test_clearing_the_retrieval_history_asks_twice(server: ui.UiServer, home: Path) -> None:
    """A destructive action shows what will go and how much, then needs the word DELETE (§12.3)."""

    from scholar_search.core import inbox

    inbox.save([{"title": "a"}], {"query": "q"}, home=home)

    status, page = _request(server, "/do/inbox-plan", method="POST", payload={"scope": "all"})
    markup = page.decode()

    assert status == 200
    assert "确认清理" in markup
    assert 'name="confirm" value="DELETE"' in markup
    assert inbox.entries(home=home), "计划页不许删东西"

    status, _ = _request(
        server,
        "/do/inbox-clear",
        method="POST",
        payload={"scope": "all", "confirm": "DELETE"},
    )

    assert status == 200
    assert inbox.entries(home=home) == []


def test_the_unclaimed_rows_can_be_read_and_opened(server: ui.UiServer, home: Path) -> None:
    """未认领的行以前只有文字，没有入口——能力（/doc 与 open-folder）早就通了（0.20.4）。"""

    from scholar_search.core import pending

    directory = pending.item_dir(home, "10.1234_unclaimed.1")
    (directory / "md").mkdir(parents=True)
    (directory / "page.mhtml").write_text("<html></html>", encoding="utf-8")
    (directory / "md" / "page.md").write_text("# unclaimed\n", encoding="utf-8")
    pending.save(
        home,
        "10.1234_unclaimed.1",
        {
            "doi": "10.1234/unclaimed.1",
            "page_title": "Unclaimed paper",
            "captured_at": "2026-12-14",
        },
    )

    status, body = _request(server, "/?tab=library")
    markup = body.decode()

    assert status == 200
    assert "未认领区" in markup
    assert "/doc/10.1234_unclaimed.1" in markup, "未认领项要能点开阅读"
    assert 'action="/do/open-folder"' in markup


def test_a_known_row_says_its_body_is_not_captured(server: ui.UiServer, home: Path) -> None:
    """`known`（有题录未抓）不能显示成「无 md」——那两种状态下一步动作完全不同（0.20.4）。"""

    from scholar_search.core import librarydb

    root = home / "library"
    with librarydb.open_db(root) as connection:
        librarydb.upsert_bib(
            connection,
            {"doi": "10.1234/known.2", "slug": "10.1234_known.2", "title": "Known only"},
        )

    status, body = _request(server, "/?tab=library")
    markup = body.decode()

    assert status == 200
    assert "Known only" in markup
    assert "未抓正文" in markup


def test_the_clean_page_says_what_it_does_not_cover(server: ui.UiServer) -> None:
    status, body = _request(server, "/?tab=clean")
    markup = body.decode()

    assert status == 200
    assert "文献库" in markup and "未认领区" in markup


def test_a_broken_batch_file_is_listed_with_its_error(server: ui.UiServer, home: Path) -> None:
    """A batch that cannot be parsed is still a row: "vanished" would read worse."""

    directory = home / "state" / "batches"
    directory.mkdir(parents=True)
    (directory / "b_20261206010101_broken.json").write_text("{not json", encoding="utf-8")

    entries = json.loads(_request(server, "/api/library")[1])["batches"]
    assert entries[0]["batch"] == "b_20261206010101_broken"
    assert "error" in entries[0]


def test_a_cross_origin_request_is_refused(server: ui.UiServer) -> None:
    status, _ = _request(server, "/api/status", headers={"origin": "https://evil.example"})
    assert status == 403


def test_our_own_origin_is_accepted(server: ui.UiServer) -> None:
    status, _ = _request(
        server, "/api/status", headers={"origin": f"http://127.0.0.1:{server.port}"}
    )
    assert status == 200


def test_the_page_is_server_rendered(server: ui.UiServer) -> None:
    """No JavaScript is required: the rows arrive in the HTML itself."""

    status, body = _request(server, "/?tab=library")
    assert status == 200
    markup = body.decode()
    assert "10.1234_demo.2026.001" in markup
    assert 'href="/doc/10.1234_demo.2026.001"' in markup


def test_the_cleanup_plan_page_asks_for_confirmation(server: ui.UiServer, home: Path) -> None:
    status, body = _request(
        server, "/do/clean-plan", method="POST", payload={"slugs": ["10.1234_demo.2026.001"]}
    )
    assert status == 200
    markup = body.decode()
    assert "/do/clean" in markup
    assert 'name="confirm" value="DELETE"' in markup
    assert (home / "pages" / "10.1234_demo.2026.001").is_dir()


def test_form_actions_redirect_back_to_their_tab(server: ui.UiServer) -> None:
    status, _ = _request(
        server, "/do/clean", method="POST", payload={"slugs": [], "confirm": "DELETE"}
    )
    assert status == 200  # PowerShell-style clients follow the 303; urllib does too


def test_clean_all_then_plan_shows_the_confirm_page(server: ui.UiServer, home: Path) -> None:
    """No JavaScript: selection lives on the server, "全选所有" is a form button."""

    status, _ = _request(
        server,
        "/do/clean-select",
        method="POST",
        payload={"action": "select-all", "page": 1, "size": 20},
    )
    assert status == 200  # 303 followed by urllib
    status, body = _request(
        server, "/do/clean-select", method="POST", payload={"action": "plan", "page": 1, "size": 20}
    )
    assert status == 200
    markup = body.decode()
    assert "确认删除" in markup
    assert 'name="confirm" value="DELETE"' in markup
    assert (home / "pages" / "10.1234_demo.2026.001").is_dir()  # planning never deletes


def test_the_open_actions_say_what_they_asked_for(
    server: ui.UiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ui, "open_folder", lambda target, home: None)
    status, body = _request(server, "/do/reveal", method="POST", payload={"path": ""})
    assert status == 200
    assert "已在系统里打开" in body.decode()


def test_writable_home_detects_a_library_that_cannot_be_written(tmp_path: Path) -> None:
    assert ui.writable_home(tmp_path) is True
    blocked = tmp_path / "readonly"
    blocked.mkdir()
    (blocked / "pages").write_text("not a directory", encoding="utf-8")
    assert ui.writable_home(blocked) is False


def test_status_reports_versions_and_library(server: ui.UiServer) -> None:
    status, body = _request(server, "/api/status")
    assert status == 200
    payload = json.loads(body)
    assert payload["cli"] == __version__
    assert payload["library"]["count"] == 1
    assert payload["quota"]["limit"] >= payload["quota"]["remaining"]


def test_library_lists_one_record_per_doi_folder(server: ui.UiServer) -> None:
    status, body = _request(server, "/api/library")
    assert status == 200
    records = json.loads(body)["records"]
    assert [record["doi"] for record in records] == ["10.1234/demo.2026.001"]
    assert records[0]["title"] == "Demo paper"
    assert records[0]["hasMd"] is True


def _denied_library(home: Path | None = None) -> list[dict[str, Any]]:
    """Stand in for `pages/` under a deny-read ACL: every listing raises (G5)."""

    raise PermissionError(f"simulated ACL denial on {home}")


def test_an_unreadable_library_renders_a_notice_page(
    server: ui.UiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G5: a denied `pages/` must not reset the connection; the tab becomes a notice."""

    monkeypatch.setattr(ui, "library_records", _denied_library)
    status, body = _request(server, "/?tab=clean")
    assert status == 200
    assert "无法读取本地库".encode() in body


def test_every_library_tab_degrades_to_the_same_notice(
    server: ui.UiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ui, "library_records", _denied_library)
    monkeypatch.setattr(ui, "library_db_records", _denied_library)
    for tab in ("clean", "library", "overview"):
        status, body = _request(server, f"/?tab={tab}")
        assert status == 200
        assert "无法读取本地库".encode() in body


def test_the_library_api_reports_a_json_error_instead_of_a_reset(
    server: ui.UiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ui, "library_records", _denied_library)
    status, body = _request(server, "/api/library")
    assert status == 500
    payload = json.loads(body)
    assert payload["ok"] is False
    assert "could not read library" in payload["reason"]


def test_the_status_api_reports_a_json_error_instead_of_a_reset(
    server: ui.UiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ui, "library_records", _denied_library)
    status, body = _request(server, "/api/status")
    assert status == 500
    assert json.loads(body)["ok"] is False


def test_a_document_that_cannot_be_read_shows_a_notice(
    server: ui.UiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(path: Path, limit: int = 400_000) -> tuple[str, bool]:
        raise PermissionError(f"simulated ACL denial on {path}")

    monkeypatch.setattr(ui.markdown_mod, "read_markdown", denied)
    status, body = _request(server, "/doc/10.1234_demo.2026.001")
    assert status == 200
    assert "无法读取文章".encode() in body


def test_diagnostic_folders_are_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    (tmp_path / "pages" / ".probe" / "assets").mkdir(parents=True)
    assert ui.library_records(tmp_path) == []


def test_tools_endpoint_reports_measured_schema_cost(server: ui.UiServer) -> None:
    status, body = _request(server, "/api/tools")
    assert status == 200
    payload = json.loads(body)
    assert len(payload["tools"]) == len(ui.TOOL_COSTS)
    # The recommendation set changed in 0.19.2 (ADR 0037): per-channel fetch + local select.
    assert sum(1 for tool in payload["tools"] if tool["enabled"]) == len(settings.RECOMMENDED_TOOLS)


def test_settings_round_trip(server: ui.UiServer) -> None:
    status, body = _request(
        server,
        "/api/settings",
        method="PUT",
        payload={"patch": {"figures": "off", "settleMs": 5000}},
    )
    assert status == 200
    payload = json.loads(body)
    assert payload["settings"]["figures"] == "off"
    assert payload["settings"]["settleMs"] == 3000  # clamped
    assert payload["warnings"]
    assert payload["restartRequired"] is True


def test_settings_refuses_a_body_without_a_patch(server: ui.UiServer) -> None:
    status, _ = _request(server, "/api/settings", method="PUT", payload={"figures": "off"})
    assert status == 400


def test_clean_plan_reports_paths_without_deleting(server: ui.UiServer, home: Path) -> None:
    status, body = _request(
        server, "/api/clean/plan", method="POST", payload={"slugs": ["10.1234_demo.2026.001"]}
    )
    assert status == 200
    plan = json.loads(body)
    assert plan["count"] == 1
    assert Path(plan["items"][0]["path"]).is_absolute()
    assert (home / "pages" / "10.1234_demo.2026.001").is_dir()


def test_clean_without_the_confirmation_string_is_refused(server: ui.UiServer, home: Path) -> None:
    status, _ = _request(
        server,
        "/api/clean",
        method="POST",
        payload={"slugs": ["10.1234_demo.2026.001"], "confirm": "yes"},
    )
    assert status == 403
    assert (home / "pages" / "10.1234_demo.2026.001").is_dir()


def test_clean_deletes_after_confirmation(server: ui.UiServer, home: Path) -> None:
    status, body = _request(
        server,
        "/api/clean",
        method="POST",
        payload={"slugs": ["10.1234_demo.2026.001"], "confirm": "DELETE"},
    )
    assert status == 200
    assert json.loads(body)["removed"][0]["slug"] == "10.1234_demo.2026.001"
    assert not (home / "pages" / "10.1234_demo.2026.001").exists()


def test_open_file_reports_a_missing_markdown(server: ui.UiServer) -> None:
    status, _ = _request(
        server, "/api/open-file", method="POST", payload={"slug": "10.0000_missing"}
    )
    assert status == 404


def test_open_path_stays_inside_the_home(home: Path) -> None:
    with pytest.raises(PermissionError):
        ui.open_path(home.parent / "outside.txt", home)


def test_open_folder_requires_a_directory(home: Path) -> None:
    with pytest.raises(FileNotFoundError):
        ui.open_folder(home / "pages" / "10.0000_missing", home)


def test_open_folder_opens_the_pages_directory(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(ui.sys, "platform", "linux")
    monkeypatch.setattr(ui.subprocess, "Popen", lambda argv: opened.append(" ".join(argv)))
    ui.open_folder(home / "pages", home)
    assert opened and opened[0].startswith("xdg-open ")


def test_stop_is_safe_before_the_server_ran(home: Path) -> None:
    bound = ui.create_server(0, home=home)
    bound.stop()  # must not block: `shutdown()` waits for a loop that never started
