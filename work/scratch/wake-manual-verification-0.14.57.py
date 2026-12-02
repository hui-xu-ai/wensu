"""Wake the existing tool tab using official methods; never navigate or retry."""

from __future__ import annotations

import base64
import csv
import datetime
import hashlib
import json
import os
import shutil
import time
import uuid
from importlib.metadata import distribution
from pathlib import Path
from urllib.parse import urlparse

import scholar_search
from scholar_search.bootstrap import build_service
from scholar_search.core.contracts import Action, Plan
from scholar_search.core.pageprobe import citation_doi, classify_mhtml
from scholar_search.core.publishers import publisher_for_host
from scholar_search.core.service import _page_meta, _page_spec

VERSION = "0.14.57"
URL = "https://www.sciencedirect.com/science/article/pii/S1385894723029534"
BASE = Path(os.environ["LOCALAPPDATA"]) / "scholar-search"
OUT = BASE / "verification" / "2026-11-27" / f"wake-manual-{VERSION}-{uuid.uuid4().hex[:8]}"


def audit_since(start, end):
    path = BASE / "audit" / "audit.jsonl"
    selected = []
    for line in path.read_text(encoding="utf-8").splitlines()[-100:]:
        item = json.loads(line)
        try:
            timestamp = datetime.datetime.fromisoformat(item.get("ts", "")).timestamp()
        except ValueError:
            continue
        if start - 0.5 <= timestamp <= end + 0.5 and item.get("channel") == "page:elsevier":
            selected.append(item)
    return selected


def main():
    assert scholar_search.__version__ == VERSION
    package = Path(scholar_search.__file__).resolve().parent
    nav = package / "core" / "page_nav.py"
    expected = next(row[1] for row in csv.reader(distribution("wensu").read_text("RECORD").splitlines())
                    if row[0].replace("\\", "/") == "scholar_search/core/page_nav.py")
    actual = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(nav.read_bytes()).digest()).rstrip(b"=").decode()
    assert actual == expected and not (package / "core" / "page_warmup.json").exists()
    OUT.mkdir(parents=True, exist_ok=False)
    evidence = {"version": VERSION, "official_record_match": True,
                "workflow": "existing_tab_wait_then_snapshot_with_official_methods",
                "new_navigation_requested": False, "human_confirmation": "pending"}
    service = build_service()
    try:
        before = service.status()
        evidence["before"] = before
        build = (before.get("browser_profile") or {}).get("bridge_build") or {}
        assert before.get("version") == VERSION and before.get("bridge_ready") is True
        assert build.get("worker") == f"background-{VERSION}.js" and build.get("handshake") == "ok"
        assert before.get("cooldown_until") is None and before.get("browser_lock") == "free"
        assert (before.get("browser_lease") or {}).get("state") == "free"
        publisher = publisher_for_host("www.sciencedirect.com")
        assert publisher is not None
        spec = _page_spec(publisher)
        started = time.time()
        print(json.dumps({"phase": "wake_and_wait_started", "seconds_allowed": 10,
                          "navigation": False}, ensure_ascii=False), flush=True)
        # The same transaction pins the host and prevents another tool job from navigating
        # between the human clearing the gate and the capture.
        with service._browser_transaction():
            wait_start = time.monotonic()
            gate = service._await_gate_clear(publisher, spec)
            evidence["gate"] = gate
            evidence["gate_call_seconds"] = round(time.monotonic() - wait_start, 3)
            print(json.dumps({"phase": "wait_finished", "gate": gate,
                              "seconds": evidence["gate_call_seconds"]}, ensure_ascii=False), flush=True)
            if gate.get("cleared") is True:
                service._run(Plan(channel=spec.name, purpose="detail", actions=(Action("sleep", {"ms": 1200}),)), spec)
                saved = service._snapshot_locked(tab="work")
                evidence["snapshot"] = saved
                if saved.get("path"):
                    staged = Path(saved["path"])
                    captured_url = str(saved.get("url") or "")
                    declared = citation_doi(staged)
                    probe = classify_mhtml(staged, url=captured_url)
                    same_url = (urlparse(captured_url).hostname == urlparse(URL).hostname and
                                urlparse(captured_url).path.rstrip("/") == urlparse(URL).path)
                    same_doi = declared.casefold() == "10.1016/j.cej.2023.144222"
                    evidence["article_check"] = {"same_article_url": same_url,
                                                 "declared_doi": declared, "doi_matches": same_doi,
                                                 "classification": probe}
                    if same_url and same_doi and probe.get("status") != "blocked":
                        # This is the official snapshot publication path, not a new page_read.
                        published, digest = service._publish_page(staged, _page_meta(saved), "")
                        evidence["capture"] = {"path": str(published), "sha256": digest,
                                               "bytes": published.stat().st_size,
                                               "navigation_id": saved.get("navigation_id"),
                                               "tab_id": saved.get("tab_id")}
                        preserved = OUT / "capture" / "page.mhtml"
                        preserved.parent.mkdir(exist_ok=True)
                        shutil.copy2(published, preserved)
                        assert hashlib.sha256(preserved.read_bytes()).hexdigest() == digest
                    else:
                        assert staged.resolve().is_relative_to((BASE / "pages" / ".probe").resolve())
                        staged.unlink()
                        evidence["capture_rejected"] = True
        ended = time.time()
        after = service.status()
        evidence["after"] = after
        evidence["quota_delta"] = before["quota_remaining"] - after["quota_remaining"]
        evidence["audit"] = audit_since(started, ended)
        evidence["navigation_actions"] = sum(item.get("verb") == "goto" for item in evidence["audit"])
        assert evidence["navigation_actions"] == 0 and evidence["quota_delta"] == 0
        if evidence.get("capture") and evidence.get("article_check", {}).get("classification", {}).get("status") == "ok":
            evidence["conversion"] = service.page2md(mhtml_path=evidence["capture"]["path"], out_dir=str(OUT / "converted"))
        print(json.dumps({"phase": "finished", "gate": evidence.get("gate"),
                          "article_check": evidence.get("article_check"), "capture": evidence.get("capture"),
                          "conversion": evidence.get("conversion"), "quota_delta": evidence["quota_delta"],
                          "navigation_actions": evidence["navigation_actions"], "audit": evidence["audit"],
                          "browser_lock": after.get("browser_lock"), "browser_lease": after.get("browser_lease")},
                         ensure_ascii=False), flush=True)
    finally:
        path = OUT / "acceptance.json"
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"evidence_path": str(path)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
