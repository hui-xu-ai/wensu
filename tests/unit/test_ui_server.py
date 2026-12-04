"""The local UI serves one page on loopback and refuses everything without its token.

These tests run the real HTTP server on an ephemeral port against a temporary home, so
they cover the wiring the browser sees: token gate, JSON shape, and the folder-open
guard that keeps `/api/open-folder` from becoming an arbitrary-file-open primitive.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from scholar_search import __version__
from scholar_search.ui import server as ui


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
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
    running = ui.create_server(0, home=home, token="test-token")
    running.start()
    yield running
    running.stop()


def _request(
    server: ui.UiServer, path: str, *, token: str | None = "test-token"
) -> tuple[int, bytes]:
    headers = {} if token is None else {ui.TOKEN_HEADER: token}
    request = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read()


def test_api_requires_the_token(server: ui.UiServer) -> None:
    status, _ = _request(server, "/api/status", token=None)
    assert status == 401


def test_api_rejects_a_wrong_token(server: ui.UiServer) -> None:
    status, _ = _request(server, "/api/status", token="not-the-token")
    assert status == 401


def test_page_requires_the_token(server: ui.UiServer) -> None:
    without, _ = _request(server, "/", token=None)
    assert without == 401
    status, body = _request(server, f"/?t={server.token}")
    assert status == 200
    assert "文溯".encode() in body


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


def test_tools_endpoint_reports_measured_schema_cost(server: ui.UiServer) -> None:
    status, body = _request(server, "/api/tools")
    assert status == 200
    tools = json.loads(body)["tools"]
    assert len(tools) == len(ui.TOOL_COSTS)
    assert sum(tool["tokens"] for tool in tools) > 1000


def test_open_file_refuses_a_slug_outside_the_library(server: ui.UiServer) -> None:
    status, _ = _post(server, "/api/open-file", {"slug": "../../etc/passwd"})
    assert status in (400, 404)


def test_open_file_reports_a_missing_markdown(server: ui.UiServer) -> None:
    status, _ = _post(server, "/api/open-file", {"slug": "10.0000_missing"})
    assert status == 404


def test_open_path_stays_inside_the_home(home: Path) -> None:
    outside = home.parent / "outside.txt"
    with pytest.raises(PermissionError):
        ui.open_path(outside, home)
    with pytest.raises(PermissionError):
        ui.open_folder(home.parent, home)


def test_open_folder_refuses_a_missing_directory(home: Path) -> None:
    with pytest.raises(FileNotFoundError):
        ui.open_folder(home / "pages" / "10.0000_missing", home)


def test_open_folder_opens_the_home_itself(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(ui.sys, "platform", "linux")
    monkeypatch.setattr(ui.subprocess, "Popen", lambda argv: opened.append(" ".join(argv)))
    ui.open_folder(home / "pages", home)
    assert opened and opened[0].startswith("xdg-open ")


def test_the_bookmark_token_survives_a_restart(home: Path) -> None:
    first = ui.create_server(0, home=home, token="bookmark-token")
    ui._write_state(first)
    first.stop()
    assert ui._stored_token() == "bookmark-token"


def test_a_missing_state_file_yields_no_token(home: Path) -> None:
    assert ui._stored_token() is None


def test_settings_endpoint_round_trips(server: ui.UiServer) -> None:
    status, body = _request(server, "/api/settings")
    assert status == 200
    assert json.loads(body)["settings"]["figures"] == "cdp"

    request = urllib.request.Request(
        f"http://127.0.0.1:{server.port}/api/settings",
        data=json.dumps({"patch": {"figures": "off", "settleMs": 5000}}).encode(),
        method="PUT",
        headers={ui.TOKEN_HEADER: "test-token", "content-type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.loads(response.read())
    assert payload["settings"]["figures"] == "off"
    assert payload["settings"]["settleMs"] == 3000  # clamped
    assert payload["warnings"]
    assert payload["restartRequired"] is True


def test_tools_endpoint_reports_enabled_state(server: ui.UiServer) -> None:
    status, body = _request(server, "/api/tools")
    assert status == 200
    tools = json.loads(body)["tools"]
    assert all("enabled" in tool for tool in tools)
    assert sum(tool["enabled"] for tool in tools) == 5  # the recommended set is the default


def test_put_refuses_a_body_without_a_patch(server: ui.UiServer) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.port}/api/settings",
        data=json.dumps({"figures": "off"}).encode(),
        method="PUT",
        headers={ui.TOKEN_HEADER: "test-token", "content-type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=5)
    assert error.value.code == 400


def _post(server: ui.UiServer, path: str, payload: dict[str, object]) -> tuple[int, bytes]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.port}{path}",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={ui.TOKEN_HEADER: "test-token", "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read()


def test_clean_plan_reports_paths_without_deleting(server: ui.UiServer, home: Path) -> None:
    status, body = _post(server, "/api/clean/plan", {"slugs": ["10.1234_demo.2026.001"]})
    assert status == 200
    plan = json.loads(body)
    assert plan["count"] == 1
    assert Path(plan["items"][0]["path"]).is_absolute()
    assert (home / "pages" / "10.1234_demo.2026.001").is_dir()


def test_clean_without_the_confirmation_string_is_refused(server: ui.UiServer, home: Path) -> None:
    status, _ = _post(server, "/api/clean", {"slugs": ["10.1234_demo.2026.001"], "confirm": "yes"})
    assert status == 403
    assert (home / "pages" / "10.1234_demo.2026.001").is_dir()


def test_clean_deletes_after_confirmation(server: ui.UiServer, home: Path) -> None:
    status, body = _post(
        server, "/api/clean", {"slugs": ["10.1234_demo.2026.001"], "confirm": "DELETE"}
    )
    assert status == 200
    assert json.loads(body)["removed"][0]["slug"] == "10.1234_demo.2026.001"
    assert not (home / "pages" / "10.1234_demo.2026.001").exists()
