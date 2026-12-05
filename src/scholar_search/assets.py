"""Browser-side assets shipped inside the distribution.

The wheel and sdist carry the native host sources, the extension and the JSON
schemas so a user who only installed the package can still complete the
documented setup. ``wensu assets --target DIR`` copies them out: a destination that
already matches the source is left alone, one that differs is replaced. That is the
upgrade path — the browser loads the copy, not the wheel's files, so a copy left
behind by an earlier version keeps the extension on that version.
"""

from __future__ import annotations

import contextlib
import hashlib
import shutil
import time
from importlib.resources import files
from pathlib import Path

from .core import hostproc

ASSET_DIRS = ("native-host", "extension", "schemas")

# Files that exist only in a working checkout: `install.ps1` writes them for the
# machine it runs on, and the repository ignores them. Copying them into a runtime
# directory would carry one machine's paths to another — an acceptance run found
# `browser/native-host/python-path.txt` pointing at the developer's `.venv`.
LOCAL_ARTEFACTS = (
    "python-path.txt",
    "scholar-host.exe",
    "com.scholar.search.json",
    "run-host.cmd",
)


def skills_root() -> Path | None:
    """Where the SKILL.md files live, or None when this install has none.

    Kept separate from the browser assets: those are copied into the tool's own
    runtime directory, while skills belong wherever the agent looks for them.
    """

    packaged = Path(str(files("scholar_search"))) / "assets" / "skills"
    if packaged.is_dir():
        return packaged
    checkout = Path(__file__).resolve().parent.parent.parent / "skills"
    if checkout.is_dir():
        return checkout
    return None


def install_skills(target: Path, *, force: bool = False) -> list[Path]:
    """Copy the bundled skills into a skill directory.

    Each skill is its own directory containing `SKILL.md`, which is the layout the
    harness expects. An existing directory is left alone unless `force` is set: a
    user who edited a skill should not lose that because a later `setup` ran.
    """

    root = skills_root()
    if root is None:
        return []
    target.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for skill in sorted(root.iterdir()):
        if not skill.is_dir() or not (skill / "SKILL.md").is_file():
            continue
        destination = target / skill.name
        if destination.exists():
            if not force:
                continue
            shutil.rmtree(destination)
        shutil.copytree(skill, destination)
        copied.append(destination)
    return copied


def stale_skills(target: Path) -> list[Path]:
    """Installed skills whose files differ from the bundled copy.

    Not an error: a user who edited a skill should keep it. But it has to be
    reportable — three copies of these files exist on a working machine, and during
    one acceptance run eight of twelve disagreed while every command printed success.
    """

    root = skills_root()
    if root is None or not target.is_dir():
        return []
    stale: list[Path] = []
    for skill in sorted(root.iterdir()):
        if not skill.is_dir() or not (skill / "SKILL.md").is_file():
            continue
        destination = target / skill.name
        if destination.exists() and not _same_tree(skill, destination):
            stale.append(destination)
    return stale


def assets_root() -> Path:
    """Where the browser assets live: the wheel's package data, or the repo."""

    packaged = Path(str(files("scholar_search"))) / "assets"
    if packaged.is_dir():
        return packaged
    # Source checkout: the assets sit at the repository root.
    checkout = Path(__file__).resolve().parent.parent.parent
    if (checkout / "native-host").is_dir() and (checkout / "extension").is_dir():
        return checkout
    return packaged


def _fingerprint(root: Path) -> dict[str, str]:
    """Relative path → content digest, for every file under ``root``.

    ``LOCAL_ARTEFACTS`` are left out on both sides: they describe the machine, not the
    build, so their presence or absence must not make two otherwise identical trees
    look different.
    """

    prints: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name not in LOCAL_ARTEFACTS:
            relative = path.relative_to(root).as_posix()
            prints[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return prints


def _drop_local_artefacts(directory: Path) -> None:
    """Remove records a previous run left behind (see ``LOCAL_ARTEFACTS``)."""

    for name in LOCAL_ARTEFACTS:
        with contextlib.suppress(OSError):
            (directory / name).unlink()


def _sync_tree(source: Path, destination: Path) -> None:
    """Copy `source` over `destination` file by file, never removing the top directory.

    Deleting `native-host/` outright is what failed: after the host was killed the directory
    could not be removed (`WinError 32`) even though it was already empty, because a handle
    outlived the process. Files are replaced individually instead, and only entries that the
    source does not have are cleaned up.
    """

    destination.mkdir(parents=True, exist_ok=True)
    # The locally generated files are kept: `setup` writes the native-messaging manifest and
    # the compiled host, and wiping them here is how a refresh used to leave the extension
    # with nothing to connect to.
    wanted: set[str] = set(LOCAL_ARTEFACTS)
    for path in source.rglob("*"):
        if any(part in LOCAL_ARTEFACTS for part in path.relative_to(source).parts):
            continue
        relative = path.relative_to(source)
        wanted.add(relative.as_posix())
        if path.is_dir():
            (destination / relative).mkdir(parents=True, exist_ok=True)
            continue
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination / relative)
    for entry in sorted(destination.rglob("*"), reverse=True):
        relative_name = entry.relative_to(destination).as_posix()
        if relative_name in wanted:
            continue
        with contextlib.suppress(OSError):
            entry.rmdir() if entry.is_dir() else entry.unlink()


def _replace_tree(source: Path, destination: Path, host_exe: Path) -> None:
    """Install `source` at `destination`, stopping the host again if it came back.

    The browser relaunches the native host as soon as it notices the port closed, so a single
    kill is not enough: each attempt stops it again before retrying. The error that finally
    escapes names the path, which is what a user needs to act on.
    """

    last: OSError | None = None
    for attempt in range(8):
        hostproc.stop(host_exe)
        try:
            _sync_tree(source, destination)
            return
        except PermissionError as error:
            last = error
            time.sleep(0.4 * (attempt + 1))
    assert last is not None
    raise last


def _same_tree(source: Path, destination: Path) -> bool:
    return _fingerprint(source) == _fingerprint(destination)


def copy_assets(target: Path, *, force: bool = False) -> list[Path]:
    """Copy the bundled browser assets into ``target``; return what was written.

    A destination that already matches the source is left alone and not reported, so
    re-running `setup` is idempotent. A destination that **differs** is replaced
    without being asked: the browser loads this copy, not the wheel's, so an upgrade
    that skipped it left the extension a version behind while `setup` still reported
    success (0.12.56 acceptance run: copy at 0.12.53, exit code 0, no warning).

    ``force`` replaces a destination even when it is identical — for the case where
    the files are suspect rather than out of date.
    """

    root = assets_root()
    if not root.is_dir():
        raise FileNotFoundError(
            "this installation has no bundled assets; use a release wheel or the source tree"
        )
    target.mkdir(parents=True, exist_ok=True)
    # The native host holds its own executable open while the browser is connected; without
    # this the copy below dies on WinError 5 half way through an upgrade (measured twice on
    # 2026-12-05). Stopping it is safe: the browser restarts it on the next extension call.
    stopped = hostproc.stop_for_install(target)
    if stopped:
        print(
            "native host: stopped pid "
            + ", ".join(str(pid) for pid in stopped)
            + " (it was holding scholar-host.exe); the browser restarts it on demand"
        )
    copied: list[Path] = []
    for name in ASSET_DIRS:
        source = root / name
        if not source.is_dir():
            continue
        destination = target / name
        if destination.exists() and not force and _same_tree(source, destination):
            _drop_local_artefacts(destination)
            continue
        _replace_tree(source, destination, target / "native-host" / "scholar-host.exe")
        copied.append(destination)
    return copied
