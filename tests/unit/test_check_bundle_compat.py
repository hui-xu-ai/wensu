"""Range evaluation in the local compatibility checker.

DSH evaluates `engines.dsh` as a semver range with prereleases participating:
`0.3.0-rc.5` and `0.3.1` are in `^0.3.0-rc.4`, `0.4.0-rc.1` is not. The checker
used to compare two strings for equality, which rejects every compatible patch.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts" / "check-bundle-compat.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_bundle_compat", CHECKER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("runtime", "expected"),
    [
        ("0.3.0-rc.4", True),
        ("0.3.0-rc.5", True),
        ("0.3.0-rc.9", True),
        ("0.3.0", True),
        ("0.3.1", True),
        ("0.3.99", True),
        ("0.3.0-rc.3", False),
        ("0.3.0-rc.2", False),
        ("0.3.0-alpha.1", False),
        ("0.4.0-rc.1", False),
        ("0.4.0", False),
        ("0.2.9", False),
        ("1.0.0", False),
        ("garbage", False),
    ],
)
def test_caret_range_on_the_prerelease_line(runtime: str, expected: bool) -> None:
    assert _module().satisfies(runtime, "^0.3.0-rc.4") is expected


def test_prerelease_precedence_follows_semver() -> None:
    checker = _module()
    assert checker.satisfies("1.2.3-alpha", ">=1.2.3-alpha <1.2.3")
    assert checker.satisfies("1.2.3-alpha.2", ">1.2.3-alpha.1")
    assert not checker.satisfies("1.2.3-alpha.1", ">1.2.3-alpha.1")
    assert not checker.satisfies("1.2.3-1", ">1.2.3-alpha")
    assert checker.satisfies("1.2.3", "^1.2.3")
    assert not checker.satisfies("2.0.0-alpha", "^1.2.3")
    # ~1.5.0 is >=1.5.0 <1.6.0, so 1.5.9 is in and 1.6.0 is not.
    assert checker.satisfies("1.5.9", "~1.5.0")
    assert checker.satisfies("1.9.9", "^1.5.0")
    assert not checker.satisfies("1.6.0", "~1.5.0")


def test_exact_legacy_market_entries_still_compare() -> None:
    checker = _module()
    assert checker.satisfies("0.3.0-rc.3", "0.3.0-rc.3")
    assert not checker.satisfies("0.3.0-rc.4", "0.3.0-rc.3")
    assert not checker.satisfies("0.3.0-rc.4", "")
    assert not checker.satisfies("0.3.0-rc.4", "not a range")
    assert checker.satisfies("0.3.0-rc.4", "^0.3.0-rc.4 || >=0.4.0")


def test_local_probe_accepts_rc4_and_rc2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checker = _module()
    for version in ("0.3.0-rc.4", "0.4.0-rc.2"):
        monkeypatch.setattr(sys, "argv", [str(CHECKER), "--dsh-version", version])
        exit_code = checker.main()
        output = capsys.readouterr().out
        assert exit_code == 0, output
        assert "provided by DSH runtime" in output
        assert "^0.3.0-rc.4 || ^0.4.0-rc.2" in output
        assert "verdict: OK" in output


def test_local_probe_rejects_an_older_or_future_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checker = _module()
    for version in ("0.3.0-rc.3", "0.4.0-rc.1", "0.5.0-rc.1"):
        monkeypatch.setattr(sys, "argv", [str(CHECKER), "--dsh-version", version])
        assert checker.main() == 1, version
        assert "verdict: MISMATCH" in capsys.readouterr().out


def test_market_history_does_not_call_private_client_releases_host_provided(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    checker = _module()
    checker.MARKET = tmp_path / "market.json"
    checker.MARKET.write_text(
        json.dumps(
            {
                "plugins": [
                    {
                        "versions": [
                            {"version": "0.12.54", "engines": {"dsh": ">=0.2.2-rc.1 <0.3.0"}},
                            {"version": "0.4.5", "engines": {"dsh": ">=0.3.0-rc.1 <0.4.0"}},
                            {"version": "0.20.5", "engines": {"dsh": "0.3.0-rc.3"}},
                        ]
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", [str(CHECKER), "--dsh-version", "0.3.0-rc.4"])
    assert checker.main() == 0
    output = capsys.readouterr().out
    summary = output.split("published with a host-provided client for DSH", 1)[1]
    assert "none yet" in summary
    assert "0.12.54" not in summary and "0.4.5" not in summary and "0.20.5" not in summary


def test_a_host_provided_market_range_would_match(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    checker = _module()
    assert checker._released_after("0.20.6")
    assert checker._released_after("0.21.0")
    assert not checker._released_after("0.20.5")
    assert not checker._released_after("garbage")
    assert checker.satisfies("0.3.0-rc.5", "^0.3.0-rc.4")
    checker.MARKET = tmp_path / "market.json"
    checker.MARKET.write_text(
        json.dumps(
            {
                "plugins": [
                    {
                        "versions": [
                            {"version": "0.20.6", "engines": {"dsh": "^0.3.0-rc.4"}},
                            {"version": "0.12.54", "engines": {"dsh": ">=0.2.2-rc.1 <0.3.0"}},
                        ]
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", [str(CHECKER), "--dsh-version", "0.3.0-rc.4"])
    assert checker.main() == 0
    summary = capsys.readouterr().out.split("published with a host-provided client for DSH", 1)[1]
    assert "0.20.6" in summary
    assert "0.12.54" not in summary
