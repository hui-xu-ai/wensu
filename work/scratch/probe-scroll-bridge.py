"""Ask the running bridge directly for one `scroll_pass` reply — no navigation, no quota.

The kernel reports `content_not_ready` and drops the worker's own wording; talking to the host
over its own TCP endpoint shows the raw error and whatever detail the worker attached.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

BRIDGE = Path.home() / "AppData/Local/scholar-search/host/bridge.json"


def main() -> int:
    info = json.loads(BRIDGE.read_text(encoding="utf-8"))
    request = {
        "id": "probe-scroll-1",
        "token": info["token"],
        "action": "scroll_pass",
        "params": {"tab": "work", "budget_ms": 6000},
        "timeout_ms": 15000,
        # The worker checks the live tab against the caller's allowlist before it touches a
        # content script (`policy.tab_scope`), so the probe has to name the publisher the tab is
        # on — the same field the kernel sends.
        "domains": ["onlinelibrary.wiley.com", "link.springer.com", "nature.com", "sciencedirect.com", "pubs.acs.org", "pubs.rsc.org", "mdpi.com", "pnas.org"],
    }
    payload = (json.dumps(request) + "\n").encode("utf-8")
    with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=20) as sock:
        sock.sendall(payload)
        buffer = b""
        while b"\n" not in buffer:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buffer += chunk
    line = buffer.split(b"\n", 1)[0].decode("utf-8", "replace")
    print(json.dumps(json.loads(line), ensure_ascii=False, indent=2)[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
