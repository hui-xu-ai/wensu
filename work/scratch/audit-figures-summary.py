"""Summarise the audit rows: per publisher, per capture, where the figures went."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROWS = Path(r"D:\Python\DeepSeek\DateWork\.tmp\figure-audit\rows.json")
if not ROWS.is_file():
    ROWS = Path(r"D:\Python\DeepSeek\DateWork\.tmp\figure-audit\rows.json")
rows = json.loads(ROWS.read_text(encoding="utf-8"))

by_publisher: dict[str, list[dict[str, object]]] = defaultdict(list)
for row in rows:
    if "error" in row:
        print(f"ERROR {row['id']}: {row['error']}")
        continue
    by_publisher[str(row["publisher"])].append(row)

print(f"{'publisher':16s} {'caps':>4s} {'declared':>8s} {'lines':>6s} {'labelled':>8s} {'local':>6s} {'remote':>7s} {'local%':>7s}")
totals = {"caps": 0, "declared": 0, "lines": 0, "labelled": 0, "local": 0, "remote": 0}
for publisher, items in sorted(by_publisher.items(), key=lambda pair: -len(pair[1])):
    declared = sum(int(item["declared"]) for item in items)
    lines = sum(int(item["extracted"]) for item in items)
    labelled = sum(int(item["labelled"]) for item in items)
    local = sum(int(item["local"]) for item in items)
    remote = sum(int(item["remote"]) for item in items)
    rate = f"{100 * local / lines:.0f}%" if lines else "-"
    print(f"{publisher:16s} {len(items):4d} {declared:8d} {lines:6d} {labelled:8d} {local:6d} {remote:7d} {rate:>7s}")
    totals["caps"] += len(items)
    totals["declared"] += declared
    totals["lines"] += lines
    totals["labelled"] += labelled
    totals["local"] += local
    totals["remote"] += remote

print(
    f"{'TOTAL':16s} {totals['caps']:4d} {totals['declared']:8d} {totals['lines']:6d} "
    f"{totals['labelled']:8d} {totals['local']:6d} {totals['remote']:7d} "
    f"{100 * totals['local'] / totals['lines']:.0f}%"
)

print("\nworst: declared figures that produced no usable line, or every line still remote")
for row in sorted(
    (row for items in by_publisher.values() for row in items),
    key=lambda row: int(row["local"]) - int(row["declared"]),
):
    declared, lines, local = int(row["declared"]), int(row["extracted"]), int(row["local"])
    if declared and local >= declared:
        continue
    print(
        f"  {str(row['publisher'])[:14]:14s} declared={declared:<3d} lines={lines:<3d} "
        f"local={local:<3d} remote={row['remote']:<3d} lazy={row['lazy']:<3d} {str(row['id'])[:40]}"
    )
    if local == 0 and lines == 0:
        print("      -> nothing extracted at all")
