"""One ordinary page_read per authorized case; diagnostics are child-process local."""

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
import subprocess
import sys
import time
from importlib.metadata import distribution
from pathlib import Path

import scholar_search
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from scholar_search.core.pageprobe import classify_mhtml

BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
VERSION = "0.14.65"
READINESS_ENV = "SCHOLAR_SEARCH_READINESS_BUDGET_MS"
CAPTURE_ENV = "SCHOLAR_SEARCH_SNAPSHOT_TIMEOUT_MS"
CASES = {
    "direct": ("10.1016/j.sna.2024.116038", {}),
    "readiness_exhausted": ("10.1016/j.cej.2023.144222", {READINESS_ENV: "50"}),
    "capture_timeout": ("10.1016/j.cej.2023.144222", {CAPTURE_ENV: "200"}),
}


def unpack(result):
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    return json.loads(next(item.text for item in result.content if item.type == "text"))


def audit_window(start, end):
    rows = []
    for line in (BASE / "audit/audit.jsonl").read_text(encoding="utf-8").splitlines()[-300:]:
        item = json.loads(line)
        if item.get("channel") == "page:elsevier" and start <= datetime.datetime.fromisoformat(item["ts"]).timestamp() <= end:
            rows.append(item)
    return rows


def assert_runtime(status):
    build = status["browser_profile"]["bridge_build"]
    assert status["version"] == VERSION and status["bridge_ready"] is True
    assert build["version"] == VERSION and build["host_version"] == VERSION
    assert build["worker"] == f"background-{VERSION}.js" and build["handshake"] == "ok"
    assert build["coordination_writable"] is True
    assert all(build["features"].get(k) == 1 for k in ["lease_control", "operation_receipts", "readiness_observe", "capture_receipts"])
    assert status["cooldown_until"] is None and status["quota_remaining"] >= 1
    assert status["browser_lock"] == "free" and not status["browser_busy"] and status["browser_lease"]["state"] == "free"


