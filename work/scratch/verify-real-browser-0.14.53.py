"""One authorized real read through the installed wensu MCP, with no retries."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import scholar_search
from scholar_search.core.pageprobe import citation_doi

VERSION = "0.14.53"
DOI = "10.3390/s26041303"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
RUN_HOME = BASE / "verification" / "2026-11-27" / f"real-{VERSION}-{uuid.uuid4().hex[:8]}"


def unpack(result):
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    for item in result.content:
        if getattr(item, "type", "") == "text":
            return json.loads(item.text)
    raise ValueError("No JSON tool result")


def status_summary(status):
    return {
        key: status.get(key) for key in (
            "version", "bridge_ready", "quota_remaining", "cooldown_until",
            "browser_busy", "browser_lock_held", "browser_lease", "last_job",
            "browser_profile",
        )
    }


async def main():
    assert scholar_search.__version__ == VERSION
    assert "installations" in str(Path(scholar_search.__file__).resolve())
    RUN_HOME.mkdir(parents=True, exist_ok=False)
    (RUN_HOME / "host" / "hosts").mkdir(parents=True)
    shutil.copy2(BASE / "browser.json", RUN_HOME / "browser.json")
    # Endpoint credentials stay in the private runtime home, never in report output.
    if (BASE / "host" / "bridge.json").is_file():
        shutil.copy2(BASE / "host" / "bridge.json", RUN_HOME / "host" / "bridge.json")
    for source in (BASE / "host" / "hosts").glob("*.json"):
        shutil.copy2(source, RUN_HOME / "host" / "hosts" / source.name)

    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment["SCHOLAR_SEARCH_HOME"] = str(RUN_HOME)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    evidence = {
        "version": VERSION,
        "python": sys.executable,
        "module": scholar_search.__file__,
        "home": str(RUN_HOME),
        "doi": DOI,
        "lease_mode": environment.get("SCHOLAR_SEARCH_LEASE_MODE", "observe"),
        "read_calls": 0,
    }
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"],
        env=environment,
    )
    try:
        async with stdio_client(parameters) as (incoming, outgoing):
            async with ClientSession(incoming, outgoing) as client:
                await client.initialize()
                before = unpack(await client.call_tool("status", {"brief": False}))
                evidence["before"] = status_summary(before)
                build = (before.get("browser_profile") or {}).get("bridge_build") or {}
                assert before["version"] == VERSION
                assert before["bridge_ready"] is True
                assert build.get("host_version") == VERSION
                assert build.get("version") == VERSION
                assert build.get("worker") == f"background-{VERSION}.js"
                assert build.get("handshake") == "ok"
                assert before.get("cooldown_until") is None
                assert before.get("browser_busy") is False
                assert (before.get("browser_lease") or {}).get("state") == "free"
                assert isinstance(before.get("quota_remaining"), int) and before["quota_remaining"] >= 3
                print(json.dumps({"phase": "real_read_started", "home": str(RUN_HOME),
                                  "quota": before["quota_remaining"], "worker": build["worker"]}), flush=True)
                evidence["read_calls"] = 1
                started = time.monotonic()
                read = unpack(await client.call_tool("page_read", {"doi": DOI, "refresh": True}))
                evidence["elapsed_seconds"] = round(time.monotonic() - started, 3)
                evidence["read"] = read
                print(json.dumps({"phase": "real_read_finished", "read": read,
                                  "seconds": evidence["elapsed_seconds"]}, ensure_ascii=False), flush=True)

                after = unpack(await client.call_tool("status", {"brief": False}))
                evidence["after"] = status_summary(after)
                evidence["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
                operation_id = read.get("operation_id") or (read.get("evidence") or {}).get("operation_id")
                if operation_id:
                    evidence["operation_query"] = unpack(await client.call_tool(
                        "navigation_status", {"operation_id": operation_id}
                    ))

                # No further navigation on blocked/timeout/no-page; only local verification on success.
                if read.get("terminal") == "ok" and read.get("mhtml_path"):
                    capture = Path(read["mhtml_path"])
                    actual_hash = hashlib.sha256(capture.read_bytes()).hexdigest()
                    saved_doi = citation_doi(capture)
                    evidence["capture"] = {
                        "path": str(capture), "bytes": capture.stat().st_size,
                        "sha256": actual_hash,
                        "hash_matches": actual_hash == read.get("capture_sha256"),
                        "navigation_matches": read.get("capture_navigation") == "match",
                        "saved_citation_doi": saved_doi,
                        "doi_matches": saved_doi.casefold() == DOI.casefold(),
                        "declared_doi_in_response": read.get("declared_doi"),
                    }
                    evidence["conversion"] = unpack(await client.call_tool(
                        "page2md", {"mhtml_path": str(capture)}
                    ))
                print(json.dumps({"phase": "verification_finished", "quota_delta": evidence["quota_delta"],
                                  "capture": evidence.get("capture"),
                                  "conversion": evidence.get("conversion"),
                                  "operation_query": evidence.get("operation_query"),
                                  "after": evidence["after"]}, ensure_ascii=False), flush=True)
    finally:
        target = RUN_HOME / "acceptance.json"
        target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"evidence_path": str(target)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
