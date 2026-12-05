"""The local page must be discoverable, not a secret.

An agent-only product hid it: nothing in the tool descriptions, the bundled skills or the
CLI output mentioned `wensu ui`, so neither a user upgrading nor the agent driving it could
learn the page exists (asked 2026-12-05). These tests pin the three surfaces that fix it.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_bundled_skill_tells_the_agent_about_the_page() -> None:
    skill = ROOT / "skills" / "wensu-ui" / "SKILL.md"

    assert skill.is_file(), "skills/wensu-ui/SKILL.md is missing"
    text = skill.read_text(encoding="utf-8")
    assert "wensu ui" in text
    assert "19872" in text
    assert "name: wensu-ui" in text


def test_the_status_tool_description_mentions_the_page() -> None:
    """Read the source: `build_server` needs a live service, the text does not."""

    source = (ROOT / "src" / "scholar_search" / "server.py").read_text(encoding="utf-8")
    status_doc = source.split("def status(", 1)[1][:2000]
    assert "wensu ui" in status_doc
    assert "19872" in status_doc


def test_the_cli_status_command_prints_the_page_address() -> None:
    source = (ROOT / "src" / "scholar_search" / "cli.py").read_text(encoding="utf-8")
    status_branch = source.split('if args.command == "status":', 1)[1][:1200]
    assert "wensu ui" in status_branch
    assert "19872" in status_branch
