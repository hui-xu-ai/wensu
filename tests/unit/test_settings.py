"""Settings: fail-soft parsing, unknown-key preservation, and the MCP whitelist."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scholar_search import settings


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCHOLAR_SEARCH_HOME", str(tmp_path))
    monkeypatch.delenv(settings.ENV_SETTINGS, raising=False)
    return tmp_path


def test_missing_file_means_defaults_and_no_whitelist() -> None:
    loaded = settings.load()
    assert loaded.settings == settings.DEFAULT
    assert loaded.warnings == []
    assert settings.enabled_tool_names() is None


def test_unknown_keys_survive_a_save() -> None:
    path = settings.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 1, "futureKey": {"a": 1}}), encoding="utf-8")

    settings.save({"figures": "off"})

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["futureKey"] == {"a": 1}
    assert payload["figures"] == "off"


def test_a_save_writes_the_validated_value_not_the_input() -> None:
    settings.save({"settleMs": 99999, "mcpTools": ["wos_fetch"]})
    payload = json.loads(settings.settings_path().read_text(encoding="utf-8"))
    assert payload["settleMs"] == settings.MAX_SETTLE_MS
    assert payload["mcpTools"] == ["wos_fetch"]
    assert payload["keepHistory"] is settings.DEFAULT.keep_history


def test_an_invalid_value_falls_back_with_a_warning() -> None:
    loaded = settings.parse({"figures": "magic", "settleMs": "soon", "cdpAttach": "yes"})
    assert loaded[0].figures == settings.DEFAULT.figures
    assert loaded[0].settle_ms == settings.DEFAULT.settle_ms
    assert loaded[0].cdp_attach is settings.DEFAULT.cdp_attach
    assert len(loaded[1]) == 3


def test_settle_ms_is_clamped_to_its_range() -> None:
    parsed, warnings = settings.parse({"settleMs": 10000})
    assert parsed.settle_ms == settings.MAX_SETTLE_MS
    assert any("收窄" in warning for warning in warnings)


def test_unknown_tool_names_are_dropped_with_a_warning() -> None:
    parsed, warnings = settings.parse({"mcpTools": ["wos_fetch", "teleport"]})
    assert parsed.mcp_tools == ("wos_fetch",)
    assert any("teleport" in warning for warning in warnings)


def test_an_empty_whitelist_is_honoured() -> None:
    """Switching everything off is a legitimate choice, not a request for defaults."""

    parsed, warnings = settings.parse({"mcpTools": []})
    assert parsed.mcp_tools == ()
    assert warnings == []


def test_enabled_tool_names_reads_a_saved_file() -> None:
    settings.save({"mcpTools": ["wos_fetch", "page_read"]})
    assert settings.enabled_tool_names() == frozenset({"wos_fetch", "page_read"})


def test_a_broken_file_does_not_raise() -> None:
    path = settings.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    loaded = settings.load()
    assert loaded.settings == settings.DEFAULT
    assert loaded.warnings


def test_the_tool_names_match_the_published_schema() -> None:
    schema = Path(__file__).resolve().parents[2] / "schemas" / "tools.json"
    published = tuple(
        tool["name"] for tool in json.loads(schema.read_text(encoding="utf-8"))["tools"]
    )
    assert set(settings.MCP_TOOL_NAMES) == set(published)
    assert set(settings.RECOMMENDED_TOOLS) <= set(published)


def test_a_saved_page2md_is_replaced_by_the_library_tool() -> None:
    """`page2md` 并入 `page_read` 后，老配置不能既看不到新工具又不给提示。"""

    parsed, warnings = settings.parse({"mcpTools": ["wos_fetch", "page_read", "page2md"]})

    assert "page2md" not in parsed.mcp_tools
    assert "library" in parsed.mcp_tools
    assert any("page2md" in warning for warning in warnings), warnings


def test_a_config_that_never_had_page2md_is_left_alone() -> None:
    parsed, warnings = settings.parse({"mcpTools": ["wos_fetch", "page_read"]})

    assert parsed.mcp_tools == ("wos_fetch", "page_read")
    assert warnings == []
