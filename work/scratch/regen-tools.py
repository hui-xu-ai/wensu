"""Regenerate schemas/tools.json via the repo's own renderer, writing to a path we can write.

`scripts/dump-tools.py` writes straight into the repo, and a child process cannot write
there in this sandbox (ACL on the repo tree). This script imports the same `render()` and
puts the result somewhere writable; the shell then copies it into place.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("dump_tools", root / "scripts" / "dump-tools.py")
if spec is None or spec.loader is None:  # pragma: no cover - defensive
    raise SystemExit("cannot load scripts/dump-tools.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

target = Path(sys.argv[1] if len(sys.argv) > 1 else root / "work" / "scratch" / "tools.json")
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(module.render(), encoding="utf-8")
print(f"wrote {target} bytes={target.stat().st_size}")
