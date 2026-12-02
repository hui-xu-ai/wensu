"""Ask the running worker whether it is the 0.17.0 build — zero quota, no navigation.

A page capture is free (ADR 0018), and only the 0.17.0 worker answers `snapshot(assets=true)` with
a `figures` key at all. Anything else means the browser is still running the previous build, which
is exactly the failure that cost a whole evening on 2026-12-01.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

BRIDGE = Path.home() / "AppData/Local/scholar-search/host/bridge.json"
PUBLISHERS = [
    "onlinelibrary.wiley.com",
    "link.springer.com",
    "nature.com",
    "sciencedirect.com",
    "pubs.acs.org",
    "pubs.rsc.org",
    "mdpi.com",
    "pnas.org",
]


def main() -> int:
    info = json.loads(BRIDGE.read_text(encoding="utf-8"))
    request = {
        "id": "probe-figures-1",
        "token": info["token"],
        "action": "snapshot",
        "params": {"tab": "work", "assets": True},
        "timeout_ms": 20000,
        "domains": PUBLISHERS,
    }
    payload = (json.dumps(request) + "\n").encode("utf-8")
    with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=30) as sock:
        sock.sendall(payload)
        buffer = b""
        while b"\n" not in buffer:
            chunk = sock.recv(1 << 16)
            if not chunk:
                break
            buffer += chunk
    answer = json.loads(buffer.split(b"\n", 1)[0].decode("utf-8", "replace"))
    data = answer.get("data") or {}
    print(json.dumps({k: v for k, v in answer.items() if k != "data"}, ensure_ascii=False))
    print("url:", data.get("url", ""))
    print("has figures key:", "figures" in data)
    print("figures:", len(data.get("figures") or []), "| error:", data.get("figures_error", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
