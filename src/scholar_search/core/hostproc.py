"""Stop the native-messaging host before replacing it, and only by PID.

`wensu setup` replaces `browser/native-host/`, but the host binary is *in use* while the
browser is connected: the copy fails with `PermissionError: [WinError 5]` on
`scholar-host.exe` and setup aborts half way (measured 2026-12-05, twice). Killing by image
name alone is not acceptable here — several unrelated processes may share a name — so this
module enumerates processes, keeps only those whose **full executable path** equals this
asset directory's host, and terminates exactly those PIDs.

The host is a leaf process the browser starts on demand: once it exits, the extension's port
closes and the browser starts a fresh copy the next time the extension calls `connectNative`.
Nothing needs restarting from here — that is what makes "stop it, copy, forget" safe.
"""

from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path
from typing import Any

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_PATH_W = 32768


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _win32() -> Any:
    """The ctypes windll, or None off Windows (so the module imports anywhere)."""

    if os.name != "nt":
        return None
    # windll 只存在于 Windows：用 getattr 取，Linux 上 mypy 与 import 都不会报错。
    return getattr(ctypes, "windll", None)


def image_path(pid: int) -> str | None:
    """Full executable path for `pid`, or None when it is gone or unreadable."""

    windll = _win32()
    if windll is None:
        return None
    kernel32 = windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = ctypes.c_ulong(MAX_PATH_W)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value or None
    finally:
        kernel32.CloseHandle(handle)


def process_names() -> list[tuple[int, str]]:
    """(pid, image name) for every process; empty off Windows."""

    windll = _win32()
    if windll is None:
        return []
    kernel32 = windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == -1:
        return []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    found: list[tuple[int, str]] = []
    try:
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return []
        while True:
            found.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def to_stop(candidates: list[tuple[int, str | None]], host_exe: Path) -> list[int]:
    """Which candidates are *this* host binary. Pure, so the rule can be tested."""

    wanted = str(host_exe).replace("/", "\\").lower()
    chosen: list[int] = []
    for pid, path in candidates:
        if path and path.replace("/", "\\").lower() == wanted:
            chosen.append(pid)
    return chosen


def host_pids(host_exe: Path) -> list[int]:
    """PIDs currently running `host_exe` (empty when it is not running)."""

    if _win32() is None or not host_exe.is_file():
        return []
    name = host_exe.name.lower()
    candidates = [
        (pid, image_path(pid))
        for pid, image in process_names()
        if image.lower() == name and pid > 4
    ]
    return to_stop(candidates, host_exe)


def stop(host_exe: Path, timeout: float = 10.0) -> list[int]:
    """Terminate the running host(s) for `host_exe`; return the PIDs that were stopped."""

    windll = _win32()
    pids = host_pids(host_exe)
    if not pids or windll is None:
        return []
    kernel32 = windll.kernel32
    stopped: list[int] = []
    for pid in pids:
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            continue
        try:
            if kernel32.TerminateProcess(handle, 0):
                stopped.append(pid)
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not set(stopped) & set(host_pids(host_exe)):
            break
        time.sleep(0.2)
    return stopped


def stop_for_install(target: Path) -> list[int]:
    """The hook the asset installer calls: free this target's host binary, if running."""

    return stop(target / "native-host" / "scholar-host.exe")
