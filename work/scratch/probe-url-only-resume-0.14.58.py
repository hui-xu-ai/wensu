"""Offline replay only: stop at the first attempted goto, with no browser adapter."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import nullcontext
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import scholar_search
from scholar_search.core.pageprobe import citation_doi, classify_mhtml
from scholar_search.core.service import ScholarService

URL = "https://www.sciencedirect.com/science/article/pii/S1385894723029534"
DOI = "10.1016/j.cej.2023.144222"


class StoppedBeforeNavigation(BaseException):
    pass


class OfflineProbe(ScholarService):
    def __init__(self, fixture):
        # No real service, adapter, registry, quota file, or browser lock is constructed.
        self.fixture = fixture
        self.trace = []

    def _page_cache_get(self, url):
        return None

    def _page_cache_walled(self, url):
        return True

    def _browser_transaction(self):
        return nullcontext()

    def _snapshot_locked(self, **kwargs):
        self.trace.append("snapshot")
        return {"path": str(self.fixture), "url": URL, "title": "Fixture article"}

    def _run(self, plan, spec):
        self.trace.extend(a.verb for a in plan.actions)
        raise StoppedBeforeNavigation()


def main():
    assert scholar_search.__version__ == "0.14.58"
    out = Path(os.environ["LOCALAPPDATA"]) / "scholar-search/verification/2026-11-27" / f"offline-url-resume-0.14.58-{uuid.uuid4().hex[:8]}"
    out.mkdir(parents=True, exist_ok=False)
    fixture = out / "synthetic.mhtml"
    message = MIMEMultipart("related")
    message.attach(MIMEText(
        f'<html><head><meta name="citation_doi" content="{DOI}"></head>'
        '<body><h1>Fixture article</h1><section id="s1"><h2>1. Introduction</h2>'
        '<p>Synthetic article fixture.</p></section></body></html>', "html", "utf-8"))
    fixture.write_bytes(message.as_bytes())
    assert citation_doi(fixture) == DOI
    assert classify_mhtml(fixture, url=URL)["status"] == "ok"
    probe = OfflineProbe(fixture)
    try:
        probe._read_page(url=URL)
    except StoppedBeforeNavigation:
        pass
    else:
        raise AssertionError("Expected the URL-only resume path to reach goto in this version")
    assert probe.trace == ["snapshot", "goto"], probe.trace
    result = {"version": scholar_search.__version__, "module": scholar_search.__file__,
              "synthetic_case": "recent_wall_and_same_article_open_with_matching_declared_doi",
              "request": {"url": URL, "refresh": False}, "trace": probe.trace,
              "capture_discarded_before_goto": not fixture.exists(),
              "real_navigation_sent": False, "browser_adapter_constructed": False}
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({**result, "evidence": str(out / "result.json")}, ensure_ascii=True))


if __name__ == "__main__":
    main()
