"""Run pytest with a timed stack dump, so an exit hang names the thread that holds it.

`pytest <file>` prints its results and then sometimes never returns here. The filesystem
"no usable temp dir" failure and the earlier hangs both point at something left running at
interpreter shutdown; this wrapper dumps every thread's stack 30 s in and every 30 s after,
which turns "it hangs" into "this frame is waiting".
"""

from __future__ import annotations

import faulthandler
import sys

import pytest

faulthandler.dump_traceback_later(30, repeat=True)
code = pytest.main(sys.argv[1:])
print(f"\npytest returned {code}; still alive at exit", file=sys.stderr, flush=True)
faulthandler.dump_traceback_later(10, repeat=True)
sys.exit(code)
