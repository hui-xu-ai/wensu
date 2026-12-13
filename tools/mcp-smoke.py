"""MCP stdio 冒烟：起一个真的 `wensu serve --transport stdio`，问它的工具清单。

为什么要有这一条：单测里 `list_tools()` 走的是同一份代码，但它证明不了**装起来之后**
守着 stdio 的那个进程会报什么。工具面这一版动过（`page2md` 下线、`library` 上线），
所以用真进程问一次，比在测试里断言一个常量更接近用户看到的东西。

用法：
    python tools/mcp-smoke.py            # 用仓库源码（PYTHONPATH=src）
    python tools/mcp-smoke.py --exe X    # 指定解释器/入口
    python tools/mcp-smoke.py --call page_read --args '{"doi":"10.3390/s26041303"}'

不带参数时只做 initialize / tools/list，**不访问站点、不消耗额度**；带 `--call` 才真的调一次工具，
那是使用者自己要求的动作（会按工具本身的规则花额度）。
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
    call_name = argv[argv.index("--call") + 1] if "--call" in argv else ""
    call_args = json.loads(argv[argv.index("--args") + 1]) if "--args" in argv else {}
    if call_name:
        requests.append(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": call_name, "arguments": call_args},
            }
        )
    stdin = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in requests)
    # stdin stays open until the answers are in: a stdio MCP server exits on EOF of stdin, so
    # feeding everything through `communicate()` closed the pipe while the tool call was still
    # running and the answer never arrived (measured 2026-12-13).
    process = subprocess.Popen(
        [python, "-m", "scholar_search.cli", "serve", "--transport", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=environment,
    )
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(stdin.encode("utf-8"))
    process.stdin.flush()
    wanted = {1, 2, 3} if call_name else {1, 2}
    answers: list[dict[str, object]] = []
    for raw in process.stdout:
        text = raw.decode("utf-8", "replace").strip()
        if not text.startswith("{"):
            continue
        try:
            payload = json.loads(text)
        except ValueError:
            continue
        answers.append(payload)
        if isinstance(payload.get("id"), int) and payload["id"] in wanted:
            wanted.discard(int(payload["id"]))
            if not wanted:
                break
    process.stdin.close()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
    stderr_text = (process.stderr.read() if process.stderr is not None else b"").decode(
        "utf-8", "replace"
    )
    names: list[str] = []
    version = ""
    for payload in answers:
        if payload.get("id") == 1:
            version = str(
                (payload.get("result") or {}).get("serverInfo", {}).get("version") or ""
            )
        if payload.get("id") == 2:
            names = [tool["name"] for tool in (payload.get("result") or {}).get("tools", [])]
        if payload.get("id") == 3:
            return _print_call(payload)

    if not names:
        print(stderr_text[-2000:], file=sys.stderr)
        print("no tools/list answer — the server did not start", file=sys.stderr)
        return 1
    if call_name:
        # The tool call was asked for but never answered: the server said something on stderr.
        print(stderr_text[-2000:], file=sys.stderr)
        print(f"no answer for tools/call {call_name!r}", file=sys.stderr)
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


def _print_call(payload: dict) -> int:
    """One tool call's answer, verbatim: this is a probe, not a formatter."""

    result = payload.get("result") or {}
    if payload.get("error"):
        print(json.dumps(payload["error"], ensure_ascii=False, indent=1), file=sys.stderr)
        return 1
    content = result.get("content") or []
    for item in content:
        if item.get("type") == "text":
            print(item.get("text"))
    if not content:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if not result.get("isError") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
