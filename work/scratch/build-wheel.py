"""Build the wheel with the repo's own backend, then prove the converter is inside it.

`release-check`'s assets/artifacts gates abort in this sandbox (hatch trips over an ACL on
`D:\\uv-cache\\sdists-v9\\.git`), so the packaging claim is verified here instead: build the
wheel and look for `scholar_search/page2md.py` inside it.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

from hatchling.build import build_wheel

out = Path(sys.argv[1] if len(sys.argv) > 1 else r"D:\Python\DeepSeek\DateWork\.tmp\wheelout")
out.mkdir(parents=True, exist_ok=True)
name = build_wheel(str(out))
wheel = out / name
print(f"wheel={name} bytes={wheel.stat().st_size}")

with zipfile.ZipFile(wheel) as archive:
    names = archive.namelist()
    wanted = [n for n in names if n.endswith("page2md.py") or n.endswith("assets/schemas/tools.json")]
    print(f"files={len(names)}")
    for entry in wanted:
        print(f"  {entry}")
    print("page2md_in_wheel=", any(n == "scholar_search/page2md.py" for n in names))
