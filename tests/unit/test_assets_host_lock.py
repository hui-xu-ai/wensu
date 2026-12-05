"""Installing assets must not depend on the native host being idle.

Two real failures on 2026-12-05: `wensu setup` died on `WinError 5` while the host had its own
executable open, and after the host was killed the directory still could not be removed
(`WinError 32`) even though it was empty. The fix replaces files individually instead of
deleting the directory — which also stops a refresh from wiping the locally generated
`scholar-host.exe` / `com.scholar.search.json` / `python-path.txt`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scholar_search import assets


def _source_tree(root: Path) -> Path:
    """Build an asset root that looks like the wheel's: `<root>/native-host/...`."""

    source = root / "native-host"
    source.mkdir(parents=True)
    (source / "launcher.cs").write_text("// launcher", encoding="utf-8")
    (source / "main.py").write_text("print(1)\n", encoding="utf-8")
    (source / "keep").mkdir()
    (source / "keep" / "install.ps1").write_text("x", encoding="utf-8")
    return source


def test_sync_tree_replaces_files_and_drops_stale_ones(tmp_path: Path) -> None:
    source = _source_tree(tmp_path)
    destination = tmp_path / "target" / "native-host"
    destination.mkdir(parents=True)
    (destination / "main.py").write_text("old\n", encoding="utf-8")
    (destination / "gone.txt").write_text("stale", encoding="utf-8")
    (destination / "old-dir").mkdir()
    (destination / "old-dir" / "left.js").write_text("stale", encoding="utf-8")

    assets._sync_tree(source, destination)

    assert (destination / "main.py").read_text(encoding="utf-8") == "print(1)\n"
    assert (destination / "launcher.cs").is_file()
    assert (destination / "keep" / "install.ps1").is_file()
    assert not (destination / "gone.txt").exists()
    assert not (destination / "old-dir").exists()
    # The top directory survives: that is the part Windows kept locked.
    assert destination.is_dir()


def test_local_artefacts_are_preserved_not_wiped(tmp_path: Path) -> None:
    """The manifest and the compiled host are written by setup; refreshing must not drop them."""

    source = _source_tree(tmp_path)
    destination = tmp_path / "target" / "native-host"
    destination.mkdir(parents=True)
    (destination / "com.scholar.search.json").write_text('{"name": "x"}', encoding="utf-8")
    (destination / "python-path.txt").write_text("D:/py/python.exe", encoding="utf-8")

    assets._sync_tree(source, destination)

    assert (destination / "com.scholar.search.json").is_file()
    assert (destination / "python-path.txt").is_file()


def test_copy_assets_stops_the_host_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source_root = tmp_path / "assets"
    _source_tree(source_root)
    monkeypatch.setattr(assets, "assets_root", lambda: source_root)
    monkeypatch.setattr(assets, "ASSET_DIRS", ("native-host",))
    monkeypatch.setattr(assets.hostproc, "stop_for_install", lambda target: [4242])

    copied = assets.copy_assets(tmp_path / "target", force=True)

    assert [path.name for path in copied] == ["native-host"]
    assert "stopped pid 4242" in capsys.readouterr().out


def test_replace_tree_retries_after_a_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser relaunches the host, so every attempt has to stop it again."""

    source = _source_tree(tmp_path)
    destination = tmp_path / "target" / "native-host"
    stops: list[int] = []
    attempts = {"count": 0}
    real_sync = assets._sync_tree

    def flaky_sync(source_dir: Path, destination_dir: Path) -> None:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise PermissionError(32, "in use")
        real_sync(source_dir, destination_dir)

    monkeypatch.setattr(assets, "_sync_tree", flaky_sync)
    monkeypatch.setattr(assets.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(assets.hostproc, "stop", lambda host_exe: stops.append(1) or [])

    assets._replace_tree(source, destination, destination / "scholar-host.exe")

    assert attempts["count"] == 3
    assert len(stops) == 3  # one stop per attempt
    assert (destination / "launcher.cs").is_file()
