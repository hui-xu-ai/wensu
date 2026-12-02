"""One authorized ScienceDirect read. No retries or CAPTCHA interactions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import scholar_search
from scholar_search.core.pageprobe import citation_doi, classify_mhtml

VERSION = "0.14.55"
URL = "https://www.sciencedirect.com/science/article/pii/S1385894723029534"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
OUT = BASE / "verification" / "2026-11-27" / f"wall-{VERSION}-{uuid.uuid4().hex[:8]}"
OLD_CAPTURE = BASE / "verification/2026-11-27/real-0.14.53-1a70620c/pages/10.3390_s26041303/page.mhtml"


def unpack(result):
    if isinstance(getattr(result, "structuredContent", None), dict):
        return result.structuredContent
    for item in result.content:
        if getattr(item, "type", "") == "text":
            return json.loads(item.text)
    raise ValueError("No JSON response")


def summary(status):
    profile = status.get("browser_profile") or {}
    return {
        "version": status.get("version"), "bridge_ready": status.get("bridge_ready"),
        "quota_remaining": status.get("quota_remaining"), "cooldown_until": status.get("cooldown_until"),
        "browser_busy": status.get("browser_busy"), "browser_lease": status.get("browser_lease"),
        "last_job": status.get("last_job"), "profile_dir": profile.get("profile_dir"),
        "bridge_build": profile.get("bridge_build"),
    }


async def main():
    assert scholar_search.__version__ == VERSION
    assert "installations" in str(Path(scholar_search.__file__).resolve())
    OUT.mkdir(parents=True, exist_ok=False)
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment["SCHOLAR_SEARCH_HOME"] = str(BASE)
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    evidence = {"version": VERSION, "python": sys.executable, "module": scholar_search.__file__,
                "url": URL, "read_calls": 0,
                "lease_mode": environment.get("SCHOLAR_SEARCH_LEASE_MODE", "observe")}
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"],
        env=environment,
    )
    try:
        async with stdio_client(parameters) as (incoming, outgoing):
            async with ClientSession(incoming, outgoing) as client:
                await client.initialize()
                before = unpack(await client.call_tool("status", {"brief": False}))
                evidence["before"] = summary(before)
                build = evidence["before"]["bridge_build"] or {}
                assert before["version"] == VERSION and before["bridge_ready"] is True
                assert build.get("worker") == f"background-{VERSION}.js"
                assert build.get("handshake") == "ok" and build.get("host_version") == VERSION
                assert build.get("coordination_writable") is True
                assert before.get("cooldown_until") is None and before.get("browser_busy") is False
                assert (before.get("browser_lease") or {}).get("state") == "free"
                assert isinstance(before.get("quota_remaining"), int) and before["quota_remaining"] >= 3
                print(json.dumps({"phase": "read_started", "url": URL, "before": evidence["before"]},
                                 ensure_ascii=False), flush=True)
                evidence["read_calls"] = 1
                start = time.monotonic()
                result = unpack(await client.call_tool("page_read", {"url": URL, "refresh": True}))
                evidence["elapsed_seconds"] = round(time.monotonic() - start, 3)
                evidence["read"] = result
                print(json.dumps({"phase": "read_finished", "seconds": evidence["elapsed_seconds"],
                                  "read": result}, ensure_ascii=False), flush=True)
                after = unpack(await client.call_tool("status", {"brief": False}))
                evidence["after"] = summary(after)
                evidence["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
                operation = result.get("operation_id") or (result.get("evidence") or {}).get("operation_id")
                if operation:
                    evidence["operation_query"] = unpack(await client.call_tool(
                        "navigation_status", {"operation_id": operation}
                    ))
                if result.get("mhtml_path"):
                    capture = Path(result["mhtml_path"])
                    evidence["capture"] = {
                        "path": str(capture), "bytes": capture.stat().st_size,
                        "sha256_matches": hashlib.sha256(capture.read_bytes()).hexdigest() == result.get("capture_sha256"),
                        "under_default_pages": capture.resolve().is_relative_to((BASE / "pages").resolve()),
                        "citation_doi": citation_doi(capture),
                    }
                print(json.dumps({"phase": "online_testing_stopped", "after": evidence["after"],
                                  "quota_delta": evidence["quota_delta"],
                                  "operation_query": evidence.get("operation_query"),
                                  "capture": evidence.get("capture")}, ensure_ascii=False), flush=True)

                # Prior MDPI findings are checked only against saved bytes, without opening the site.
                if OLD_CAPTURE.is_file():
                    converted = unpack(await client.call_tool("page2md", {
                        "mhtml_path": str(OLD_CAPTURE), "out_dir": str(OUT / "mdpi-offline")
                    }))
                    evidence["offline_conversion"] = converted
                    if converted.get("page_md"):
                        page = Path(converted["page_md"])
                        meta = json.loads((page.parent / "meta.json").read_text(encoding="utf-8"))
                        body = page.read_text(encoding="utf-8")
                        probe = classify_mhtml(OLD_CAPTURE, url="https://www.mdpi.com/1424-8220/26/4/1303")
                        evidence["offline_mdpi"] = {
                            "tables_rendered": meta.get("tables_rendered"), "table_rows": meta.get("table_rows"),
                            "coverage": meta.get("coverage"), "warnings": meta.get("warnings"),
                            "pdf_url": probe.get("pdf_url"), "citation_doi": citation_doi(OLD_CAPTURE),
                            "headers_present": {header: header in body for header in (
                                "Sample Composition", "Manufacturing Technique", "Tensile Strength (KPa)",
                                "Mean Absolute Angle Error (°)")},
                        }
                    print(json.dumps({"phase": "offline_mdpi_checked", "result": evidence.get("offline_mdpi"),
                                      "conversion": converted}, ensure_ascii=False), flush=True)
    finally:
        target = OUT / "acceptance.json"
        target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"evidence_path": str(target)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
