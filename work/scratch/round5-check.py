"""第 4 轮整改后的量化核对（map9 → map10）。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

NEW = Path("work/tools/out/map10")
OLD = Path("work/tools/out/map9")


def est(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return int(cjk / 1.6 + (len(text) - cjk) / 4)


def report(label: str, base: Path) -> None:
    page = (base / "page.md").read_text(encoding="utf-8")
    index = (base / "index.json").read_text(encoding="utf-8")
    meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
    lines = page.split("\n")
    print(f"== {label} ==")
    print(f"page.md {len(page):6d} chars {est(page):5d} tok | index.json {len(index):6d} B {est(index):5d} tok")
    print(f"  ratio {100 * est(index) / est(page):5.1f}% | meta tokens_total {meta['tokens_total']}")
    print(f"  headings: {[l[:40] for l in lines if l.startswith('## ')]}")
    print(f"  末 4 块: {[l[:50] for l in [b for b in page.split(chr(10) * 2) if b.strip()][-4:]]}")
    figures = [f["label"] for f in json.loads(index)["figures"]]
    numbers = sum(len(s["numbers"]) for s in json.loads(index)["sections"])
    print(f"  figures {len(figures)} {figures} | numbers {numbers}")


def verify(base: Path) -> None:
    page = (base / "page.md").read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", page)
    data = json.loads((base / "index.json").read_text(encoding="utf-8"))
    bad_value = [
        (s["title"][:18], n["value"]) for s in data["sections"] for n in s["numbers"] if n["value"] not in flat
    ]
    bad_ctx = [
        (s["title"][:18], n["value"])
        for s in data["sections"]
        for n in s["numbers"]
        if n["ctx"] and n["ctx"] not in flat
    ]
    bad_ks = [
        (s["title"][:18], k[:40])
        for s in data["sections"]
        for k in s["key_sentences"]
        if re.sub(r"\s+", " ", k).removesuffix(" …") not in flat
    ]
    bad_fig = [f["label"] for f in data["figures"] if re.sub(r"\s+", " ", f["caption"]) not in flat]
    print(f"== 逐字回查 {base.name} ==")
    print(f"  numbers value 未命中 {len(bad_value)} {bad_value[:5]}")
    print(f"  numbers ctx 未命中 {len(bad_ctx)} {bad_ctx[:5]}")
    print(f"  key_sentences 未命中 {len(bad_ks)} {bad_ks[:3]}")
    print(f"  figure 图注未命中 {len(bad_fig)} {bad_fig}")


report("map10（修后）", NEW)
report("map9（修前）", OLD)
verify(NEW)
sample = json.loads((NEW / "index.json").read_text(encoding="utf-8"))["sections"][9]
print("== 示例（section 10）==")
print(json.dumps({k: sample[k] for k in ("title", "tokens", "numbers", "key_sentences")}, ensure_ascii=False, indent=1)[:900])
