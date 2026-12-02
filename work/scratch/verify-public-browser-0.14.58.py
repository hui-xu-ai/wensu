"""One official public-MCP article read; never retry or solve verification."""

from __future__ import annotations

import argparse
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
from importlib.metadata import distribution
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import scholar_search
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from scholar_search.core.page_nav import article_navigation

VERSION = "0.14.58"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
CASES = {
    "elsevier": (
        "https://www.sciencedirect.com/science/article/pii/S1385894723029534",
        "10.1016/j.cej.2023.144222",
    ),
    "mdpi": ("https://www.mdpi.com/1424-8220/26/4/1303", "10.3390/s26041303"),
}


def unpack(result):
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    for part in result.content:
        if part.type == "text":
            return json.loads(part.text)
    raise ValueError("No JSON response")


def audit_since(start, end):
    selected = []
    path = BASE / "audit/audit.jsonl"
    if not path.exists():
        return selected
    for line in path.read_text(encoding="utf-8").splitlines()[-150:]:
        item = json.loads(line)
        timestamp = datetime.datetime.fromisoformat(item["ts"]).timestamp()
        if start - 0.5 <= timestamp <= end + 0.5 and item.get("channel", "").startswith("page:"):
            selected.append(item)
    return selected


def official_baseline(url, publisher):
    assert scholar_search.__version__ == VERSION
    package = Path(scholar_search.__file__).resolve().parent
    assert package.is_relative_to(BASE / "installations" / VERSION / "venv")
    assert not (package / "core/page_warmup.json").exists()
    dist = distribution("wensu")
    verified = 0
    for row in csv.reader(dist.read_text("RECORD").splitlines()):
        if not row[1].startswith("sha256="):
            continue
        path = Path(dist.locate_file(row[0]))
        actual = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).rstrip(b"=").decode()
        assert actual == row[1], row[0]
        verified += 1

    class OfflineProbe:
        def _page_goto_params(self, target):
            return {"url": target}

    actions = article_navigation(OfflineProbe(), url, SimpleNamespace(name=publisher))
    assert len(actions) == 1 and actions[0].verb == "goto"
    return {"official_files_verified": verified, "private_table_present": False,
            "planned_goto_count": len(actions), "module": str(package)}


