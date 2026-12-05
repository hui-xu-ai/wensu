"""Replacing the native host must survive the host being loaded.

`wensu setup` aborted with `PermissionError: [WinError 5]` on `scholar-host.exe` whenever the
browser had the host running (2026-12-05, twice in a row). The fix kills exactly the host of
that asset directory and nothing else, which is why the matching rule is a pure function here.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scholar_search.core import hostproc

HOST = Path(r"C:\Users\someone\AppData\Local\scholar-search\browser\native-host\scholar-host.exe")


def test_only_the_exact_executable_is_selected() -> None:
    """A same-named process elsewhere must never be terminated."""

    candidates = [
        (100, str(HOST)),
        (101, str(HOST).replace("\\", "/")),  # same file, forward slashes
        (102, str(HOST).upper()),  # same file, different case
        (103, r"C:\other\place\scholar-host.exe"),  # same name, different directory
        (104, None),  # unreadable path
        (105, str(HOST) + ".bak"),
    ]

    assert hostproc.to_stop(candidates, HOST) == [100, 101, 102]


def test_nothing_running_means_nothing_stopped(tmp_path: Path) -> None:
    """A missing binary short-circuits before any process enumeration."""

    assert hostproc.stop_for_install(tmp_path) == []


@pytest.mark.skipif(os.name != "nt", reason="process enumeration is Windows-only")
def test_enumeration_returns_processes_and_this_one() -> None:
    names = hostproc.process_names()

    assert any(pid == os.getpid() for pid, _name in names)
    assert hostproc.image_path(os.getpid())