async def main(args):
    assert scholar_search.__version__ == VERSION
    assert Path(scholar_search.__file__).resolve().is_relative_to(BASE / f"installations/{VERSION}/venv")
    assert not (Path(scholar_search.__file__).parent / "core/page_warmup.json").exists()
    dist = distribution("wensu")
    verified = 0
    for row in csv.reader(dist.read_text("RECORD").splitlines()):
        if row[1].startswith("sha256="):
            actual = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(Path(dist.locate_file(row[0])).read_bytes()).digest()).rstrip(b"=").decode()
            assert actual == row[1], row[0]
            verified += 1
    out = Path(args.out).resolve()
    assert out.is_relative_to((BASE / "verification/2026-11-27").resolve())
    path = out / "acceptance.json"
    evidence = json.loads(path.read_text(encoding="utf-8"))
    assert not evidence.get("batch_stopped"), "Do not continue a stopped batch"
    assert args.case not in evidence["cases"], "Never repeat a case"
    order = list(CASES)
    assert all(name in evidence["cases"] for name in order[:order.index(args.case)])
    doi, overrides = CASES[args.case]
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop(READINESS_ENV, None)
    env.pop(CAPTURE_ENV, None)
    env.update(SCHOLAR_SEARCH_HOME=str(BASE), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    env.update(overrides)
    settings = subprocess.run([sys.executable, "-c", "import json; from scholar_search.core.config import readiness_budget_ms,snapshot_timeout_ms; print(json.dumps({'readiness_budget_ms':readiness_budget_ms(),'snapshot_timeout_ms':snapshot_timeout_ms()}))"], env=env, capture_output=True, text=True, check=True)
    case = {"request": {"doi": doi, "refresh": True}, "diagnostic_environment": overrides,
            "effective_config": json.loads(settings.stdout), "read_calls": 0}
    evidence["cases"][args.case] = case
    evidence["baseline"] = {"official_unpatched": True, "record_files_verified": verified, "python": sys.executable}
    params = StdioServerParameters(command=sys.executable, args=["-m", "scholar_search.cli", "serve", "--transport", "stdio"], env=env)
    try:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                before = unpack(await client.call_tool("status", {}))
                case["before"] = before
                assert_runtime(before)
                print(json.dumps({"case": args.case, "phase": "starting", "request": case["request"], "config": case["effective_config"]}), flush=True)
                started = time.time()
                case["started_at"] = started
                case["read_calls"] = 1
                path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
                reply = unpack(await client.call_tool("page_read", case["request"], read_timeout_seconds=datetime.timedelta(seconds=240)))
                ended = time.time()
                case.update(reply=reply, ended_at=ended, elapsed_seconds=round(ended-started, 3))
                print(json.dumps({"case": args.case, "phase": "reply", "reply": {k: reply.get(k) for k in [
                    "status", "terminal", "stage", "reason", "readiness", "capture_navigation", "navigation_id", "declared_doi", "full_text", "mhtml_path", "quota_charged", "operation_id", "job_id"]}}, ensure_ascii=True), flush=True)
                after = unpack(await client.call_tool("status", {}))
                case["after"] = after
                case["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
                case["actions"] = audit_window(started, ended)
                case["goto_count"] = sum(a.get("verb") == "goto" for a in case["actions"])
                checks = {"reported_quota_matches": reply.get("quota_charged") == case["quota_delta"],
                          "one_navigation": case["goto_count"] == 1,
                          "lock_free": after["browser_lock"] == "free", "lease_free": after["browser_lease"]["state"] == "free",
                          "not_busy": after["browser_busy"] is False}
                readiness = reply.get("readiness") or {}
                if args.case in {"direct", "readiness_exhausted"}:
                    checks.update(status_ok=reply.get("status") == "ok", terminal_ok=reply.get("terminal") == "ok",
                                  stage_publish=reply.get("stage") == "publish", observe_strategy=readiness.get("strategy") == "observe")
                    if args.case == "direct":
                        checks["navigation_matches"] = reply.get("capture_navigation") == "match"
                    else:
                        checks.update(budget_exhausted=readiness.get("budget_exhausted") is True, observing_state=readiness.get("state") == "observing")
                if reply.get("mhtml_path"):
                    capture = Path(reply["mhtml_path"])
                    sha = hashlib.sha256(capture.read_bytes()).hexdigest()
                    checks.update(file_exists=capture.is_file(), doi_directory=capture.parent.name == doi.replace("/", "_"),
                                  sha256_matches=sha == reply.get("capture_sha256"), declared_doi_matches=reply.get("declared_doi") == doi)
                    preserved = out / args.case / "page.mhtml"
                    preserved.parent.mkdir(exist_ok=True)
                    shutil.copy2(capture, preserved)
                    case["capture"] = {"path": str(capture), "bytes": capture.stat().st_size, "sha256": sha, "preserved": str(preserved)}
                    case["content_check"] = classify_mhtml(preserved, url=reply.get("captured_url") or "")
                    if reply.get("status") == "ok":
                        case["conversion"] = unpack(await client.call_tool("page2md", {"mhtml_path": str(preserved), "out_dir": str(out / args.case / "converted")}, read_timeout_seconds=datetime.timedelta(seconds=120)))
                elif args.case != "capture_timeout":
                    checks["file_exists"] = False
                if args.case == "capture_timeout":
                    checks.update(capture_stage=reply.get("stage") == "capture", capture_unconfirmed=reply.get("reason") == "capture_unconfirmed",
                                  terminal_timeout=reply.get("terminal") == "timeout", no_file=reply.get("mhtml_path") is None,
                                  one_quota=reply.get("quota_charged") == 1)
                    capture_timeout = reply.get("reason") == "capture_unconfirmed"
                    if capture_timeout:
                        operation_id = reply.get("operation_id") or (reply.get("evidence") or {}).get("operation_id")
                        last = after.get("last_job") or {}
                        if not operation_id and last.get("job_id") == reply.get("job_id"):
                            operation_id = last.get("operation_id")
                        case["operation_id"] = operation_id
                        checks["operation_id_available"] = bool(operation_id)
                        if operation_id:
                            case["receipt_queries"] = []
                            for query_index in range(2):
                                if query_index:
                                    print(json.dumps({"phase": "waiting_30_seconds_for_readonly_receipt_query"}), flush=True)
                                    await asyncio.sleep(30)
                                query = unpack(await client.call_tool("navigation_status", {"operation_id": operation_id}))
                                case["receipt_queries"].append({"seconds_since_read_reply": round(time.time()-ended, 3), "reply": query})
                                print(json.dumps({"phase": "receipt_query", "query_number": query_index+1, "reply": query}, ensure_ascii=True), flush=True)
                                if query.get("known") is not False:
                                    break
                            final_query = case["receipt_queries"][-1]["reply"]
                            operation = final_query.get("operation") or {}
                            checks.update(receipt_known=final_query.get("known") is True,
                                          receipt_is_snapshot=operation.get("action") == "snapshot",
                                          receipt_state_valid=operation.get("state") in {"settled", "unknown"},
                                          query_free=final_query.get("quota_charged") == 0)
                            final_status = unpack(await client.call_tool("status", {}))
                            case["after_queries"] = final_status
                            checks["queries_actual_quota_zero"] = final_status["quota_remaining"] == after["quota_remaining"]
                if reply.get("status") == "blocked" or reply.get("stage") == "wall" or after.get("cooldown_until"):
                    evidence["batch_stopped"] = {"case": args.case, "reason": "risk_or_verification"}
                elif reply.get("status") == "timeout" or reply.get("reason") in {"navigation_unconfirmed", "capture_unconfirmed"}:
                    evidence["batch_stopped"] = {"case": args.case, "reason": "unconfirmed_operation_no_further_reads"}
                case["checks"] = checks
                print(json.dumps({"phase": "finished", "case": args.case, "checks": checks, "quota_delta": case["quota_delta"],
                    "goto_count": case["goto_count"], "quota_remaining": after["quota_remaining"], "capture": case.get("capture"),
                    "content_check": case.get("content_check"), "batch_stopped": evidence.get("batch_stopped")}, ensure_ascii=True), flush=True)
    finally:
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / "actions.jsonl").write_text("".join(json.dumps({"acceptance_case": name, **a}, ensure_ascii=False)+"\n"
            for name, entry in evidence["cases"].items() for a in entry.get("actions", [])), encoding="utf-8")
        print(json.dumps({"evidence_path": str(path), "diagnostic_variables_written_globally": False}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--out", required=True)
    asyncio.run(main(parser.parse_args()))
