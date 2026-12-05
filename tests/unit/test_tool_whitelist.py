"""The MCP server hides tools the settings file switched off.

`StrictFastMCP.list_tools` is the single place `tools/list` reads from, and `call_tool`
re-checks the whitelist because this SDK resolves handlers from its own registry — a
caller that already knows a name would otherwise still run a switched-off tool.

The dummy tools use real tool names (`search`, `detail`) on purpose: the settings parser
canonicalises `mcpTools` against the published names, so an invented name would be
dropped on the way in and the test would prove nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import pytest

from scholar_search import settings
from scholar_search.server import StrictFastMCP


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    monkeypatch.delenv(settings.ENV_SETTINGS, raising=False)
    return tmp_path


def _two_tools(*, record: list[str] | None = None) -> StrictFastMCP:
    app = StrictFastMCP("test")

    @app.tool()
    def wos_fetch() -> str:
        if record is not None:
            record.append("wos_fetch")
        return "s"

    @app.tool()
    def cnki_detail() -> str:
        if record is not None:
            record.append("cnki_detail")
        return "d"

    return app


def _names(app: StrictFastMCP) -> list[str]:
    return [tool.name for tool in asyncio.run(app.list_tools())]


def test_everything_is_registered_without_a_settings_file() -> None:
    assert sorted(_names(_two_tools())) == ["cnki_detail", "wos_fetch"]


def test_the_whitelist_hides_the_other_tools() -> None:
    settings.save({"mcpTools": ["wos_fetch"]})
    assert _names(_two_tools()) == ["wos_fetch"]


def test_an_empty_whitelist_registers_nothing() -> None:
    settings.save({"mcpTools": []})
    assert _names(_two_tools()) == []


def test_a_disabled_tool_never_runs() -> None:
    settings.save({"mcpTools": ["wos_fetch"]})
    ran: list[str] = []
    app = _two_tools(record=ran)
    with contextlib.suppress(Exception):
        asyncio.run(app.call_tool("cnki_detail", {}))
    assert ran == []
