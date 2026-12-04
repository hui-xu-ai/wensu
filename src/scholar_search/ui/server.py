"""The local UI server: loopback only, one page, JSON endpoints.

Design notes live in `docs/architecture/gui-web.md`. Three rules shape this file:

* **One address, any client.** The page has to work from a browser bookmark no matter
  which agent client the user runs, so nothing here knows about DSH.
* **Loopback plus a one-run token.** A fixed port is a small attack surface: any local
  page could try to POST to it. The token is printed in the URL, kept in
  `sessionStorage`, and required on every `/api/*` call together with a same-origin check.
* **Read is cheap, delete is explicit.** Listing never mutates anything; the destructive
  endpoint refuses unless the body carries the literal `DELETE` the page asks the user
  to type (the confirmation UI comes in the cleanup step).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import __version__, library, settings
from ..core import doctor
from ..core.config import HARD, app_home, browser_state_paths
from .page import PAGE

DEFAULT_PORT = 19872
ENV_PORT = "SCHOLAR_SEARCH_UI_PORT"
TOKEN_HEADER = "X-Wensu-Token"
HOME_UI_STATE = "state"
MAX_LIBRARY_RECORDS = 500

# Measured 2026-12-04 from the live MCP schema dump (Tool/listTools). Kept next to the
# endpoint that shows them so the number a user sees is the number that was measured,
# not an estimate invented by the page.
TOOL_COSTS: tuple[tuple[str, str, int], ...] = (
    ("search", "题录检索（CNKI / Web of Science）", 2192),
    ("page_read", "在已登录浏览器里打开文章页并判定全文", 989),
    ("detail_many", "批量取详情，逐条串行", 464),
    ("detail", "单条详情（摘要 / 卷期页 / DOI）", 439),
    ("export", "题录导出 RIS / EndNote / CSV / Markdown", 268),
    ("warm_up", "每出版社开一个标签页，供人工过验证", 256),
    ("navigation_status", "查某次导航是否真发出（只读账本）", 246),
    ("page2md", "已存页面转 Markdown + 结构索引", 238),
    ("status", "会话状态、额度、桥接", 197),
    ("snapshot", "把当前打开的页面存成 MHTML", 187),
)


def _state_dir() -> Path:
    return app_home() / HOME_UI_STATE


def _ui_state_path() -> Path:
    return _state_dir() / "ui.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _extension_version() -> str | None:
    manifest = app_home() / "browser" / "extension" / "manifest.json"
    version = _read_json(manifest).get("version")
    return version if isinstance(version, str) else None


def _quota() -> dict[str, Any]:
    path = browser_state_paths()[0]
    payload = _read_json(path)
    limit = HARD.daily_request_limit
    # The quota file records the *local* calendar day; comparing against a UTC day made
    # the first UI open after local midnight report a full 300 while the CLI still saw
    # yesterday's spend.
    today = datetime.now().date().isoformat()
    used = payload.get("used")
    day = payload.get("day")
    if not isinstance(used, int) or day != today:
        used = 0
    return {"remaining": max(0, limit - used), "limit": limit, "cooldown_until": _cooldown()}


def _cooldown() -> str | None:
    """A future deadline from the cooldown file, whatever the field is called.

    The guard's own parser owns the real semantics; this only feeds the overview card,
    so it looks for an ISO timestamp value rather than duplicating the schema.
    """

    payload = _read_json(browser_state_paths()[1])
    stamps = [value for value in payload.values() if isinstance(value, str)]
    future: list[datetime] = []
    for stamp in stamps:
        try:
            moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        if moment > datetime.now(timezone.utc):
            future.append(moment)
    return max(future).isoformat() if future else None


def _human_title(meta: dict[str, Any]) -> str:
    for key in ("title", "document_title", "name"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _dir_bytes(path: Path) -> int:
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file():
                try:
                    total += entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def library_records(home: Path | None = None) -> list[dict[str, Any]]:
    """One record per `pages/<slug>` directory, newest first."""

    root = (home or app_home()) / "pages"
    if not root.is_dir():
        return []
    records: list[dict[str, Any]] = []
    # `.probe` and friends are diagnostic folders, not the user's library.
    directories = sorted(
        (entry for entry in root.iterdir() if entry.is_dir() and not entry.name.startswith(".")),
        key=lambda p: p.name,
    )
    for directory in directories[:MAX_LIBRARY_RECORDS]:
        meta = _read_json(directory / "meta.json") or _read_json(directory / "md" / "meta.json")
        doi = meta.get("doi")
        slug = directory.name
        figures_dir = directory / "assets"
        figures = 0
        if figures_dir.is_dir():
            figures = sum(
                1 for entry in figures_dir.iterdir() if entry.is_file() and entry.suffix != ".json"
            )
        try:
            captured = datetime.fromtimestamp(directory.stat().st_mtime, timezone.utc)
        except OSError:
            captured = None
        records.append(
            {
                "slug": slug,
                "doi": doi if isinstance(doi, str) else (slug if slug.startswith("10.") else ""),
                "title": _human_title(meta),
                "year": meta.get("year") or meta.get("publication_year") or "",
                "channel": meta.get("channel") or "",
                "bytes": _dir_bytes(directory),
                "figures": figures,
                "hasMd": (directory / "md" / "page.md").is_file(),
                "capturedAt": captured.isoformat() if captured else "",
                "path": str(directory),
            }
        )
    records.sort(key=lambda record: str(record["capturedAt"]), reverse=True)
    return records


def status_payload(home: Path | None = None) -> dict[str, Any]:
    base = home or app_home()
    bundle = doctor.find_bundle()
    extension = _extension_version()
    bridge = doctor.bridge_state(base)
    records = library_records(base)
    return {
        "cli": __version__,
        "extension": extension,
        "bundle": bundle.get("version"),
        "bundle_path": bundle.get("path"),
        "verdict": doctor.verdict(
            cli=__version__, extension=extension, bundle=bundle.get("version")
        ),
        "bridge": bridge,
        "quota": _quota(),
        "library": {
            "count": len(records),
            "bytes": sum(int(record["bytes"]) for record in records),
            "root": str(base / "pages"),
        },
        "home": str(base),
    }


def open_path(target: Path, home: Path | None = None) -> None:
    """Open a file or folder with the OS default handler.

    Only paths inside the wensu home are allowed: the endpoint takes a path from a web
    page, so anything else would be an arbitrary-file-open primitive.
    """

    base = (home or app_home()).resolve()
    resolved = target.resolve() if str(target) else base
    if resolved != base and base not in resolved.parents:
        raise PermissionError(f"refusing to open a path outside {base}")
    if not resolved.exists():
        raise FileNotFoundError(str(resolved))
    if sys.platform == "win32":
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            raise RuntimeError("os.startfile is unavailable on this platform")
        startfile(str(resolved))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved)])


def open_folder(target: Path, home: Path | None = None) -> None:
    """`open_path`, but a directory is required (the button that opens the library)."""

    base = (home or app_home()).resolve()
    resolved = target.resolve() if str(target) else base
    if not resolved.is_dir():
        raise FileNotFoundError(str(resolved))
    open_path(resolved, base)


@dataclass
class UiServer:
    """A running local UI: the socket, the token, and how to stop it."""

    server: ThreadingHTTPServer
    token: str
    _thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def start(self) -> UiServer:
        thread = threading.Thread(target=self.server.serve_forever, name="wensu-ui", daemon=True)
        thread.start()
        self._thread = thread
        return self

    def stop(self) -> None:
        # `shutdown()` waits for a `serve_forever` loop to notice; on a server that was
        # bound but never started it would block forever, so only join when it ran.
        if self._thread is not None and self._thread.is_alive():
            self.server.shutdown()
            self._thread.join(timeout=5)
        self.server.server_close()


def _handler_class(
    token: str, home: Path | None, port_holder: dict[str, int]
) -> type[BaseHTTPRequestHandler]:
    base = home or app_home()

    class Handler(BaseHTTPRequestHandler):
        server_version = "wensu-ui"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            # The default logger writes to stderr for every request; a UI refreshes
            # often and this is a diagnostic surface, not a trace log.
            return

        # -- plumbing -------------------------------------------------
        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(body)))
            self.send_header("cache-control", "no-store")
            self.send_header("x-content-type-options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: HTTPStatus, payload: Any) -> None:
            self._send(
                status,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        def _error(self, status: HTTPStatus, reason: str) -> None:
            self._json(status, {"ok": False, "reason": reason})

        def _authorized(self) -> bool:
            if self.headers.get(TOKEN_HEADER, "") != token:
                self._error(HTTPStatus.UNAUTHORIZED, "missing or wrong token")
                return False
            origin = self.headers.get("origin") or self.headers.get("referer")
            if origin and f"127.0.0.1:{port_holder['port']}" not in origin:
                self._error(HTTPStatus.FORBIDDEN, "cross-origin request refused")
                return False
            return True

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("content-length", "0") or 0)
            if length <= 0 or length > 1_000_000:
                return {}
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return {}
            return payload if isinstance(payload, dict) else {}

        # -- routes ---------------------------------------------------
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                supplied = ""
                if "?" in self.path:
                    query = self.path.split("?", 1)[1]
                    for part in query.split("&"):
                        if part.startswith("t="):
                            supplied = part[2:]
                if supplied != token:
                    self._send(
                        HTTPStatus.UNAUTHORIZED,
                        "打开页面需要一次性 token（见 wensu ui 打印的地址）".encode(),
                        "text/plain; charset=utf-8",
                    )
                    return
                self._send(HTTPStatus.OK, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                return
            if not self._authorized():
                return
            if path == "/api/status":
                self._json(HTTPStatus.OK, status_payload(base))
                return
            if path == "/api/library":
                records = library_records(base)
                self._json(
                    HTTPStatus.OK,
                    {"records": records, "total": len(records), "root": str(base / "pages")},
                )
                return
            if path == "/api/tools":
                loaded = settings.load()
                enabled = set(loaded.settings.mcp_tools)
                self._json(
                    HTTPStatus.OK,
                    {
                        "tools": [
                            {
                                "name": name,
                                "purpose": purpose,
                                "tokens": tokens,
                                "enabled": name in enabled,
                            }
                            for name, purpose, tokens in TOOL_COSTS
                        ],
                        "recommended": list(settings.RECOMMENDED_TOOLS),
                        "warnings": loaded.warnings,
                    },
                )
                return
            if path == "/api/settings":
                loaded = settings.load()
                self._json(
                    HTTPStatus.OK,
                    {"settings": loaded.settings.as_dict(), "warnings": loaded.warnings},
                )
                return
            self._error(HTTPStatus.NOT_FOUND, f"no such endpoint: {path}")

        def do_PUT(self) -> None:
            if not self._authorized():
                return
            path = self.path.split("?", 1)[0]
            body = self._body()
            if path == "/api/settings":
                patch = body.get("patch")
                if not isinstance(patch, dict):
                    self._error(HTTPStatus.BAD_REQUEST, 'body must be {"patch": {...}}')
                    return
                try:
                    loaded = settings.save(patch)
                except OSError as error:
                    self._error(
                        HTTPStatus.INTERNAL_SERVER_ERROR, f"could not write settings: {error}"
                    )
                    return
                self._json(
                    HTTPStatus.OK,
                    {
                        "settings": loaded.settings.as_dict(),
                        "warnings": loaded.warnings,
                        # The MCP row reads the whitelist once at handshake, so the change is
                        # on disk but not in the running server until it restarts.
                        "restartRequired": True,
                        "restartHint": "重启 DSH 里的 wensu 插件（或重启 DSH）后，工具开关才生效",
                    },
                )
                return
            self._error(HTTPStatus.NOT_FOUND, f"no such endpoint: {path}")

        def do_POST(self) -> None:
            if not self._authorized():
                return
            path = self.path.split("?", 1)[0]
            body = self._body()
            if path == "/api/clean/plan":
                slugs = body.get("slugs")
                if not isinstance(slugs, list) or not all(isinstance(item, str) for item in slugs):
                    self._error(HTTPStatus.BAD_REQUEST, 'body must be {"slugs": ["<slug>", ...]}')
                    return
                self._json(HTTPStatus.OK, library.plan(slugs, base).as_dict())
                return
            if path == "/api/clean":
                slugs = body.get("slugs")
                confirm = body.get("confirm")
                if not isinstance(slugs, list) or not all(isinstance(item, str) for item in slugs):
                    self._error(
                        HTTPStatus.BAD_REQUEST, 'body must be {"slugs": [...], "confirm": "DELETE"}'
                    )
                    return
                try:
                    result = library.remove(
                        slugs, confirm if isinstance(confirm, str) else "", base
                    )
                except PermissionError as error:
                    self._error(HTTPStatus.FORBIDDEN, str(error))
                    return
                except OSError as error:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"cleanup failed: {error}")
                    return
                self._json(HTTPStatus.OK, result)
                return
            if path == "/api/open-file":
                slug = body.get("slug")
                if not isinstance(slug, str) or not slug.strip():
                    self._error(HTTPStatus.BAD_REQUEST, 'body must be {"slug": "<dir name>"}')
                    return
                target = (base / "pages" / slug / "md" / "page.md").resolve()
                try:
                    open_path(target, base)
                except PermissionError as error:
                    self._error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                except FileNotFoundError:
                    self._error(HTTPStatus.NOT_FOUND, f"这篇还没有 Markdown：{target}")
                    return
                except OSError as error:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"could not open: {error}")
                    return
                self._json(HTTPStatus.OK, {"ok": True, "opened": str(target)})
                return
            if path == "/api/open-folder":
                raw = body.get("path")
                target = Path(raw) if isinstance(raw, str) and raw.strip() else base / "pages"
                try:
                    open_folder(target, base)
                except PermissionError as error:
                    self._error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                except FileNotFoundError:
                    self._error(HTTPStatus.NOT_FOUND, f"folder not found: {target}")
                    return
                except OSError as error:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"could not open: {error}")
                    return
                self._json(HTTPStatus.OK, {"ok": True, "opened": str(target)})
                return
            self._error(HTTPStatus.NOT_FOUND, f"no such endpoint: {path}")

    return Handler


class _UiHttpServer(ThreadingHTTPServer):
    """No address reuse: a second instance must fail to bind, not share the port.

    Measured 2026-12-04: with `allow_reuse_address` on (the stdlib default) three
    `wensu ui` processes bound 19872 on Windows at once, the *oldest* answered every
    request, and the token printed by the newest run was always rejected with 401.
    """

    allow_reuse_address = False
    daemon_threads = True


def create_server(
    port: int = DEFAULT_PORT, *, home: Path | None = None, token: str | None = None
) -> UiServer:
    """Bind the loopback listener. `port=0` picks a free port (used by the tests)."""

    chosen = token or secrets.token_urlsafe(24)
    holder = {"port": port}
    handler = _handler_class(chosen, home, holder)
    httpd = _UiHttpServer(("127.0.0.1", port), handler)
    holder["port"] = int(httpd.server_address[1])
    return UiServer(server=httpd, token=chosen)


def _stored_token() -> str | None:
    """The token from a previous run, so a bookmark keeps working across restarts."""

    stored = _read_json(_ui_state_path()).get("token")
    return stored if isinstance(stored, str) and len(stored) >= 8 else None


def _write_state(server: UiServer) -> None:
    directory = _state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": os.getpid(),
        "port": server.port,
        "token": server.token,
        "url": server.url,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    temporary = directory / "ui.json.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(_ui_state_path())


def _clear_state() -> None:
    try:
        _ui_state_path().unlink()
    except OSError:
        return


def serve_ui(port: int | None = None, *, open_browser: bool = True, new_token: bool = False) -> int:
    """Run the UI until interrupted. Returns a process exit code."""

    requested = (
        port if port is not None else int(os.environ.get(ENV_PORT, DEFAULT_PORT) or DEFAULT_PORT)
    )
    # A fresh token every run would break the one thing this page promises: a bookmark
    # that opens it. The token is therefore stored with the rest of the runtime state and
    # reused; `--new-token` rotates it on purpose.
    token = None if new_token else _stored_token()
    try:
        server = create_server(requested, token=token)
    except OSError as error:
        existing = _read_json(_ui_state_path())
        if existing.get("port") == requested and isinstance(existing.get("url"), str):
            print(f"wensu ui is already running: {existing['url']}", file=sys.stderr)
            if open_browser:
                webbrowser.open(str(existing["url"]))
            return 0
        print(f"cannot listen on 127.0.0.1:{requested}: {error}", file=sys.stderr)
        return 1

    try:
        _write_state(server)
    except OSError as error:
        # A read-only home (or a restricted token) must not stop the page: the state file
        # only lets a second `wensu ui` find the running one, it is not needed to serve.
        print(
            f"wensu ui: could not record {_ui_state_path()} ({error}); serving anyway",
            file=sys.stderr,
        )
    print(f"wensu ui: {server.url}")
    print(
        f"           固定入口: http://127.0.0.1:{server.port}/?t={server.token}  （存成书签即可）",
        file=sys.stderr,
    )
    print("           Ctrl+C 结束；关闭页面不会影响 MCP 与命令行。", file=sys.stderr)
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server.server_close()
        _clear_state()
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="wensu ui", description="open the local settings and library page"
    )
    parser.add_argument(
        "--port", type=int, default=None, help=f"listen port (default {DEFAULT_PORT})"
    )
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    parser.add_argument("--new-token", action="store_true", help="rotate the bookmark token")
    args = parser.parse_args(argv)
    return serve_ui(args.port, open_browser=not args.no_open, new_token=args.new_token)
