"""验收前置探针：0 额度，确认工具面与版本，不改任何状态。"""

from __future__ import annotations

import asyncio
import json
import sys

sys.path.insert(0, r"D:\Python\DeepSeek\DateWork\scholar-search\src")

from scholar_search.bootstrap import build_service
from scholar_search.server import build_server

EXPECTED = {
    "wos_fetch",
    "cnki_fetch",
    "cnki_detail",
    "records_select",
    "page_read",
    "page2md",
    "export",
    "status",
    "snapshot",
    "warm_up",
    "navigation_status",
}
RETIRED = {"search", "detail", "detail_many"}


async def main() -> None:
    server = build_server(build_service())
    listed = await server.list_tools()
    names = {tool.name for tool in listed}
    print("工具数:", len(names))
    print("缺失:", sorted(EXPECTED - names) or "无")
    print("多余:", sorted(names - EXPECTED) or "无")
    print("已退役工具仍在:", sorted(RETIRED & names) or "无")
    for retired in sorted(RETIRED):
        try:
            await server.call_tool(retired, {"query": "x"})
        except Exception as error:  # noqa: BLE001 - 只观察错误类型
            print(f"  {retired}: {type(error).__name__}")
        else:
            print(f"  {retired}: !! 仍可调用")
    # 工具可在设置页被关掉（mcpTools），关掉不等于缺失：如实区分。
    for name in ("status",):
        try:
            answer = await server.call_tool(name, {})
        except ValueError as error:
            print(f"  {name}: 被设置关闭 -> {error}")
        else:
            payload = getattr(answer, "structuredContent", None) or {}
            print(
                f"  {name}:",
                json.dumps(
                    {k: payload.get(k) for k in ("version", "verdict", "quota")},
                    ensure_ascii=False,
                )[:240],
            )


if __name__ == "__main__":
    asyncio.run(main())
