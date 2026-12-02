"""Extract tab URLs from the newest Edge session file (SNSS is binary, URLs are plain text).

Prints every distinct http(s)/about:blank string found in the newest session file, in
first-seen order, so a growing list of stale pages is visible as evidence that tabs were
created and left behind.
"""
import re
import sys
from pathlib import Path

profile = Path(sys.argv[1] if len(sys.argv) > 1 else r"E:\LiteratureEdgeProfile")
sessions = sorted(
    (profile / "Default" / "Sessions").glob("*"),
    key=lambda p: p.stat().st_mtime,
    reverse=True,
)
if not sessions:
    print("no session files")
    raise SystemExit(0)

newest = sessions[0]
raw = newest.read_bytes()
print(f"file={newest.name} bytes={len(raw)} mtime_source={newest.stat().st_mtime}")

for enc, label in (("utf-16-le", "utf16"), ("latin-1", "ascii")):
    try:
        text = raw.decode(enc, "ignore")
    except LookupError:
        continue
    found = re.findall(r"https?://[^\x00-\x1f\"'<>\\ ]{8,200}|about:blank", text)
    uniq = []
    for item in found:
        if item not in uniq:
            uniq.append(item)
    print(f"\n== {label}: {len(found)} hits, {len(uniq)} distinct ==")
    for item in uniq[:40]:
        print("  " + item)
