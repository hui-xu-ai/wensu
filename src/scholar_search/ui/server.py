"""The local UI server: loopback only, one page, JSON endpoints.

Design notes live in `docs/architecture/gui-web.md`. Three rules shape this file:

* **One address, any client.** The page has to work from a browser bookmark no matter
  which agent client the user runs, so nothing here knows about DSH.
* **Loopback plus a same-origin check.** The port is reachable by any local process, and a
  page in the user's browser could try to POST to it. Nothing here needs a token in the
  URL (a normal user should just open `http://127.0.0.1:19872/`): mutations are JSON-only,
  the browser sends `Origin`/`Referer`, and anything not from this origin is refused. A
  request without those headers (curl, a script) is a local process, which already has
  more access than this page sells.
* **Read is cheap, delete is explicit.** Listing never mutates anything; the destructive
  endpoint refuses unless the body carries the literal `DELETE` the page asks the user
  to type (the confirmation UI comes in the cleanup step).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from .. import __version__, library, settings
from ..core import batches, doctor, inbox, librarydb, pending
from ..core.config import HARD, app_home, browser_state_paths
from . import markdown as markdown_mod
from . import render, snapshot

DEFAULT_PORT = 19872
ENV_PORT = "SCHOLAR_SEARCH_UI_PORT"
HOME_UI_STATE = "state"
MAX_LIBRARY_RECORDS = 500

# Measured 2026-12-04 from the live MCP schema dump (Tool/listTools). Kept next to the
# endpoint that shows them so the number a user sees is the number that was measured,
# not an estimate invented by the page.
TOOL_COSTS: tuple[tuple[str, str, int], ...] = (
    # Measured 2026-12-05: (name + description + inputSchema) chars / 3.5, with every tool
    # enabled. Re-measure after touching a docstring — the page claims these are real.
    ("wos_fetch", "Web of Science 整批抓取（导出或翻页）", 331),
    ("cnki_fetch", "知网整批抓取（翻页）", 146),
    ("records_select", "本地筛选与排序已抓批次", 510),
    ("cnki_detail", "知网详情（列表无摘要）", 246),
    ("page_read", "在已登录浏览器里打开文章页并判定全文", 438),
    ("status", "会话状态、额度、桥接", 430),
    ("export", "题录导出 RIS / EndNote / CSV / Markdown", 319),
    ("warm_up", "每出版社开一个标签页，供人工过验证", 313),
    ("navigation_status", "查某次导航是否真发出（只读账本）", 299),
    # 2026-12-13 复测：`page2md` 并入 `page_read`，换来的是文献库维护入口。
    ("library", "文献库维护：清单、未认领、认领", 451),
    ("snapshot", "把当前打开的页面存成 MHTML", 227),
)


def bundled_skills() -> list[dict[str, str]]:
    """The SKILL.md files this install ships: name and the line that makes an agent read it.

    Skills cost nothing until they are read, which is exactly why they are listed apart from
    the tools on the page — one is a prefix tax, the other is a bookshelf.
    """

    from ..assets import skills_root

    root = skills_root()
    if root is None:
        return []
    found: list[dict[str, str]] = []
    for entry in sorted(root.iterdir()):
        skill = entry / "SKILL.md"
        if not skill.is_file():
            continue
        head = skill.read_text(encoding="utf-8", errors="replace").split("---")
        summary = ""
        block = head[1] if len(head) > 2 else ""
        for line in block.splitlines():
            if line.startswith("description:"):
                summary = line.split(":", 1)[1].strip()
                break
        found.append({"name": entry.name, "description": summary, "path": str(skill)})
    return found


def _state_dir() -> Path:
    return app_home() / HOME_UI_STATE


def _ui_state_path() -> Path:
    return _state_dir() / "ui.json"


_SELECTION: set[str] = set()


def _selection() -> set[str]:
    """Cleanup selection shared by the rendered pages.

    The UI has no JavaScript, so "select all on this page" cannot live in the browser:
    the server keeps the set between form submissions. It is per process and per user,
    which is exactly the scope of a local single-user tool.
    """

    return _SELECTION


_ASSET_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}


def _asset_type(suffix: str) -> str:
    return _ASSET_TYPES.get(suffix.lower(), "application/octet-stream")


def _stop_soon() -> None:
    """Exit this process shortly after a response, so the port is free for the new one."""

    os._exit(0)


def _desktop_folders() -> list[Path]:
    """Every place Windows may keep the Desktop: it is often redirected off C:."""

    folders: list[Path] = []
    try:
        import ctypes

        buffer = ctypes.c_wchar_p()
        # FOLDERID_Desktop = {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
        guid = ctypes.create_string_buffer(
            b"\x3a\xcc\xbf\xb4\x2c\xdb\x4c\x42\xb0\x29\x7f\xe9\x9a\x87\xc6\x41", 16
        )
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            raise AttributeError("windll")  # 非 Windows：走下面的兜底猜测
        if windll.shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(buffer)) == 0:
            resolved = buffer.value
            if resolved:
                folders.append(Path(resolved))
            windll.ole32.CoTaskMemFree(buffer)
    except (AttributeError, OSError, ValueError):
        pass
    for guess in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if guess not in folders:
            folders.append(guess)
    return folders


def launcher_hint() -> dict[str, str]:
    """What the user has to run to get a full-privilege instance.

    A process started by someone else cannot promote itself: no child it spawns keeps the
    desktop session's rights. So the page says the one thing that works — double-click the
    launcher — and shows the command as a fallback.
    """

    command = f'"{sys.executable}" -m scholar_search.cli ui'
    for folder in _desktop_folders():
        candidate = folder / "文溯设置页.lnk"
        if candidate.is_file():
            return {"command": command, "shortcut": str(candidate)}
    return {"command": command, "shortcut": ""}


def _pages_dir(home: Path | None = None) -> Path:
    return (home or app_home()) / "pages"


def writable_home(home: Path | None = None) -> bool:
    """Can this process create and remove a file inside `pages/`?

    The GUI's only destructive action is deleting a page directory, so a run that cannot
    write there will fail every cleanup no matter what the page does.
    """

    folder = _pages_dir(home)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".wensu-write-probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
    except OSError:
        return False
    return True


def _log_path() -> Path:
    """Where request and page-error lines go.

    `SCHOLAR_SEARCH_UI_LOG` overrides it; otherwise `state/ui.log`, and a read-only home
    falls back to the system temp folder. Without a log, "the button did nothing" has no
    evidence to look at.
    """

    override = os.environ.get("SCHOLAR_SEARCH_UI_LOG")
    if override:
        return Path(override).expanduser()
    default = _state_dir() / "ui.log"
    try:
        default.parent.mkdir(parents=True, exist_ok=True)
        with default.open("a", encoding="utf-8"):
            pass
    except OSError:
        return Path(tempfile.gettempdir()) / "wensu-ui.log"
    return default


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
    """One record per `pages/<slug>` directory, newest first (shared with `search`)."""

    return library.records(home)


def capture_roots(home: Path | None = None) -> dict[str, Path]:
    """The three places a capture can live, in the order the UI must look for one.

    Library first (ADR 0043), then the unclaimed area (ADR 0045), then the retired `pages/`
    layout — which is only read so an upgraded machine can still see and import what an older
    build wrote there.
    """

    base = home or app_home()
    return {
        "library": librarydb.papers_root(library.library_root(base)),
        "pending": pending.root(base),
        "legacy": library.pages_root(base),
    }


def find_capture(slug: str, home: Path | None = None) -> tuple[str, Path] | None:
    """Where this slug actually lives right now — one answer, used by every document route."""

    for store, root in capture_roots(home).items():
        candidate = (root / slug).resolve()
        if candidate.parent == root.resolve() and candidate.is_dir():
            return store, candidate
    return None


def library_db_records(home: Path | None = None) -> list[dict[str, Any]]:
    """The library as the index knows it (ADR 0043): one row per paper, `known` included."""

    base = home or app_home()
    root = library.library_root(base)
    if not librarydb.db_path(root).is_file():
        return []
    with librarydb.open_db(root, create=False) as connection:
        rows = librarydb.list_papers(connection, limit=2000)
    records = []
    for row in rows:
        rel_dir = str(row.get("rel_dir") or "")
        folder = librarydb.resolve(root, rel_dir) if rel_dir else None
        has_md = (
            bool(row.get("has_md")) and folder is not None and (folder / "md" / "page.md").is_file()
        )
        records.append(
            {
                "slug": str(row.get("slug") or ""),
                "doi": str(row.get("doi") or ""),
                "title": str(row.get("title") or ""),
                "year": row.get("year"),
                "journal": str(row.get("journal") or ""),
                "impactFactor": row.get("impact_factor"),
                "status": str(row.get("status") or ""),
                "hasMd": has_md,
                "capturedAt": str(row.get("captured_at") or ""),
                "channel": "webofscience",
                "bytes": 0,
                "figures": 0,
            }
        )
    return records


def unclaimed_records(home: Path | None = None) -> list[dict[str, Any]]:
    return pending.items(home)


def legacy_count(home: Path | None = None) -> int:
    """How many folders an older build left in `pages/` — so the page can point at the import."""

    root = library.pages_root(home)
    if not root.is_dir():
        return 0
    return sum(1 for entry in root.iterdir() if entry.is_dir() and not entry.name.startswith("."))


def batch_records(home: Path | None = None) -> list[dict[str, Any]]:
    """Fetched batches under `state/batches/`, newest first (acceptance gap G3b).

    A batch is what `records_select` reads; listing only `pages/` hid every one of them
    from the page (2026-12-06). Kept next to `library_records` so both list-shaped views
    fail the same way when the home cannot be read.
    """

    return batches.inventory(home)


def batches_root(home: Path | None = None) -> Path:
    return (home or app_home()) / batches.BATCH_DIR


def legacy_batch_count(home: Path | None = None) -> int:
    """How many files the retired `state/batches/` still holds (the inventory caps at 50)."""

    root = batches_root(home)
    if not root.is_dir():
        return 0
    return sum(1 for _ in root.glob("b_*.json"))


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
            "root": str(library.pages_root(base)),
        },
        "home": str(base),
        # The page says out loud whether this process can delete: a cleanup that cannot
        # write is a permission fact, not a click that failed.
        "writable": writable_home(base),
        "launcher": launcher_hint(),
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
        try:
            if startfile is None:
                raise OSError("os.startfile is unavailable")
            startfile(str(resolved))
        except OSError:
            # Measured 2026-12-04: under a restricted token ShellExecute refuses a
            # *directory* with WinError 5 while Explorer itself starts fine. Fall back to
            # spawning Explorer so the button keeps working in restricted environments.
            subprocess.Popen(["explorer", str(resolved)])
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
    """A running local UI: the socket and how to stop it."""

    server: ThreadingHTTPServer
    _thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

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


def _handler_class(home: Path | None, port_holder: dict[str, int]) -> type[BaseHTTPRequestHandler]:
    base = home or app_home()

    class Handler(BaseHTTPRequestHandler):
        server_version = "wensu-ui"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            # The default logger writes to stderr and vanishes under a hidden launch. The
            # UI is a diagnostic surface, so every request goes to `state/ui.log` instead:
            # a click that never appears there means the problem is in the page, not here.
            try:
                stamp = datetime.now(timezone.utc).isoformat()
                line = f"{stamp} {self.command} {self.path} {format % args}\n"
                path = _log_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError:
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

        def _same_origin(self) -> bool:
            """Refuse a browser request that came from another page.

            A browser always sends `Origin` on a cross-site POST and `Referer` on a
            cross-site GET, so checking them is what stops another open tab from driving
            this page. No header at all means a local process (curl, a script, this
            project's own tests) — those already run with the user's own access.
            """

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
            content_type = (self.headers.get("content-type") or "").split(";", 1)[0].strip()
            if content_type == "application/x-www-form-urlencoded":
                # Row actions are plain <form> posts, so they keep working even if the
                # page's own script is broken or blocked.
                parsed = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
                return {
                    key: values[0] if len(values) == 1 else values for key, values in parsed.items()
                }
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return {}
            return payload if isinstance(payload, dict) else {}

        def _is_form(self) -> bool:
            return (self.headers.get("content-type") or "").startswith(
                "application/x-www-form-urlencoded"
            )

        def _form_sink(self) -> None:
            """A form post lands in a hidden iframe; a 204 keeps it blank."""

            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("content-length", "0")
            self.end_headers()

        # -- helpers for the server-rendered pages ---------------------
        def _query(self) -> dict[str, str]:
            raw = self.path.split("?", 1)[1] if "?" in self.path else ""
            parsed = parse_qs(raw, keep_blank_values=True)
            return {key: values[0] for key, values in parsed.items()}

        def _see_other(self, location: str) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("location", location)
            self.send_header("content-length", "0")
            self.end_headers()

        def _html(self, markup: str) -> None:
            self._send(HTTPStatus.OK, markup.encode("utf-8"), "text/html; charset=utf-8")

        def _unreadable_notice(self, error: Exception) -> None:
            """A page, not a crash, when the library cannot be read (acceptance G5).

            A denied `pages/` root made `library_records` kill the request thread, and the
            reset connection was the only symptom the browser saw. Listing the library is
            the one thing every tab does, so the failure gets one page of its own.

            Takes `Exception`, not `OSError`: since the library is a SQLite index, a broken or
            locked database is the same kind of failure and deserves the same page.
            """

            self._html(
                render.render_notice(
                    "无法读取本地库",
                    f"列出文献时失败：{error}",
                    "检查本地库目录的读取权限；安全软件的文档防护也会造成 WinError 5。",
                )
            )

        def _render(
            self,
            tab: str,
            query: str = "",
            saved: bool = False,
            message: str = "",
            page: int = 1,
            size: int = 0,
            opened: str = "",
            failed: str = "",
            confirm_items: Sequence[Mapping[str, Any]] = (),
        ) -> None:
            if tab == "library":
                try:
                    records = library_db_records(base)
                except (OSError, librarydb.LibraryError, sqlite3.Error) as error:
                    self._unreadable_notice(error)
                    return
                if query:
                    needle = query.casefold()
                    records = [
                        record
                        for record in records
                        if needle
                        in " ".join(
                            str(record.get(key) or "")
                            for key in ("doi", "slug", "title", "year", "journal", "channel")
                        ).casefold()
                    ]
                self._html(
                    render.render_library(
                        records,
                        str(library.library_root(base)),
                        tab,
                        query,
                        page=page,
                        size=size or 50,
                        opened=opened,
                        failed=failed,
                        batches=batch_records(base),
                        batches_root=str(batches_root(base)),
                        pending=unclaimed_records(base),
                        unclaimed_root=str(capture_roots(base)["pending"]),
                        legacy=legacy_count(base),
                        legacy_root=str(capture_roots(base)["legacy"]),
                        inbox_groups=inbox.groups(base),
                        inbox_root=str(inbox.root(base)),
                        legacy_batches=legacy_batch_count(base),
                    )
                )
                return
            if tab == "tools":
                loaded = settings.load(base)
                enabled = set(loaded.settings.mcp_tools)
                tools = [
                    {"name": name, "purpose": purpose, "tokens": tokens, "enabled": name in enabled}
                    for name, purpose, tokens in TOOL_COSTS
                ]
                self._html(
                    render.render_tools(
                        tools,
                        list(settings.RECOMMENDED_TOOLS),
                        loaded.warnings,
                        tab,
                        saved,
                        skills=bundled_skills(),
                    )
                )
                return
            if tab == "capture":
                loaded = settings.load(base)
                values = dict(loaded.settings.as_dict())
                # Show where the papers actually live: the switch is the only setting, but
                # "where did it save" is still worth answering on the page.
                values["pagesRoot"] = str(library.pages_root(base))
                self._html(render.render_capture(values, loaded.warnings, tab, saved))
                return
            if tab == "clean":
                try:
                    records = library_records(base)
                except OSError as error:
                    self._unreadable_notice(error)
                    return
                self._html(
                    render.render_clean(
                        records,
                        _selection(),
                        tab,
                        message,
                        page=page,
                        size=size or 20,
                        confirm_items=confirm_items,
                        writable=writable_home(base),
                    )
                )
                return
            try:
                payload = status_payload(base)
            except OSError as error:
                self._unreadable_notice(error)
                return
            self._html(render.render_overview(payload, "overview"))

        # -- routes ---------------------------------------------------
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            query = self._query()
            if path == "/" and not self.path.startswith("/api/"):
                self._render(
                    query.get("tab", "overview"),
                    query.get("q", ""),
                    query.get("saved") == "1",
                    page=max(1, int(query.get("page", "1") or 1)),
                    size=max(0, int(query.get("size", "0") or 0)),
                    opened=query.get("opened", ""),
                    failed=query.get("failed", ""),
                )
                return
            if path.startswith("/doc/"):
                self._document(path)
                return
            if not self._same_origin():
                return
            if path == "/api/status":
                try:
                    payload = status_payload(base)
                except OSError as error:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"could not read status: {error}")
                    return
                self._json(HTTPStatus.OK, payload)
                return
            if path == "/api/library":
                try:
                    records = library_records(base)
                except OSError as error:
                    self._error(
                        HTTPStatus.INTERNAL_SERVER_ERROR, f"could not read library: {error}"
                    )
                    return
                # `batches` answers "where did my quota go": every fetch lands here and
                # `records_select` reads it, so the page must show it (G3b, 2026-12-06).
                self._json(
                    HTTPStatus.OK,
                    {
                        "records": records,
                        "total": len(records),
                        "root": str(library.library_root(base)),
                        # 0.20.0: every fetch lands in the inbox and `records_select` reads it.
                        "inbox": inbox.groups(base),
                        "inbox_root": str(inbox.root(base)),
                        # Legacy: `state/batches/` is no longer written, but old ids still resolve.
                        "batches": batch_records(base),
                        "batches_root": str(batches_root(base)),
                    },
                )
                return
            if path == "/api/tools":
                loaded = settings.load(base)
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
                loaded = settings.load(base)
                self._json(
                    HTTPStatus.OK,
                    {"settings": loaded.settings.as_dict(), "warnings": loaded.warnings},
                )
                return
            self._error(HTTPStatus.NOT_FOUND, f"no such endpoint: {path}")

        def _document(self, path: str) -> None:
            """Serve the converted article, its raw Markdown and its local images."""

            parts = [piece for piece in path.split("/") if piece]
            if len(parts) < 2:
                self._html(render.render_notice("找不到文章", "URL 里缺少 DOI 目录名。"))
                return
            slug = parts[1]
            located = find_capture(slug, base)
            if located is None:
                self._html(render.render_notice("找不到文章", f"没有这个目录：{slug}"))
                return
            folder = located[1]
            markdown_file = folder / "md" / "page.md"
            if len(parts) >= 3 and parts[2] == "snapshot":
                capture = folder / "page.mhtml"
                if not capture.is_file():
                    self._html(
                        render.render_notice("没有网页快照", f"这篇没有 page.mhtml：{capture}")
                    )
                    return
                page = snapshot.render(capture)
                if not page:
                    self._html(
                        render.render_notice(
                            "快照无法解析", f"这个 mhtml 里没有可展示的 HTML 部分：{capture}"
                        )
                    )
                    return
                self._send(HTTPStatus.OK, page.encode("utf-8"), "text/html; charset=utf-8")
                return
            if len(parts) >= 3 and parts[2] == "asset":
                name = "/".join(parts[3:])
                asset = (folder / "md" / "assets" / name).resolve()
                if (folder / "md" / "assets").resolve() not in asset.parents or not asset.is_file():
                    self._error(HTTPStatus.NOT_FOUND, f"no such asset: {name}")
                    return
                self._send(HTTPStatus.OK, asset.read_bytes(), _asset_type(asset.suffix))
                return
            if not markdown_file.is_file():
                self._html(
                    render.render_notice(
                        "还没有 Markdown",
                        f"这篇没有 md/page.md：{markdown_file}",
                        "重读一次这篇（page_read 会自动转换），或检查这个目录是不是只抓了页面。",
                    )
                )
                return
            try:
                text, truncated = markdown_mod.read_markdown(markdown_file)
            except OSError as error:
                # The is_dir/is_file checks above swallow a denial on the folder itself;
                # opening the file does not, so a guarded page.md still reaches here.
                self._html(
                    render.render_notice("无法读取文章", f"读取这篇的 Markdown 失败：{error}")
                )
                return
            title = slug
            try:
                for record in library_records(base):
                    if record.get("slug") == slug and record.get("title"):
                        title = str(record["title"])
                        break
            except OSError:
                pass  # the article still reads fine with the slug standing in as title
            markup = markdown_mod.to_html(text)
            # Figures live in `md/assets/`, beside the Markdown: point them at the asset
            # route so the page shows the image instead of a broken icon.
            for prefix in ('src="assets/', "src='assets/", 'src="./assets/', "src='./assets/"):
                quote_char = prefix[4]
                markup = markup.replace(
                    prefix, f"src={quote_char}/doc/{quote(slug, safe='')}/asset/"
                )
            self._html(
                render.render_document(
                    title,
                    slug,
                    markup,
                    str(markdown_file),
                    truncated,
                    (folder / "page.mhtml").is_file(),
                    str(folder),
                )
            )

        def do_PUT(self) -> None:
            if not self._same_origin():
                return
            path = self.path.split("?", 1)[0]
            body = self._body()
            if path == "/api/settings":
                patch = body.get("patch")
                if not isinstance(patch, dict):
                    self._error(HTTPStatus.BAD_REQUEST, 'body must be {"patch": {...}}')
                    return
                try:
                    loaded = settings.save(patch, base)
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
                        "restartRequired": True,
                        "restartHint": "重启 DSH 里的 wensu 插件（或重启 DSH）后，工具开关才生效",
                    },
                )
                return
            self._error(HTTPStatus.NOT_FOUND, f"no such endpoint: {path}")

        # -- form posts (the page needs no JavaScript for these) --------
        def _form(self, path: str, body: dict[str, Any]) -> bool:
            def chosen_slugs() -> list[str]:
                raw = body.get("slugs")
                values = raw if isinstance(raw, list) else ([raw] if raw else [])
                return [str(value) for value in values]

            if path in ("/do/open-md", "/do/open-mhtml", "/do/open-folder", "/do/reveal"):
                back = "/?tab=library"
                try:
                    slug = str(body.get("slug") or "")
                    located = find_capture(slug, base) if slug else None
                    if slug and located is None:
                        raise FileNotFoundError(f"文献库里、未认领区、旧目录都没有：{slug}")
                    folder = located[1] if located is not None else capture_roots(base)["library"]
                    if path in ("/do/open-md", "/do/open-mhtml"):
                        name = "md/page.md" if path == "/do/open-md" else "page.mhtml"
                        target = (folder / name).resolve()
                        open_path(target, base)
                    else:
                        raw = str(body.get("path") or "")
                        target = Path(raw) if raw.strip() else folder
                        open_folder(target, base)
                except (PermissionError, FileNotFoundError, OSError) as error:
                    # One click must end where it started: back on the library with a note,
                    # not on a page the user has to read and leave.
                    self._see_other(f"{back}&failed={quote(str(error))}")
                    return True
                self._see_other(f"{back}&opened={quote(str(target))}")
                return True
            if path == "/do/step-aside":
                # Freed the port first, then stop: the launcher the user double-clicks has
                # to be able to bind 127.0.0.1:<port>.
                self._html(
                    render.render_notice(
                        "本实例已退出",
                        "端口已释放。现在双击桌面上的「文溯设置页」启动的实例会带完整权限，"
                        "概览里的「写权限」应显示「可删除」。",
                        "本页面之后不会再响应；关闭它即可。",
                    )
                )
                threading.Timer(0.6, _stop_soon).start()
                return True
            if path == "/do/tools":
                chosen = body.get("tools")
                names = chosen if isinstance(chosen, list) else ([chosen] if chosen else [])
                try:
                    settings.save({"mcpTools": names}, base)
                except OSError as error:
                    self._render("tools", message=f"保存失败：{error}")
                    return True
                self._see_other("/?tab=tools&saved=1")
                return True
            if path == "/do/capture":
                # Only the switch that is wired to the capture path is written here; the
                # other settings fields stay in the file untouched.
                patch: dict[str, Any] = {
                    "figures": str(body.get("figures") or "cdp"),
                    "libraryRoot": str(body.get("libraryRoot") or "").strip(),
                }
                # Search behaviour (ADR 0037): the values the GUI exposes as numbers are the
                # only way to change them — the tool surface deliberately has no such parameters.
                if body.get("wosMode"):
                    patch["wosMode"] = str(body.get("wosMode"))
                for key in ("fetchPerBatch", "capturePages"):
                    raw_value = body.get(key)
                    text_value = "" if raw_value is None else str(raw_value).strip()
                    if not text_value:
                        continue
                    try:
                        patch[key] = int(text_value)
                    except ValueError:
                        continue  # a non-number is ignored; the saved value stays in force
                try:
                    settings.save(patch, base)
                except OSError as error:
                    self._render("capture", message=f"保存失败：{error}")
                    return True
                self._see_other("/?tab=capture&saved=1")
                return True
            if path == "/do/clean-select":
                action = str(body.get("action") or "")
                page = max(1, int(str(body.get("page") or "1")))
                size = max(1, int(str(body.get("size") or "20")))
                chosen = _selection()
                if action == "clear":
                    chosen.clear()
                else:
                    # A form only carries the current page's boxes: drop the page's slugs
                    # from the selection and re-add the ones that came back checked. That
                    # is how a selection survives paging without any JavaScript.
                    raw_page = body.get("page_slugs")
                    on_page = (
                        raw_page if isinstance(raw_page, list) else ([raw_page] if raw_page else [])
                    )
                    chosen.difference_update(str(slug) for slug in on_page if slug)
                    chosen.update(slug for slug in chosen_slugs() if slug)
                if action == "select-page":
                    window = library_records(base)[(page - 1) * size : page * size]
                    chosen.update(str(record.get("slug") or "") for record in window)
                elif action == "select-all":
                    chosen.update(str(record.get("slug") or "") for record in library_records(base))
                elif action == "plan":
                    if not chosen:
                        self._render("clean", message="先勾选要删除的条目，或用「全选所有」")
                        return True
                    planned = library.plan(sorted(chosen), base)
                    # Same page, one button more: the toolbar turns into 确认 / 取消.
                    self._render(
                        "clean",
                        page=page,
                        size=size,
                        confirm_items=[
                            {"slug": item.slug, "path": str(item.path), "bytes": item.bytes}
                            for item in planned.items
                        ],
                    )
                    return True
                self._see_other(f"/?tab=clean&page={page}&size={size}")
                return True
            if path == "/do/clean-plan":
                chosen = _selection()
                if not chosen:
                    chosen.update(chosen_slugs())
                return self._show_plan(sorted(chosen))
            if path == "/do/inbox-plan":
                scope = str(body.get("scope") or "all")
                before = "" if scope == "all" else datetime.now().strftime("%Y-%m-%d")
                doomed = [
                    entry for entry in inbox.entries(base) if not before or entry["day"] < before
                ]
                total = sum(int(entry.get("bytes") or 0) for entry in doomed)
                label = "全部检索历史" if scope == "all" else f"{before} 之前的检索历史"
                return self._show_inbox_plan(label, scope, len(doomed), total, doomed)
            if path == "/do/inbox-clear":
                scope = str(body.get("scope") or "all")
                before = "" if scope == "all" else datetime.now().strftime("%Y-%m-%d")
                if str(body.get("confirm") or "") != library.CONFIRMATION:
                    self._see_other("/?tab=library&failed=" + quote("清理需要确认"))
                    return True
                report = inbox.clear(base, before=before, confirm=True)
                message = (
                    f"已清理 {report['removed']} 批，释放 {report['bytes'] / 1_048_576:.1f} MB"
                )
                self._see_other("/?tab=library&opened=" + quote(message))
                return True
            if path == "/do/clean":
                chosen = _selection()
                chosen.update(chosen_slugs())
                try:
                    result = library.remove(sorted(chosen), str(body.get("confirm") or ""), base)
                except (PermissionError, OSError) as error:
                    self._render("clean", message=f"删除失败：{error}")
                    return True
                gone = len(result["removed"])
                trouble = [f"{entry['slug']}：{entry['reason']}" for entry in result["failed"]]
                trouble += [f"{entry['slug']}：{entry['reason']}" for entry in result["rejected"]]
                if trouble:
                    # Never say "deleted" while the folder still exists: report what
                    # stayed behind and why.
                    self._render(
                        "clean",
                        message=f"已删 {gone} 项，另有 {len(trouble)} 项没删掉："
                        + "；".join(trouble[:5]),
                    )
                    return True
                _selection().clear()
                self._see_other(f"/?tab=clean&removed={gone}")
                return True
            return False

        def _show_plan(self, slugs: list[str]) -> bool:
            planned = library.plan(slugs, base)
            self._html(
                render.render_confirm(
                    [
                        {"slug": item.slug, "path": str(item.path), "bytes": item.bytes}
                        for item in planned.items
                    ],
                    [{"slug": slug, "reason": reason} for slug, reason in planned.rejected],
                    planned.bytes,
                )
            )
            return True

        def _show_inbox_plan(
            self,
            label: str,
            scope: str,
            count: int,
            total_bytes: int,
            doomed: list[dict[str, Any]],
        ) -> bool:
            """第二道确认：先说清"删几天、几批、多少 MB"，再让人按下删除 (§12.3)。"""

            items = [
                {
                    "slug": str(entry.get("records_id") or ""),
                    "path": f"{entry.get('day')}/{entry.get('records_id')}",
                    "bytes": entry.get("bytes"),
                }
                for entry in doomed[:200]
            ]
            self._html(
                render.render_confirm(
                    items,
                    [],
                    total_bytes,
                    action="/do/inbox-clear",
                    heading=f"确认清理：{label}（{count} 批）",
                    note=(
                        "清理的是本地检索副本，**文献库与未认领区不受影响**；"
                        "删掉后要再筛只能重新检索（花额度）。"
                    ),
                    extra_hidden={"scope": scope},
                )
            )
            return True

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            body = self._body()
            if path.startswith("/do/"):
                if self._form(path, body):
                    return
                self._error(HTTPStatus.NOT_FOUND, f"no such action: {path}")
                return
            if not self._same_origin():
                return
            if path == "/api/log":
                # The page reports its own JS errors here; without it a broken handler is
                # invisible in a browser the agent cannot see.
                message = body.get("message")
                try:
                    log_path = _log_path()
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    with log_path.open("a", encoding="utf-8") as handle:
                        handle.write(
                            f"{datetime.now(timezone.utc).isoformat()} PAGE {str(message)[:500]}\n"
                        )
                except OSError:
                    pass
                self._json(HTTPStatus.OK, {"ok": True})
                return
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
                target = (library.pages_root(base) / slug / "md" / "page.md").resolve()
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
                target = (
                    Path(raw) if isinstance(raw, str) and raw.strip() else library.pages_root(base)
                )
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
    `wensu ui` processes bound 19872 on Windows at once and the *oldest* answered every
    request, so a page reload could show a stale build. A second instance must fail to
    bind and say so instead.
    """

    allow_reuse_address = False
    daemon_threads = True


def create_server(port: int = DEFAULT_PORT, *, home: Path | None = None) -> UiServer:
    """Bind the loopback listener. `port=0` picks a free port (used by the tests)."""

    holder = {"port": port}
    handler = _handler_class(home, holder)
    httpd = _UiHttpServer(("127.0.0.1", port), handler)
    holder["port"] = int(httpd.server_address[1])
    return UiServer(server=httpd)


def _write_state(server: UiServer) -> None:
    directory = _state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": os.getpid(),
        "port": server.port,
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


def serve_ui(port: int | None = None, *, open_browser: bool = True) -> int:
    """Run the UI until interrupted. Returns a process exit code."""

    requested = (
        port if port is not None else int(os.environ.get(ENV_PORT, DEFAULT_PORT) or DEFAULT_PORT)
    )
    try:
        server = create_server(requested)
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
        # A read-only home must not stop the page: the state file only lets a second
        # `wensu ui` find the running one, it is not needed to serve.
        print(
            f"wensu ui: could not record {_ui_state_path()} ({error}); serving anyway",
            file=sys.stderr,
        )
    probe = writable_home()
    if not probe:
        # Measured 2026-12-04 on this machine: the folder's ACL grants the user full
        # control, PowerShell writes into it, but python.exe is refused with WinError 5 —
        # i.e. something outside this program (a security suite's document guard) is
        # blocking the interpreter. Say what to whitelist instead of guessing.
        print(
            "wensu ui: 警告——当前 Python 进程对 "
            f"{_pages_dir()} 没有写权限，删除文献、保存设置都会失败。\n"
            "          目录权限本身没问题：本机实测 cmd / PowerShell / node 都能写同一目录，\n"
            f"          只有这个解释器不行——{sys.executable}\n"
            "          换一个装了 wensu 的解释器即可（实测系统 Python 3.14 正常），\n"
            "          或双击项目里的「启动文溯设置页.cmd」，它优先用系统 Python。",
            file=sys.stderr,
        )
    print(f"wensu ui: 打开 {server.url}  （可存成书签，地址固定）")
    print("          Ctrl+C 结束；关闭页面不会影响 MCP 与命令行。", file=sys.stderr)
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
    args = parser.parse_args(argv)
    return serve_ui(args.port, open_browser=not args.no_open)
