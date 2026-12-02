"""Execute only the two public-MCP calls in codex-request-0.14.64.md."""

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
from importlib.metadata import distribution
from pathlib import Path

import scholar_search
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from scholar_search.core.pageprobe import classify_mhtml

VERSION = "0.14.64"
URL = "https://www.sciencedirect.com/science/article/pii/S1385894723029534"
DOI = "10.1016/j.cej.2023.144222"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
FEATURES = ("lease_control", "operation_receipts", "readiness_observe", "capture_receipts")


def unpack(result):
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    return json.loads(next(part.text for part in result.content if part.type == "text"))


def digest_json(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def audit_window(start, end):
    result = []
    path = BASE / "audit/audit.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines()[-300:]:
        item = json.loads(line)
        stamp = datetime.datetime.fromisoformat(item["ts"]).timestamp()
        if start <= stamp <= end and item.get("channel") == "page:elsevier":
            result.append(item)
    return result


def assert_runtime(status):
    build = status["browser_profile"]["bridge_build"]
    assert status["version"] == VERSION and status["bridge_ready"] is True
    assert build["worker"] == f"background-{VERSION}.js" and build["handshake"] == "ok"
    assert build["version"] == VERSION and build["host_version"] == VERSION
    assert build["coordination_writable"] is True
    assert all(build["features"].get(key) == 1 for key in FEATURES)
    assert status["cooldown_until"] is None
    assert status["browser_lock"] == "free" and not status["browser_busy"]
    assert status["browser_lease"]["state"] == "free"


async def main(args):
    assert scholar_search.__version__ == VERSION
    package = Path(scholar_search.__file__).resolve().parent
    assert package.is_relative_to(BASE / f"installations/{VERSION}/venv")
    assert not (package / "core/page_warmup.json").exists()
    dist = distribution("wensu")
    verified = 0
    for row in csv.reader(dist.read_text("RECORD").splitlines()):
        if row[1].startswith("sha256="):
            actual = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(Path(dist.locate_file(row[0])).read_bytes()).digest()).rstrip(b"=").decode()
            assert actual == row[1], row[0]
            verified += 1
    out = Path(args.out).resolve()
    assert out.is_relative_to((BASE / "verification/2026-11-27").resolve())
    evidence_path = out / "acceptance.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert args.phase not in evidence["calls"], "Never repeat an already attempted phase"
    old_reply = evidence["calls"].get("initial", {}).get("reply")
    old_digest = digest_json(old_reply) if old_reply else None
    if args.phase == "resume":
        assert args.human_confirmation and old_reply and old_reply.get("stage") == "wall"
        request = {"resume_job_id": old_reply["job_id"]}
    else:
        assert not evidence["calls"]
        request = {"url": URL, "refresh": True}
    call = {"request": request, "invocations": 0, "human_confirmation": args.human_confirmation}
    evidence["calls"][args.phase] = call
    evidence["baseline"] = {"official_unpatched": True, "record_files_verified": verified, "module": str(package)}
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.update(SCHOLAR_SEARCH_HOME=str(BASE), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    parameters = StdioServerParameters(command=sys.executable,
        args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"], env=environment)
    try:
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                tools = await client.list_tools()
                schema = next(t.inputSchema for t in tools.tools if t.name == "page_read")
                assert "resume_job_id" in schema["properties"]
                evidence["page_read_input_schema"] = schema
                before = unpack(await client.call_tool("status", {}))
                call["before"] = before
                assert_runtime(before)
                assert before["quota_remaining"] >= (1 if args.phase == "initial" else 0)
                print(json.dumps({"phase": args.phase + "_started", "request": request,
                                  "worker": before["browser_profile"]["bridge_build"]["worker"]}), flush=True)
                started = time.time()
                call["started_at"] = started
                call["invocations"] = 1
                # Persist before dispatch so an interrupted harness cannot issue this phase twice.
                evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
                reply = unpack(await client.call_tool("page_read", request, read_timeout_seconds=datetime.timedelta(seconds=240)))
                ended = time.time()
                call.update(reply=reply, ended_at=ended, elapsed_seconds=round(ended-started, 3))
                print(json.dumps({"phase": args.phase + "_reply", "reply": {k: reply.get(k) for k in [
                    "status", "terminal", "stage", "reason", "readiness", "waited", "wait_reason", "full_text", "full_text_reason",
                    "capture_navigation", "navigation_id", "declared_doi", "mhtml_path", "capture_sha256", "quota_charged", "job_id", "resumed_from"]}}, ensure_ascii=True), flush=True)
                after = unpack(await client.call_tool("status", {}))
                call["after"] = after
                call["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
                call["actions"] = audit_window(started, ended)
                call["goto_count"] = sum(item.get("verb") == "goto" for item in call["actions"])
                checks = {"quota_report_matches_actual": reply.get("quota_charged") == call["quota_delta"],
                    "lock_free": after["browser_lock"] == "free", "lease_free": after["browser_lease"]["state"] == "free",
                    "not_busy": after["browser_busy"] is False}
                if args.phase == "resume":
                    checks.update(zero_navigation=call["goto_count"] == 0,
                        zero_quota=reply.get("quota_charged") == 0 and call["quota_delta"] == 0,
                        resumed_from_matches=reply.get("resumed_from") == old_reply["job_id"],
                        new_job_id=bool(reply.get("job_id")) and reply["job_id"] != old_reply["job_id"],
                        initial_reply_preserved=digest_json(evidence["calls"]["initial"]["reply"]) == old_digest)
                if reply.get("mhtml_path"):
                    capture = Path(reply["mhtml_path"])
                    digest = hashlib.sha256(capture.read_bytes()).hexdigest()
                    checks.update(file_exists=capture.is_file(), under_home_pages=capture.resolve().is_relative_to((BASE / "pages").resolve()),
                        sha256_matches=digest == reply.get("capture_sha256"))
                    call["capture"] = {"path": str(capture), "bytes": capture.stat().st_size, "sha256": digest}
                    preserved = out / args.phase / "page.mhtml"
                    preserved.parent.mkdir(exist_ok=True)
                    shutil.copy2(capture, preserved)
                    assert hashlib.sha256(preserved.read_bytes()).hexdigest() == digest
                    call["content_check"] = classify_mhtml(preserved, url=reply.get("captured_url") or URL)
                    if reply.get("status") == "ok":
                        checks.update(terminal_ok=reply.get("terminal") == "ok", stage_publish=reply.get("stage") == "publish")
                        call["conversion"] = unpack(await client.call_tool("page2md", {
                            "mhtml_path": str(preserved), "out_dir": str(out / args.phase / "converted")},
                            read_timeout_seconds=datetime.timedelta(seconds=120)))
                    if args.phase == "initial" and reply.get("status") == "ok":
                        readiness = reply.get("readiness") or {}
                        checks.update(readiness_observe=readiness.get("strategy") == "observe",
                            valid_readiness_state=readiness.get("state") in {"candidate", "observing"},
                            readiness_budget_boolean=isinstance(readiness.get("budget_exhausted"), bool),
                            navigation_matches=reply.get("capture_navigation") == "match",
                            declared_doi_matches=reply.get("declared_doi") == DOI,
                            doi_directory=capture.parent.name == DOI.replace("/", "_"),
                            single_navigation=call["goto_count"] == 1, one_quota=reply.get("quota_charged") == 1)
                call["checks"] = checks
                print(json.dumps({"phase": args.phase + "_finished", "checks": checks,
                    "goto_count": call["goto_count"], "quota_delta": call["quota_delta"],
                    "quota_remaining": after["quota_remaining"], "content_check": call.get("content_check"),
                    "conversion": call.get("conversion")}, ensure_ascii=True), flush=True)
    finally:
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        action_path = out / "actions.jsonl"
        action_path.write_text("".join(json.dumps({"acceptance_phase": name, **row}, ensure_ascii=False) + "\n"
            for name, item in evidence["calls"].items() for row in item.get("actions", [])), encoding="utf-8")
        print(json.dumps({"evidence_path": str(evidence_path)}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["initial", "resume"])
    parser.add_argument("--out", required=True)
    parser.add_argument("--human-confirmation", default="")
    asyncio.run(main(parser.parse_args()))
