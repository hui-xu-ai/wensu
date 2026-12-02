"""Offline acceptance probes; runtime data stays in isolated temporary homes.

No browser is started and no website is accessed. Product code is not modified.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def payload(result):
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    for item in result.content:
        if getattr(item, "type", "") == "text":
            return json.loads(item.text)
    raise AssertionError("MCP result has no JSON payload")


def late_frame(store, operation_id, *, ok=True, error=None, data=None):
    from scholar_search.adapters.bridge.host import BridgeHost, write_frame
    from scholar_search.core.lease import archive_late_reply

    host = BridgeHost(
        stdin=io.BytesIO(),
        stdout=io.BytesIO(),
        late_replies=lambda rid, message, action: archive_late_reply(
            store, rid, message, action
        ),
    )
    host._handshaked = True
    timed_out = host.request(
        "goto", {"url": "https://pubs.acs.org/doi/10.1021/offline"},
        timeout_s=0.01, request_id=operation_id,
    )
    assert timed_out["error"] == "bridge.timeout", timed_out
    frames = io.BytesIO()
    write_frame(frames, {
        "type": "action_result", "id": operation_id, "ok": ok,
        "error": error, "data": data or {},
    })
    frames.seek(0)
    host._in = frames
    host.serve_extension()
    assert not host.orphans()
    return store.operation(operation_id)


def race_probe(store):
    from scholar_search.adapters.bridge.host import BridgeHost, write_frame
    from scholar_search.core.lease import archive_late_reply

    waiter_done = threading.Event()
    resume_waiter = threading.Event()
    frame_processed = threading.Event()
    allow_eof = threading.Event()
    operation_id = "probe-timeout-registration-gap"
    seen = []

    class PausedHost(BridgeHost):
        def _wait(self, request_id, deadline, action=""):
            value = super()._wait(request_id, deadline, action=action)
            if request_id == operation_id and value is None:
                waiter_done.set()
                assert resume_waiter.wait(3)
            return value

    class HoldEOF(io.BytesIO):
        def read(self, length=-1):
            if self.tell() == len(self.getbuffer()):
                frame_processed.set()
                assert allow_eof.wait(3)
            return super().read(length)

    frames = io.BytesIO()
    frame = {
        "type": "action_result", "id": operation_id, "ok": True,
        "data": {"navigation_id": "nav-gap", "tab_id": 42},
    }
    write_frame(frames, frame)
    write_frame(frames, frame)  # Duplicate delivery must not archive twice.

    def archive(rid, message, action):
        seen.append(rid)
        archive_late_reply(store, rid, message, action)

    host = PausedHost(
        stdin=HoldEOF(frames.getvalue()), stdout=io.BytesIO(), late_replies=archive,
    )
    host._handshaked = True
    host._pending["unrelated-next-waiter"] = None
    answers, failures = [], []

    def request():
        try:
            answers.append(host.request(
                "goto", {"url": "https://pubs.acs.org/doi/10.1021/offline"},
                timeout_s=0.01, request_id=operation_id,
            ))
        except BaseException as exc:
            failures.append(repr(exc))

    caller = threading.Thread(target=request)
    reader = threading.Thread(target=host.serve_extension)
    caller.start()
    try:
        assert waiter_done.wait(3)
        reader.start()
        assert frame_processed.wait(3)
        resume_waiter.set()
        caller.join(3)
        assert not caller.is_alive() and not failures, failures
        result = {
            "reply": answers[0],
            "archive_calls": len(seen),
            "archived": store.operation(operation_id) is not None,
            "orphan_still_registered": operation_id in host.orphans(),
            "unrelated_waiter_untouched": host._pending["unrelated-next-waiter"] is None,
        }
        assert result["reply"]["error"] == "bridge.timeout", result
        assert result["archive_calls"] == 1 and result["archived"], result
        assert not result["orphan_still_registered"], result
        assert result["unrelated_waiter_untouched"], result
    finally:
        resume_waiter.set()
        allow_eof.set()
        caller.join(3)
        if reader.ident is not None:
            reader.join(3)
    return result

def request_identity_probe():
    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.core.contracts import Action

    class Socket:
        sent = None

        def settimeout(self, value):
            pass

        def sendall(self, data):
            self.sent = json.loads(data)

    class Reader:
        def __init__(self, socket):
            self.socket = socket

        def readline(self):
            return json.dumps({
                "id": self.socket.sent["id"], "ok": False,
                "error": "bridge.timeout",
            }) + "\n"

    adapter = BridgeAdapter()
    socket = Socket()
    adapter._socket = socket
    adapter._reader = Reader(socket)
    outcome = adapter._send(Action("goto", {"url": "https://pubs.acs.org/"}), 20)
    assert outcome.data["operation_id"] == socket.sent["id"]
    return {
        "request_id_generated": bool(socket.sent["id"]),
        "outcome_data": dict(outcome.data),
        "outcome_error": outcome.error,
        "operation_id_exposed": "operation_id" in outcome.data,
    }


def adapter_error_probes():
    from scholar_search.adapters.bridge import BridgeAdapter
    from scholar_search.core.contracts import Action

    class Socket:
        sent = None
        def settimeout(self, value):
            pass
        def sendall(self, data):
            self.sent = json.loads(data)
        def close(self):
            pass

    class Reader:
        def __init__(self, socket, mode):
            self.socket, self.mode = socket, mode
        def readline(self):
            if self.mode == "timeout":
                raise TimeoutError("timed out")
            return json.dumps({
                "id": self.socket.sent["id"], "ok": True,
                "data": {"navigation_id": "nav-first", "tab_id": 41},
            }) + "\n"
        def close(self):
            pass

    def ready(mode):
        adapter = BridgeAdapter()
        socket = Socket()
        adapter._connect = lambda: None
        adapter._socket = socket
        adapter._reader = Reader(socket, mode)
        return adapter, socket

    action = Action("goto", {"url": "https://pubs.acs.org/"})
    adapter, socket = ready("timeout")
    timeout = adapter.execute(action, timeout_ms=20)
    assert timeout.data["operation_id"] == socket.sent["id"]
    timeout_fact = {
        "sent_id": socket.sent["id"], "error": timeout.error,
        "data": dict(timeout.data), "sent": True,
    }

    adapter, socket = ready("success")
    first = adapter.execute(action, timeout_ms=20)
    adapter.close()
    def no_connection():
        raise ConnectionError("no live native host found")
    adapter._connect = no_connection
    second = adapter.execute(action, timeout_ms=20)
    return timeout_fact, {
        "first_id": first.data["operation_id"],
        "second_id": second.data.get("operation_id"),
        "second_error": second.error,
        "second_action_sent": False,
        "reused_previous_id": second.data.get("operation_id") == first.data["operation_id"],
    }


async def verify(root):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    import scholar_search
    from scholar_search import bootstrap
    from scholar_search.core.lease import LeaseStore, Operation

    assert scholar_search.__version__ == "0.14.47"
    store = LeaseStore()
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"],
        cwd=str(ROOT), env=environment,
    )
    async with stdio_client(parameters) as (incoming, outgoing):
        async with ClientSession(incoming, outgoing) as client:
            await client.initialize()
            tools = await client.list_tools()
            assert "navigation_status" in {tool.name for tool in tools.tools}
            before = payload(await client.call_tool("status", {"brief": True}))
            missing = payload(await client.call_tool(
                "navigation_status", {"operation_id": "probe-never-existed"}
            ))
            assert missing["known"] is False
            assert missing["operation"]["navigation_issued"] is None
            assert missing["quota_charged"] == 0
            store.archive(Operation(
                operation_id="probe/collision", action="goto", state="settled",
                navigation_issued=True, quiescent=True, outcome="landed",
            ))
            collision = payload(await client.call_tool(
                "navigation_status", {"operation_id": "probe?collision"}
            ))

            slash = payload(await client.call_tool(
                "navigation_status", {"operation_id": "probe/collision"}
            ))
            for response in (collision, slash):
                assert response["known"] is False, response
                assert response["operation"]["navigation_issued"] is None, response
                assert response["quota_charged"] == 0
            lease = store.acquire(lease_id="probe-observe-lease", job_id="probe-observe-job")
            assert lease is not None
            assert store.record_operation(lease.lease_id, lease.fence, Operation(
                operation_id="probe-unresolved", action="goto", state="executing",
                navigation_issued=True,
            ))
            active = payload(await client.call_tool("status", {"brief": True}))
            assert active["version"] == "0.14.47"
            assert active["browser_busy"] is False
            assert active["browser_lock_held"] is False
            assert active["browser_lease"]["state"] == "active"
            assert active["browser_lease"]["admission_blocked"] is False
            full = payload(await client.call_tool("status", {"brief": False}))
            assert full["browser_busy"] is False
            assert full["browser_lease"]["admission_blocked"] is False
            store.finish(lease_id=lease.lease_id, fence=lease.fence, evidence="deadline_passed")
            unconfirmed = payload(await client.call_tool("status", {"brief": True}))
            assert unconfirmed["browser_lease"]["state"] == "unconfirmed"
            assert unconfirmed["browser_lease"]["admission_blocked"] is False

            late_frame(store, "probe-late-success", data={
                "navigation_id": "nav-late", "tab_id": 41,
                "navigation_attempts": 1,
            })
            late = payload(await client.call_tool(
                "navigation_status", {"operation_id": "probe-late-success"}
            ))
            assert late["known"] is True
            assert late["operation"]["navigation_issued"] is True
            assert late["operation"]["outcome"] == "landed"

            late_frame(store, "probe-late-domain", ok=False, error="policy.domain", data={
                "navigation_id": "nav-redirect", "tab_id": 43,
                "navigation_attempts": 1,
            })
            domain = payload(await client.call_tool(
                "navigation_status", {"operation_id": "probe-late-domain"}
            ))
            assert domain["operation"]["navigation_issued"] is True, domain
            assert domain["operation"]["outcome"] == "navigated_then_refused", domain
            race = race_probe(store)
            race_status = payload(await client.call_tool(
                "navigation_status", {"operation_id": "probe-timeout-registration-gap"}
            ))
            assert race_status["known"] is True, race_status
            assert race_status["operation"]["navigation_issued"] is True, race_status
            after = payload(await client.call_tool("status", {"brief": True}))
            assert before["quota_remaining"] == after["quota_remaining"]

    with patch.object(bootstrap.LeaseStore, "read", side_effect=PermissionError("offline")):
        unreadable = bootstrap._lease_summary()
    assert unreadable["admission_blocked"] is False
    assert unreadable["readable"] is False
    assert unreadable["error"] == "lease_state_unreadable"

    sys.path.insert(0, str(ROOT / "tests" / "unit"))
    sys.path.insert(0, str(ROOT / "tests"))
    from test_page_read import build_service

    fixture_dir = root / "home" / "fixture"
    fixture_dir.mkdir()
    from scholar_search.core.contracts import Action
    timeout_fact, reused = adapter_error_probes()
    first_url = "https://www.mdpi.com/"
    second_url = "https://www.mdpi.com/1424-8220/26/4/1303"
    actions = (Action("goto", {"url": first_url}), Action("goto", {"url": second_url}))
    service = build_service(fixture_dir, [[
        {"verb": "goto", "data": {"operation_id": "first-op", "url": first_url}},
        {"verb": "goto", "ok": False, "error": "bridge.timeout",
         "data": {"operation_id": "second-op"}},
    ]])
    with patch("scholar_search.core.service.article_navigation", return_value=actions):
        timed_out_read = service.read_page(doi="10.3390/s26041303", refresh=True)
    assert timed_out_read["reason"] == "navigation_unconfirmed", timed_out_read
    assert timed_out_read["operation_id"] == "second-op", timed_out_read
    assert timed_out_read["evidence"]["operation_id"] == "second-op", timed_out_read
    assert service.last_job()["operation_id"] == "second-op", service.last_job()
    host_timeout_last_job = service.last_job()

    socket_dir = root / "home" / "socket-fixture"
    socket_dir.mkdir()
    socket_service = build_service(socket_dir, [[{
        "verb": "goto", "ok": False, "error": timeout_fact["error"],
        "data": timeout_fact["data"],
    }]])
    socket_read = socket_service.read_page(doi="10.3390/s26041303", refresh=True)
    assert socket_read["operation_id"] == timeout_fact["sent_id"], socket_read
    assert socket_read["evidence"]["operation_id"] == timeout_fact["sent_id"], socket_read
    assert socket_service.last_job()["operation_id"] == timeout_fact["sent_id"]

    print(json.dumps({
        "tested_version": scholar_search.__version__,
        "module": str(Path(scholar_search.__file__).resolve()),
        "transport": "real MCP stdio; isolated home and browser-state",
        "missing_operation": missing,
        "nonexistent_alias_of_other_operation": collision,
        "slash_id": slash,
        "observe_status": {
            key: active[key] for key in ("version", "browser_busy", "browser_lock_held", "browser_lease")
        },
        "late_success": late,
        "observe_unconfirmed": unconfirmed["browser_lease"],
        "post_navigation_domain_error": domain,
        "late_reply_race": {**race, "query": race_status},
        "unreadable_lease_summary": unreadable,
        "adapter_identity": request_identity_probe(),
        "fixture_timeout_read": {
            key: timed_out_read.get(key) for key in (
                "status", "terminal", "stage", "reason", "operation_id", "evidence"
            )
        },
        "fixture_last_job": host_timeout_last_job,
        "socket_timeout_after_send": timeout_fact,
        "socket_timeout_read": socket_read,
        "pre_send_failure_after_previous_success": reused,
        "quota_before": before["quota_remaining"],
        "quota_after": after["quota_remaining"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="wensu-lease-receipt-01447-") as temporary:
        test_root = Path(temporary)
        os.environ["SCHOLAR_SEARCH_HOME"] = str(test_root / "home")
        os.environ["SCHOLAR_SEARCH_BROWSER_STATE"] = str(test_root / "browser-state")
        asyncio.run(verify(test_root))
