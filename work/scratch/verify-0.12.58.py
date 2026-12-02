"""0.12.58 真实链路验证：用**已安装的官方包**（不是仓库源码）跑一次 page_read，
再把产出的 MHTML 交给仓库里的 tools/page2md.py 转一次，检查尾部与 numbers。

跑法（工作区根目录）：
    $env:SCHOLAR_SEARCH_HOME = "D:\\Python\\DeepSeek\\DateWork\\wensu-test-home"
    <官方 venv>\\python.exe work\\scratch\\verify-0.12.58.py <doi>
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path(os.environ.get("SCHOLAR_SEARCH_HOME", r"D:\Python\DeepSeek\DateWork\wensu-test-home"))
REAL = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
REPO = Path(r"D:\Python\DeepSeek\DateWork\scholar-search")
OUT = REPO / "work" / "tools" / "out" / "live-0132"


def borrow_bridge() -> None:
    """别人重启宿主后端点会变：把实时桥接文件拷进隔离家目录（HANDOFF 的已知坑）。"""
    (HOME / "host" / "hosts").mkdir(parents=True, exist_ok=True)
    copied = []
    for source in list((REAL / "host").glob("bridge*.json")) + list(
        (REAL / "host" / "hosts").glob("bridge*.json")
    ):
        shutil.copy2(source, HOME / "host" / "hosts" / source.name)
        copied.append(source.name)
    for name in ("browser.json",):
        candidate = REAL / name
        if candidate.is_file():
            shutil.copy2(candidate, HOME / name)
            copied.append(name)
    print("borrowed:", copied)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    doi = sys.argv[1] if len(sys.argv) > 1 else "10.1016/j.cej.2023.145123"

    import scholar_search

    print(f"包版本 {scholar_search.__version__} @ {scholar_search.__file__}")
    borrow_bridge()

    from scholar_search.bootstrap import build_service

    service = build_service()
    print("status:", json.dumps(service.status(brief=True), ensure_ascii=False))

    result = service.read_page(doi=doi)
    print("page_read:", json.dumps(result, ensure_ascii=False)[:600])
    if not result.get("ok", True) and not result.get("path"):
        print("没有落盘路径，停止")
        return 1

    mhtml = Path(str(result.get("mhtml_path") or ""))
    print("mhtml:", mhtml, "存在" if mhtml.is_file() else "缺失")
    if not mhtml.is_file():
        return 1

    subprocess.run(
        [
            str(REPO / "work" / "tools" / ".venv" / "Scripts" / "python.exe"),
            str(REPO / "tools" / "page2md.py"),
            "--in",
            str(mhtml),
            "--out",
            str(OUT),
        ],
        check=True,
    )

    page = (OUT / "page.md").read_text(encoding="utf-8")
    index = json.loads((OUT / "index.json").read_text(encoding="utf-8"))
    headings = [line for line in page.split("\n") if line.startswith("## ")]
    numbers = [n for section in index["sections"] for n in section["numbers"]]
    with_ctx = [n for n in numbers if n["ctx"]]
    print("\n== 检查 ==")
    print("page.md 字符数:", len(page))
    print("小节标题:", headings)
    print(
        "numbers:",
        len(numbers),
        "| 带 ctx:",
        len(with_ctx),
        "| 例:",
        json.dumps(numbers[:2], ensure_ascii=False)[:200],
    )
    print("字段:", sorted(index["sections"][0].keys()))
    print("全文 tokens:", index["total_tokens"], "| 地图 bytes:", len(json.dumps(index, ensure_ascii=False)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
