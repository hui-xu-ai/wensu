"""诊断 page.md 尾部到底有没有独有内容（决定 B 的截断是否安全）。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

BASE = Path("work/tools/out/map9")
TEXT = (BASE / "page.md").read_text(encoding="utf-8")
LINES = TEXT.split("\n")
SPLIT = 190  # 1-based 191 起算尾部
BODY = "\n".join(LINES[:SPLIT])
TAIL = "\n".join(LINES[SPLIT:])


def sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text)
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [p.strip() for p in parts if len(p.strip()) >= 25]


def norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", s.casefold())


BODY_KEYS = [norm(s) for s in sentences(BODY)]
unique: list[str] = []
for sent in sentences(TAIL):
    key = norm(sent)
    if key and not any(key in body_key or body_key in key for body_key in BODY_KEYS):
        unique.append(sent)

print(f"tail sentences: {len(sentences(TAIL))}, 独有: {len(unique)}")
for s in unique:
    print("  UNIQUE:", s[:110])

index = json.loads((BASE / "index.json").read_text(encoding="utf-8"))
labels = [f["label"] for f in index["figures"]]
print("\nindex figures:", labels)
for label in labels:
    head = label + "."
    in_body = any(line.strip().startswith(head) for line in LINES[:SPLIT])
    in_tail = any(line.strip().startswith(head) for line in LINES[SPLIT:])
    print(f"  {label:8} body={in_body} tail={in_tail}")
sys.stdout.flush()
