"""MCP stdio 冒烟：起一个真的 `wensu serve --transport stdio`，问它的工具清单。

为什么要有这一条：单测里 `list_tools()` 走的是同一份代码，但它证明不了**装起来之后**
守着 stdio 的那个进程会报什么。工具面这一版动过（`page2md` 下线、`library` 上线），
所以用真进程问一次，比在测试里断言一个常量更接近用户看到的东西。

用法：
    python tools/mcp-smoke.py            # 用仓库源码（PYTHONPATH=src）
    python tools/mcp-smoke.py --exe X    # 指定解释器/入口

不访问任何站点，不消耗额度：只做 initialize / tools/list 两次 JSON-RPC。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    python = sys.executable
    if "--exe" in argv:
        python = argv[argv.index("--exe") + 1]
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    environment.pop("SCHOLAR_SEARCH_HOME", None)

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "wensu-smoke", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    stdin = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in requests)

    completed = subprocess.run(
        [python, "-m", "scholar_search.cli", "serve", "--transport", "stdio"],
        input=stdin.encode("utf-8"),
        capture_output=True,
        timeout=120,
        cwd=str(ROOT),
        env=environment,
    )
    names: list[str] = []
    version = ""
    for line in completed.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if payload.get("id") == 1:
            version = str(
                (payload.get("result") or {}).get("serverInfo", {}).get("version") or ""
            )
        if payload.get("id") == 2:
            names = [tool["name"] for tool in (payload.get("result") or {}).get("tools", [])]

    if not names:
        print(completed.stderr.decode("utf-8", "replace")[-2000:], file=sys.stderr)
        print("no tools/list answer — the server did not start", file=sys.stderr)
        return 1
    print(f"server version : {version}")
    print(f"tools ({len(names)})    : " + ", ".join(sorted(names)))
    expected = {"wos_fetch", "records_select", "page_read", "library"}
    missing = expected - set(names)
    if missing:
        print(f"MISSING: {', '.join(sorted(missing))}", file=sys.stderr)
        return 1
    if "page2md" in names:
        print(
            "page2md is still exposed — ADR 0045 / §12.4 say it belongs to page_read",
            file=sys.stderr,
        )
        return 1
    print("verdict: ok — page2md retired, library present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
