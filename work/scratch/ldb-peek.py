"""Peek at Chromium's Session Storage LevelDB for the extension's work-tab id.

The DB is a LevelDB whose blocks may be snappy-compressed, so this searches for the plain
key bytes and dumps the neighbourhood; if nothing is found it says so rather than guessing.
"""
import re
import sys
from pathlib import Path

root = Path(sys.argv[1] if len(sys.argv) > 1 else r"E:\LiteratureEdgeProfile\Default\Session Storage")
needles = [b"wensuWorkTabId", b"wensuDisposableTabs", b"wensu"]

for path in sorted(root.glob("*")):
    if not path.is_file():
        continue
    raw = path.read_bytes()
    for needle in needles:
        start = 0
        hits = 0
        while hits < 4:
            idx = raw.find(needle, start)
            if idx < 0:
                break
            window = raw[idx - 8 : idx + 48]
            printable = re.sub(rb"[^\x20-\x7e]", b".", window).decode("ascii")
            print(f"{path.name} @{idx} {needle.decode()}: {printable}")
            start = idx + 1
            hits += 1
print("done")
