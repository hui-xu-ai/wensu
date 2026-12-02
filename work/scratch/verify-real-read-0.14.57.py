"""0.14.57 acceptance: exactly one URL-only real read, without retry."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import scholar_search

VERSION = "0.14.57"
URL = "https://www.sciencedirect.com/science/article/pii/S1385894723029534"
DECLARED_DOI = "10.1016/j.cej.2023.144222"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
OUT = BASE / "verification" / "2026-11-27" / f"real-{VERSION}-{uuid.uuid4().hex[:8]}"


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
                print(json.dumps({"phase": "before", "status": summarize(before)}, ensure_ascii=False), flush=True)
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
    finally:
        target = OUT / "acceptance.json"
        target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"evidence_path": str(target)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
