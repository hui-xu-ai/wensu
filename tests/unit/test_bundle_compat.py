"""The bundle is a configuration-only host: DSH supplies the MCP client.

The old exact pin was honest while the bundle shipped its own copy of
`@deepseek-ai/dsh-mcp-client`: that copy's peers are locked to one DSH build.
Shipping it again would silently bring the per-rc release treadmill back.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = json.loads((ROOT / "packages" / "dsh-wensu" / "package.json").read_text(encoding="utf-8"))
CLIENT = "@deepseek-ai/dsh-mcp-client"


def test_the_host_supplies_the_mcp_client_not_the_bundle() -> None:
    for field in ("dependencies", "optionalDependencies", "peerDependencies"):
        declared = BUNDLE.get(field, {})
        assert CLIENT not in declared, f"{field} would bind or pin a private MCP client copy"
        assert not any(name.startswith("@deepseek-ai/dsh") for name in declared), (
            f"{field} must not carry DSH core packages"
        )


def test_the_supported_host_line_is_a_semver_range_covering_rc4_and_rc2() -> None:
    engine = BUNDLE["engines"]["dsh"]

    assert engine == "^0.3.0-rc.4 || ^0.4.0-rc.2", (
        "this release is verified against DSH 0.3.0-rc.4 and 0.4.0-rc.2; the two carets "
        "keep the verified prerelease lines without admitting 0.5 or another major line"
    )


def test_the_patch_still_inserts_one_wensu_mcp_row_with_the_same_identity() -> None:
    patch = (ROOT / "packages" / "dsh-wensu" / "cordis.patch.yml").read_text(encoding="utf-8")

    assert "name: '@deepseek-ai/dsh-mcp-client'" in patch
    assert "id: mcp-scholar-search" in patch
    assert "serverName: wensu" in patch
    assert "transport: stdio" in patch
    assert "toolCallTimeoutMs: 180000" in patch