async def main(case):
    url, doi = CASES[case]
    out = BASE / "verification/2026-11-27" / f"public-{VERSION}-{case}-{uuid.uuid4().hex[:8]}"
    baseline = official_baseline(url, case)
    out.mkdir(parents=True, exist_ok=False)
    evidence = {"version": VERSION, "case": case, "request": {"url": url, "refresh": True},
                "baseline": baseline, "read_calls": 0, "human_confirmation": "pending"}
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.update(SCHOLAR_SEARCH_HOME=str(BASE), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    parameters = StdioServerParameters(command=sys.executable,
        args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"], env=environment)
    try:
        async with stdio_client(parameters) as (incoming, outgoing):
            async with ClientSession(incoming, outgoing) as client:
                await client.initialize()
                tools = await client.list_tools()
                evidence["page_read_input_schema"] = next(t.inputSchema for t in tools.tools if t.name == "page_read")
                before = unpack(await client.call_tool("status", {}))
                evidence["before"] = before
                build = before["browser_profile"]["bridge_build"]
                assert before["version"] == VERSION and before["bridge_ready"]
                assert build["worker"] == f"background-{VERSION}.js" and build["handshake"] == "ok"
                assert build["version"] == VERSION and build["host_version"] == VERSION
                assert "await_gate_clear" in build["capabilities"]
                assert before["browser_lock"] == "free" and not before["browser_busy"]
                assert before["browser_lease"]["state"] == "free"
                assert before["cooldown_until"] is None and before["quota_remaining"] >= 1
                print(json.dumps({"phase": "starting_public_page_read", "case": case,
                                  "baseline": baseline, "worker": build["worker"],
                                  "quota": before["quota_remaining"]}), flush=True)
                started = time.time()
                evidence["read_calls"] = 1
                result = unpack(await client.call_tool("page_read", evidence["request"]))
                ended = time.time()
                evidence.update(read=result, elapsed_seconds=round(ended-started, 3))
                print(json.dumps({"phase": "page_read_finished", "result": result}, ensure_ascii=False), flush=True)
                after = unpack(await client.call_tool("status", {}))
                evidence["after_read"] = after
                evidence["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
                evidence["audit"] = audit_since(started, ended)
                evidence["navigation_actions"] = sum(a.get("verb") == "goto" for a in evidence["audit"])
                waits = [a for a in evidence["audit"] if a.get("verb") == "await_gate_clear"]
                evidence["gate_wait"] = {"executed": bool(waits),
                    "duration_ms": [a.get("duration_ms") for a in waits],
                    "same_public_call_published": bool(waits) and result.get("terminal") == "ok" and result.get("stage") == "publish"}
                checks = {
                    "one_official_navigation": evidence["navigation_actions"] == 1,
                    "quota_matches_navigation": evidence["quota_delta"] == evidence["navigation_actions"],
                    "reported_quota_matches": result.get("quota_charged") == evidence["quota_delta"],
                    "lock_free": after["browser_lock"] == "free",
                    "lease_free": after["browser_lease"]["state"] == "free",
                    "not_busy": after["browser_busy"] is False,
                }
                if result.get("status") == "ok" and result.get("mhtml_path"):
                    capture = Path(result["mhtml_path"])
                    digest = hashlib.sha256(capture.read_bytes()).hexdigest()
                    checks.update(terminal_ok=result.get("terminal") == "ok", stage_publish=result.get("stage") == "publish",
                        capture_navigation_match=result.get("capture_navigation") == "match",
                        declared_doi_matches=result.get("declared_doi") == doi,
                        same_article_path=urlparse(result.get("captured_url", "")).path.rstrip("/") == urlparse(url).path.rstrip("/"),
                        doi_directory=capture.parent.name == doi.replace("/", "_"),
                        under_home_pages=capture.resolve().is_relative_to((BASE / "pages").resolve()),
                        sha256_matches=digest == result.get("capture_sha256"))
                    evidence["capture"] = {"path": str(capture), "bytes": capture.stat().st_size, "sha256": digest}
                    preserved = out / "capture/page.mhtml"
                    preserved.parent.mkdir(exist_ok=True)
                    shutil.copy2(capture, preserved)
                    assert hashlib.sha256(preserved.read_bytes()).hexdigest() == digest
                    cache_started = time.time()
                    cached = unpack(await client.call_tool("page_read", {"url": url}))
                    cache_ended = time.time()
                    evidence["cache_read"] = cached
                    evidence["cache_audit"] = audit_since(cache_started, cache_ended)
                    checks.update(cache_hit=cached.get("cached") is True, cache_zero_quota=cached.get("quota_charged") == 0,
                        cache_same_capture=cached.get("mhtml_path") == str(capture) and cached.get("capture_sha256") == digest,
                        cache_no_goto=not any(a.get("verb") == "goto" for a in evidence["cache_audit"]))
                    evidence["conversion"] = unpack(await client.call_tool("page2md", {
                        "mhtml_path": str(preserved), "out_dir": str(out / "converted")}))
                else:
                    evidence["stopped_after_unsuccessful_read"] = True
                evidence["checks"] = checks
                evidence["after"] = unpack(await client.call_tool("status", {}))
                print(json.dumps({"phase": "finished", "case": case, "checks": checks,
                    "gate_wait": evidence["gate_wait"], "quota_delta": evidence["quota_delta"],
                    "quota_remaining": evidence["after"]["quota_remaining"],
                    "conversion": evidence.get("conversion")}, ensure_ascii=False), flush=True)
    finally:
        path = out / "acceptance.json"
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"evidence_path": str(path)}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=CASES)
    asyncio.run(main(parser.parse_args().case))
