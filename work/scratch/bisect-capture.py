"""Bisect the MHTML-capture failure across the three uncommitted extension changes.

Baseline is the *published* worker (capture verified working). Each variant adds one change; after
each deploy the browser is restarted and `goto` + `snapshot` is run through the bridge. The first
variant that fails names the culprit.

Runs against the isolated home (`wensu-test-home`), so the real ledger is untouched.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(r"D:\Python\DeepSeek\DateWork\scholar-search")
PUBLISHED = Path(r"D:\Python\Python314\Lib\site-packages\scholar_search\assets\extension")
EXT = Path(os.environ["LOCALAPPDATA"]) / "scholar-search" / "browser" / "extension"
HOME = Path(r"D:\Python\DeepSeek\DateWork\wensu-test-home")
REAL = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
URL = "https://www.mdpi.com/1424-8220/26/4/1303"
PROFILE = "E:\\LiteratureEdgeProfile"


def kill_browser() -> None:
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -match 'LiteratureEdgeProfile' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["pwsh", "-NoProfile", "-Command", script], capture_output=True, text=True)
    time.sleep(10)


def start_browser() -> None:
    subprocess.run(["wensu", "browser", "start"], capture_output=True, text=True)
    time.sleep(28)


def deploy(worker: str, text: str) -> None:
    (EXT / worker).write_text(text, encoding="utf-8")
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    manifest["background"]["service_worker"] = worker
    (EXT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def probe() -> tuple[bool, str]:
    for item in (REAL / "host").glob("*.json"):
        shutil.copy2(item, HOME / "host" / item.name)
    sys.path.insert(0, str(REPO / "src"))
    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.core.contracts import Action

    adapter = BridgeAdapter()
    adapter.domains = ("www.mdpi.com", "mdpi.com")
    try:
        goto = adapter.execute(Action("goto", {"url": URL}), timeout_ms=30_000)
        if not goto.ok:
            return False, f"goto: {goto.error}"
        snap = adapter.execute(Action("snapshot", {"tab": "work"}), timeout_ms=25_000)
        return bool(snap.ok), str(snap.error or "")
    finally:
        adapter.close()


def inject(lines: list[str], anchor: str, extra: list[str], after: bool = True) -> list[str]:
    for index, line in enumerate(lines):
        if anchor in line:
            at = index + 1 if after else index
            return lines[:at] + extra + lines[at:]
    raise SystemExit(f"anchor not found: {anchor}")


def main() -> int:
    base = (PUBLISHED / "background-0.14.15.js").read_text(encoding="utf-8").splitlines(keepends=True)

    cache = [
        '  await chrome.debugger.sendCommand({ tabId }, "Network.setCacheDisabled", {\n',
        "    cacheDisabled: true,\n",
        "  }).catch(() => null);\n",
    ]
    v1 = inject(base, "maxResourceBufferSize:", cache)
    v1 = [
        line
        .replace('chrome.windows.update(tab.windowId, { state: "normal" })',
                 'chrome.windows.update(tab.windowId, { state: "normal", focused: false })')
        for line in v1
    ]

    variants = [
        ("background-b1.js", "① 缓存禁用 + 窗口不聚焦", v1),
    ]
    for worker, label, lines in variants:
        deploy(worker, "".join(lines))
        kill_browser()
        start_browser()
        ok, error = probe()
        print(f"{label}: capture={'OK' if ok else 'FAIL'} {error[:120]}", flush=True)
        if not ok:
            print(f"→ 故障来自：{label}", flush=True)
            return 1
    print("→ 这三处都不是故障源（基线本身也可能已恢复）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
