"""Native messaging host entry point.

Started by Edge/Chrome through a registry-registered manifest. It speaks the
native messaging protocol on stdin/stdout and a line-delimited JSON protocol
on a loopback TCP port for the MCP server.

stdout must carry protocol frames only; every diagnostic goes to stderr.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

from scholar_search import __version__ as VERSION
from scholar_search.adapters.bridge.host import BridgeHost, write_frame
from scholar_search.adapters.bridge.policy import TRUSTED_DOMAINS, narrow_domains
from scholar_search.core.config import ensure_host_runtime, host_runtime_dir
from scholar_search.core.lease import LeaseStore, archive_late_reply, lease_check

HOST_NAME = "com.scholar.search"
ENDPOINT_NAME = "bridge.json"


def _profile_dir() -> str | None:
    """The profile recorded in `browser.json`, as a hint and nothing more.

    This is deliberately **not** proof of which browser launched this host. The
    extension cannot report the path of the profile it runs in, and the launcher
    manifest is registered once per user, so every host on the machine reads the same
    file and would claim the same profile. An independent review showed exactly that:
    two simulated hosts both labelled `E:\\ProfileA` while only one of them was.

    A hint that can be wrong is worse than no hint if a client trusts it, so the
    client does not treat a match as identification — see `_candidates`. What this
    field is good for is telling a single-profile setup apart from a two-browser one.
    """

    try:
        from scholar_search.core import browser as browser_cfg

        recorded = browser_cfg.load()
    except Exception:
        # A host must start even if the config is unreadable; the field is advisory.
        return None
    return recorded.profile_dir if recorded is not None else None


def write_endpoint(port: int, token: str) -> Path:
    root = host_runtime_dir()
    payload = {
        "port": port,
        "token": token,
        "pid": os.getpid(),
        "started": time.time(),
        # Which browser profile this host was launched for. Without it a client that
        # opens two profiles sees two endpoints, takes whichever answers first, and a
        # search issued for one profile can read the other's page.
        "profile_dir": _profile_dir(),
    }
    encoded = json.dumps(payload)

    path = root / ENDPOINT_NAME
    path.write_text(encoded, encoding="utf-8")

    registry = root / "hosts"
    registry.mkdir(parents=True, exist_ok=True)
    (registry / f"bridge-{os.getpid()}.json").write_text(encoded, encoding="utf-8")
    return path


def clear_endpoint(path: Path) -> None:
    registry = host_runtime_dir() / "hosts" / f"bridge-{os.getpid()}.json"
    with contextlib.suppress(OSError):
        registry.unlink()
    with contextlib.suppress(OSError):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if int(payload.get("pid", -1)) == os.getpid():
            path.unlink()


# A request is one JSON line. Accepting an unbounded line means one client can make
# the host buffer without limit before it ever validates a token.
MAX_LINE_BYTES = 1_000_000


def serve_client(
    connection: socket.socket, host: BridgeHost, token: str, domains: tuple[str, ...]
) -> None:
    reader = connection.makefile("r", encoding="utf-8", newline="\n")
    try:
        while True:
            line = reader.readline(MAX_LINE_BYTES)
            if not line:
                break
            if not line.endswith("\n"):
                # The line reached the cap before a newline: refuse it rather than
                # grow the buffer. The connection is dropped because the stream is
                # no longer aligned on line boundaries.
                connection.sendall(b'{"ok":false,"error":"protocol.line_too_long"}\n')
                break
            if not line.strip():
                continue
            try:
                request = json.loads(line)
            except ValueError:
                connection.sendall(b'{"ok":false,"error":"protocol.json"}\n')
                continue

            if not secrets.compare_digest(str(request.get("token", "")), token):
                connection.sendall(b'{"ok":false,"error":"policy.token"}\n')
                continue

            if request.get("cmd") == "ping":
                connection.sendall(b'{"ok":true}\n')
                continue

            if request.get("cmd") == "info":
                # What is *running*, not what is installed: the host build and whatever the
                # extension said in its handshake. `status` reports both, because "the manifest
                # says 0.14.29" and "the worker runs 0.14.29" are different facts (audit D batch).
                # The handshake is performed here on purpose: a cold host used to answer with
                # nothing but its own version (retest 2026-11-26, §1).
                ensure = getattr(host, "ensure_handshake", None)
                if ensure is not None:
                    ensure()
                describe = getattr(host, "build_info", None)
                build = describe() if describe is not None else {}
                payload = {
                    "ok": True,
                    "host_version": VERSION,
                    "build": build if isinstance(build, dict) else {},
                    # This process runs at the browser's low integrity, so *its* answer is the
                    # evidence: lease records and late receipts are written here, and a medium-
                    # integrity probe from the kernel could never tell whether this one can
                    # (unverified.md §2). A write that fails silently is worse than a refusal.
                    "coordination_writable": _coordination_writable(),
                }
                connection.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
                continue

            if request.get("cmd") == "shutdown":
                connection.sendall(b'{"ok":true}\n')
                connection.close()
                # os._exit skips every finally block, so the endpoint file has to be
                # cleared by hand: a stale one makes the next client dial a dead port.
                with contextlib.suppress(OSError):
                    clear_endpoint(host_runtime_dir() / ENDPOINT_NAME)
                os._exit(0)

            action = request.get("action")
            params = request.get("params") or {}
            timeout_raw = request.get("timeout_ms", 15_000)
            try:
                timeout_ms = int(timeout_raw)
            except (TypeError, ValueError):
                connection.sendall(b'{"ok":false,"error":"policy.params"}\n')
                continue
            # 60 s fits a click that waits for a 1000-record export file (ADR 0024); every
            # other action is still capped at 15 s by the kernel and the params validator.
            if not 0 < timeout_ms <= 180_000:  # 与内核 HARD.max_download_wait_ms 对齐（ADR 0041）
                connection.sendall(b'{"ok":false,"error":"policy.deadline"}\n')
                continue
            if not isinstance(action, str) or not isinstance(params, dict):
                connection.sendall(b'{"ok":false,"error":"policy.params"}\n')
                continue

            requested_domains = request.get("domains")
            if isinstance(requested_domains, list):
                effective = narrow_domains(
                    (str(item) for item in requested_domains if item), domains
                )
                if not effective:
                    # A scope that survives nothing means "nothing is allowed". Passing it on as
                    # `None` used to fall back to the *default* trusted list and let the request
                    # through — the opposite of narrowing (audit 2026-11-26, F04). Fail closed.
                    connection.sendall(b'{"ok":false,"error":"policy.domains"}\n')
                    continue
            else:
                effective = domains

            reply = host.request(
                action,
                params,
                timeout_s=timeout_ms / 1000,
                domains=effective,
                request_id=str(request.get("id") or "") or None,
            )
            connection.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
    except OSError:
        pass
    finally:
        try:
            reader.close()
            connection.close()
        except OSError:
            pass


def start_tcp_server(
    host: BridgeHost, token: str, domains: tuple[str, ...]
) -> tuple[socket.socket, int]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = int(server.getsockname()[1])

    def accept_loop() -> None:
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            threading.Thread(
                target=serve_client,
                args=(connection, host, token, domains),
                daemon=True,
            ).start()

    threading.Thread(target=accept_loop, daemon=True, name="tcp-accept").start()
    return server, port


def _log(message: str) -> None:
    """Diagnostics go to a file because Chrome discards host stderr."""
    try:
        path = host_runtime_dir() / "logs" / "host.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def _handle_bridge_frame(message: dict[str, object]) -> bool:
    """The extension's alarm heartbeat (ADR 0042): log it, answer ok, consume it.

    This is the whole point of the heartbeat — `_log` writes the line whose
    timestamp the kernel reads as `bridge_last_seen`, so a worker woken by its
    alarm proves the bridge is alive without touching a page or spending quota.
    Not a verb: the action vocabulary stays closed; this is a host protocol
    command in the shape of `info`/`shutdown`, arriving over native messaging.
    """

    if message.get("cmd") != "heartbeat":
        return False
    _log("heartbeat")
    with contextlib.suppress(OSError, ValueError):
        write_frame(sys.stdout.buffer, {"type": "heartbeat_ack", "ok": True})
    return True


def read_endpoint() -> tuple[int, str] | None:
    path = host_runtime_dir() / ENDPOINT_NAME
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        return int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def retire_endpoint(endpoint: tuple[int, str] | None) -> None:
    """Ask the previous host to exit, so only the newest one survives."""

    if endpoint is None:
        return
    port, token = endpoint
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0) as sock:
            payload = json.dumps({"cmd": "shutdown", "token": token}) + "\n"
            sock.sendall(payload.encode("utf-8"))
    except OSError:
        pass


def prune_registry() -> None:
    """Drop registry files whose host no longer listens."""

    registry = host_runtime_dir() / "hosts"
    for path in registry.glob("*.json"):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
            with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=0.3):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            with contextlib.suppress(OSError):
                path.unlink()


def _apply_runtime_home() -> None:
    """Honour the HOME recorded at install time (browser env cannot set it)."""

    if os.environ.get("SCHOLAR_SEARCH_HOME"):
        return
    marker = Path(__file__).with_name("runtime-home.txt")
    try:
        home = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if home:
        os.environ["SCHOLAR_SEARCH_HOME"] = home


def _coordination_writable() -> bool:
    """Can *this* process write the lease records? Answered by writing one.

    A permission check (`os.access`) lies under Windows integrity levels, and the question is not
    "may I" but "did it work", so the probe creates and removes a real file in the directory the
    records live in. Failure is reported as `false`, never as an exception: the host must still
    answer `info` on a machine where the installer's ACL did not take.
    """

    try:
        root = LeaseStore().root
        root.mkdir(parents=True, exist_ok=True)
        probe = root / f".probe-{os.getpid()}.tmp"
        probe.write_text("wensu", encoding="utf-8")
        probe.unlink()
    except OSError:
        return False
    return True


def main() -> int:
    try:
        _apply_runtime_home()
        ensure_host_runtime()
        prune_registry()
        _log(f"start pid={os.getpid()} cwd={os.getcwd()}")
        # A reply that arrives after its caller gave up is the only evidence about whether the
        # browser navigated. Keep the facts; never hand them to the next caller (plan §二.3).
        lease_store = LeaseStore()
        host = BridgeHost(
            late_replies=lambda rid, message, action: archive_late_reply(
                lease_store, rid, message, action, at=time.time()
            ),
            # A frame whose lease was superseded is refused here, before it reaches the browser.
            lease_checker=lease_check,
            # ADR 0042: heartbeat frames are logged (and answered) by the host itself.
            frame_hook=_handle_bridge_frame,
        )
        token = secrets.token_urlsafe(24)
        domains = (
            tuple(item for item in os.environ.get("SCHOLAR_SEARCH_DOMAINS", "").split(",") if item)
            or TRUSTED_DOMAINS
        )

        previous = read_endpoint()
        server, port = start_tcp_server(host, token, domains)
        endpoint = write_endpoint(port, token)
        _ = previous  # kept for diagnostics; hosts no longer retire each other

        _log(f"ready port={port} endpoint={endpoint}")
        print(
            f"scholar-search host ready: 127.0.0.1:{port} ({endpoint})",
            file=sys.stderr,
            flush=True,
        )

        try:
            host.serve_extension()
        finally:
            _log("extension channel closed; shutting down")
            clear_endpoint(endpoint)
            server.close()
        return 0
    except BaseException as error:
        import traceback

        _log("fatal: " + "".join(traceback.format_exception(error)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
