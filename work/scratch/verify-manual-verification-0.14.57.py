"""Official 0.14.57: one user-authorized manual verification and continuation test."""

from __future__ import annotations

import asyncio
import base64
import csv
import datetime
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse
from types import SimpleNamespace
from importlib.metadata import distribution

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import scholar_search
from scholar_search.core.page_nav import article_navigation

VERSION = "0.14.57"
URL = "https://www.sciencedirect.com/science/article/pii/S1385894723029534"
DECLARED_DOI = "10.1016/j.cej.2023.144222"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
OUT = BASE / "verification" / "2026-11-27" / f"manual-{VERSION}-{uuid.uuid4().hex[:8]}"


def unpack(result):
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    for item in result.content:
        if getattr(item, "type", "") == "text":
            return json.loads(item.text)
    raise ValueError("Missing JSON tool response")


def summarize(status):
    return {
        "version": status.get("version"),
        "bridge_ready": status.get("bridge_ready"),
        "bridge_build": (status.get("browser_profile") or {}).get("bridge_build"),
        "quota_remaining": status.get("quota_remaining"),
        "cooldown_until": status.get("cooldown_until"),
        "browser_busy": status.get("browser_busy"),
        "browser_lock": status.get("browser_lock"),
        "browser_lease": status.get("browser_lease"),
    }


def audit_for_window(start, end):
    path = BASE / "audit" / "audit.jsonl"
    selected = []
    if not path.is_file():
        return selected
    for line in path.read_text(encoding="utf-8").splitlines()[-100:]:
        item = json.loads(line)
        try:
            timestamp = datetime.datetime.fromisoformat(item.get("ts", "")).timestamp()
        except ValueError:
            continue
        if start - 0.5 <= timestamp <= end + 0.5 and item.get("channel") == "page:elsevier":
            selected.append(item)
    return selected


