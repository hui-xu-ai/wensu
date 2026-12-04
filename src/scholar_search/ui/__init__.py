"""Local web UI: a fixed-address page any client can open.

`wensu ui` serves one page on `http://127.0.0.1:<port>/` so the settings, the local
library and cleanup do not depend on any host application's UI: DSH, Codex, a plain
terminal and a browser bookmark all reach the same address (see
`docs/architecture/gui-web.md`).

Everything here is local-only on purpose: the listener binds the loopback address,
every response carries a one-run token, and destructive operations are refused
without an explicit confirmation string.
"""

from .server import DEFAULT_PORT, UiServer, serve_ui

__all__ = ["DEFAULT_PORT", "UiServer", "serve_ui"]