async def main():
    assert scholar_search.__version__ == VERSION
    assert "installations" in str(Path(scholar_search.__file__).resolve())
    package = Path(scholar_search.__file__).resolve().parent
    nav_file = package / "core" / "page_nav.py"
    assert not (package / "core" / "page_warmup.json").exists()
    record_text = distribution("wensu").read_text("RECORD")
    official_hash = next(
        row[1] for row in csv.reader(record_text.splitlines())
        if row[0].replace("\\", "/") == "scholar_search/core/page_nav.py"
    )
    actual_hash = "sha256=" + base64.urlsafe_b64encode(
        hashlib.sha256(nav_file.read_bytes()).digest()
    ).rstrip(b"=").decode("ascii")
    assert actual_hash == official_hash
    class OfflineProbe:
        def _page_goto_params(self, target):
            return {"url": target}
    planned = article_navigation(OfflineProbe(), URL, SimpleNamespace(name="elsevier"))
    assert len(planned) == 1 and planned[0].verb == "goto"
    baseline = {"kind": "official_unpatched", "navigation_record_match": True,
                "private_table_present": False, "planned_goto_count": len(planned),
                "navigation_module": str(nav_file)}
    OUT.mkdir(parents=True, exist_ok=False)
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment["SCHOLAR_SEARCH_HOME"] = str(BASE)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    evidence = {
        "version": VERSION, "python": sys.executable, "module": scholar_search.__file__,
        "request": {"url": URL, "refresh": True}, "read_calls": 0,
        "lease_mode": environment.get("SCHOLAR_SEARCH_LEASE_MODE", "observe"),
        "baseline": baseline,
        "test_scenario": "human_verification_within_official_10_second_wait",
    }
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"],
        env=environment,
    )
    try:
        async with stdio_client(parameters) as (incoming, outgoing):
            async with ClientSession(incoming, outgoing) as client:
                await client.initialize()
                before = unpack(await client.call_tool("status", {"brief": False}))
                evidence["before"] = before
                build = (before.get("browser_profile") or {}).get("bridge_build") or {}
                assert before.get("version") == VERSION and before.get("bridge_ready") is True
                assert build.get("worker") == f"background-{VERSION}.js"
                assert build.get("version") == VERSION and build.get("host_version") == VERSION
                assert build.get("handshake") == "ok"
                assert before.get("browser_lock") == "free" and before.get("browser_busy") is False
                assert (before.get("browser_lease") or {}).get("state") == "free"
                assert before.get("cooldown_until") is None
                assert isinstance(before.get("quota_remaining"), int) and before["quota_remaining"] >= 3
                print(json.dumps({"phase": "before", "baseline": baseline, "status": summarize(before)}, ensure_ascii=False), flush=True)
                evidence["read_calls"] = 1
                started_wall = time.time()
                started = time.monotonic()
                result = unpack(await client.call_tool("page_read", {"url": URL, "refresh": True}))
                ended_wall = time.time()
                evidence["elapsed_seconds"] = round(time.monotonic() - started, 3)
                evidence["started_at"] = started_wall
                evidence["finished_at"] = ended_wall
                evidence["read"] = result
                print(json.dumps({"phase": "read_finished", "seconds": evidence["elapsed_seconds"],
                                  "read": result}, ensure_ascii=False), flush=True)

                after = unpack(await client.call_tool("status", {"brief": False}))
                evidence["after"] = after
                evidence["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
                audit = audit_for_window(started_wall, ended_wall)
                evidence["audit"] = audit
                navigations = sum(item.get("event") == "action" and item.get("verb") == "goto" for item in audit)
                evidence["navigation_actions"] = navigations
                waits = [item for item in audit if item.get("verb") == "await_gate_clear"]
                evidence["gate_wait"] = {
                    "executed": bool(waits),
                    "duration_ms": [item.get("duration_ms") for item in waits],
                    "continued_to_publish": bool(waits) and result.get("terminal") == "ok" and result.get("stage") == "publish",
                    "human_completion_confirmation": "pending_user_confirmation",
                }
                evidence["official_single_navigation"] = navigations == 1
                (OUT / "actions.jsonl").write_text(
                    "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in audit), encoding="utf-8"
                )

                checks = {
                    "status_ok": result.get("status") == "ok",
                    "terminal_ok": result.get("terminal") == "ok",
                    "stage_publish": result.get("stage") == "publish",
                    "identity_url": result.get("identity") == "url",
                    "capture_navigation_match": result.get("capture_navigation") == "match",
                    "same_article_url": urlparse(result.get("captured_url") or "").path.rstrip("/") == urlparse(URL).path,
                    "declared_doi_matches": result.get("declared_doi") == DECLARED_DOI,
                    "lease_free": (after.get("browser_lease") or {}).get("state") == "free",
                    "lock_free": after.get("browser_lock") == "free",
                    "not_busy": after.get("browser_busy") is False,
                    "quota_matches_navigation_count": evidence["quota_delta"] == navigations,
                    "reported_quota_matches_actual": result.get("quota_charged") == evidence["quota_delta"],
                    "one_official_navigation": navigations == 1,
                }
                capture_path = result.get("mhtml_path")
                if capture_path:
                    capture = Path(capture_path)
                    digest = hashlib.sha256(capture.read_bytes()).hexdigest()
                    evidence["capture"] = {"path": str(capture), "sha256": digest,
                                           "bytes": capture.stat().st_size}
                    checks["mhtml_exists"] = capture.is_file()
                    checks["under_home_pages"] = capture.resolve().is_relative_to((BASE / "pages").resolve())
                    checks["doi_directory"] = capture.parent.name == "10.1016_j.cej.2023.144222"
                    checks["sha256_matches"] = digest == result.get("capture_sha256")
                    preserved = OUT / "capture" / "page.mhtml"
                    preserved.parent.mkdir(exist_ok=True)
                    shutil.copy2(capture, preserved)
                    assert hashlib.sha256(preserved.read_bytes()).hexdigest() == digest
                    evidence["preserved_capture"] = str(preserved)
                    (OUT / "capture-sha256.txt").write_text(digest + "  capture/page.mhtml\n", encoding="utf-8")
                else:
                    checks["mhtml_exists"] = False
                evidence["checks"] = checks
                operation_id = result.get("operation_id") or (result.get("evidence") or {}).get("operation_id")
                if operation_id:
                    evidence["operation_query"] = unpack(await client.call_tool(
                        "navigation_status", {"operation_id": operation_id}
                    ))
                print(json.dumps({"phase": "after", "status": summarize(after),
                                  "quota_delta": evidence["quota_delta"], "navigation_actions": navigations,
                                  "checks": checks, "capture": evidence.get("capture"),
                                  "operation_query": evidence.get("operation_query")}, ensure_ascii=False), flush=True)
                if result.get("terminal") == "ok" and capture_path:
                    evidence["conversion"] = unpack(await client.call_tool("page2md", {
                        "mhtml_path": str(capture_path), "out_dir": str(OUT / "converted")
                    }))
                    print(json.dumps({"phase": "converted_saved_capture",
                                      "conversion": evidence["conversion"]}, ensure_ascii=False), flush=True)
                print(json.dumps({"phase": "gate_summary", "gate_wait": evidence["gate_wait"],
                                  "read_calls": evidence["read_calls"]}, ensure_ascii=False), flush=True)
    finally:
        target = OUT / "acceptance.json"
        target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"evidence_path": str(target)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
