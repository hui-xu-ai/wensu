"""Service facade: the only entry point transports talk to.

It owns the request lifecycle (validate → plan → execute → parse → cache) and
never exposes browser details to callers.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_module
import json
import math
import os
import re
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, ClassVar, Literal, NamedTuple
from urllib.parse import urlparse

from .. import __version__, library
from ..adapters.bridge import BridgeAdapter
from . import config, librarydb, pending
from .cache import Cache
from .contracts import (
    Action,
    ActionOutcome,
    BrowserAdapter,
    Channel,
    ChannelManifest,
    Plan,
    Record,
    SearchPage,
    SearchQuery,
)
from .errors import (
    ActionError,
    BridgeError,
    ChannelError,
    LockUnavailable,
    ParseError,
    PolicyError,
    RiskBlocked,
    ScholarSearchError,
)
from .export import to_csv, to_endnote, to_markdown, to_ris
from .lease import LeaseStore, lease_mode, missing_features, readiness_supported
from .locking import interprocess_lock
from .page_nav import article_navigation
from .pageprobe import challenge_in_title, citation_doi, citation_fulltext_url, classify_mhtml
from .params import MAX_SLEEP_MS
from .planner import Planner
from .policy import NETWORK_VERBS, PolicyEngine
from .publishers import PUBLISHERS, Publisher, publisher_for_doi, publisher_for_host
from .registry import ChannelRegistry, ChannelSpec
from .risk import RISK_TITLE_MARKERS, RiskGuard

# How long one slice of a result-list wait may be when the channel can also be asked what the
# page says. It is the price of noticing "the site already answered" late: on the happy path
# nothing changes (the first slice succeeds), and a slow-but-real page pays one free read per
# slice. Measured 2026-11-25: the alert is not in the DOM when the click returns, so a single
# check right after the click finds nothing and the refusal still costs the whole budget.
ANSWER_SLICE_MS = 1_200
# Article bodies paint after the load event; a capture taken too early holds only the
# highlights. Both waits are clamped by the extension to 3 s per action.
_ARTICLE_SETTLE_MS = 2_500
# ADR 0031: observation budgets. The first is how long tab metadata may be watched before the
# capture happens anyway; the second keeps a single observation RPC well inside the host limit.
_OBSERVE_RPC_MS = 8_000
# Waits between re-captures. Increasing on purpose: the first look is already 2.5 s after the
# load event, and a page that is still painting needs the later, longer looks to be worth a
# second file — three captures cover ~12.5 s, which is where the observed articles arrived
# (3–11 s). Writing fewer, better-spaced captures keeps the disk churn down without giving up
# the tail: a fixed 2.5 s × 6 wrote twice as much for no extra coverage (2026-12-09).
_RECAPTURE_WAITS_MS = (4_000, 6_000)


def _classify_saved(saved: dict[str, Any], *, url: str = "") -> dict[str, Any]:
    """Probe whatever the capture wrote; a missing file is `not_written`, never `ok`."""

    path = Path(str(saved.get("path") or ""))
    if path.is_file():
        return classify_mhtml(path, url=url)
    return {
        "status": "no_html",
        "reason": "not_written",
        "sections": 0,
        "headings": 0,
        "paywall_hits": 0,
    }


def _still_rendering(probe: dict[str, Any]) -> bool:
    """No article body **and** no sign-in prompt: the page is late, not closed.

    A challenge wall (`blocked` / `challenge`) is never a late page: the second snapshot
    would be a second fetch of the wall, which ADR 0004 forbids.

    `headings` used to be part of this test, and that is exactly how a client-rendered shell
    passed as finished: a Next.js page paints its menu and footer (with headings) long before
    the article body, so the read kept a 617 KB frame instead of the 9.4 MB article behind it
    (2026-12-09, `10.1089/soro.2019.0115`: the API returns the full page in ~100 ms; we simply
    asked too early, once). The caller now re-captures a bounded number of times and keeps the
    richest result, so `headings` no longer has to decide.
    """

    return (
        probe.get("status") == "no_html"
        # `pdf_only` is excluded: that page will never grow a body, and a re-capture would only
        # burn time. `not_written` is included: a capture that wrote nothing may still be late.
        and probe.get("reason") in {"abstract_only", "paywall", "not_written"}
        # A blocking marker means the body is behind a wall, so no amount of waiting helps;
        # a soft one ("institutional access") is printed on pages that are still painting.
        and not probe.get("blocking_hits")
    )


def _capture_rank(probe: dict[str, Any]) -> tuple[int, int, int]:
    """How much of the article a capture holds: body first, then sections, then words."""

    return (
        1 if probe.get("status") == "ok" else 0,
        int(probe.get("sections") or 0),
        int(probe.get("prose_words") or 0),
    )


def _page_next(probe: dict[str, Any]) -> str:
    """What the caller should do next, in the state the page was actually in.

    A paywall or an abstract-only page is almost always a *session* problem: the page was
    opened without the reader's institutional access. Telling the caller to "offer the PDF
    route" hides the one action that fixes it — ask the user to sign in, then read again.
    A challenge wall is different: it is the *site* asking for a person, so the user has to
    finish it in the browser, and nothing may be fetched until then. The tool never retries
    by itself (ADR 0004).
    """

    status = probe.get("status")
    reason = probe.get("reason")
    if status == "ok":
        return (
            "the page was converted as part of this read: read `md.page_md` (see `md.coverage` "
            "and `md.warnings` before quoting numbers). `page2md` is no longer a separate tool."
        )
    if status == "blocked":
        return (
            "the publisher challenged this browser and the tab is already on it: ask the user to "
            "finish the check in that window, then call `page_read` again — a solved wall is read "
            "from the open tab at 0 quota. `snapshot` is also free but captures whichever tab is "
            "in front."
        )
    if status == "no_html" and reason == "doi_not_found":
        return (
            "the DOI did not resolve: the publisher answered with its own 'no such DOI' page, so "
            "nothing was kept and only the navigation is charged (1 unit). Check the identifier "
            "itself — a mistyped or not-yet-indexed DOI lands here; signing in will not change it."
        )
    if status == "no_html" and reason == "pdf_only":
        # Deliberately no "use `pdf_url`" advice: fetching that file is the one thing this
        # project does not do (AGENTS.md §1 — no PDF download, no PDF endpoint). The article
        # is readable, just not by us, so the caller is told what to do instead of what we
        # will not do.
        return (
            "this page offers the article only as a PDF, and wensu does not download PDFs "
            "(read-only by design). Open `pdf_url` yourself and read it there."
        )
    if status == "no_html" and reason in {"paywall", "abstract_only"}:
        return (
            "no full text on this page, which is not the same as no access: the site may want a "
            "subscription, or may publish only an abstract for this article. Try another source, "
            "or open the publisher page yourself and use `snapshot` + `page2md`."
        )
    return "no full text on the page: offer the PDF route instead"


def _network_actions(actions: Sequence[Action]) -> int:
    """How many of these actions the policy would bill: one unit per network verb that runs."""

    return sum(1 for action in actions if action.verb in NETWORK_VERBS)


# The steps a read can stop at, in the order they happen. `render` is the old name for "the page
# arrived but nothing usable came of it"; it stays for cached answers written by older builds.
_PAGE_STAGES = frozenset({"cache", "navigate", "wall", "capture", "identity", "publish", "render"})


def _page_stage(payload: dict[str, Any]) -> str:
    """Which step the read stopped at: `cache|navigate|wall|capture|identity|publish`.

    Derived from the answer's own fields, so every exit is covered without each exit having to
    remember to label itself — the failure mode this field exists to prevent.

    An explicit `stage` on the payload wins. The derivation cannot tell *which* timeout this is:
    a capture that timed out looked exactly like a navigation that never confirmed, so it was
    reported as `navigate` — "the page never arrived" for a page that had arrived and been
    captured (review of the readiness plan, 2026-11-27). Exits that know their stage say it.
    """

    explicit = payload.get("stage")
    if isinstance(explicit, str) and explicit in _PAGE_STAGES:
        return explicit
    if payload.get("cached"):
        return "cache"
    status = str(payload.get("status") or "")
    reason = str(payload.get("reason") or "")
    if status == "blocked" or reason == "challenge":
        return "wall"
    if reason in {"capture_mismatch", "unverified_capture"}:
        return "identity"
    if status == "unsupported_site":
        return "navigate"
    # A navigation that never confirmed sits at `navigate`, not at a render it never reached.
    if status == "timeout" or reason == "navigation_unconfirmed":
        return "navigate"
    if status == "ok":
        return "publish" if payload.get("mhtml_path") else "capture"
    if status == "no_page":
        return "navigate"
    return "capture" if payload.get("mhtml_path") else "render"


def _page_terminal(payload: dict[str, Any]) -> str:
    """One word for how the read ended, so a caller branches on it instead of on a status.

    `ok` — the body was read; `partial` — a page was read but not the article's body;
    `blocked` — a human has to act; `timeout` / `no_page` / `unsupported_site` as they say.
    """

    status = str(payload.get("status") or "")
    reason = str(payload.get("reason") or "")
    code = str(payload.get("code") or "")
    if status == "ok":
        return "ok"
    if status == "blocked" or "RISK_" in code:
        # `verification_timeout` is the only "we asked and waited" outcome; a wait that could not
        # run at all (`gate_wait_unavailable`) stays `blocked` — a build problem, not a slow click.
        return "timeout" if reason == "verification_timeout" else "blocked"
    if "timeout" in reason or "timeout" in code.casefold():
        return "timeout"
    # A navigation the bridge gave up on: the tab may still land, so this is a timeout, not "a
    # page without a body" (ADR 0030, second slice).
    if status == "timeout" or reason == "navigation_unconfirmed":
        return "timeout"
    if status == "unsupported_site":
        return "unsupported_site"
    if status == "no_page":
        return "no_page"
    return "partial"


def _page_evidence(payload: dict[str, Any]) -> dict[str, Any]:
    """What was observed, quoted rather than summarised — the answer to "why did it stop?"."""

    evidence: dict[str, Any] = {}
    for key in (
        "title",
        "captured_url",
        "final_url",
        "declared_doi",
        "identity",
        "prose_words",
        "sections",
        "navigation_attempts",
        "tab_id",
        "navigation_id",
        "operation_id",
    ):
        value = payload.get(key)
        if value not in (None, "", 0):
            evidence[key] = value
    return evidence


def _navigation_unconfirmed(
    *,
    code: str,
    operation_id: str,
    doi: str,
    publisher: str,
    target: str,
    error: str,
    issued: bool | None = None,
) -> dict[str, Any]:
    """The answer for a navigation that may still land.

    `issued` is the only thing allowed to produce "it was not issued, ask again": `False` means the
    frame provably never left (a pre-dispatch failure), and `None` — the normal case for every
    bridge timeout, including `TimeoutError("timed out")` whose text contains no "timeout" — stays
    unconfirmed, because a second navigation while the first may still land is the failure this
    whole field exists to prevent (retest 2026-11-27, F47-01).
    """

    not_issued = issued is False
    return {
        "status": "error" if not_issued else "timeout",
        "reason": code if not_issued else "navigation_unconfirmed",
        "stage": "navigate",
        "doi": doi,
        "publisher": publisher,
        "final_url": target,
        "mhtml_path": None,
        "bytes": 0,
        "operation_id": operation_id or None,
        "unconfirmed": not not_issued,
        "error": error,
        "quota_charged": 0,
        "quota_reason": "unknown",
        "next": (
            "the action never left this machine (pre-dispatch failure): asking again is safe."
            if not_issued
            else (
                "the navigation was not confirmed: the tab may still land. Check "
                "`status.browser_busy` (and the tab) before asking again — a second navigation "
                "while this one is in flight is what makes captures untrustworthy. Ask "
                "`navigation_status` with `operation_id` once you have one."
            )
        ),
    }


def _page_full_text(payload: dict[str, Any]) -> dict[str, Any]:
    """Say whether the full text was actually read, in a field worth branching on.

    `status` / `reason` keep their meanings — `no_html` still covers every "no article body"
    case — but a caller that only reads them cannot tell a paywall from a PDF-only landing page
    from a site that never serves HTML (2026-11-26 report: all three were reported as "no
    institutional access"). `full_text` answers the one question that was actually asked.
    """

    if str(payload.get("status") or "") == "ok":
        return {**payload, "full_text": True}
    reason = str(payload.get("reason") or payload.get("status") or "").strip()
    return {**payload, "full_text": False, "full_text_reason": reason or "unknown"}


def _mentions_risk(title: str) -> bool:
    """Does this title carry one of the kernel's risk markers (`core/risk.py`, single source)?"""

    text = (title or "").casefold()
    return bool(text) and any(marker.casefold() in text for marker in RISK_TITLE_MARKERS)


def _charged_units(outcomes: Sequence[ActionOutcome]) -> int:
    """What the policy actually billed: one unit per network action that ran.

    The answer used to say `1` for every wall, while a read that navigates through the
    publisher's home page first runs two `goto`s and is billed two (measured 2026-11-26: the
    answer said 1, the quota dropped by 2, and `audit.jsonl` held two `goto` lines).
    """

    return sum(1 for outcome in outcomes if outcome.action.verb in NETWORK_VERBS) or (
        1 if outcomes else 0
    )


@dataclass(frozen=True)
class _FollowResult:
    """What one full-text follow-up did: its actions, its risk state, its capture.

    Every field is reported, because the caller has to be able to tell "the second look found
    nothing" from "the site refused and the ledger was charged" (audit 2026-11-26, F07).
    """

    outcomes: Sequence[ActionOutcome]
    saved: dict[str, Any] | None = None
    probe: dict[str, Any] | None = None
    final_url: str = ""
    blocked: dict[str, Any] | None = None
    charged: int = 0


def _page_cached_payload(
    cached: dict[str, Any], identifier: str, publisher: Publisher, target: str
) -> dict[str, Any]:
    """The answer for a page that is already on disk — one shape, used by both call sites.

    Idempotent on purpose: the page is already captured, so navigating again could only replace
    a good capture with whatever the publisher serves now. The verdict travels with the capture:
    an answer that drops `captured_url`, `judge` or `prose_words` forces the caller to trust it,
    and filling `final_url` with the *requested* address hides where the page actually was
    (audit F13).
    """

    return {
        "status": "ok",
        "cached": True,
        "doi": identifier,
        "publisher": publisher.name,
        "final_url": str(cached.get("final_url") or target),
        "captured_url": str(cached.get("captured_url") or ""),
        "reason": str(cached.get("reason") or ""),
        "prose_words": cached.get("prose_words"),
        "judge": cached.get("judge"),
        "capture_sha256": cached.get("capture_sha256"),
        "mhtml_path": str(cached.get("mhtml_path") or ""),
        "bytes": cached.get("bytes"),
        "headings": cached.get("headings"),
        "title": str(cached.get("title") or ""),
        "quota_charged": 0,
        "quota_reason": "cache_hit",
        "next": _page_next({"status": "ok"}),
    }


_DOI_IN_URL = re.compile(r"10\.\d{4,9}/[^\s?#'\"]+", re.IGNORECASE)


def _is_home_page(url: str) -> bool:
    """Is this the site's front page rather than an article (no path, or one bare segment)?"""

    path = urlparse(url).path or "/"
    return path in {"", "/"} or len([part for part in path.split("/") if part]) <= 0


def _page_identity(
    captured_url: str,
    declared_doi: str,
    identifier: str,
    requested_url: str = "",
) -> tuple[bool, str]:
    """(refused, evidence) — is this capture the article that was asked for?

    Three strengths of evidence, because publisher attribution is not article identity (audit
    2026-11-26, R31-03: a Wiley request answered with another Wiley DOI passed on the host alone):

    * `declared` — the page prints the DOI that was asked for;
    * `url` — the address carries that DOI, or (URL-only request) the article identity the caller
      named;
    * `publisher_only` — neither, but nothing contradicts it either: ScienceDirect addresses an
      article by PII and a legitimate page can hold no DOI anywhere, so silence is not proof of
      the wrong article;
    * `mismatch` — the page prints or carries a *different* DOI or a *different* article identity,
      which is positive proof that it is another article, and the only case that refuses.

    A URL-only request has no DOI to compare against, and comparing a declared DOI with an empty
    string refused a correct ScienceDirect capture whose address and PII both matched
    (real-browser acceptance 2026-11-27, F55-01). In that case the address is the constraint.
    """

    if not identifier:
        return _url_identity(captured_url, requested_url)
    wanted = identifier.casefold()
    if declared_doi:
        return (False, "declared") if declared_doi.casefold() == wanted else (True, "mismatch")
    found = _DOI_IN_URL.search(captured_url or "")
    if found:
        matched = found.group(0).casefold().startswith(wanted)
        return (False, "url") if matched else (True, "mismatch")
    return (False, "publisher_only")


# The article identity a publisher prints in its own paths: Elsevier's PII, and the ids other
# publishers use in place of one. Two addresses with the same token are the same article.
_ARTICLE_TOKEN = re.compile(
    r"/(?:pii|doi/(?:abs|full|pdf|epdf)?/?|article/(?:abs/)?|abs/)([A-Za-z0-9()\-._/]+)",
    re.IGNORECASE,
)


def _url_identity(captured_url: str, requested_url: str) -> tuple[bool, str]:
    """Compare two addresses as *articles* when no DOI was asked for.

    Refusing here needs positive proof, exactly like the DOI branch: a different article token, on
    the same publisher, in both addresses. Tolerating the rest keeps a legitimate capture (a
    landing page that redirects to a `/full` view, a locale prefix) from being thrown away.
    """

    captured = (captured_url or "").strip()
    requested = (requested_url or "").strip()
    if not captured:
        return (False, "publisher_only")
    if not requested:
        return (False, "url")
    if captured.split("?")[0].rstrip("/") == requested.split("?")[0].rstrip("/"):
        return (False, "url")
    asked = _ARTICLE_TOKEN.search(requested)
    got = _ARTICLE_TOKEN.search(captured)
    if asked and got and asked.group(1).casefold() != got.group(1).casefold():
        return (True, "mismatch")
    return (False, "url")


def _page_evidence_site(url: str, publisher: Publisher, identifier: str) -> bool:
    """Is `url` the page this read asked for — the same publisher, or one carrying the DOI?

    A wall is evidence about *a page*. A challenge title seen on some other tab, or on an earlier
    navigation of the same read, says nothing about this DOI: measured 2026-11-26 (report L26),
    asking for an RSC DOI answered with the `science.org` URL of whatever tab was in front.
    """

    text = (url or "").strip()
    if not text:
        return False
    if identifier and identifier.casefold() in text.casefold():
        return True
    found = publisher_for_host(urlparse(text).hostname or "")
    return found is not None and found.name == publisher.name


# How much of the title survives in the directory name. A person reads these folder names in a
# file manager, so the readable part matters — but it is exactly the *prefix* that used to collide.
_PAGE_SLUG_CHARS = 60
# How long an unpublished (staged) capture may sit in `pages/.probe/` before it is swept.
_PROBE_TTL_S = 300.0
# Which rule set produced a cached verdict. Bump it whenever the classifier or the wall rules
# change meaning: entries stamped with an older value are not served, so a fix takes effect
# without asking the reader to clear anything. Pre-existing entries carry no stamp at all.
_PAGE_JUDGE_REV = 2
# How long a person gets to clear a verification page, and how often the extension looks at the
# tab title while waiting (ADR 0027). Both are action parameters, not verbs.
_GATE_WAIT_MS = 10_000
# A passive interstitial that is still solving itself deserves more than ten seconds, but not
# twenty-five: once the click-through page has loaded, its "请稍候…" title is already gone, and the
# poll (2 s) returns the moment that happens. The extra wait is only the ceiling for "nothing
# happened yet" (measured 2026-12-03: 25 s felt far too long to a reader who had already clicked).
_GATE_WAIT_EXTENDED_MS = 12_000
_PASSIVE_CHALLENGE_MARKERS = (
    "请稍候",
    "just a moment",
    "checking your browser",
    "verifying you are human",
    "正在验证",
    "安全验证",
)


def _is_passive_challenge(title: str) -> bool:
    """A challenge that solves itself, as opposed to one waiting for a click."""

    text = (title or "").casefold()
    return any(marker.casefold() in text for marker in _PASSIVE_CHALLENGE_MARKERS)


_GATE_POLL_MS = 2_000
# How far a cache timestamp may sit in the future before it is treated as corrupt rather than as
# a small clock difference between two machines (audit F13).
_CLOCK_SKEW_S = 300.0


def _page_meta(saved: dict[str, Any]) -> dict[str, str]:
    """The two facts a capture's folder name is built from."""

    return {
        "url": str(saved.get("url") or ""),
        "title": str(saved.get("title") or ""),
    }


_CAPTURE_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")


def _is_slug(name: str) -> bool:
    return bool(_CAPTURE_SLUG.match(name))


def _doi_from_slug(slug: str) -> str:
    """`10.1002_adma.1` → `10.1002/adma.1` (the first `_` after the `10.` prefix was a `/`)."""

    if not slug.lower().startswith("10."):
        return ""
    head, _, tail = slug.partition("_")
    return f"{head}/{tail}" if head and tail else ""


def _doi_from_capture(page: Path) -> str:
    """The DOI the saved page declares about itself — a fact, not a guess."""

    with suppress(OSError):
        return citation_doi(page)
    return ""


def _page_title_of(page: Path) -> str:
    """The page's own `<title>`, read from the saved MHTML without a browser.

    The HTML part of an MHTML is usually **quoted-printable encoded**, so reading the raw bytes
    gives soft line breaks and `=E2=80=93` escapes in the middle of words (measured on the 28
    imported captures, 2026-12-13: "3D-= Printed MXene=E2=80=93Hydrogel"). Decode the part first.
    """

    import email
    from email import policy

    with suppress(OSError):
        message = email.message_from_bytes(page.read_bytes(), policy=policy.default)
        for part in message.walk():
            if part.get_content_type() != "text/html":
                continue
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            html = payload.decode(part.get_content_charset() or "utf-8", "ignore")
            match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
            if match is not None:
                return re.sub(r"\s+", " ", html_module.unescape(match.group(1))).strip()
    return ""


def _page_slug_for(identifier: str, meta: dict[str, str]) -> str:
    """Folder name for an article: its DOI when there is one, else the old title+hash rule.

    `10.1021/jacs.6c13448` → `10.1021_jacs.6c13448`. A DOI is stable, readable and unique, which
    is everything a folder name needs; the URL-hash rule stays for pages that have no DOI (a
    landing page read by URL) and for captures written by older builds.
    """

    doi = (identifier or "").strip().casefold()
    if doi.startswith("10.") and "/" in doi:
        slug = re.sub(r"[^a-z0-9._-]+", "_", doi.replace("/", "_")).strip("_")
        if slug:
            return slug[:120]
    return _page_dir_slug(meta)


def _page_dir_slug(meta: dict[str, str]) -> str:
    """Directory name for one capture: readable title prefix, then a hash that makes it unique.

    The name used to be the title cut at 80 characters, so two papers in the same series landed in
    one folder and the second capture overwrote the first (P9, 2026-11-25:
    `…Proximity-Sensing-and`). The hash comes from the URL, which is what actually identifies the
    article — and a page with no usable title (`page`, or a title the rule strips entirely, as CJK
    titles are) still gets a directory of its own.
    """

    title = meta.get("title") or meta.get("url") or "page"
    readable = re.sub(r"[^A-Za-z0-9._-]+", "-", title)[:_PAGE_SLUG_CHARS].strip("-") or "page"
    digest = hashlib.sha1((meta.get("url") or title).encode("utf-8")).hexdigest()[:8]
    return f"{readable}-{digest}"


def _page_spec(publisher: Publisher) -> ChannelSpec:
    """A manifest-shaped view of one publisher, so the planner can run against it.

    The planner needs a manifest for the domain scope and the verb list; page reading
    has no channel package, so it borrows both from the curated publisher entry.
    `doi.org` is in scope because a DOI is resolved there before the publisher is
    known; the resolver only ever redirects to a domain that is on the same list.
    """

    manifest = ChannelManifest(
        channel=f"page:{publisher.name}",
        site_version="v1",
        schema_version=1,
        min_core=__version__,
        domains=(*publisher.hosts(), "doi.org"),
        verbs=("goto", "read_html", "wait_for", "sleep", "snapshot", "await_gate_clear"),
        capabilities=(),
    )
    return ChannelSpec(name=manifest.channel, site_version="v1", manifest=manifest, package="")


# A page snapshot moves a few megabytes through the browser's own write path. The host
# rejects any deadline above 15 s (`policy.deadline`), so this is the ceiling too.
SNAPSHOT_TIMEOUT_MS = config.SNAPSHOT_TIMEOUT_MS
# Below the native host's hard ceiling (`native-host/main.py` rejects `timeout_ms > 60_000`), so a
# slow `pageCapture` fails with our own timeout and a receipt instead of being cut off at the wire
# — and there is room for the reply to come back. 15 s was measured too short: a real article
# capture was still running at 17.034 s (real run 2026-11-27, F58-01). Raising this above 55 s
# needs the host ceiling raised first, which is a protocol change, not a constant.
# One chunk per round trip; the extension sends at most this many bytes per reply.
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024

_SCRIPT_BLOCK = re.compile(rb"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_SCRIPT_TAG = re.compile(rb"<script\b[^>]*/?>", re.IGNORECASE)


def _strip_scripts(payload: bytes) -> bytes:
    """Remove script blocks from the stored capture.

    An MHTML file is rendered by whatever opens it, and a publisher page is full of
    third-party script. The reader only needs the markup, so the stored copy carries none —
    that also makes the file safe to hand to another tool.
    """

    without_blocks = _SCRIPT_BLOCK.sub(b"", payload)
    return _SCRIPT_TAG.sub(b"", without_blocks)


class BridgeWatch(NamedTuple):
    """What the kernel needs to watch the bridge's liveness (ADR 0042).

    Injected by `bootstrap.build_service`, because the readers live there: the
    host log's tail timestamp and the profile's browser lock are environment
    facts, not service logic. The clock and sleeper are part of the same tuple
    so the gate is testable without real time.
    """

    last_seen: Callable[[], str | None]
    profile_running: Callable[[], bool | None]
    remediation: Callable[[str | None], dict[str, object]]
    now: Callable[[], datetime] = datetime.now
    sleep: Callable[[float], None] = time.sleep


# How long the host's log may go without a line before the bridge is presumed
# cold. The extension's alarm heartbeat runs every minute, so four minutes of
# silence is several missed heartbeats, not one (ADR 0042: 3–5 minutes).
_BRIDGE_FRESH_AFTER_S = 240.0
# One full alarm cycle plus the worker's wake latency: the alarm is the browser's
# promise to pull the worker up, so waiting past one cycle waits for a promise
# already broken.
_BRIDGE_GRACE_S = 70.0
_BRIDGE_POLL_S = 5.0


def _host_stamp_age(stamp: str | None, now: datetime) -> float | None:
    """Seconds since the host last logged, or None when it never did.

    The stamp is a `host.log` line prefix, `%Y-%m-%d %H:%M:%S` in local time: the
    host writes `time.strftime` and the watch reads `datetime.now`, so the two
    clocks only have to agree with each other, not with UTC. A stamp slightly
    ahead of the clock reads as zero, not negative.
    """

    if not stamp:
        return None
    try:
        moment = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return max(0.0, (now - moment).total_seconds())


def _await_bridge_handshake(
    watch: BridgeWatch,
    *,
    fresh_after_s: float = _BRIDGE_FRESH_AFTER_S,
    grace_s: float = _BRIDGE_GRACE_S,
    poll_s: float = _BRIDGE_POLL_S,
) -> dict[str, object] | None:
    """The pre-plan wake gate (ADR 0042): wait out a cold bridge, or refuse.

    `None` means the plan may proceed. A dict is the refusal: the watch's own
    remediation payload, plus how long this gate held the plan.

    A cold bridge is not the same failure as a dead one, and the two answers must
    stay different:

    - **Fresh** — the host logged within `fresh_after_s`: proceed. The extension's
      alarm heartbeat keeps this true whenever its worker is alive.
    - **Stale, profile not running** (or the probe cannot tell): proceed *without
      waiting*, into the existing fast-fail — pinning a host that is not there
      refuses with its own remediation, and waiting would only delay that answer.
    - **Stale, profile running**: hold one grace window. An alarm-woken worker
      reconnects the native channel, and either its heartbeat or the host start
      that reconnect causes refreshes the stamp. If the window closes with no
      heartbeat, refuse: the plan would otherwise spend its first actions
      discovering what `bridge_last_seen` already said.
    """

    stamp = watch.last_seen()
    age = _host_stamp_age(stamp, watch.now())
    if age is not None and age <= fresh_after_s:
        return None
    # `False` (the lock is free) and `None` (cannot tell) both mean "do not wait":
    # the window is only for a browser that is proven to be there.
    if watch.profile_running() is not True:
        return None
    deadline = watch.now() + timedelta(seconds=grace_s)
    while watch.now() < deadline:
        watch.sleep(poll_s)
        stamp = watch.last_seen()
        age = _host_stamp_age(stamp, watch.now())
        if age is not None and age <= fresh_after_s:
            return None
    refusal = dict(watch.remediation(stamp))
    refusal["waited_s"] = grace_s
    return refusal


class BridgeStale(BridgeError):
    """The bridge logged nothing for minutes and did not wake in the grace window.

    Carries the watch's refusal payload as `diagnostics`, which is where the server
    already looks for facts a message cannot hold. Being a `BridgeError`, the
    server reports it as a bridge problem: not retryable without an external
    change — the person has to reload or click the extension.
    """

    def __init__(self, refusal: dict[str, object]) -> None:
        super().__init__(str(refusal.get("diagnosis") or "bridge stale and did not wake"))
        self.diagnostics = refusal


class _BrowserTransaction:
    """The browser lock plus the adapter that lock protects.

    A context manager rather than a bare `interprocess_lock` call so the two things
    that must move together — the lock, and the host the transaction is pinned to —
    are acquired and released in one place.
    """

    __slots__ = ("_lease", "_lock", "_service")

    def __init__(self, service: ScholarService) -> None:
        self._service = service
        self._lock = interprocess_lock(service._browser_lock_path(), timeout_s=180.0)
        self._lease: tuple[str, int] | None = None

    def __enter__(self) -> None:
        self._lock.__enter__()
        self._service._transaction_depth += 1
        try:
            # ADR 0042: before the host is pinned — a host that answers the pin
            # probe can still sit in front of a recycled worker, and the first
            # action is exactly where that used to be discovered, at quota cost.
            self._service._bridge_wake()
            # Fail here, not halfway through: a profile that is explicitly requested
            # but not running must not silently fall back to another browser.
            self._service._pin_transaction_host()
            # Opt-in admission (plan §二.2). Off unless `SCHOLAR_SEARCH_LEASE_MODE=enforce`, and
            # even then it only refuses — it never retries or clears anything.
            self._lease = self._service._lease_enter()
        except BaseException:
            self._service._transaction_depth -= 1
            self._lock.__exit__(None, None, None)
            raise
        return None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._service._transaction_depth -= 1
        if self._service._transaction_depth == 0:
            self._service._close_pinned()
        try:
            self._service._lease_exit(self._lease, exc)
        finally:
            self._lease = None
            self._lock.__exit__(exc_type, exc, tb)  # type: ignore[arg-type]


def _home_from_state_dir(state_dir: Path) -> Path:
    """Best guess at the home that owns *state_dir*, for callers that do not pass one.

    `build_service` passes `app_home()` explicitly; this fallback keeps hand-built services (and
    the test helpers) working. The convention is `<home>/state/<file>`, and a state directory not
    named `state` *is* the home — guessing its parent instead put every test's captures one level
    too high, where they were shared.
    """

    path = Path(state_dir)
    return path.parent if path.name == "state" else path


def _figure_suffix(url: str, mime: str) -> str:
    """A file extension for a figure: the MIME type first, the URL's own only when it agrees.

    Springer serves `…_Fig1_HTML.png?as=webp`, so the URL says png and the bytes are WebP. The
    file name should describe the bytes — a `.png` that is not a PNG is the kind of detail that
    makes a reader distrust the whole directory.
    """

    known = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/svg+xml": ".svg",
        "image/avif": ".avif",
        "image/tiff": ".tif",
        "image/bmp": ".bmp",
    }.get(mime.lower())
    suffix = Path(re.sub(r"[?#].*$", "", url)).suffix.lower()
    if known and (not suffix or suffix != known):
        return known
    if re.fullmatch(r"\.[a-z0-9]{2,5}", suffix or ""):
        return suffix
    return known or ".bin"


def _figure_name(caption: str, position: int, url: str = "") -> str:
    """Name the file after the figure it is: `fig-06.png` for a caption that says "Fig. 6".

    Position is the fallback, not the default: on an article whose figures are 1-4, 6, 7 the file
    called `figure-05.png` was Fig. 6, which is exactly the sort of off-by-one a reader notices
    before the code does. When the page has no readable caption (MDPI), the publisher's own file
    name carries the number (`…-g002-550.jpg` is Fig. 2).
    """

    match = re.search(r"(?:fig(?:ure)?\.?\s*)(\d{1,2})", caption or "", re.IGNORECASE)
    if match:
        return f"fig-{int(match.group(1)):02d}"
    from_url = re.search(r"[-_]g(\d{2,3})(?=[-_.]|$)", url or "", re.IGNORECASE)
    if from_url:
        return f"fig-{int(from_url.group(1)):02d}"
    return f"figure-{position:02d}"


def _figures_saved(answer: dict[str, Any]) -> int:
    """How many figures a read answer says it wrote."""

    figures = answer.get("figures")
    if not isinstance(figures, dict):
        return 0
    try:
        return int(figures.get("saved") or 0)
    except (TypeError, ValueError):
        return 0


class ScholarService:
    def __init__(
        self,
        registry: ChannelRegistry,
        adapter_factory: Callable[[], BrowserAdapter],
        *,
        planner_factory: Callable[[BrowserAdapter], Planner],
        policy: PolicyEngine,
        cache: Cache,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        risk: RiskGuard | None = None,
        bridge_probe: Callable[[], bool] | None = None,
        home_dir: Path | None = None,
        bridge_watch: BridgeWatch | None = None,
    ) -> None:
        self._registry = registry
        self._adapter_factory = adapter_factory
        self._planner_factory = planner_factory
        self._policy = policy
        self._cache = cache
        # Where this home keeps its documents: the page cache, `pages/` and the last-job marker.
        # Deliberately **not** derived from `policy.state_path`: since ADR 0029 that path is the
        # machine-scoped quota file, and deriving documents from it moved every capture into the
        # shared browser directory — two homes then read and overwrote each other's articles
        # (P5 retest 2026-11-27, F41-01). Falls back to the policy file's parent so existing
        # callers and tests keep their layout; `build_service` passes `app_home()` explicitly.
        self._home_dir = (
            Path(home_dir) if home_dir is not None else _home_from_state_dir(policy.state_dir)
        )
        self._status_provider = status_provider or (lambda: {})
        # Injectable so tests that use a stub adapter are not blocked by a real
        # bridge probe. Resolved lazily so a monkeypatched `BridgeAdapter.probe`
        # still takes effect — binding it at construction time froze the reference.
        self._bridge_probe = bridge_probe or (lambda: BridgeAdapter.probe())
        self._risk = risk
        # ADR 0042: the pre-plan wake gate. `None` keeps every caller that does
        # not wire a watch (all existing tests, hand-built services) unchanged.
        self._bridge_watch = bridge_watch
        # Pinned for the duration of a browser transaction so a search cannot submit
        # to one host and read from another. Depth guards re-entry.
        self._pinned_adapter: Any = None
        self._transaction_depth = 0

    def _ensure_ready(self) -> None:
        if self._risk is not None:
            self._risk.ensure_ready()

    def _browser_transaction(self) -> AbstractContextManager[None]:
        """Hold the shared browser for a whole request, not one plan at a time.

        A split search submits, then reads. Between those two calls the planner's
        `plan.lock` is released, so a second request can submit in the gap and the
        first one then reads *its* results — silently, and cached under the first
        request's key. The lock has to span the request, which means it cannot be the
        planner's: that one is taken inside every `_run`, and re-entering it would
        deadlock. This is a separate file for that reason.

        The transaction also pins one adapter. Without that, each `_run` re-discovers
        a host, and a browser that dies mid-search is simply replaced by whichever
        other host answers — the search then returns another profile's page. Pinning
        means the failure surfaces as a bridge error instead.

        The cost is contention, not latency: a lone request holds this lock for
        exactly as long as it already held the browser. A second request waits, which
        is what "the policy layer serialises network actions" already promised.
        """

        return _BrowserTransaction(self)

    # -- public surface -------------------------------------------------

    def search(self, query: SearchQuery) -> SearchPage:
        query.validate()
        spec, channel = self._resolve(query.channel)
        # Refuse a filter the channel cannot honour rather than silently returning
        # unfiltered records: a caller that asked for high-impact venues and got
        # everything back has no way to notice.
        if (
            query.min_impact_factor is not None
            and "journal_metrics" not in spec.manifest.capabilities
        ):
            raise ScholarSearchError(
                f"channel {query.channel!r} does not report journal metrics, "
                "so min_impact_factor cannot be applied"
            )
        # A record range is read out of the site's export file (Web of Science) or by
        # turning its result pages (CNKI), so only a channel that declares an envelope can
        # honour it. Saying so is better than quietly returning the fifty-record page the
        # caller explicitly asked to go past.
        span = query.records_span
        cap = int(getattr(channel, "record_range_max", 0) or 0)
        if span is not None:
            if cap <= 0:
                raise ScholarSearchError(
                    f"channel {query.channel!r} cannot read a record range: it reads the "
                    "result page, not an export file. Use page/limit there, or ask "
                    "webofscience."
                )
            if span[0] != 1 and getattr(channel, "record_range_starts_at_one", False):
                raise ScholarSearchError(
                    f"channel {query.channel!r} reads a range from the first record only: it "
                    f"turns pages rather than jumping to record {span[0]}. Ask for "
                    f"records_from=1, or use page/limit."
                )
            if span[1] - span[0] + 1 > cap:
                raise ScholarSearchError(
                    f"channel {query.channel!r} reads at most {cap} records per call "
                    f"(asked for {span[1] - span[0] + 1}); read the next range instead"
                )
        key = _key("search", spec, _site_signature(channel, query))

        # 不读检索缓存：按检索式缓存会把旧题录当新答案，而且排序等参数不在键里
        # （2026-12-05 实测：改 order 后额度 0、记录与上次完全相同）。

        self._ensure_ready()

        # Everything from here to the parsed page depends on the browser showing the
        # page this request navigated to. Held across the split, so the submit and the
        # read belong to the same owner.
        with self._browser_transaction():
            return self._search_locked(query, spec, channel, key)

    def _search_locked(
        self, query: SearchQuery, spec: ChannelSpec, channel: Any, key: str
    ) -> SearchPage:
        splitter = getattr(channel, "plan_search_split", None)
        if splitter is not None:
            head, tail = splitter(query)
            heads = self._run(head, spec)
            landed, settled = _click_landing(heads)
            is_results = getattr(channel, "is_results_url", None)
            # A click that overran the extension's 2 s race returns
            # `navigation_expected: true` and **no url**. Treating "no url" as "no
            # problem" skipped this guard entirely, and the next step then reloaded the
            # search form.
            #
            # But it cannot be treated as a failure either, which is what the first
            # attempt at this did: it required `settled` and reported "the query may
            # not have started" on a real Web of Science search that had already
            # spent three quota points and did run. WoS's submit control never reports
            # going busy, so that condition was always true for the one channel that
            # most needs the split path.
            #
            # So an unconfirmed landing is carried forward rather than judged: the
            # tail plan reads the page, and the caller sees what is actually there. If
            # the click really did nothing, the read returns the form and the parse
            # fails visibly instead of being pre-empted by a guess.
            #
            # The one thing that must not happen is reloading the *search form*: a
            # reload there re-runs the query against nothing and wastes a round. When
            # the landing is unknown, the tail is still run — but the reload is
            # skipped only if the URL proves it is a form, which is exactly what
            # `is_results` decides below.
            if landed is None and not settled:
                # Nothing was confirmed. Carry on without asserting either outcome;
                # the tail plan reads whatever is on screen.
                pass
            # The click waits for the site to finish, so this URL is the final state,
            # not a sample taken mid-flight. A tab on anything other than a results
            # route means the query matched nothing: that is where the "no results"
            # answer lives, and reloading it would erase the evidence.
            tail_outcomes: tuple[ActionOutcome, ...] | None = None
            if landed and is_results is not None and not is_results(landed):
                if not settled:
                    # The URL has not moved *yet*. It used to be judged here, right after the
                    # click, and the plan therefore had to buy the site time by asking the
                    # extension to wait for the submit button to come back — a transition
                    # this site never makes, so it burned 10 s to protect a check that runs
                    # in microseconds (2026-11-24). Run the tail first instead: it waits for
                    # the result list, which is the site's own "the query ran" signal. If the
                    # page still is not a results route afterwards, the click did nothing.
                    tail_outcomes = self._run_tail(channel, spec, tail)
                    if tail_outcomes is None:
                        return self._empty_result(query, channel, key)
                    proof = _last_url(tail_outcomes) or landed
                    if not is_results(proof):
                        raise ActionError(
                            "click did not start a query (the result list never appeared)",
                            verb="click",
                            code="click.not_started",
                        )
                    landed = proof
                else:
                    return self._empty_result(query, channel, key)
            if tail_outcomes is None:
                tail_outcomes = self._run_tail(channel, spec, tail)
                if tail_outcomes is None:
                    return self._empty_result(query, channel, key)
            outcomes = heads + tail_outcomes
        else:
            plan = channel.plan_search(query)
            try:
                outcomes = self._run(plan, spec)
            except ActionError as error:
                # Only a failure to see the *result list* can be the site refusing to run the
                # query. A capture timeout has its own diagnostics probe and must keep it: an
                # extra `read_text` here would spend the step that probe needs.
                refusal, nothing_matched = (
                    self._site_diagnosis(channel, spec)
                    if error.stage == "wait.result-list"
                    else (None, False)
                )
                # A record range asks for N pages; a result set smaller than the range has
                # no next page, and the turn then fails with `not_found`. That is not a
                # failed search: the first page is already on screen, so read it and answer
                # with what exists rather than throwing away a good page.
                if query.records_span is not None and error.stage == "click.page-turn":
                    outcomes = self._run(
                        Plan(
                            channel=query.channel,
                            purpose="search",
                            actions=(Action("read_html", timeout_ms=4_000),),
                        ),
                        spec,
                    )
                # Channels without a splittable plan can still say "nothing matched" — or
                # "your expression is wrong" — in their own wording; ask the page once
                # before calling it a failure.
                elif refusal or nothing_matched:
                    if refusal:
                        raise ChannelError(
                            f"the site refused this query (query.rejected): {refusal}"
                        ) from None
                    return self._empty_result(query, channel, key)
                else:
                    raise
        # An export-capable channel has no read action in its plan — the payload is a file —
        # so demanding a page payload here would fail before the file is even looked at.
        html = "" if getattr(channel, "parse_export", None) is not None else _html(outcomes)
        fixer = getattr(channel, "sort_fix", None)
        for _ in range(2):
            if fixer is None:
                break
            fix_plan = fixer(query, html)
            if fix_plan is None:
                break
            outcomes = self._run(fix_plan, spec)
            html = _html(outcomes)
        page = self._read_result(channel, outcomes, query)

        # Seed the detail cache before any filtering happens. A caller that wants
        # five records now may want the abstract of the twelfth one later, and
        # fetching it from the site would cost a browser action for data we have
        # already parsed and are about to throw away.
        #
        # The test is not "has an abstract". A CNKI list row is a title and a link, so
        # caching it would make a later detail(url) answer with strictly less than the
        # detail page holds — worse than not caching. A Web of Science row is a full
        # record minus the abstract, so caching it is not a downgrade. Gating on the
        # abstract made a WoS paper *without* one unreachable: not cached, and that
        # channel implements no detail plan to fall back to.
        seeds = spec.manifest.search_seeds_detail
        for record in page.records:
            if not record.url:
                continue
            if seeds or record.abstract:
                self._cache.set(_key("detail", spec, {"url": record.url}), record.to_dict())

        # What the channel actually typed. A bare keyword becomes `SU='…'` on CNKI,
        # and Web of Science appends `AND PY=(…)` when no year range was given — so
        # the query that ran is often not the query the caller sent, and a
        # zero-result answer is otherwise undiagnosable.
        effective = getattr(channel, "effective_query", None)
        if effective is not None and page.query_effective is None:
            # A channel that cannot describe its query is not an error: the field
            # stays None and the response is still complete without it.
            with suppress(ChannelError, ValueError):
                page = replace(page, query_effective=effective(query))
        # 不写入检索缓存：一次检索对应一次网站请求（见上，2026-12-05）。
        # `channel` is untyped here (it is whatever the plugin module exposes), so
        # `parse_search` returns Any. Narrow it once, at the exit.
        result: SearchPage = _present(page, query)
        return result

    def _read_result(
        self,
        channel: Channel,
        outcomes: Sequence[ActionOutcome],
        query: SearchQuery,
    ) -> SearchPage:
        """Turn what the plan produced into records, whichever way the channel reads.

        A channel that can only be read through an export file declares `parse_export`;
        the file path arrives in the click's reply, so nothing else in the kernel has to
        know that this path exists. When such a channel reports no file, that is a
        failure, not an empty result — reading the (empty) page instead would report
        "no records found" for a run that never got any.
        """

        parse_export = getattr(channel, "parse_export", None)
        # Having `parse_export` is not the same as *using* it: a channel with two ways to
        # read declares the export parser and decides per call which one runs (ADR 0037).
        # Without this check a capture-mode plan still demanded a downloaded file and threw
        # the captured payload away — measured 2026-12-05: `ACTION_EXPORT_MISSING` on a plan
        # that had already read the capture node.
        chooser = getattr(channel, "uses_export", None)
        if parse_export is not None and callable(chooser) and not chooser():
            parse_export = None
        if parse_export is None:
            pages = [channel.parse_search(item, query=query) for item in _payloads(outcomes)]
            if not pages:
                raise ParseError("plan produced no page payload")
            return pages[0] if len(pages) == 1 else _merge_pages(pages)

        download = next(
            (
                outcome.data.get("download")
                for outcome in outcomes
                if isinstance(outcome.data, dict) and isinstance(outcome.data.get("download"), dict)
            ),
            None,
        )
        path = download.get("path") if isinstance(download, dict) else None
        if not isinstance(path, str) or not path:
            seen = next(
                (
                    outcome.data.get("download_seen")
                    for outcome in outcomes
                    if isinstance(outcome.data, dict) and outcome.data.get("download_seen")
                ),
                None,
            )
            detail = ""
            if isinstance(seen, list) and seen:
                detail = (
                    " [saw "
                    + "; ".join(
                        f"{item.get('why')}:{item.get('filename') or item.get('url') or '?'}"
                        for item in seen[:3]
                        if isinstance(item, dict)
                    )
                    + "]"
                )
            raise ActionError(
                "the export click produced no file: the browser reported no completed "
                "BibTeX download for this tab" + detail,
                verb="click",
                code="export.missing",
                stage="action.click",
            )
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            raise ActionError(
                f"the export file could not be read ({error.__class__.__name__})",
                verb="click",
                code="export.unreadable",
                stage="action.click",
            ) from error
        page: SearchPage = parse_export(text, query=query)
        return page

    def channel_for_url(self, url: str) -> str | None:
        """Which channel owns this URL, judged by the manifests' domain lists.

        `detail(url)` used to default to CNKI, so passing back a URL that `search`
        had just returned for Web of Science was refused by the policy layer that
        had just allowed it. The caller has no way to know it must also pass
        `channel` — the tool description never said so. Deriving it from the URL the
        tool itself produced keeps search → detail a closed loop.
        """

        host = urlparse(url).hostname or ""
        host = host.lower()
        for spec in self._registry.discover():
            for domain in spec.manifest.domains:
                value = domain.lower()
                if host == value or host.endswith(f".{value}"):
                    return spec.name
        return None

    def detail_by_doi(self, doi: str, *, channel: str | None = None) -> Record:
        """Look a record up by DOI and return its full detail.

        CNKI detail URLs are hundreds of characters of encrypted signature (the only
        parameter is `v=`), so handing them back verbatim is easy to truncate. A DOI
        is short, stable and already present in every record.

        Resolving costs one search, because the detail page is only reachable by its
        URL — there is no separate DOI-to-page endpoint. That is the honest price of
        not requiring the signature string back.

        Lives here rather than in the MCP layer so the CLI cannot drift from the
        tool: that divergence has already cost three fields.
        """

        target = channel
        if target is None:
            lowered = doi.casefold()
            # CNKI's own DOIs use the j.cnki / d.cnki namespaces; anything else is
            # assumed to be a Web of Science-indexed DOI.
            target = "cnki" if ("j.cnki." in lowered or "d.cnki." in lowered) else "webofscience"

        expression = f"DOI='{doi}'" if target == "cnki" else f'DO=("{doi}")'
        page = self.search(
            SearchQuery(
                text=expression,
                channel=target,
                limit=1,
                include_abstract=True,
                # A DOI identifies one record; appending an unrequested time window
                # would exclude older papers for no reason. The WoS query builder
                # adds `PY=(last five years)` whenever no year is given, and the
                # `detail` contract says a bare DOI works — so the window is widened
                # here rather than left implicit. 1900 is a floor no real DOI falls
                # below; it only exists to suppress the default.
                year_from=1900 if target == "webofscience" else None,
            )
        )
        if not page.records:
            raise ChannelError(f"no record found for DOI {doi!r} on channel {target!r}")
        record = page.records[0]
        if not record.url:
            raise ChannelError(f"the record for {doi!r} carries no detail URL")
        return self.detail(record.url, channel=target)

    def detail(self, url: str, *, channel: str) -> Record:
        spec, impl = self._resolve(channel)
        self._validate_detail_url(url, spec)

        key = _key("detail", spec, {"url": url})
        cached = self._cache.get(key)
        if cached is not None:
            # Serving a cached record costs the site nothing, so the cooldown does
            # not apply: it exists to stop traffic, not to withhold data that was
            # already retrieved. Checking it first made a cooldown withhold records
            # the user already had.
            return _record_from(cached)

        self._ensure_ready()
        # Same transaction as `search`. A detail fetch navigates the shared tab, so it
        # must not run while a split search is between its submit and its read: the
        # search would then read the detail page. A review reproduced exactly that,
        # with the detail page's title stored under the search's cache key.
        with self._browser_transaction():
            record = impl.parse_detail(_html(self._run(impl.plan_detail(url), spec)), url=url)
        self._cache.set(key, record.to_dict())
        return record

    def journal(self, *, issn: str, year: int, issue: str, channel: str) -> SearchPage:
        self._ensure_ready()
        spec, impl = self._resolve(channel)
        if "journal" not in spec.manifest.capabilities:
            raise ChannelError(f"channel {channel!r} does not support journal listings")

        # 期刊目录同样不缓存：它也是"按请求"的，会随站点更新而过期。
        plan = impl.plan_journal(issn=issn, year=year, issue=issue)
        with self._browser_transaction():
            page = impl.parse_journal(
                _html(self._run(plan, spec)), issn=issn, year=year, issue=issue
            )
        result: SearchPage = page
        return result

    def export(
        self,
        records: Sequence[Record],
        *,
        fmt: Literal["ris", "endnote", "markdown", "csv"],
    ) -> str:
        if fmt == "ris":
            return to_ris(records)
        if fmt == "endnote":
            return to_endnote(records)
        if fmt == "markdown":
            return to_markdown(records)
        if fmt == "csv":
            return to_csv(records)
        raise ValueError(f"unsupported export format: {fmt!r}")

    def status(self, *, brief: bool = False) -> dict[str, Any]:
        """Session state. `brief` returns only what a health check needs."""

        provider: Any = self._status_provider
        try:
            return dict(provider(brief=brief))
        except TypeError:
            # Providers written before `brief` existed take no argument.
            return dict(provider())

    # A captured article is reused for this long instead of navigating again. Re-navigating
    # is what turned a good capture into a challenge page (2026-11-24 report, D1/D2), and it
    # is also the only reason a second look at the same DOI cost another two quota points.
    _PAGE_CACHE_TTL_S = 3600.0
    # How long "this URL hit a wall" is remembered. Long enough to cover "the reader is
    # clicking through the challenge right now", short enough that a later attempt is not
    # second-guessed by a stale marker.
    _PAGE_WALL_TTL_S = 300.0

    def _page_cache_path(self) -> Path:
        # Home-scoped on purpose: a capture belongs to the home that took it, not to the browser
        # (F41-01). Two homes sharing a quota file must not share their articles.
        return self._home_dir / "state" / "page-read.json"

    def _page_cache_get(self, url: str) -> dict[str, Any] | None:
        """A capture of this URL that is still on disk, still fresh and still judged the same."""

        try:
            payload = json.loads(self._page_cache_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        entry = payload.get(url) if isinstance(payload, dict) else None
        if not isinstance(entry, dict) or entry.get("status", "ok") != "ok":
            return None
        # The fingerprint is the *rule set* that produced the verdict, not the page's state:
        # entries written before it existed cannot be checked, so they are not served. Nothing
        # is deleted — a later read simply navigates again and writes a stamped entry.
        if entry.get("judge") != _PAGE_JUDGE_REV:
            return None
        if not Path(str(entry.get("mhtml_path") or "")).is_file():
            return None
        # The entry quotes the bytes it judged. A later capture of the same article replaces that
        # one file (one article, one file), so a digest that no longer matches means this entry
        # describes a file that is gone: navigating again is cheaper than serving a verdict about
        # bytes nobody has (audit 2026-11-26, R31-04).
        digest = entry.get("capture_sha256")
        if isinstance(digest, str) and digest:
            try:
                actual = hashlib.sha256(Path(str(entry["mhtml_path"])).read_bytes()).hexdigest()
            except OSError:
                return None
            if actual != digest:
                return None
        stamp = float(entry.get("at") or 0.0)
        # A timestamp in the future (or not a finite number) is a corrupt entry, not a fresh one:
        # subtracting it yields a negative age, so the entry would live forever (audit F13).
        if not math.isfinite(stamp) or stamp > time.time() + _CLOCK_SKEW_S:
            return None
        if time.time() - stamp > self._PAGE_CACHE_TTL_S:
            return None
        return entry

    def _page_cache_walled(self, url: str) -> bool:
        """Did this exact URL meet a verification wall recently?

        A wall is remembered as a marker rather than a capture: it has no file, it expires on
        its own (`_PAGE_WALL_TTL_S`), and its only job is to make the *next* attempt look at
        the tab the person is on before navigating — they may have solved the challenge by
        hand, and navigating again is what replaces a body already on screen.
        """

        try:
            payload = json.loads(self._page_cache_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        entry = payload.get(url) if isinstance(payload, dict) else None
        if not isinstance(entry, dict) or entry.get("status") != "blocked":
            return False
        return time.time() - float(entry.get("at") or 0.0) <= self._PAGE_WALL_TTL_S

    def _page_cache_put(self, url: str, payload: dict[str, Any]) -> None:
        """Best effort: a cache that cannot be written must never fail a read."""

        target = self._page_cache_path()
        try:
            stored: dict[str, Any] = {}
            if target.is_file():
                existing = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(existing, dict):
                    stored = existing
            stored[url] = {
                # `blocked` entries are markers, not captures: no file, and `_page_cache_get`
                # refuses them (only `ok` can be served as a capture).
                "status": payload.get("status") or "ok",
                "mhtml_path": payload.get("mhtml_path"),
                "bytes": payload.get("bytes"),
                "headings": payload.get("headings"),
                "title": payload.get("title"),
                # What the verdict was made of. Without it a later read cannot tell "this page
                # was judged by a 3,700-word body" from "it was judged by a shell" — and the
                # 2026-11-26 report showed exactly that: a capture that read as an abstract kept
                # being served for an hour after the reader could see the article.
                "judge": _PAGE_JUDGE_REV,
                "reason": payload.get("reason"),
                "prose_words": payload.get("prose_words"),
                "final_url": payload.get("final_url"),
                "captured_url": payload.get("captured_url"),
                # The exact bytes this verdict describes. A later capture of the same article
                # replaces that one file, and the digest is how `_page_cache_get` notices
                # (audit 2026-11-26, R31-04).
                "capture_sha256": payload.get("capture_sha256"),
                "at": time.time(),
            }
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
        except (OSError, ValueError):
            return

    @staticmethod
    def _page_goto_params(target: str) -> dict[str, Any]:
        """The `goto` that opens an article, carrying the gate markers worth stopping for.

        A verification interstitial never fires the load event, so `waitComplete` sits out its
        whole budget on a page that is already final: measured 12.12 s on Wiley (2026-11-25),
        for an answer the title had given away in about a second. Handing the markers to the
        extension lets it end the wait as soon as one of them persists (ADR 0025).

        The lists come from `core/risk.py`, which is where a wall is decided — the extension
        treats them as opaque strings and never learns what a gate page is. Passing a copy of
        the *values* is deliberate: the extension gets no second opinion to drift from, and the
        kernel's own `RiskGuard` and `challenge_in_title` still make the call.
        """

        return {
            "url": target,
            # Empty on purpose: a URL that merely contains `captcha` is not a challenge (ACS hops
            # through such a URL and lands on the article, and the tab title we saw was the article
            # itself — 2026-11-25). Only a gate *title* stops the wait; the kernel no longer trips
            # on URL markers either.
            "halt_url_markers": [],
            "halt_titles": list(RISK_TITLE_MARKERS),
        }

    def _await_gate_clear(
        self, publisher: Publisher, spec: ChannelSpec, *, budget_ms: int = _GATE_WAIT_MS
    ) -> dict[str, Any]:
        """Bring the working tab to the person and wait, bounded, for the gate to go away.

        The one thing this function asks of a human is a click. It runs a single action that
        issues no request — the extension polls the tab's title (ADR 0027) — so waiting costs no
        quota; if the title never clears the read still stops (`verification_timeout`) and the
        batch layer skips this publisher.
        """

        try:
            outcomes = self._run(
                Plan(
                    channel=f"page:{publisher.name}",
                    purpose="detail",
                    actions=(
                        Action(
                            "await_gate_clear",
                            {
                                "halt_titles": list(RISK_TITLE_MARKERS),
                                "halt_url_markers": [],
                                "timeout_ms": budget_ms,
                                "poll_ms": _GATE_POLL_MS,
                            },
                            timeout_ms=budget_ms + 5_000,
                        ),
                    ),
                ),
                spec,
            )
        except (ActionError, ScholarSearchError, RiskBlocked) as error:
            # The wait did not run. Saying "the person did not clear it in ten seconds" here would
            # be a lie that hides a protocol fault: the P5 acceptance saw `verification_timeout`
            # on a read whose whole life was 3.3 s and which executed no wait at all
            # (2026-11-26, F33-02). The failure keeps its own name and code.
            return {
                "cleared": False,
                "ran": False,
                "title": "",
                "url": "",
                "reason": getattr(error, "code", "") or type(error).__name__,
            }
        last = outcomes[-1].data if outcomes and isinstance(outcomes[-1].data, dict) else {}
        return {
            "cleared": last.get("cleared") is True,
            "ran": True,
            "title": str(last.get("title") or ""),
            "url": str(last.get("url") or ""),
            "reason": str(last.get("reason") or ""),
        }

    def _follow_fulltext(self, url: str, publisher: Publisher, spec: ChannelSpec) -> _FollowResult:
        """One navigation to the page's own full-text view.

        Called only for an explicit `view="full"`, only when the first capture held no body, and
        only when the page named a different address for it. Everything it did is reported back —
        the risk state, the actions that ran, and whether the second look produced the article.

        A swallowed `RiskBlocked` used to lose both the stop and the charge, so the answer said
        `no_html` while the shared ledger had paid for a navigation and the site had cooled down
        (audit 2026-11-26, F07). A refusal is now its own outcome, not "no benefit".
        """

        actions = article_navigation(self, url, publisher)
        try:
            outcomes = self._run(
                Plan(
                    channel=f"page:{publisher.name}",
                    purpose="detail",
                    actions=actions,
                ),
                spec,
            )
        except RiskBlocked as blocked:
            # One navigation ran before the planner stopped — or two, when the warmup patch adds
            # a front page. Counting the plan is honest; the old constant `1` under-reported the
            # private shape (retest 2026-11-26, F07).
            return _FollowResult(
                outcomes=(),
                blocked=dict(blocked.to_payload()),
                charged=getattr(blocked, "charged", _network_actions(actions)),
            )
        final_url = outcomes[-1].url or url
        last = outcomes[-1].data if isinstance(outcomes[-1].data, dict) else {}
        title = last.get("title") if isinstance(last.get("title"), str) else ""
        if last.get("halted") is not False and challenge_in_title(str(title)):
            return _FollowResult(outcomes=outcomes, final_url=final_url)
        saved = self._snapshot_locked(tab="work")
        if saved.get("status") == "blocked":
            return _FollowResult(outcomes=outcomes, saved=saved, final_url=final_url)
        probe = _classify_saved(saved, url=final_url)
        return _FollowResult(
            outcomes=outcomes,
            saved=saved,
            probe=probe,
            final_url=final_url,
        )

    def read_page(
        self,
        *,
        url: str = "",
        doi: str = "",
        refresh: bool = False,
        view: str = "landing",
        resume_job_id: str = "",
        assets: bool = False,
    ) -> dict[str, Any]:
        """`_read_page`, plus the one field a caller should branch on: `full_text`.

        The 2026-11-26 report found the same `status: "no_html"` standing for a paywall, a
        PDF-only landing page and a site that never serves HTML — and the advice built on it told
        the reader they had no institutional access. `full_text` says what actually happened; the
        older `status` / `reason` keep their meanings so existing callers do not break.

        `refresh` skips the capture cache and navigates again. It is explicit and off by default
        because navigating again is what replaced a good capture with a wall once already
        (2026-11-24, report D1/D2).

        `view="full"` follows the page's own `citation_fulltext_html_url` one extra time when the
        landing page holds no body. It costs a navigation, so it is off by default; `view_applied`
        says whether the second look produced the article.

        `job_id`, `terminal`, `stage` and `evidence` are what a caller reads to know *where* the
        read stopped, instead of inferring it from a status string: `stage` names the step
        (`navigate`/`wall`/`render`/`capture`/`identity`/`publish`) and `evidence` quotes what was
        actually observed at that step.

        `resume_job_id` continues a read that stopped at a wall, **without navigating**: the
        person has cleared the challenge in the browser, and asking again used to re-navigate —
        which refreshed away the very page they had just let through (decision 2(b), 2026-11-27).
        It refuses to combine with `refresh` (that would be a new navigation pretending to be a
        resume), and it inherits the capture count of the session it continues (ADR 0031, I1).
        """

        resume = (resume_job_id or "").strip()
        if resume:
            if refresh:
                raise PolicyError(
                    "resume_job_id and refresh cannot be combined: a resume must not navigate",
                    rule="policy.params",
                )
            return self._resume_page(resume)
        job_id = uuid.uuid4().hex[:12]
        answer = self._read_page(url=url, doi=doi, refresh=refresh, view=view, assets=assets)
        retry = self._figures_want_retry(answer)
        if retry:
            # A cache hit emits no `Network.responseReceived`, so a figure that *is* on the page
            # never reaches the capture (measured on Wiley 2026-12-02: 2 of 5 on a cached load,
            # 5 of 5 on the next). One more navigation, charged as one — never a silent refetch.
            again = self._read_page(url=url, doi=doi, refresh=True, view=view, assets=True)
            # Two navigations were billed whichever way this went, and the answer must say so.
            charged = int(answer.get("quota_charged") or 0) + int(again.get("quota_charged") or 0)
            if _figures_saved(again) > _figures_saved(answer):
                again["quota_charged"] = charged
                again["figures_retry"] = {
                    "attempted": True,
                    "saved_before": _figures_saved(answer),
                    "saved_after": _figures_saved(again),
                    "quota_charged": charged,
                }
                answer = again
            else:
                answer["quota_charged"] = charged
                answer["figures_retry"] = {
                    "attempted": True,
                    "saved_before": _figures_saved(answer),
                    "saved_after": _figures_saved(again),
                    "quota_charged": charged,
                }
        answer["job_id"] = job_id
        answer["stage"] = _page_stage(answer)
        answer["evidence"] = _page_evidence(answer)
        answer["terminal"] = _page_terminal(answer)
        self._note_job(answer)
        return _page_full_text(answer)

    def _figures_want_retry(self, answer: dict[str, Any]) -> bool:
        """True when the page named figures the network never reported (cache hit, usually).

        Deliberately narrow: only the figures path, only when the DOM had figure candidates and
        the worker says some had no response at all. A read that asked for no figures is never
        repeated, and a read that got everything is never repeated either.
        """

        figures = answer.get("figures")
        if not isinstance(figures, dict):
            return False
        stats = figures.get("stats") or {}
        if not isinstance(stats, dict):
            return False
        # A cache hit loses several figures at once; a single missing response is usually one
        # edge image (a cover, an abstract) and not worth another navigation.
        if int(stats.get("no_response") or 0) >= 2:
            return True
        # The other way figures go missing: the page was still downloading them when the capture
        # ran (`pending`), so they never even entered the DOM set — measured 2026-12-03 on Springer
        # (3 kept with 6 still pending, and `no_response` stayed 0).
        walk = stats.get("walk") or {}
        return bool(isinstance(walk, dict) and int(walk.get("pending") or 0) >= 3)

    def warm_up(self, targets: Sequence[str]) -> dict[str, Any]:
        """Open one article per publisher in a kept tab, for the person to click through.

        A verification page is per-site and short-lived: clearing it once for a publisher is what
        lets the batch that follows read that publisher's articles without asking again. Each
        target costs one navigation (a `goto`) and one site visit, so the caller is told exactly
        that before it happens, and the tabs are left in place (ADR 0028) — a later navigation
        blanks its own transient tabs, and these are not among them.
        """

        opened: list[dict[str, Any]] = []
        charged = 0
        with self._browser_transaction():
            for raw in targets:
                target = str(raw or "").strip()
                if not target:
                    continue
                identifier = target if target.startswith("10.") else ""
                url = (
                    target
                    if target.startswith(("http://", "https://"))
                    else (f"https://doi.org/{identifier}" if identifier else "")
                )
                publisher = publisher_for_doi(identifier) if identifier else None
                if publisher is None and url:
                    publisher = publisher_for_host(urlparse(url).hostname or "")
                if publisher is None or not url:
                    opened.append({"target": target, "ok": False, "reason": "unsupported_site"})
                    continue
                spec = _page_spec(publisher)
                try:
                    outcomes = self._run(
                        Plan(
                            channel=f"page:{publisher.name}",
                            purpose="detail",
                            actions=(
                                Action(
                                    "goto",
                                    {
                                        "url": url,
                                        "open": "new",
                                        "keep": True,
                                        "wait": "load",
                                    },
                                ),
                            ),
                        ),
                        spec,
                    )
                except RiskBlocked as error:
                    # A refusal ends the whole warm-up: the cooldown that came with it blocks the
                    # remaining targets anyway, and a caller that only saw per-target `ok: false`
                    # went on to the batch believing the publishers were cleared (P5 acceptance
                    # 2026-11-26, F33-03).
                    charged += getattr(error, "charged", 1)
                    opened.append(
                        {
                            "target": target,
                            "publisher": publisher.name,
                            "ok": False,
                            "reason": error.signal,
                        }
                    )
                    return {
                        "status": "blocked",
                        "signal": error.signal,
                        "cooldown_until": error.cooldown_until,
                        "opened": opened,
                        "not_attempted": [
                            str(item)
                            for item in targets[targets.index(raw) + 1 :]
                            if str(item or "").strip()
                        ],
                        "quota_charged": charged,
                        "quota_reason": "challenge",
                        "next": (
                            "the site refused a warm-up navigation: stop here, do not run the "
                            "batch, and tell the user which publisher cooled down."
                        ),
                    }
                except (ActionError, ScholarSearchError) as error:
                    opened.append(
                        {
                            "target": target,
                            "publisher": publisher.name,
                            "ok": False,
                            "reason": getattr(error, "code", "") or "action_failed",
                        }
                    )
                    continue
                cost = _charged_units(outcomes)
                charged += cost
                last = outcomes[-1].data if outcomes and isinstance(outcomes[-1].data, dict) else {}
                landing = str(last.get("url") or url)
                opened.append(
                    {
                        "target": target,
                        "publisher": publisher.name,
                        # Warm-up is per *subdomain*, not per publisher: measured 2026-11-26, a
                        # Wiley warm-up on `4spepublications…` did not cover an article on
                        # `scijournals…`. Reporting where each tab actually landed is what lets a
                        # caller group the batch by that host instead of by the publisher name.
                        "landing_host": urlparse(landing).hostname or "",
                        "landing_url": landing,
                        "ok": True,
                        "quota_charged": cost,
                    }
                )
        return {
            "status": "ok",
            "opened": opened,
            "quota_charged": charged,
            "quota_reason": "navigate",
            "next": (
                "ask the user to solve any verification page in these tabs, then run the batch: "
                "each of these publishers is cleared for a while."
            ),
        }

    def _read_page(
        self,
        *,
        url: str = "",
        doi: str = "",
        refresh: bool = False,
        view: str = "landing",
        resume: bool = False,
        assets: bool = False,
    ) -> dict[str, Any]:
        """Open the article a reader asked for, then say what is on it.

        One navigation: the article URL is opened directly — a deep link, the
        same thing a reader who pasted the URL would do. Nothing is clicked and nothing is
        typed; only `goto` and `sleep` are used, so a page that challenges the browser ends
        as `blocked` / `challenge` and the human solves it in the browser (ADR 0004).

        Answers with `status: "ok"` and the saved path when the page holds the article,
        `status: "no_html"` with a `reason` when it holds only a preview or a PDF, and
        `status: "unsupported_site"` when the DOI leads to a publisher this build does not
        visit (ADR 0019).
        """

        target = (url or "").strip()
        identifier = (doi or "").strip()

        if not refresh:
            # Checked before the publisher lookup on purpose: a capture this machine already holds
            # needs no publisher, and answering "unsupported_site" for an article sitting in the
            # library would be a lie (2026-12-13, found by the reuse tests).
            stored = self._stored_capture(identifier)
            if stored is not None:
                return stored

        publisher = publisher_for_doi(identifier) if identifier else None
        if publisher is None and target:
            host = urlparse(target).hostname or ""
            publisher = publisher_for_host(host)
        if publisher is None:
            return {
                "status": "unsupported_site",
                "reason": f"no curated publisher matches {identifier or target!r}",
                "doi": identifier,
                "url": target,
                "quota_charged": 0,
                "quota_reason": "unsupported_site",
                "publishers": [item.name for item in PUBLISHERS],
            }
        if not target:
            # DOIs are case-insensitive, and two spellings used to be two entries — one blocked
            # marker and one capture, neither protecting the other (measured 2026-11-26: the same
            # DOI sat in `page-read.json` twice, differing only in case).
            target = f"https://doi.org/{identifier.casefold()}"

        cached = None if refresh else self._page_cache_get(target)
        if cached is not None:
            return _page_cached_payload(cached, identifier, publisher, target)

        spec = _page_spec(publisher)
        # The navigation is its own plan, because what it returns decides whether anything
        # else may happen at all: on a wall (ADR 0004) the tool must not sleep, capture or
        # look again. The title arrives with the `goto` reply, so this check is free.
        with self._browser_transaction():
            # Asked again, now that the lock is held. The check above ran before the lock, so a
            # second request for the same page could queue behind the first and, once inside,
            # navigate all over again: two readers, four units, neither answer `cached`
            # (measured 2026-11-26, offline concurrency test).
            if not refresh:
                arrived = self._page_cache_get(target)
                if arrived is not None:
                    return _page_cached_payload(arrived, identifier, publisher, target)
            # The one tab this read touches without navigating it itself is the tab in front,
            # so the look happens *under the browser lock*: doing it outside let another read
            # navigate the shared tab in between, and the answer carried that article's URL
            # (2026-11-26 report L26/L27: an RSC DOI answered with a `science.org` page).
            if self._page_cache_walled(target) and not resume:
                # This URL hit a wall recently. Before navigating again — which is what replaces
                # a body the reader already captured — look at the tab the person is on: if they
                # solved the challenge by hand, the article is right there and `snapshot` costs
                # nothing and issues no request (ADR 0018/0022).
                open_tab = self._snapshot_locked(tab="active")
                # Only the page this read is about can carry its verdict: the tab in front may
                # be another article, another site, or last night's challenge page.
                if open_tab.get("status") == "blocked" and _page_evidence_site(
                    str(open_tab.get("url") or ""), publisher, identifier
                ):
                    return {
                        "status": "blocked",
                        "reason": "challenge",
                        "signal": "title:active-tab",
                        "doi": identifier,
                        "publisher": publisher.name,
                        "final_url": open_tab.get("url") or target,
                        "mhtml_path": None,
                        "bytes": 0,
                        "quota_charged": 0,
                        "quota_reason": "open_tab",
                        "next": _page_next({"status": "blocked", "reason": "challenge"}),
                    }
                reuse = bool(identifier) and identifier in str(open_tab.get("url") or "")
                if not reuse and identifier and open_tab.get("path"):
                    # ACS (and friends) keep the DOI out of the landing URL, so a substring test
                    # can never match there and a page the reader already has on screen was
                    # re-navigated — two units, and often another challenge (measured 2026-11-26).
                    # The page's own `citation_doi` is a positive identity, not a guess.
                    reuse = (
                        citation_doi(Path(str(open_tab["path"]))).casefold()
                        == identifier.casefold()
                    )
                if reuse:
                    # Identity is not content: a page whose DOI matches can still be a paywall
                    # or an abstract (audit 2026-11-26, F06). The classifier the navigation path
                    # uses decides here too, so `full_text` means the same thing on both paths.
                    probe_tab = _classify_saved(open_tab, url=str(open_tab.get("url") or ""))
                    published, capture_sha256 = self._publish_page(
                        Path(str(open_tab.get("path") or "")),
                        _page_meta(open_tab),
                        identifier or str(open_tab.get("url") or ""),
                    )
                    return {
                        **probe_tab,
                        "source": "open-tab",
                        "doi": identifier,
                        "publisher": publisher.name,
                        "final_url": open_tab.get("url"),
                        "captured_url": str(open_tab.get("url") or ""),
                        "mhtml_path": str(published),
                        "capture_sha256": capture_sha256,
                        "bytes": open_tab.get("bytes"),
                        "title": open_tab.get("title"),
                        # It was already open: nothing was navigated, nothing was charged.
                        "quota_charged": 0,
                        "quota_reason": "open_tab",
                        "view_applied": False,
                        "fulltext_url": None,
                        "next": _page_next(probe_tab),
                    }
                # Not the article: that capture was a guess, so it must not become a file.
                with suppress(OSError):
                    Path(str(open_tab.get("path") or "")).unlink()

            navigation_actions = () if resume else article_navigation(self, target, publisher)
            if assets and navigation_actions:
                # ADR 0026: the figure session has to be attached *before* the navigation, so the
                # flag rides on the goto itself rather than on a separate action. Set here rather
                # than in `page_nav` because the installed build may replace that module.
                navigation_actions = (
                    Action("goto", {**navigation_actions[0].params, "assets": True}),
                )
            try:
                outcomes = (
                    ()
                    if resume
                    else self._run(
                        Plan(
                            channel=f"page:{publisher.name}",
                            purpose="detail",
                            # One navigation to the article, built in one place (ADR 0025).
                            actions=navigation_actions,
                        ),
                        spec,
                    )
                )
            except RiskBlocked as blocked:
                # The wall was named by the `goto` outcome itself (gate title / captcha /
                # verify redirect), so the planner stopped before the next action: nothing
                # was captured, nothing was written (ADR 0004). Remembered so the next
                # attempt looks at the reader's own tab first instead of navigating again.
                self._page_cache_put(target, {"status": "blocked", "title": target})
                return {
                    **blocked.to_payload(),
                    "doi": identifier,
                    "publisher": publisher.name,
                    "final_url": target,
                    "mhtml_path": None,
                    "bytes": 0,
                    # What actually ran, reported by the planner: a plan of two navigations whose
                    # first was refused used one unit, not two (audit 2026-11-26, R31-06).
                    "quota_charged": getattr(
                        blocked, "charged", _network_actions(navigation_actions)
                    ),
                    "quota_reason": "challenge",
                    "next": _page_next({"status": "blocked", "reason": "challenge"}),
                }
            except ActionError as error:
                # A navigation the bridge gave up on is not a navigation that did not happen: the
                # tab may land after the caller has been told "timeout" (ADR 0030, second slice).
                return _navigation_unconfirmed(
                    code=getattr(error, "code", "") or "navigation_failed",
                    operation_id=getattr(error, "operation_id", "") or "",
                    doi=identifier,
                    publisher=publisher.name,
                    target=target,
                    error=str(error),
                    issued=getattr(error, "operation_issued", None),
                )
            failed = outcomes[-1] if outcomes else None
            if failed is not None and not failed.ok:
                # The navigation failed *after* it was dispatched (or was refused by the bridge).
                # Report it here, from the outcome itself, so the operation id travels with the
                # answer instead of being dropped on the way to an exception (F46-01).
                failed_data = failed.data if isinstance(failed.data, dict) else {}
                issued = failed_data.get("operation_issued")
                return _navigation_unconfirmed(
                    code=str(failed.error or "") or "navigation_failed",
                    operation_id=str(failed_data.get("operation_id") or ""),
                    doi=identifier,
                    publisher=publisher.name,
                    target=target,
                    error=str(failed.error or ""),
                    issued=issued if isinstance(issued, bool) else None,
                )
            final_url = outcomes[-1].url or target if outcomes else target
            # Only the last navigation's title can be this page's title. With two `goto`s (the
            # warmup patch) the first one belongs to another page, and an empty title means the
            # page was still painting when the extension read it — that is "no evidence yet",
            # not "look at an earlier page" (measured 2026-11-26, T0 1a).
            last = outcomes[-1].data if outcomes and isinstance(outcomes[-1].data, dict) else {}
            wall_title = last.get("title") if isinstance(last.get("title"), str) else ""
            marker = challenge_in_title(str(wall_title))
            if marker and last.get("halted") is False:
                # The extension times the gate title for 1.5 s and reports `halted`. A title that
                # did not persist is an interstitial on its way out — the ACS one clears itself in
                # ~40 s (live 2026-11-26) — so the capture decides instead of the title.
                marker = None
            if marker and not _page_evidence_site(
                str(last.get("url") or final_url), publisher, identifier
            ):
                marker = None
            if marker:
                # The title is a claim about the tab at the instant `goto` returned, not a
                # verdict about the page: measured 2026-11-26, ACS answered 「请稍候…」 and the
                # article itself was on screen minutes later. A person can clear it in one click,
                # so ask them — the window comes to the front and the extension watches the title
                # for ten seconds (ADR 0027). Cleared means the article is there; not cleared
                # means this read stops, and a batch skips the publisher (plan 2026-11-26 §三).
                self._page_cache_put(target, {"status": "blocked", "title": wall_title})
                # Cloudflare's passive interstitial clears itself in a few seconds: waiting 25 s
                # once is honest, telling the reader to click after 10 s was not (2026-12-03).
                # An interactive captcha keeps the short wait — a human is already the answer.
                passive = _is_passive_challenge(f"{wall_title} {marker}")
                gate = self._await_gate_clear(
                    publisher,
                    spec,
                    budget_ms=_GATE_WAIT_EXTENDED_MS if passive else _GATE_WAIT_MS,
                )
                if not gate["cleared"]:
                    # The last polled title decides: a title that no longer carries a gate marker
                    # means the page entered between the last poll and this line (Cloudflare does
                    # exactly that, just after a timeout). Continuing is the honest answer; the
                    # capture below proves it either way.
                    late = str(gate.get("title") or "")
                    if late and not challenge_in_title(late):
                        gate = {
                            **gate,
                            "cleared": True,
                            "reason": "cleared_after_timeout",
                        }
                if not gate["cleared"]:
                    # Two different failures, two different names: "the wait ran and the person
                    # did not clear it" versus "the wait could not run at all".
                    waited = bool(gate.get("ran"))
                    return {
                        "status": "blocked",
                        "reason": "verification_timeout" if waited else "gate_wait_unavailable",
                        "signal": f"title:{marker}",
                        "doi": identifier,
                        "publisher": publisher.name,
                        "final_url": gate["url"] or final_url,
                        "mhtml_path": None,
                        "bytes": 0,
                        "title": gate["title"] or wall_title,
                        "action_required": "manual_verification",
                        # A caller has to be able to *show* this: the read stopped waiting for a
                        # person, and the next step belongs to them (2026-12-03: the answer had
                        # `action_required` and nothing else highlighted it).
                        "notice": (
                            "这张页面被验证拦截了：请在 wensu 浏览器窗口里点一下通过验证，"
                            "然后用同一个 DOI 再读一次（会复用这个标签页，不重复导航）。"
                        ),
                        "human_step_required": True,
                        "waited": waited,
                        "wait_reason": gate["reason"],
                        "quota_charged": _charged_units(outcomes),
                        "quota_reason": "challenge",
                        "next": (
                            "the verification page has not cleared yet (the read waited for it): "
                            "solve it in the wensu browser window, then call page_read again with "
                            "the same doi — it resumes this tab without navigating."
                            if waited
                            else (
                                "the wait for the verification page could not run "
                                f"({gate['reason']}): a tool/build problem, not a slow click — "
                                "check `status` for the running worker and its capabilities."
                            )
                        ),
                    }
            # Publisher article bodies render after the load event: capturing straight after
            # `goto` returned 1.8 KB of "Highlights" from a ScienceDirect article page that
            # was fully accessible (0.12.59, real run after signing in).
            #
            # ADR 0031: on a build that advertises `readiness_observe`, this waits for tab
            # metadata to be a candidate instead of sleeping a fixed 1200 ms — evidence instead of
            # a timer, and the observation costs no quota and issues no request. An older worker
            # gets the old behaviour, and the answer says which one ran.
            readiness = self._observe_before_capture(final_url, publisher, spec, last)
            navigation_tab = last.get("tab_id")
            try:
                saved = self._snapshot_locked(
                    tab="work",
                    tab_id=navigation_tab if isinstance(navigation_tab, int) else None,
                    assets=assets,
                )
            except ActionError as error:
                # ADR 0031: a capture that did not come back is `capture` / `capture_unconfirmed`,
                # not an opaque bridge error and not "the page has no body". The bytes may still
                # arrive — `navigation_status(<operation_id>)` answers that, and a caller must not
                # start a second capture meanwhile.
                if "timeout" in (getattr(error, "code", "") or "").casefold():
                    return {
                        "status": "no_page",
                        "reason": "capture_unconfirmed",
                        "stage": "capture",
                        "code": getattr(error, "code", "") or "bridge.timeout",
                        "doi": identifier,
                        "publisher": publisher.name,
                        "final_url": final_url,
                        "mhtml_path": None,
                        "readiness": readiness,
                        "operation_id": getattr(error, "operation_id", "") or "",
                        "capture_issued": getattr(error, "operation_issued", None),
                        "quota_charged": _charged_units(outcomes),
                        "quota_reason": "navigate",
                        "next": (
                            "the capture was sent and never came back: ask "
                            "`navigation_status(<operation_id>)` about it instead of capturing "
                            "again — the browser may still be producing the file."
                        ),
                    }
                raise
            probe = _classify_saved(saved, url=final_url)
            # A client-rendered article is not in the DOM one second after the navigation, and
            # the capture is cheap (0 quota, ~100 ms measured on a 9.4 MB page), so look again a
            # bounded number of times and keep the richest take. The old code took exactly one
            # extra look and only when the shell had no headings — which a real shell has
            # (2026-12-09, `10.1089/soro.2019.0115`: shell 617 KB, article 9.4 MB).
            attempts = 0
            seen_bytes = int(saved.get("bytes") or 0)
            for wait_ms in _RECAPTURE_WAITS_MS:
                if saved.get("status") == "blocked" or not _still_rendering(probe):
                    break
                attempts += 1
                self._page_sleep(publisher, spec, wait_ms)
                retry = self._snapshot_locked(tab="work", activate=True)
                retry_probe = _classify_saved(retry, url=final_url)
                retry_bytes = int(retry.get("bytes") or 0)
                if retry_probe.get("status") == "blocked":
                    # The wall appeared between the two looks: stop here and report it, rather
                    # than keep capturing a challenge page (ADR 0004).
                    with suppress(OSError):
                        Path(str(saved.get("path") or "")).unlink()
                    saved, probe = retry, retry_probe
                    break
                if _capture_rank(retry_probe) > _capture_rank(probe):
                    # The later take wins, so the earlier one is inspection debris: delete it
                    # rather than leave a copy of an older render next to the article.
                    with suppress(OSError):
                        Path(str(saved.get("path") or "")).unlink()
                    saved, probe = retry, retry_probe
                    seen_bytes = max(seen_bytes, retry_bytes)
                    if probe.get("status") == "ok":
                        break
                    continue
                with suppress(OSError):
                    Path(str(retry.get("path") or "")).unlink()
                # The page is *always* the article: when we only have the frame, the frame has
                # simply not been replaced yet. So an unchanged take is not proof of anything —
                # two in a row are not either (2026-12-09: a ScienceDirect article gave 1,015
                # words and stopped after two identical takes, while the same URL reads 19,997
                # words a few seconds later). Keep sampling with a per-attempt wait until the
                # body appears or the attempts run out; captures are free.
                if retry_bytes > seen_bytes:
                    seen_bytes = retry_bytes
            readable = Path(str(saved.get("path") or ""))
            if saved.get("status") == "blocked" or probe.get("status") == "blocked":
                # The site asked for a person (extension-level challenge or the probe's own
                # marker match). Nothing more may be fetched; the captured bytes were
                # discarded by `_snapshot_locked`, so there is no file to point at.
                self._page_cache_put(target, {"status": "blocked", "title": saved.get("title")})
                stored = saved.get("path")
                return {
                    **(probe if probe.get("status") == "blocked" else {}),
                    **saved,
                    "doi": identifier,
                    "publisher": publisher.name,
                    "final_url": final_url,
                    "mhtml_path": str(stored) if stored else None,
                    "quota_charged": _charged_units(outcomes),
                    "quota_reason": "challenge",
                    "next": _page_next({"status": "blocked", "reason": "challenge"}),
                }

            # A landing page that shows only the abstract often carries the address of the view
            # that holds the body (`citation_fulltext_html_url`) — ACS lands on
            # `/jacsat/article/…` and injects the body only on "Full Text" (2026-11-26 report
            # P1-4). This is opt-in because it costs another navigation: a caller that wants the
            # body asks for `view="full"` and pays for the second look.
            view_applied = False
            fulltext_declared = ""
            # Only worth a second navigation when the first capture held no body: a page that
            # already has the article is not improved by following another address (audit F07).
            if view == "full" and probe.get("status") != "ok" and readable.is_file():
                fulltext_declared = citation_fulltext_url(readable)
                if fulltext_declared and fulltext_declared != final_url:
                    follow = self._follow_fulltext(fulltext_declared, publisher, spec)
                    # Counted whether or not it helped: the ledger was charged for what ran.
                    outcomes = (*outcomes, *follow.outcomes)
                    if follow.blocked is not None or (
                        isinstance(follow.saved, dict) and follow.saved.get("status") == "blocked"
                    ):
                        # The site refused during the follow-up — either the planner raised, or
                        # the snapshot itself recognized the wall. Both are a stop, and folding
                        # the second one into "no benefit" reported the initial paywall instead
                        # (retest 2026-11-26, §3).
                        payload = dict(follow.blocked or {})
                        payload.setdefault("status", "blocked")
                        payload.setdefault("reason", "challenge")
                        payload.setdefault("action_required", "manual_verification")
                        return {
                            **payload,
                            "doi": identifier,
                            "publisher": publisher.name,
                            "final_url": follow.final_url or final_url,
                            "fulltext_url": fulltext_declared,
                            "view_applied": False,
                            "mhtml_path": None,
                            "bytes": 0,
                            "quota_charged": _charged_units(outcomes) + follow.charged,
                            "quota_reason": "challenge",
                            "next": _page_next({"status": "blocked", "reason": "challenge"}),
                        }
                    if follow.probe is not None and follow.probe.get("status") == "ok":
                        assert follow.saved is not None
                        saved, probe = follow.saved, follow.probe
                        final_url = follow.final_url or final_url
                        readable = Path(str(saved.get("path") or ""))
                        view_applied = True

            # Identity of the capture, not just of the request: the tab can move between the
            # navigation and the snapshot. Two pieces of evidence, and the order matters — the
            # address the capture came from is checked first, `citation_doi` is the extra
            # confirmation (retest 2026-11-26, §补充 F05: a Wiley request answered with an ACS
            # page and no DOI metadata still came back `ok`).
            declared = citation_doi(readable) if readable.is_file() else ""
            captured_url = str(saved.get("url") or "")
            # `target` is the address this read navigated to: what a URL-only request constrained.
            refused, identity = _page_identity(captured_url, declared, identifier, target)
            if identifier and declared and declared.casefold() != identifier.casefold():
                # Only meaningful when the caller named a DOI. Comparing a declared DOI with an
                # empty request refused a correct ScienceDirect capture (F55-01).
                refused = True
            # A publisher that answers a deep link with its home page is not showing a partial
            # article: the P5 acceptance got 192 words of an ACS home page reported as
            # `abstract_only`, which reads like "this article has no body". Judging the address is
            # cheap and says what actually happened (2026-11-26).
            landing_home = identity == "publisher_only" and _is_home_page(captured_url)
            # ADR 0030, second slice: did this capture follow the navigation this read issued?
            # `match` / `mismatch` / `absent` — absence is not a failure, because a worker from an
            # older build (or a build the user assembled) does not report it; a *mismatch* is.
            capture_nav = str(saved.get("navigation_id") or "")
            # The navigation the capture **followed**, which is the last one this read issued, not
            # the first. A plan of two `goto`s (the private navigation patch: publisher front page,
            # then the article) issued two ids; the snapshot records the tab's most recent one, and
            # taking the first id here rejected a perfectly good capture on a real read
            # (2026-11-27, `10.3390/s26041303`, `capture_navigation: mismatch`).
            read_nav = next(
                (
                    str(outcome.data.get("navigation_id"))
                    for outcome in reversed(outcomes)
                    if isinstance(outcome.data, dict) and outcome.data.get("navigation_id")
                ),
                "",
            )
            if not capture_nav or not read_nav:
                capture_navigation = "absent"
            elif capture_nav == read_nav:
                capture_navigation = "match"
            else:
                capture_navigation = "mismatch"
                # A tab the reader moved, or a navigation this read did not issue: either way the
                # bytes are not the page we asked for.
                refused = True
            if refused or landing_home:
                with suppress(OSError):
                    readable.unlink()
                reason = (
                    "capture_mismatch"
                    if refused and capture_navigation != "mismatch"
                    else "unverified_capture"
                    if refused
                    else "landing_home"
                )
                self._page_cache_put(target, {"status": "blocked", "title": reason})
                return {
                    "status": "no_page",
                    "reason": reason,
                    # The bytes arrived and were rejected on identity: say so, instead of letting
                    # the derivation guess `navigate` from a status it cannot read (2026-11-27).
                    "stage": "identity",
                    "doi": identifier,
                    "publisher": publisher.name,
                    "final_url": final_url,
                    "declared_doi": declared,
                    "captured_url": captured_url,
                    "tab_id": saved.get("tab_id"),
                    "navigation_id": capture_nav or None,
                    "capture_navigation": capture_navigation,
                    "mhtml_path": None,
                    "bytes": 0,
                    "quota_charged": _charged_units(outcomes),
                    "quota_reason": "navigate",
                    "next": (
                        "the capture followed a different navigation than the one this read "
                        "issued (ADR 0030): ask again — something moved the tab."
                        if capture_navigation == "mismatch"
                        else (
                            # State what was observed. Claiming the tab moved blamed the reader
                            # for a wrong comparison (F55-01).
                            "the captured page names another article than the one asked for "
                            f"(page declares {declared or 'no DOI'}, "
                            f"captured {captured_url or 'no URL'}); "
                            "this is a different article, not a slow click."
                        )
                        if refused
                        else (
                            "the publisher answered with its home page instead of the article "
                            "(no DOI anywhere on it): ask again, or pass the article's own URL."
                        )
                    ),
                }

            # Publish the one capture this answer describes: `pages/<doi>/page.mhtml`, written
            # once and atomically. Everything up to here worked on staged bytes, so a read that
            # looked twice or glanced at the reader's tab leaves no half-described file behind
            # (audit 2026-11-26, R31-04).
            #
            # The storage key is the DOI the answer can *prove*, not the one the caller happened to
            # pass: a URL-only request has no identifier, and the capture then landed under a
            # title+hash folder although the page declared its DOI — the same article read twice
            # would produce two files, and a DOI read later would not replace either (real read
            # 2026-11-27, F57-01). `declared` is only used when identity accepted it.
            storage_key = identifier or (declared if not refused else "")
            published, capture_sha256 = self._publish_page(readable, _page_meta(saved), storage_key)
            readable = published
            # Figures are written *now*, beside the published page, not while the capture was
            # still staged: the first version wrote them into `pages/.probe/assets`, where the
            # answer could point at a directory that the next read would sweep away.
            reported = saved.get("figures_raw")
            if reported is not None:
                saved["figures"] = self._write_figures(
                    self._transaction_adapter(),
                    Path(readable).parent,
                    list(reported),
                    str(saved.get("figures_reason") or ""),
                )
                # `seen` vs `dom` vs `kept` is what separates "the page has fewer figures than it
                # declared" from "we could not read them": the numbers disagree for a reason.
                saved["figures"]["stats"] = saved.get("figures_stats") or {}
                if str(saved["figures"].get("reason") or "") == "debugger_not_attached":
                    # The gate wait drops the debugger on purpose (a challenge page must not have
                    # one attached). The figures then need one more navigation, and the answer says
                    # so instead of leaving an empty directory unexplained.
                    saved["figures"]["next"] = (
                        "the verification page was waited for with no debugger attached; read the "
                        "same doi once more (one navigation) to fetch its figures"
                    )

            result = {
                **probe,
                "doi": identifier,
                "publisher": publisher.name,
                "final_url": final_url,
                # What was actually captured, so a caller can check it instead of trusting it:
                # the tab can move between the navigation and the snapshot.
                "captured_url": str(saved.get("url") or ""),
                # Which rule set produced this verdict — the same stamp a cache hit reports, so
                # the two answers are comparable (audit F13).
                "judge": _PAGE_JUDGE_REV,
                # How strongly the capture was tied to this article: `declared` (the page prints
                # the DOI), `url` (the address carries it) or `publisher_only` (nothing
                # contradicts it, nothing confirms it). A caller that needs article identity can
                # treat `publisher_only` as "unconfirmed" instead of guessing (audit R31-03).
                "identity": identity,
                # The value the identity decision actually used. `identity: declared` without it
                # made a caller re-derive the DOI from the references, and one probe got a negative
                # answer out of a correct capture (real-browser acceptance 2026-11-27, F53-03).
                "declared_doi": declared or None,
                # How the capture was timed (ADR 0031): `strategy: observe|settle`, the state the
                # observation ended in, and whether the budget ran out first. A caller can tell
                # "the page was ready" from "we captured anyway" without guessing.
                "readiness": readiness,
                "mhtml_path": str(readable),
                # ADR 0026: the figure bytes the network delivered during this navigation, already
                # written beside the page. `None` when the read did not ask for them, so "off" and
                # "asked but nothing came" stay distinguishable.
                "figures": saved.get("figures"),
                # Which tab and which navigation produced this capture (ADR 0030).
                "tab_id": last.get("tab_id"),
                "navigation_id": read_nav or None,
                "capture_navigation": capture_navigation,
                # Which bytes this answer is about. A later capture of the same article replaces
                # the file, so an answer that quotes a digest can be checked instead of trusted.
                "capture_sha256": capture_sha256,
                "bytes": int(saved.get("bytes") or 0),
                "title": str(saved.get("title") or probe.get("title") or ""),
                # Billed per navigation, measured: `snapshot` is not in `NETWORK_VERBS` and is
                # free, so the old flat 2 over-quoted every direct read (measured 2026-11-26 on
                # the live ledger and in `policy.py:354`).
                "quota_charged": _charged_units(outcomes),
                "quota_reason": "navigate",
                "view_applied": view_applied,
                "fulltext_url": fulltext_declared or None,
                "next": _page_next(probe),
            }
            # ADR 0045: one call does capture + convert + bookkeeping. `md` / `library` / `pending`
            # tell the caller where the paper went without it having to ask a second tool.
            result.update(
                self._record_capture(
                    published,
                    identifier,
                    capture_sha256,
                    str(result.get("title") or ""),
                    evidence=result,
                )
            )
            if probe.get("status") == "ok":
                self._page_cache_put(target, result)
            elif probe.get("reason") == "doi_not_found":
                # There is no article here, so the capture is discarded instead of becoming a
                # file a caller could mistake for one, and only the navigation is reported.
                with suppress(OSError):
                    readable.unlink()
                result["mhtml_path"] = None
                result["bytes"] = 0
                result["quota_charged"] = _charged_units(outcomes)
                result["quota_reason"] = "navigate"
            return result

    def _collect_chunks(self, adapter: Any, first: dict[str, Any]) -> bytes:
        """Assemble the capture from base64 chunks the extension hands out on request."""

        token = str(first.get("token") or "")
        total = int(first.get("total") or 0)
        if not token or total <= 0:
            raise ActionError(
                "the extension sent no page data",
                verb="snapshot",
                code="snapshot.empty",
                stage="snapshot",
            )
        if total > MAX_SNAPSHOT_BYTES:
            raise ActionError(
                f"the page is {total} bytes, larger than the {MAX_SNAPSHOT_BYTES}-byte cap",
                verb="snapshot",
                code="snapshot.too_large",
                stage="snapshot",
            )

        buffer = bytearray()
        chunk = str(first.get("base64") or "")
        while True:
            if chunk:
                buffer.extend(base64.b64decode(chunk))
            if len(buffer) >= total:
                break
            follow_up = adapter.execute(
                Action("snapshot", {"token": token, "offset": len(buffer)}),
                timeout_ms=config.snapshot_timeout_ms(),
            )
            if not follow_up.ok:
                raise ActionError(
                    f"the page could not be read back ({follow_up.error or 'action.failed'})",
                    verb="snapshot",
                    code=follow_up.error or "snapshot.chunk",
                    stage="snapshot",
                )
            chunk = str(dict(follow_up.data).get("base64") or "")
            if not chunk:
                raise ActionError(
                    "the extension stopped sending data mid-page",
                    verb="snapshot",
                    code="snapshot.chunk",
                    stage="snapshot",
                )
        return bytes(buffer[:total])

    def _lease_enter(self) -> tuple[str, int] | None:
        """Take the shared lease — only in `enforce` mode, and only if the chain can honour it.

        Returns `(lease_id, fence)` when a lease is held, `None` in observe mode. A refusal raises
        `ScholarSearchError` whose `code` is one of the `lease_*` reasons, so the read answers
        `blocked` with a stage of `navigate` and spends nothing: the refusal happens before any
        action is planned, let alone dispatched.
        """

        if lease_mode() != "enforce":
            return None
        build = self._bridge_build()
        missing = missing_features(build)
        if missing:
            raise ScholarSearchError(
                "the connected browser build does not advertise "
                f"{', '.join(missing)}: run `wensu doctor`, reload the extension, then try again "
                "— refusing rather than pretending to protect this call"
            )
        store = LeaseStore()
        job_id = uuid.uuid4().hex[:12]
        lease = store.acquire(lease_id=f"lease-{job_id}", job_id=job_id)
        if lease is None:
            current = store.read()
            reason = (
                "lease_unconfirmed"
                if current.state in {"unconfirmed", "recovering", "quarantined"}
                else "lease_held"
            )
            raise ScholarSearchError(
                f"the browser is not available: {reason} (lease state {current.state}) — "
                "wait for the previous call to settle, or ask `navigation_status` about it"
            )
        return lease.lease_id, lease.fence

    def _lease_exit(self, lease: tuple[str, int] | None, exc: object) -> None:
        """Declare the call finished. Evidence decides whether the lease frees, nothing else."""

        if lease is None:
            return
        lease_id, fence = lease
        store = LeaseStore()
        # A call that raised before any action is the one case we can prove was not issued; every
        # other path leaves the operation's fate to the receipt that arrives (or does not).
        evidence = "refused_before_navigation" if exc is not None else "settled_with_receipt"
        with suppress(OSError, ValueError, ScholarSearchError):
            store.finish(lease_id=lease_id, fence=fence, evidence=evidence)

    def _bridge_build(self) -> dict[str, Any]:
        """What the connected build advertised in its handshake, or `{}`."""

        try:
            describe = getattr(self._transaction_adapter(), "info", None)
            info = describe() if callable(describe) else {}
        except (ActionError, ScholarSearchError, OSError):
            return {}
        return info if isinstance(info, dict) else {}

    def browser_busy(self) -> bool:
        """Is another read holding the browser right now?

        `page_read` is one call that runs a whole plan, and a caller has no way to see whether the
        previous call is still inside it — which is exactly the reader the timeout story needs
        (P5 acceptance 2026-11-26: "the AI cannot tell whether the last action finished"). The
        lock already knows: if it cannot be taken without waiting, a plan is in flight.
        """

        path = self._browser_lock_path()
        try:
            with interprocess_lock(path, timeout_s=0.0):
                return False
        except LockUnavailable:
            # Permission denied is not "busy": waiting would never free it.
            return False
        except (ScholarSearchError, OSError):
            return True

    def navigation_status(self, operation_id: str) -> dict[str, Any]:
        """What is known about one action whose caller may have given up on it.

        Read-only and free: it reads the shared ledger, issues no browser action and holds no
        lease. `known: false` means "no facts here", which is **not** the same as "the navigation
        was not issued" — that distinction is the whole point of the tri-state
        (docs/protocol-lease.md).
        """

        identifier = str(operation_id or "").strip()
        if not identifier:
            return {
                "ok": False,
                "known": False,
                "error": "usage.operation_id",
                "next": "pass the operation_id from a read's evidence or from status.last_job.",
            }
        operation = LeaseStore().operation(identifier)
        if operation is None:
            return {
                "ok": True,
                "known": False,
                "target_operation_id": identifier,
                "source": "ledger",
                "operation": {"state": "unknown", "navigation_issued": None},
                "quota_charged": 0,
                "next": (
                    "no facts were archived for this operation yet: it may still be in flight, or "
                    "the record is gone. Do not read this as 'the navigation was not issued'."
                ),
            }
        return {
            "ok": True,
            "known": True,
            "target_operation_id": identifier,
            "source": "ledger",
            "operation": {
                "action": operation.action,
                "state": operation.state,
                "navigation_issued": operation.navigation_issued,
                "navigation_id": operation.navigation_id or None,
                "tab_id": operation.tab_id,
                "quiescent": operation.quiescent,
                "outcome": operation.outcome or None,
                "error_code": operation.error_code or None,
                "receipt_seq": operation.receipt_seq,
            },
            "quota_charged": 0,
            "next": (
                "these are the facts that were archived; a live look at the tab is not part of "
                "this build yet."
            ),
        }

    def last_job(self) -> dict[str, Any] | None:
        """The last finished read, for a caller that wants to know how the previous one ended."""

        path = self._last_job_path()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _last_job_path(self) -> Path:
        # The writer and `status`'s reader must agree on one path, and it is the home's: "how did
        # the last read end" is about this caller's work, not about the browser's shared ledger
        # (F41-03).
        return self._home_dir / "state" / "last-job.json"

    def _readiness_build(self) -> dict[str, Any] | None:
        """What the connected worker says it can do. A seam: tests replace this, not the browser."""

        try:
            describe = getattr(self._transaction_adapter(), "info", None)
            if describe is None:
                return None
            info = describe()
        except (OSError, ValueError, RuntimeError, ScholarSearchError):
            return None
        return info if isinstance(info, dict) else None

    def _observe_before_capture(
        self,
        target: str,
        publisher: Publisher,
        spec: Any,
        last: dict[str, Any],
    ) -> dict[str, Any]:
        """Decide *when* the capture is worth starting — never whether it may happen.

        ADR 0031: the readiness budget times the *first* capture; when it runs out the capture
        happens anyway and the evidence says `budget_exhausted`. Timers never decide that the page
        is absent. A worker without `readiness_observe` keeps the old fixed settle, and the answer
        records `strategy: "settle"` so nobody mistakes a sleep for an observation.
        """

        evidence: dict[str, Any] = {"strategy": "settle", "state": "not_observed"}
        if not readiness_supported(self._readiness_build()):
            self._run(
                Plan(
                    channel=f"page:{publisher.name}",
                    purpose="detail",
                    actions=(Action("sleep", {"ms": _ARTICLE_SETTLE_MS}),),
                ),
                spec,
            )
            return evidence

        evidence["strategy"] = "observe"
        spent_ms = 0.0
        state = "observing"
        budget_ms = config.readiness_budget_ms()
        while spent_ms < budget_ms:
            budget = int(min(_OBSERVE_RPC_MS, budget_ms - spent_ms))
            if budget <= 0:
                break
            params: dict[str, Any] = {"mode": "observe", "observe_ms": budget}
            tab_id = last.get("tab_id")
            if isinstance(tab_id, int):
                params["tab_id"] = tab_id
            try:
                outcomes = self._run(
                    Plan(
                        channel=f"page:{publisher.name}",
                        purpose="detail",
                        actions=(Action("snapshot", params, timeout_ms=budget + 5_000),),
                    ),
                    spec,
                )
            except (ActionError, ScholarSearchError) as error:
                # An observation that cannot run is not a wall and not a verdict: fall back to
                # capturing, which is what the budget expiring does anyway.
                evidence["observation_error"] = str(getattr(error, "code", "") or str(error))
                state = "unavailable"
                break
            data = outcomes[-1].data if outcomes and isinstance(outcomes[-1].data, dict) else {}
            state = str(data.get("state") or "observing")
            # Milliseconds everywhere: mixing them with seconds made the loop run 30 000 rounds in
            # the first draft of this (the fixture caught it before it reached a browser).
            spent_ms += float(data.get("elapsed_ms") or 0) or _OBSERVE_RPC_MS
            page_state = data.get("page_state")
            if isinstance(page_state, dict):
                evidence["page_state"] = {
                    "status": page_state.get("status"),
                    "title": page_state.get("title"),
                }
                # The wall vocabulary stays in the kernel (`core/risk.py`); the worker only reports
                # what the tab says. A title that names a challenge is a wall even if the worker
                # was happy to call the page a candidate.
                title = str(page_state.get("title") or "")
                if state != "tab_lost" and (challenge_in_title(title) or _mentions_risk(title)):
                    state = "risk"
            if state in {"candidate", "risk", "tab_lost"}:
                break
        evidence["state"] = state
        evidence["elapsed_ms"] = int(spent_ms)
        evidence["budget_exhausted"] = state == "observing" and spent_ms >= budget_ms
        if state == "risk":
            raise RiskBlocked(
                f"the page asks for a person ({(evidence.get('page_state') or {}).get('title')})",
                signal="challenge",
                cooldown_until=None,
            )
        # An "observed" tab is the browser's metadata settling, not the article being on screen:
        # a client-rendered article reports `complete` and its own title long before its body
        # exists (2026-12-09: 617 KB of frame at that point, 9.4 MB a few seconds later). So the
        # first capture is never taken immediately — the settle below applies to both strategies.
        self._settle_before_capture(publisher, spec, already_ms=spent_ms)
        return evidence

    def _settle_before_capture(self, publisher: Publisher, spec: Any, *, already_ms: float) -> None:
        """Wait out the rest of the first-look settle, as audited `sleep`s."""

        self._page_sleep(publisher, spec, _ARTICLE_SETTLE_MS - int(already_ms))

    def _page_sleep(self, publisher: Publisher, spec: Any, total_ms: int) -> None:
        """Sleep on the page's channel, split into chunks the policy allows.

        `sleep` is capped at `MAX_SLEEP_MS` (3 s) by `core/params.py`, and that cap is about
        pacing a page, not about this wait. Raising it for these longer gaps would loosen the
        cap for every caller, so the wait is expressed as several legal sleeps instead.
        """

        remaining = max(0, int(total_ms))
        while remaining > 0:
            chunk = min(remaining, MAX_SLEEP_MS)
            self._run(
                Plan(
                    channel=f"page:{publisher.name}",
                    purpose="detail",
                    actions=(Action("sleep", {"ms": chunk}),),
                ),
                spec,
            )
            remaining -= chunk

    def _resume_page(self, job_id: str) -> dict[str, Any]:
        """Continue a read that stopped at a wall — capture the page, never navigate.

        The person cleared the challenge in the browser; the page they cleared is the one to read.
        So this is: verify the earlier job is the one being continued, re-read its target, then run
        the capture half of `_read_page` against the tab that is already there.

        It does not inherit the old answer's verdict and does not rewrite it: the earlier call said
        `timeout` and stays `timeout` in `last_job` history. This call gets its own `job_id` and its
        own answer, with `resumed_from` pointing at the one it continued.
        """

        record = self._read_last_job()
        if not record or str(record.get("job_id") or "") != job_id:
            raise PolicyError(
                f"no read to resume for {job_id!r}: the state file names a different job "
                f"({record.get('job_id') if record else 'nothing'}) — resume continues the *last* "
                "read, and a read that already succeeded needs no resume",
                rule="policy.resume_unknown",
            )
        target = str(record.get("final_url") or record.get("captured_url") or "")
        identifier = str(record.get("doi") or "")
        answer = self._read_page(url=target, doi=identifier, resume=True)
        answer["job_id"] = uuid.uuid4().hex[:12]
        answer["resumed_from"] = job_id
        answer["stage"] = _page_stage(answer)
        answer["evidence"] = _page_evidence(answer)
        answer["terminal"] = _page_terminal(answer)
        self._note_job(answer)
        return _page_full_text(answer)

    def _read_last_job(self) -> dict[str, Any]:
        try:
            raw = self._last_job_path().read_text(encoding="utf-8")
            parsed = json.loads(raw)
        except (OSError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _note_job(self, answer: dict[str, Any]) -> None:
        """Remember how this read ended. Best effort: a state file must never fail a read."""

        record = {
            key: answer.get(key)
            for key in (
                "job_id",
                "terminal",
                "stage",
                "status",
                "reason",
                "doi",
                "publisher",
                "quota_charged",
                "capture_sha256",
                # Where the read actually landed: a resume continues *this* address, and asking
                # the caller to pass it back would let a typo resume the wrong article.
                "final_url",
                "captured_url",
                # The action the caller would have to ask about if this read timed out (F46-01).
                "operation_id",
            )
            if answer.get(key) not in (None, "")
        }
        record["finished_at"] = time.time()
        try:
            path = self._last_job_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        except (OSError, ValueError):
            return

    def _browser_lock_path(self) -> Path:
        """The lock that serialises the browser — machine-scoped, not per-home (ADR 0029)."""

        return config.browser_state_dir() / "browser.lock"

    def _stage_page(self, payload: bytes, meta: dict[str, str]) -> Path:
        """Write a captured page into `pages/.probe/`: inspection, not storage.

        Every `snapshot` used to write the article's own `page.mhtml`, so one read that looked
        twice — or a look at the reader's own tab — left bytes behind that no verdict described
        (audit 2026-11-26, R31-04). Staged bytes have no identity yet; the one capture the answer
        refers to is published, once, by `_publish_page`.
        """

        staged_dir = library.pages_root(self._home_dir) / ".probe"
        staged_dir.mkdir(parents=True, exist_ok=True)
        # Inspection left-behinds are not storage: a capture nobody published (the first look
        # that a second look replaced, the reader's own tab) is deleted as it happens, and this
        # sweep covers the ones a crashed run left behind.
        for stale in staged_dir.glob("*.mhtml"):
            try:
                if time.time() - stale.stat().st_mtime > _PROBE_TTL_S:
                    stale.unlink()
            except OSError:
                continue
        body = _strip_scripts(payload)
        name = f"{time.time_ns()}-{hashlib.sha256(body).hexdigest()[:8]}.mhtml"
        target = staged_dir / name
        target.write_bytes(body)
        return target

    def _publish_page(
        self, staged: Path, meta: dict[str, str], identifier: str
    ) -> tuple[Path, str]:
        """Publish *one* capture under `<store>/<slug>/page.mhtml`, atomically.

        The DOI is the article's identity, so it names the folder (`10.1021_jacs.6c13448`) and a
        later capture of the same article replaces that one file — one article, one file. The
        rename is atomic so a reader never sees half a capture, and the returned digest is what
        an answer and the cache quote when they say which bytes they describe.

        Which store (ADR 0045): a capture whose bib the library already holds lands in
        `papers/<slug>/`; anything else lands in the unclaimed area `pending/<slug>/`. The naming
        rule is the same on both sides, so claiming later is a move, not a re-capture.
        """

        slug = _page_slug_for(identifier, meta)
        target = self._capture_dir(slug, identifier) / "page.mhtml"
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(staged.read_bytes()).hexdigest()
        os.replace(staged, target)
        return target, digest

    def _claimed_doi(self, identifier: str) -> bool:
        """Does the library already hold this paper's bib metadata?"""

        doi = normalise_doi(identifier)
        if doi is None:
            return False
        root = library.library_root(self._home_dir)
        try:
            with librarydb.open_db(root, create=False) as connection:
                return librarydb.get_paper(connection, doi) is not None
        except (librarydb.LibraryError, sqlite3.Error, OSError):
            return False

    def _capture_dir(self, slug: str, identifier: str) -> Path:
        if self._claimed_doi(identifier):
            return librarydb.papers_root(library.library_root(self._home_dir)) / slug
        return pending.root(self._home_dir) / slug

    def _convert_md(self, published: Path) -> tuple[dict[str, Any] | None, str]:
        """Run the converter beside a capture. Returns `(answer, error)`; never raises."""

        try:
            return (
                self.page2md(mhtml_path=str(published), out_dir=str(published.parent / "md")),
                "",
            )
        except (OSError, ValueError, KeyError, SystemExit) as error:
            # `SystemExit` too: the converter is also a CLI entry point and calls `sys.exit()` on
            # input it cannot read. In-process that would kill the server, and a derived file
            # failing is not a reason to take the source file down with it.
            return None, f"{type(error).__name__}: {error}"

    @staticmethod
    def _md_fields(md: dict[str, Any] | None) -> dict[str, Any] | None:
        if md is None:
            return None
        return {
            "page_md": md.get("page_md"),
            "index_json": md.get("index_json"),
            "bytes_md": md.get("bytes_md"),
            "coverage": md.get("coverage"),
            "sections_total": md.get("sections_total"),
            "warnings": md.get("warnings") or [],
        }

    def _stored_capture(self, identifier: str) -> dict[str, Any] | None:
        """A capture already on disk for this DOI, answered at 0 quota.

        Both stores are checked (ADR 0045): the library for a paper with bib metadata, the
        unclaimed area otherwise. The retired `pages/` directory is deliberately *not* consulted —
        since 0.19.23 nothing new is written there, and `wensu library import` is the way to bring
        those captures forward.

        Answers with the same fields a live read produces, because a caller must not have to
        branch on "was this from disk": `full_text`, `mhtml_path`, `capture_sha256` and `md` mean
        the same thing either way.
        """

        doi = normalise_doi(identifier)
        if doi is None:
            return None
        root = library.library_root(self._home_dir)
        row: dict[str, Any] | None = None
        try:
            with librarydb.open_db(root, create=False) as connection:
                row = librarydb.get_paper(connection, doi)
        except (librarydb.LibraryError, sqlite3.Error, OSError):
            row = None

        if row is not None and row.get("rel_dir"):
            directory = librarydb.resolve(root, str(row["rel_dir"]))
            store, title, captured_at = (
                "library",
                str(row.get("title") or ""),
                str(row.get("captured_at") or ""),
            )
            sha = str(row.get("capture_sha256") or "")
            verdict: dict[str, Any] = {"judge": row.get("judge")}
        else:
            slug = librarydb.slug_for_doi(doi) or ""
            item = pending.get(self._home_dir, slug)
            if item is None:
                return None
            directory = Path(str(item["path"]))
            store = "pending"
            title = str(item.get("page_title") or "")
            captured_at = str(item.get("captured_at") or "")
            verdict = pending.meta(self._home_dir, slug)
            sha = str(verdict.get("capture_sha256") or "")

        page = directory / "page.mhtml"
        if not page.is_file():
            return None
        actual = hashlib.sha256(page.read_bytes()).hexdigest()
        if sha and actual != sha:
            # The bytes on disk are not the bytes we captured: that is a miss, not a shortcut.
            return None
        converted, md_error = self._convert_md(page)
        publisher = publisher_for_doi(doi)
        payload: dict[str, Any] = {
            "status": "ok",
            "cached": True,
            "source": store,
            "doi": doi,
            "publisher": publisher.name if publisher is not None else "",
            "declared_doi": doi,
            "identity": "declared",
            "captured_url": "",
            "reason": "",
            "prose_words": None,
            "judge": verdict.get("judge"),
            "captured_at": captured_at,
            "mhtml_path": str(page),
            "capture_sha256": sha,
            "bytes": page.stat().st_size,
            "title": title,
            "full_text": True,
            "quota_charged": 0,
            "quota_reason": "library_hit" if store == "library" else "pending_hit",
            "md": self._md_fields(converted),
            "md_error": md_error or None,
            "pending": store == "pending",
            "next": (
                "this paper is already in the library: read `md.page_md`. Nothing was navigated."
                if store == "library"
                else "this capture waits in the unclaimed area: read `md.page_md`; claim it with "
                "library(action='claim') once the user agrees. Nothing was navigated."
            ),
        }
        for field in ("captured_url", "reason", "prose_words", "final_url"):
            if verdict.get(field) is not None:
                payload[field] = verdict[field]
        if store == "library":
            payload["library"] = {
                "root": str(root),
                "rel_dir": str(row["rel_dir"]) if row is not None else "",
                "status": str(row.get("status") or "") if row is not None else "",
            }
        else:
            payload["pending_path"] = str(directory)
            payload["pending_total"] = pending.count(self._home_dir)
        return payload

    def _record_capture(
        self,
        published: Path,
        identifier: str,
        capture_sha256: str,
        title: str,
        evidence: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Convert the capture, then record it where it belongs (ADR 0043 / 0045).

        Conversion is part of "read the paper", so it runs here instead of being left to a second
        tool call the caller may forget. A conversion failure does not condemn the capture: the
        source file is what cannot be re-made, so it stays and the answer says `md: null` with the
        reason (ADR 0045 §风险).
        """

        slug = published.parent.name
        md, md_error = self._convert_md(published)

        doi = normalise_doi(identifier) or ""
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        has_md = md is not None
        verdict = dict(evidence or {})
        result: dict[str, Any] = {
            "md": self._md_fields(md),
            "md_error": md_error or None,
        }

        if self._claimed_doi(identifier):
            root = library.library_root(self._home_dir)
            rel_dir = librarydb.relative_dir(slug)
            status = "ok" if has_md else "partial"
            with librarydb.open_db(root) as connection:
                librarydb.attach_capture(
                    connection,
                    doi,
                    rel_dir=rel_dir,
                    captured_at=captured_at,
                    capture_sha256=capture_sha256,
                    has_md=has_md,
                    status=status,
                    judge=str(verdict.get("judge") or ""),
                )
            result.update(
                {
                    "library": {"root": str(root), "rel_dir": rel_dir, "status": status},
                    "pending": False,
                }
            )
            return result

        pending.save(
            self._home_dir,
            slug,
            {
                "doi": doi,
                "page_title": title,
                "captured_at": captured_at,
                "capture_sha256": capture_sha256,
                "has_md": has_md,
                # The verdict the live answer carried, so a later 0-quota answer quotes the same
                # evidence instead of dropping it (the invariant behind audit F13).
                "judge": verdict.get("judge"),
                "reason": verdict.get("reason"),
                "prose_words": verdict.get("prose_words"),
                "captured_url": verdict.get("captured_url"),
                "final_url": verdict.get("final_url"),
            },
        )
        result.update(
            {
                "library": None,
                "pending": True,
                "pending_path": str(published.parent),
                "pending_total": pending.count(self._home_dir),
                # Deliberately not a question at capture time (ADR 0045): a read must not stop the
                # work to ask. The caller batches this at the end of the task.
                "pending_hint": (
                    "this capture is in the unclaimed area, not in the library. Do not ask the "
                    "user now; before delivering, call library(action='pending') once and ask "
                    "whether to claim these papers."
                ),
            }
        )
        return result

    @property
    def home(self) -> Path:
        """Where this service keeps its documents: settings, the library, the unclaimed area."""

        return self._home_dir

    # ---- library maintenance (ADR 0043 / 0044 / 0045) --------------------------------------

    def remember_bib(self, records: Sequence[Mapping[str, Any]]) -> int:
        """Write the bib side of every fetched record that carries a DOI.

        This is the *only* place metadata enters the library (ADR 0044). Records without a DOI
        are skipped instead of being given a made-up identity: a row keyed by a guess is worse
        than no row.
        """

        root = library.library_root(self._home_dir)
        written = 0
        with librarydb.open_db(root) as connection:
            for record in records:
                doi = normalise_doi(str(record.get("doi") or ""))
                if doi is None:
                    continue
                authors = record.get("authors")
                librarydb.upsert_bib(
                    connection,
                    {
                        "doi": doi,
                        "title": record.get("title") or "",
                        "year": record.get("year"),
                        "journal": record.get("source") or record.get("journal"),
                        "issn": record.get("issn"),
                        "impact_factor": record.get("impact_factor"),
                        "jcr_quartile": record.get("jcr_quartile"),
                        "authors": "; ".join(str(name) for name in authors)
                        if isinstance(authors, list)
                        else authors,
                        "bib_key": record.get("bib_key"),
                        "bib_source": record.get("bib_source"),
                    },
                )
                written += 1
        return written

    def library_has_bib(self, doi: str) -> bool:
        return self._claimed_doi(doi)

    def library_pending(self) -> dict[str, Any]:
        """The unclaimed list the caller batches into one question at the end of its task."""

        items = pending.items(self._home_dir)
        return {
            "count": len(items),
            "root": str(pending.root(self._home_dir)),
            "items": items,
            "hint": (
                "Ask the user once, in one message, whether these should be claimed. Claiming "
                "needs bib metadata: `library(action='claim', dois=[…])` fetches it (quota) and "
                "moves the folders into the library."
            ),
        }

    def library_list(self, *, limit: int = 50) -> dict[str, Any]:
        root = library.library_root(self._home_dir)
        if not librarydb.db_path(root).is_file():
            return {"root": str(root), "papers": 0, "records": [], "unclaimed": 0}
        with librarydb.open_db(root, create=False) as connection:
            rows = librarydb.list_papers(connection, limit=limit)
            report = librarydb.check(connection, root)
        return {
            "root": str(root),
            "papers": report["papers"],
            "missing_files": report["missing"],
            "records": rows,
            "unclaimed": pending.count(self._home_dir),
        }

    def library_import(self, source: Path, *, move: bool = False) -> dict[str, Any]:
        """Bring captures from the retired `pages/<slug>/` layout into the unclaimed area.

        The old layout is where every capture went before 0.19.23, so a machine that upgraded keeps
        a pile of articles nobody can reach through the library UI. They are imported as
        **unclaimed** items, not as library rows: they carry no bib metadata, and ADR 0045 says the
        library only holds papers whose metadata came from a bib (ADR 0044). The user decides
        later, per paper, whether to claim them.

        Missing Markdown is generated on the way in (`--no-md` skips it): an imported article that
        cannot be read without another call is not "imported", it is moved.
        """

        base = source.expanduser()
        if not base.is_dir():
            raise pending.PendingError(f"没有这个目录：{base}")
        imported: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        made_md = 0
        failed_md = 0
        for directory in sorted(base.iterdir()):
            if not directory.is_dir() or not _is_slug(directory.name):
                continue
            page = directory / "page.mhtml"
            if not page.is_file():
                skipped.append({"name": directory.name, "reason": "no page.mhtml"})
                continue
            slug = directory.name
            doi = _doi_from_capture(page) or _doi_from_slug(slug)
            target = pending.root(self._home_dir) / slug
            if target.exists():
                skipped.append({"name": slug, "reason": "already in the unclaimed area"})
                continue
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(page, target / "page.mhtml")
            assets = directory / "assets"
            if assets.is_dir():
                shutil.copytree(assets, target / "assets", dirs_exist_ok=True)
            existing_md = directory / "md"
            if (existing_md / "page.md").is_file():
                # A usable conversion already exists: copy it instead of paying for it again.
                shutil.copytree(existing_md, target / "md", dirs_exist_ok=True)
                converted: dict[str, Any] | None = {"page_md": str(target / "md" / "page.md")}
            else:
                converted, _ = self._convert_md(target / "page.mhtml")
            if converted is None:
                failed_md += 1
            else:
                made_md += 1
            pending.save(
                self._home_dir,
                slug,
                {
                    "doi": doi,
                    "page_title": _page_title_of(page),
                    "captured_at": datetime.fromtimestamp(
                        page.stat().st_mtime, timezone.utc
                    ).isoformat(timespec="seconds"),
                    "capture_sha256": hashlib.sha256(page.read_bytes()).hexdigest(),
                    "imported_from": str(directory),
                },
            )
            if move:
                shutil.rmtree(directory, ignore_errors=True)
            imported.append({"slug": slug, "doi": doi, "md": converted is not None})
        return {
            "imported": imported,
            "skipped": skipped,
            "md_built": made_md,
            "md_failed": failed_md,
            "pending_total": pending.count(self._home_dir),
        }

    def library_claim(self, dois: Sequence[str]) -> dict[str, Any]:
        """Move unclaimed captures into the library. Metadata must already be there.

        The metadata lookup is deliberately *not* done here: fetching it costs quota, and the tool
        layer is where quota is reported (and where the caller's approval is visible). This method
        only does the part that must be all-or-nothing per paper.
        """

        root = library.library_root(self._home_dir)
        claimed: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        missing_metadata: list[str] = []
        for raw in dois:
            doi = normalise_doi(str(raw))
            if doi is None:
                skipped.append({"doi": str(raw), "reason": "not a DOI"})
                continue
            slug = librarydb.slug_for_doi(doi) or ""
            item = pending.get(self._home_dir, slug)
            if item is None:
                skipped.append({"doi": doi, "reason": "not in the unclaimed area"})
                continue
            if not self._claimed_doi(doi):
                missing_metadata.append(doi)
                continue
            try:
                target = pending.claim(self._home_dir, slug, root)
            except pending.PendingError as error:
                skipped.append({"doi": doi, "reason": str(error)})
                continue
            status = "ok" if item.get("has_md") else "partial"
            with librarydb.open_db(root) as connection:
                librarydb.attach_capture(
                    connection,
                    doi,
                    rel_dir=librarydb.relative_dir(slug),
                    captured_at=str(item.get("captured_at") or ""),
                    capture_sha256=str(item.get("capture_sha256") or ""),
                    has_md=bool(item.get("has_md")),
                    status=status,
                )
            claimed.append({"doi": doi, "rel_dir": librarydb.relative_dir(slug), "status": status})
            _ = target
        return {
            "claimed": claimed,
            "missing_metadata": missing_metadata,
            "skipped": skipped,
            "unclaimed_remaining": pending.count(self._home_dir),
        }

    def page2md(self, *, mhtml_path: str, out_dir: str = "") -> dict[str, Any]:
        """Turn a saved article page into Markdown: local, free, and no shell involved.

        This is the last link of "read the paper", and it used to be a command line only —
        so any session whose shell could not be provisioned lost the whole chain after the
        page had already been captured (`docs/publishing.md` §2, 2026-11-24 report D3/D7).
        The converter ships inside this package, so it can be called in-process.
        """

        from .. import page2md as converter

        source = Path(mhtml_path).expanduser()
        if not source.is_file():
            raise FileNotFoundError(f"no such saved page: {source}")
        if source.suffix.lower() not in {".html", ".htm", ".mhtml", ".mht"}:
            raise ValueError("expected a saved .html or .mhtml page")
        target = Path(out_dir).expanduser() if out_dir else source.parent / "md"
        meta = converter.convert(source, target)
        return {
            "status": "ok",
            "page_md": str(target / "page.md"),
            "index_json": str(target / "index.json"),
            "bytes_md": meta.get("bytes_md"),
            "engine": meta.get("engine"),
            "math_engine": meta.get("math_engine"),
            "math_failed": meta.get("math_failed"),
            "warnings": meta.get("warnings") or [],
            "references_csv": meta.get("references_csv") or "",
            "references": meta.get("references") or 0,
            # 这两项以前只写在 meta.json 里，调用方拿不到就没法判断"读全没有"
            # （2026-12-10 核查：44 次调用全部如此）。`coverage.ratio` 是转换后词数 / 页面词数，
            # `sections_total` 是分节数，`sections_source` 说明分节从哪来
            # （containers / headings / paragraphs）。
            "coverage": meta.get("coverage"),
            "sections_total": meta.get("sections_total"),
            "sections_source": meta.get("sections_source"),
            "table_rows": meta.get("table_rows"),
            # 转换是分几次落盘的：`complete` 为 False 时 page.md/sections 可能缺件，
            # 读 meta.json 的 `status` 会看到 in_progress（中断）而不是 ok。
            "complete": meta.get("status") == "ok",
        }

    def snapshot(self) -> dict[str, Any]:
        """Save the page the user has open as MHTML, next to the other snapshots.

        No channel is involved and no request is issued (ADR 0018): `pageCapture` reads
        the tab the user is already looking at and the browser's download manager writes
        the file, so nothing is charged to the quota and no domain scope applies.
        """

        with self._browser_transaction():
            saved = self._snapshot_locked()
            if saved.get("path"):
                # An explicit `snapshot` is a capture the caller asked for, so it is published
                # under the article folder its own metadata implies (no DOI is known here).
                published, digest = self._publish_page(
                    Path(str(saved["path"])), _page_meta(saved), ""
                )
                return {**saved, "path": str(published), "capture_sha256": digest}
            return saved

    def _write_figures(
        self,
        adapter: Any,
        page_dir: Path,
        figures: list[dict[str, Any]],
        error: str = "",
    ) -> dict[str, Any]:
        """ADR 0026: write the figure bytes the network already delivered, beside the page.

        Each figure travels as its own `snapshot` token and comes back in the same 192 KiB slices
        the page bytes use — the frame is 2 MB, which a figure alone can exceed. A figure that
        cannot be read is named in `skipped`: "not saved" must never read as "no figures here".
        """

        assets_dir = page_dir / "assets"
        index: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        total = 0
        if assets_dir.is_dir():
            # A previous read may have written a different set of figures (the first, unfiltered
            # build wrote a logo, another article's thumbnail and a hit counter here). Leaving
            # them makes the directory contradict `index.json`.
            for stale in assets_dir.glob("figure-*"):
                with suppress(OSError):
                    stale.unlink()
        for number, figure in enumerate(figures, start=1):
            token = str(figure.get("token") or "")
            url = str(figure.get("url") or "")
            mime = str(figure.get("mime") or "")
            caption = str(figure.get("caption") or "")
            # The worker numbers by document order; fall back to arrival order only if it did not.
            declared = str(figure.get("n") or "")
            position = int(declared) if declared.isdigit() else number
            if not token:
                skipped.append({"url": url, "reason": "no_token"})
                continue
            try:
                first = adapter.execute(
                    Action("snapshot", {"token": token, "offset": 0}),
                    timeout_ms=config.snapshot_timeout_ms(),
                )
                if not first.ok:
                    raise ActionError(
                        str(first.error or "snapshot.chunk"),
                        verb="snapshot",
                        code=str(first.error or "snapshot.chunk"),
                    )
                payload = self._collect_chunks(adapter, dict(first.data))
            except (ActionError, ScholarSearchError, OSError):
                skipped.append({"url": url, "reason": "no_body"})
                continue
            if not payload:
                skipped.append({"url": url, "reason": "no_body"})
                continue
            name = f"{_figure_name(caption, position, url)}{_figure_suffix(url, mime)}"
            assets_dir.mkdir(parents=True, exist_ok=True)
            (assets_dir / name).write_bytes(payload)
            total += len(payload)
            index.append(
                {
                    "n": position,
                    "url": url,
                    "file": name,
                    "mime": mime,
                    "bytes": len(payload),
                    "caption": caption,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
        if index:
            (assets_dir / "index.json").write_text(
                json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        # Prune by what was just written, not by an assumed prefix: the naming rule changed once
        # (`figure-NN` → `fig-NN`), and a glob for the old one left 14 files for 7 figures.
        keep = {entry["file"] for entry in index}
        if assets_dir.is_dir():
            for stale in list(assets_dir.iterdir()):
                if not stale.is_file() or stale.name == "index.json" or stale.name in keep:
                    continue
                if re.fullmatch(r"(?:fig|figure)-.+", stale.name):
                    with suppress(OSError):
                        stale.unlink()
        return {
            "saved": len(index),
            "bytes": total,
            "dir": str(assets_dir) if index else "",
            "skipped": skipped,
            "reason": error,
        }

    def _snapshot_locked(
        self,
        *,
        tab: str = "active",
        tab_id: int | None = None,
        assets: bool = False,
        activate: bool = False,
    ) -> dict[str, Any]:
        """`snapshot` without taking the browser lock — for a caller already holding it.

        The bytes travel as base64 chunks over the bridge and the *kernel* writes the file.
        Going through the browser's download manager was the first design and it does not
        work: Edge's file-reputation check holds every `.mhtml` download behind a
        "may harm your device" prompt, which surfaces as a `未确认 NNNN.crdownload` that
        never completes (ADR 0018, amendment 2).
        """

        self._ensure_bridge()
        adapter = self._transaction_adapter()
        params: dict[str, Any] = {}
        if tab != "active":
            params["tab"] = tab
        # ADR 0030, third slice: name the tab the navigation used, so the capture cannot come
        # from a different one. The extension falls back to its own choice if that tab is gone.
        if isinstance(tab_id, int):
            params["tab_id"] = tab_id
        # ADR 0026 (reinstated): ask for the figure bytes the network already delivered, alongside
        # the page. A parameter of `snapshot`, not a new verb.
        if assets:
            params["assets"] = True
        # A renderer that is not painting may never put the article body in the DOM, so a
        # re-capture asks the extension to bring the window and the tab forward first. The first
        # capture never does this: a read that succeeds must not steal focus (2026-12-09).
        if activate:
            params["activate"] = True
        action = Action("snapshot", params) if params else Action("snapshot")
        first = adapter.execute(action, timeout_ms=config.snapshot_timeout_ms())
        if not first.ok:
            if str(first.error or "").startswith("policy."):
                # `snapshot` reads "the tab the user is looking at", and a browser tab is not
                # always a web page — `edge://settings`, a blank new tab, the downloads list.
                # Reporting `policy.url_scheme` for that is a policy error where the honest
                # answer is "there is no page here".
                return {
                    "status": "no_page",
                    "code": first.error,
                    "retryable": True,
                    "hint": (
                        "the tab you are on is not a web page (browser-internal or blank): "
                        "open the article in this window, then ask again."
                    ),
                }
            issued = (first.data or {}).get("operation_issued")
            raise ActionError(
                f"the page could not be saved ({first.error or 'action.failed'})",
                verb="snapshot",
                code=first.error or "action.failed",
                stage="snapshot",
                operation_id=str((first.data or {}).get("operation_id") or ""),
                # Tri-state, and it decides whether the caller may try again: a capture that was
                # issued may still be running inside the browser, and starting a second one would
                # put two `saveAsMHTML` calls on the same tab. Only "we know nothing was sent" is
                # safely repeatable (review of the readiness plan, 2026-11-27).
                operation_issued=issued if isinstance(issued, bool) else None,
            )
        data = dict(first.data)
        meta = {
            "url": str(data.get("url") or ""),
            "title": str(data.get("title") or ""),
        }
        payload = self._collect_chunks(adapter, data)
        # A wall is decided here, before the bytes reach the disk: saving one would leave a
        # file that looks like an article, overwrite nothing useful, and invite a caller to
        # convert 73 KB of "please wait" into Markdown (2026-11-24, report D1/D2).
        wall = data.get("captcha_visible") is True or challenge_in_title(meta["title"])
        if wall:
            marker = challenge_in_title(meta["title"]) or "captcha_visible"
            return {
                "status": "blocked",
                "reason": "challenge",
                "signal": f"title:{marker}" if marker != "captcha_visible" else marker,
                "code": "RISK_CAPTCHA",
                "retryable": False,
                "path": None,
                "bytes": 0,
                "discarded_bytes": len(payload),
                **meta,
                "hint": (
                    "the tab is showing a human-verification challenge, so nothing was "
                    "saved: solve it in the browser yourself, then ask again — do not retry "
                    "automatically."
                ),
            }
        staged = self._stage_page(payload, meta)

        result: dict[str, Any] = {
            "path": str(staged),
            "bytes": len(payload),
            **meta,
        }
        if assets:
            reported = data.get("figures")
            if reported is None:
                # A worker from before 0.17.0 ignores `assets` and answers without a `figures`
                # key. Reporting `saved: 0` for that would read as "the article has no figures";
                # this says the extension never looked, which is what it takes to fix it.
                result["figures"] = {
                    "saved": 0,
                    "bytes": 0,
                    "dir": "",
                    "skipped": [],
                    "reason": "worker_has_no_figure_support",
                    "next": "reload the extension (edge://extensions → 重新加载) so it runs 0.17.0",
                }
            else:
                # Held until the page has been published: the bytes belong beside the final
                # `pages/<doi>/page.mhtml`, and the staging directory is swept between reads.
                result["figures_raw"] = list(reported)
                result["figures_reason"] = str(data.get("figures_error") or "")
                # How many image responses the network saw against how many the page called a
                # figure: the gap is what "some figures are missing" actually means.
                result["figures_stats"] = data.get("figures_stats") or {}
        # ADR 0030: which tab and which navigation these bytes came from. Dropped here once, and
        # the capture then looked "absent" no matter what the worker reported.
        if isinstance(data.get("tab_id"), int):
            result["tab_id"] = data["tab_id"]
        if isinstance(data.get("navigation_id"), str) and data["navigation_id"]:
            result["navigation_id"] = data["navigation_id"]
        return result

    # -- internals ------------------------------------------------------

    def _resolve(self, name: str) -> tuple[ChannelSpec, Channel]:
        spec = self._registry.select(name)
        return spec, self._registry.load(name, spec.site_version)

    def _validate_detail_url(self, url: str, spec: ChannelSpec) -> None:
        self._policy.check_url(url, spec.manifest.domains)
        path = urlparse(url).path
        prefixes = spec.manifest.detail_url_prefixes
        if prefixes and not any(path.startswith(prefix) for prefix in prefixes):
            raise PolicyError(f"detail URL path is not allowed: {path}", rule="url.detail_path")

    # The permitted reaction to a missing bridge, as data. `bootstrap` fills in the
    # diagnosis (profile running or not) and names the command; this is the fallback
    # for callers that only see the error payload.
    BRIDGE_REMEDIATION: ClassVar[dict[str, object]] = {
        # Deliberately not "the browser extension is not connected". A
        # `bridge.timeout` says only that an action got no reply in time; the
        # connection, the content script in that tab, and the page itself are all
        # candidates, and the acceptance run that hit this had `bridge_ready: true`
        # immediately before and after. Asserting one cause sent the user to restart
        # a browser that was already working.
        "diagnosis": "the browser did not answer one action in time",
        "next_action": "bring_the_tab_forward",
        "command": "wensu status",
        "human_step_required": True,
        "note": "Check `bridge_ready` first. If it is true, the connection is fine and "
        "the tab itself stopped answering — bring that window to the foreground, or "
        "click the wensu icon in it, and retry. Only run `wensu browser start` when "
        "`bridge_ready` is false. Never start, stop, reload or kill browser processes "
        "that are already running.",
    }

    def _effective_query(self, channel: Any, query: SearchQuery) -> str | None:
        """What the channel will actually type, or None if it cannot say.

        Used on **every** exit path, including the early returns for "nothing
        matched". Those were the one place it mattered most — a zero-result answer
        is exactly when a caller needs to see the expression that produced it — and
        they were the one place it was missing.
        """

        hook = getattr(channel, "effective_query", None)
        if hook is None:
            return None
        with suppress(ChannelError, ValueError):
            produced = hook(query)
            return produced if isinstance(produced, str) else None
        return None

    def _ensure_capabilities(self, adapter: Any, plan: Any) -> None:
        """Refuse a verb the connected build does not advertise — before any navigation.

        The gate is only possible when the extension says what it can serve. Until now the
        handshake carried nothing but a protocol number, so a plan could ask for a verb the
        content script was never injected for and learn about it one navigation too late (audit
        2026-11-26, F08). A build that advertises nothing — or an adapter that cannot be asked,
        like the fixture — leaves this check silent on purpose: refusing every plan because the
        peer is old would be worse than the risk.
        """

        describe = getattr(adapter, "info", None)
        if describe is None:
            return
        try:
            info = describe()
        except (ActionError, ScholarSearchError, OSError):
            info = {}
        if not isinstance(info, dict):
            info = {}
        universal = info.get("capabilities")
        planned = tuple(getattr(plan, "actions", ()) or ())
        first_verb = planned[0].verb if planned else "goto"
        if not isinstance(universal, list) or not universal:
            # Unknown is not permission. The first version of this gate returned here, so a plan
            # asking for `wait_for` on a publisher page ran, navigated, spent a quota point and
            # only then timed out (retest 2026-11-26, §2). Refusing costs nothing and says what
            # to do; the `handshake` field distinguishes "not yet answered" from "old worker".
            handshake = str(info.get("handshake") or "")
            if handshake == "timeout":
                raise ActionError(
                    "the browser extension has not answered the handshake, so it cannot be "
                    "asked what it supports: reload the extension, then try again",
                    verb=first_verb,
                    code="bridge.handshake",
                )
            raise ActionError(
                "the running browser extension does not advertise what it supports (it is older "
                "than this build): reload the extension, then try again",
                verb=first_verb,
                code="action.unsupported",
            )
        advertised = {str(item) for item in universal}
        # The DOM verbs need `content/actions.js`, which the manifest injects into the two
        # channels' domains only. A publisher page gets the universal set and nothing else — this
        # is the check whose absence let `wait_for` be requested on ACS (audit F08).
        channel_capabilities = info.get("channel_capabilities")
        channel_name = str(getattr(plan, "channel", ""))
        if not channel_name.startswith("page:") and isinstance(channel_capabilities, list):
            advertised |= {str(item) for item in channel_capabilities}
        missing = [
            action.verb for action in getattr(plan, "actions", ()) if action.verb not in advertised
        ]
        if not missing:
            return
        raise ActionError(
            f"the connected browser extension cannot run {sorted(set(missing))} on this page "
            f"(it advertises {sorted(advertised)}): reload the extension, then try again",
            verb=missing[0],
            code="action.unsupported",
        )

    def _ensure_bridge(self) -> None:
        """Fail before spending quota if no extension is listening.

        The reservation happens inside `planner.run`, so a dead bridge used to cost
        one quota point per attempt while being unable to succeed. Checking first is
        free: `probe` only reads the endpoint file and tries the socket.
        """

        if self._bridge_probe():
            return
        raise ActionError(
            "no live native host found: the browser extension is not connected",
            verb="goto",
            code="bridge.not_ready",
        )

    def _run(self, plan: Any, spec: ChannelSpec) -> tuple[ActionOutcome, ...]:
        self._ensure_bridge()
        # An adapter created here would re-discover a host for every plan. Inside one
        # search that is two discoveries, and if the browser picked at submit time
        # disappears before the read, the second discovery happily selects a
        # *different* profile — so the search completes with another browser's page.
        # A review reproduced exactly that. The transaction pins one adapter instead.
        adapter = self._transaction_adapter()
        self._ensure_capabilities(adapter, plan)
        planner = self._planner_factory(adapter)
        if self._risk is None:
            self._risk = getattr(planner, "risk", None)
        try:
            outcomes = planner.run(plan, spec.manifest)
        except ActionError as error:
            # A bridge failure means the request never left the machine, so the
            # reservation taken for it paid for something that did not happen. The
            # probe above cannot close this window by itself: the host can die
            # between the probe and the call, and it did — a search charged one
            # point and then reported `no live native host found`.
            if (error.code or "").startswith("bridge.") and self._policy is not None:
                self._policy.refund()
            raise
        finally:
            # Closing is the transaction's job when it owns the adapter: the next
            # plan in the same search has to reach the same host.
            self._release_transaction_adapter()
        for index, outcome in enumerate(outcomes):
            if not outcome.ok:
                stage = self._stage_of(outcome, index)
                failure_data = outcome.data if isinstance(outcome.data, dict) else {}
                raise ActionError(
                    self._failure_message(outcome, index, plan),
                    verb=outcome.action.verb,
                    code=outcome.error or "action.failed",
                    stage=stage,
                    diagnostics=self._diagnose_failure(stage, spec),
                    # So the caller of a timed-out action can ask the ledger about *that* action
                    # (F46-01). Without this the id stopped at the adapter.
                    operation_id=str(failure_data.get("operation_id") or ""),
                    operation_issued=(
                        failure_data.get("operation_issued")
                        if isinstance(failure_data.get("operation_issued"), bool)
                        else None
                    ),
                )
        return outcomes

    def _diagnose_failure(self, stage: str, spec: ChannelSpec) -> dict[str, Any] | None:
        """What the page looked like when a wait ran out — read locally, charged nothing.

        `wait.capture` has timed out in every acceptance run so far, and each time the
        only fact available was "it timed out". Three different situations produce that
        symptom: the stream never started, the stream started and never finished, or the
        records arrived and the readiness flag did not. They need different fixes, and
        guessing which one it was is how a diagnosis turns into a wrong instruction.

        **This must never raise.** It runs while a real `ActionError` is being built, so
        anything escaping here replaces the failure the caller needs to see with a
        diagnostic about it. The first version did exactly that: it read `.selector` off
        the bound method `capture_state` instead of calling it first, so a capture
        timeout became `AttributeError: 'function' object has no attribute 'selector'`
        and the timeout, the stage and the quota charge were all lost. Hence the broad
        catch below, which is deliberate and not a shortcut.
        """

        if stage != "wait.capture":
            return None
        try:
            impl = self._registry.load(spec.name, spec.site_version)
            factory = getattr(impl, "capture_state", None)
            if factory is None:
                return None
            # A channel may expose either the descriptor itself or a factory for it.
            descriptor = factory() if callable(factory) else factory
            selector = getattr(descriptor, "selector", None)
            describe = getattr(descriptor, "describe", None)
            if not isinstance(selector, str) or not callable(describe):
                return None
            probe = Plan(
                channel=spec.name,
                purpose="probe",
                actions=(Action("read_text", {"selector": selector, "mode": "text"}),),
            )
            outcomes = self._run(probe, spec)
            for outcome in outcomes:
                data = outcome.data
                text = data.get("text") if isinstance(data, dict) else data
                if outcome.ok and isinstance(text, str):
                    described = describe(text)
                    if isinstance(described, dict):
                        return described
        except Exception:
            # Deliberate: a diagnostic must never mask the failure it describes.
            # Anything raised here replaces a `bridge.timeout` that carries the stage
            # and the quota charge with an error about the diagnostic itself.
            return None
        return None

    @staticmethod
    def _stage_of(outcome: ActionOutcome, index: int) -> str:
        """A short, content-free label for where a plan stopped.

        Three different waits in one Web of Science search all failed as
        `wait_for failed: timeout`: the query editor not appearing, the result list not
        rendering, and the capture stream never arriving. A caller reading the public
        error could not tell them apart and had to reconstruct the sequence from an
        audit log — the acceptance run did exactly that.

        The label names the *kind* of thing that was waited for, never the selector
        itself: which elements a channel uses is implementation detail, and on some
        paths the selector is derived from page content.
        """

        params = outcome.action.params or {}
        if outcome.action.verb == "wait_for":
            selector = str(params.get("selector", ""))
            if selector.startswith("#wensu-") or "capture" in selector:
                return "wait.capture"
            if "textarea" in selector or "input" in selector or "SearchInput" in selector:
                return "wait.query-input"
            return "wait.result-list"
        if outcome.action.verb == "click":
            return "click.submit" if index < 6 else "click.page-turn"
        if outcome.action.verb == "goto":
            return "navigate.reload" if params.get("reload") else "navigate.open"
        if outcome.action.verb in {"type", "select"}:
            return "input.fill"
        return f"action.{outcome.action.verb}"

    @classmethod
    def _failure_message(cls, outcome: ActionOutcome, index: int, plan: Any) -> str:
        """`<verb> failed: <error>` plus where it happened and what the page was.

        The step count is against the **plan**, not against the actions that ran. It
        used to be `len(outcomes)`, which for a plan that died on its second action
        read `step 2/2` — indistinguishable from a two-action plan, and it sent one
        investigation looking for a small plan that did not exist.
        """

        stage = cls._stage_of(outcome, index)
        total = len(plan.actions)
        message = (
            f"{outcome.action.verb} failed: {outcome.error or 'unknown'} "
            f"(step {index + 1}/{total}, stage {stage})"
        )
        # A refused navigation says `goto failed: policy.domain`, and the one thing a
        # caller needs is *where* it was sent instead. The acceptance run that hit this
        # could only see a cooldown timestamp, and had to reconstruct the cause from an
        # audit line that did not carry the host either.
        url = outcome.url or ""
        if not url and isinstance(outcome.data, dict):
            nested = outcome.data.get("url")
            url = nested if isinstance(nested, str) else ""
        if url:
            host = urlparse(url).hostname
            if host:
                message = f"{message} [reached {host}]"
        # The channel's own wording for why it could not reach the page. A bare
        # `content_not_ready` covers "no such tab", "the document is not there yet" and
        # "the script is there but its channel closed"; only the extension can say
        # which, and one investigation was spent guessing between them.
        if isinstance(outcome.data, dict):
            reason = outcome.data.get("reason")
            if isinstance(reason, str) and reason.strip():
                message = f"{message} [{reason.strip()[:160]}]"
        return message

    def _bridge_wake(self) -> None:
        """Hold one grace window for a cold bridge, then refuse (ADR 0042).

        Once per browser transaction, not per action: the window delays the
        caller, and every action after the first rides the same wake-up.
        """

        watch = self._bridge_watch
        # The outermost transaction owns the wait; a nested one is already past
        # its own gate.
        if watch is None or self._transaction_depth != 1:
            return
        refusal = _await_bridge_handshake(watch)
        if refusal is not None:
            raise BridgeStale(refusal)

    def _pin_transaction_host(self) -> None:
        """Choose the host for this transaction, once, and refuse if it is ambiguous.

        Runs at the start of the transaction instead of at each `_run`. A host that
        disappears later is an error, not an invitation to pick another one: the
        caller asked for a specific browser, and answering with a different one is
        worse than answering with nothing.
        """

        adapter = self._adapter_factory()
        self._pinned_adapter = adapter
        # `BridgeAdapter` raises at this point when candidates cannot be told apart.
        probe = getattr(adapter, "pin", None)
        if callable(probe):
            probe()

    def _transaction_adapter(self) -> Any:
        """The adapter for this browser transaction, created once.

        Outside a transaction (`_transaction_depth == 0`) this behaves as before:
        one adapter per plan, closed by that plan.
        """

        if self._transaction_depth > 0:
            if self._pinned_adapter is None:
                self._pinned_adapter = self._adapter_factory()
            return self._pinned_adapter
        self._pinned_adapter = self._adapter_factory()
        return self._pinned_adapter

    def _release_transaction_adapter(self) -> None:
        if self._transaction_depth > 0:
            return
        self._close_pinned()

    def _close_pinned(self) -> None:
        if self._pinned_adapter is not None:
            with suppress(Exception):
                self._pinned_adapter.close()
            self._pinned_adapter = None

    def _empty_result(self, query: SearchQuery, channel: Any, key: str) -> SearchPage:
        """The site's own "nothing matched" answer, cached like any other page.

        A zero-hit search is not a failure: the actions that ran were really sent, and "the
        expression matches nothing" is a true answer about it (2026-11-25: two legal zero-hit
        expressions were reported as refused expressions instead).
        """

        empty = SearchPage(
            records=(),
            total=0,
            page=None,
            empty_reason="no_match",
            query_effective=self._effective_query(channel, query),
        )
        return empty

    def _run_tail(
        self, impl: Channel, spec: ChannelSpec, tail: Plan
    ) -> tuple[ActionOutcome, ...] | None:
        """Run the part of a split plan that reads the result, translating a refusal.

        A bad expression is answered with an alert instead of a result list, so this wait can
        only time out. The site says what is wrong in a sentence; reporting that is the
        difference between "your expression is invalid" and "nothing happened" (measured
        2026-11-24: `TS=(ionic OR electroactive) AND actuator` → 「布尔运算符的使用无效」).

        `None` means the site said the expression matched nothing. That is an answer, not a
        failure: the caller renders it as an empty page instead of an error.

        **The wait is taken in slices when the channel names an alert container.** The alert is
        not in the DOM when the click returns — measured 2026-11-25: one look right after the
        click passed in 2 ms with nothing there, and the refusal still cost 10.8 s of waiting
        for a result list that was never coming. Between slices the page is asked what it says,
        so whichever of "results are up" and "the site answered" happens first wins. Both polls
        are reads, so a slice costs a round trip and no quota.
        """

        alert_selector = getattr(impl, "alert_selector", None)
        first = tail.actions[0] if tail.actions else None
        polls_between_slices = (
            isinstance(alert_selector, str)
            and bool(alert_selector)
            and first is not None
            and first.verb == "wait_for"
        )
        if not polls_between_slices:
            return self._tail_once(impl, spec, tail)
        assert first is not None  # narrowed by `polls_between_slices`
        deadline = time.monotonic() + max(1, first.timeout_ms) / 1000
        last: ActionError | None = None
        while True:
            left_ms = int((deadline - time.monotonic()) * 1000)
            if left_ms <= 0:
                break
            slice_ms = min(ANSWER_SLICE_MS, left_ms)
            sliced = replace(
                first,
                params={**first.params, "timeout_ms": slice_ms},
                timeout_ms=slice_ms + 1_000,
            )
            try:
                return self._run(replace(tail, actions=(sliced, *tail.actions[1:])), spec)
            except ActionError as error:
                if error.stage != "wait.result-list":
                    raise
                last = error
            refusal, nothing_matched = self._site_diagnosis(impl, spec)
            if refusal is not None:
                raise ChannelError(
                    f"the site refused this query (query.rejected): {refusal}"
                ) from None
            if nothing_matched:
                return None
        if last is not None:
            raise last
        raise ActionError(
            "the result list never appeared",
            verb="wait_for",
            code="timeout",
            stage="wait.result-list",
        )

    def _tail_once(
        self, impl: Channel, spec: ChannelSpec, tail: Plan
    ) -> tuple[ActionOutcome, ...] | None:
        """The whole tail in one go, then one look at the page when the wait failed."""

        try:
            return self._run(tail, spec)
        except ActionError as error:
            # Only "the result list never appeared" can be the site refusing the query. An
            # export that produced no file is a different failure with its own message, and it
            # must not spend a step on a probe that cannot describe it.
            if error.stage != "wait.result-list":
                raise
            refusal, nothing_matched = self._site_diagnosis(impl, spec)
            if refusal is not None:
                raise ChannelError(
                    f"the site refused this query (query.rejected): {refusal}"
                ) from None
            if nothing_matched:
                return None
            raise

    def _site_diagnosis(self, impl: Channel, spec: ChannelSpec) -> tuple[str | None, bool]:
        """One free look at the page: was the expression refused, or did it match nothing?

        Both answers need the same `read_text` (not a network verb, so free), and asking twice
        would spend two actions on a failure path — the older tests caught exactly that.

        * a refusal is the site's own sentence ("布尔运算符的使用无效…"); before this probe the
          caller was told the result list never appeared, which is true and useless;
        * "no results" is not a refusal: both render the same alert, so the wording decides.
          When the channel names that alert, no wording list is needed at all — an alert that
          does not refuse the expression *is* the zero-hit notice — and that is what makes it
          work on a localized UI, where the empty wording is a sentence nobody has captured
          (2026-11-25: a Chinese zero-hit page was reported as a refused expression, quoting
          the search form's help panel, because the English-only wording list matched nothing
          and the whole page was read instead of the alert).
        """

        refusal_checker = getattr(impl, "query_error", None)
        empty_checker = getattr(impl, "is_empty_page", None)
        if refusal_checker is None and empty_checker is None:
            return (None, False)
        # `inner` is rendered text, so the alert container the site keeps in the DOM while it
        # is not showing anything reads as empty rather than as a message.
        alert_selector = getattr(impl, "alert_selector", None)
        if isinstance(alert_selector, str) and alert_selector:
            probe_action = Action("read_text", {"selector": alert_selector, "mode": "inner"})
        else:
            probe_action = Action("read_text", {"selector": "body", "mode": "text"})
        probe = Plan(
            channel=spec.name,
            purpose="probe",
            actions=(probe_action,),
        )
        try:
            outcomes = self._run(probe, spec)
        except ActionError:
            return (None, False)
        text = ""
        for outcome in outcomes:
            if outcome.action.verb == "read_text" and isinstance(outcome.data, dict):
                candidate = outcome.data.get("text")
                if isinstance(candidate, str):
                    text = candidate
        if not text.strip():
            return (None, False)
        if refusal_checker is not None:
            message = refusal_checker(text)
            if isinstance(message, str) and message.strip():
                return (message.strip(), False)
        if isinstance(alert_selector, str) and alert_selector:
            return (None, True)
        if empty_checker is not None and empty_checker(text):
            return (None, True)
        return (None, False)


# -- cache serialisation ---------------------------------------------------


def _key(kind: str, spec: ChannelSpec, payload: Any) -> str:
    raw = json.dumps(
        {
            "kind": kind,
            "v": __version__,
            "channel": spec.name,
            "site": spec.site_version,
            "q": payload,
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"{kind}:{spec.name}:{spec.site_version}:{digest}"


def _page_to(page: SearchPage) -> dict[str, Any]:
    return {
        "records": [record.to_dict() for record in page.records],
        "total": page.total,
        "page": page.page,
        "page_count": page.page_count,
        # Cached so a repeated search answers the same question the first one did.
        # Without it a cached zero-result page reported `query_effective: null`
        # while the identical live call reported the expression — the field was
        # present or absent depending on a cache hit.
        "query_effective": page.query_effective,
        "empty_reason": page.empty_reason,
        "dropped_year": page.dropped_year,
        "dropped_filter": page.dropped_filter,
    }


def _page_from(payload: dict[str, Any]) -> SearchPage:
    return SearchPage(
        records=tuple(_record_from(item) for item in payload["records"]),
        total=payload.get("total"),
        page=payload.get("page"),
        page_count=payload.get("page_count"),
        query_effective=payload.get("query_effective"),
        empty_reason=payload.get("empty_reason"),
        dropped_year=payload.get("dropped_year") or 0,
        dropped_filter=payload.get("dropped_filter") or 0,
    )


def _record_from(payload: dict[str, Any]) -> Record:
    data = dict(payload)
    # Derived from `doc_type` when the record was serialised; not a constructor
    # field, so it must be dropped before rebuilding.
    data.pop("doc_type_unified", None)
    fetched = data.get("fetched_at")
    if isinstance(fetched, str):
        data["fetched_at"] = datetime.fromisoformat(fetched)
    return Record(**data)


def normalise_doi(identifier: str) -> str | None:
    """The bare DOI inside whatever the caller typed, or None if it is not a DOI.

    A DOI arrives in at least four spellings, and only one of them used to be
    recognised:

        10.1002/adma.74981
        doi:10.1002/adma.74981
        https://doi.org/10.1002/adma.74981
        https://dx.doi.org/10.1002/adma.74981

    The last three were reported as `UNKNOWN_CHANNEL` with "no channel claims the
    host" — true but useless: the host is a resolver, not a publisher, and the thing
    the caller has *is* the identifier. Naming the fix is the whole job here, so the
    prefix is stripped rather than diagnosed.

    Returns None for anything that is not a DOI, so a URL keeps going to the channel
    that owns it.
    """

    value = identifier.strip()
    lowered = value.lower()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
    ):
        if lowered.startswith(prefix):
            value = value[len(prefix) :]
            break
    else:
        if lowered.startswith("doi:"):
            value = value[4:]
    value = value.strip()
    if value.lower().startswith("10.") and "/" in value:
        return value
    return None


def _site_signature(channel: Any, query: SearchQuery) -> Any:
    """A stable digest of the actions this channel would run for this query.

    Deciding "which parameters are site-facing" by hand was a mistake that cost two
    rounds. The first version put the whole query in the cache key, so re-sorting a
    page in hand re-ran the search. The second version kept only a hand-picked list —
    and got it wrong for CNKI in both directions at once:

    * `limit` was excluded, but CNKI's plan **does** differ above 20 (it switches the
      site's page size), so a cached 20-record page answered a later `limit: 50` with
      20 records and `cache_hit: true`;
    * `year_from`/`year_to` were kept, but CNKI filters locally only, so adding a year
      cost a full 14 s re-search for an identical site request.

    Both are the same mistake: guessing what the channel will do. So stop guessing —
    build the plan and hash it. Whatever the plan does is, by definition, what the site
    is asked to do; anything not in the plan cannot change the fetch.

    The fallback matters: a query the channel refuses to plan (an out-of-range page, an
    unknown field code) still needs a key, and collapsing every such query into one
    entry would let a later valid query read a page it never fetched. Falling back to
    the whole query is conservative and correct.
    """

    try:
        splitter = getattr(channel, "plan_search_split", None)
        declared: Any = getattr(channel, "volatile_url_params", frozenset())
        volatile = (
            frozenset(declared)
            if isinstance(declared, (set, frozenset, tuple, list))
            else frozenset()
        )
        plans: tuple[Any, ...]
        if splitter is not None:
            head, tail = splitter(query)
            plans = (head, tail)
        else:
            plans = (channel.plan_search(query),)
        # The stripped text rides along with the plan. A channel is supposed to put the
        # expression into a `type` action, and both of ours do — but "supposed to" is
        # the kind of assumption that produced the two bugs above. Including the
        # question makes the identity correct even for a channel that sends it some
        # other way.
        #
        # Stripped, not raw: surrounding whitespace produces byte-identical plans and
        # this repository's own acceptance run paid for a control query that differed
        # only by leading and trailing spaces.
        #
        # Sleep durations are dropped. `settle(jitter(...))` picks a random pause on
        # every call, so hashing it made two identical queries hash differently and the
        # cache never hit at all. A pause is pacing, not content: it cannot change what
        # the site is asked.
        #
        # URL parameters the channel declares as navigation nonces are dropped for the
        # same reason. CNKI appends `&t=<epoch ms>`, which made every call a new
        # identity — identical requests a second apart each paid 3 quota for the same
        # page.
        return [
            query.text.strip(),
            [
                [action.verb, _content_of(action, volatile)]
                for plan in plans
                for action in plan.actions
            ],
        ]
    except (ChannelError, ValueError, AttributeError, TypeError):
        return {"fallback": dict(_site_fields(query))}


def _content_of(action: Action, volatile_url_params: frozenset[str]) -> dict[str, Any]:
    """The part of an action that decides what the site is asked.

    Two kinds of parameter are removed:

    * `sleep.ms` — `settle(jitter(...))` picks a pause per call, so hashing it makes two
      identical queries hash differently and the cache never hits. A pause is pacing.
    * URL query parameters the channel declares as navigation nonces. CNKI appends
      `&t=<epoch ms>` to force a real page load; hashing it made every single call a
      new identity, so CNKI never reused a cached page at all — identical requests a
      second apart each paid 3 quota for the same page.

    The second is a declaration by the channel, not a guess here: only the code that
    writes the nonce knows it is not a search term.
    """

    params = dict(action.params or {})
    if action.verb == "sleep":
        params.pop("ms", None)
    url = params.get("url")
    if volatile_url_params and isinstance(url, str) and "?" in url:
        head, _, tail = url.partition("?")
        fragment = ""
        if "#" in tail:
            tail, _, fragment = tail.partition("#")
            fragment = f"#{fragment}"
        kept = [
            pair
            for pair in tail.split("&")
            if pair and pair.split("=", 1)[0] not in volatile_url_params
        ]
        params["url"] = f"{head}?{'&'.join(kept)}{fragment}" if kept else f"{head}{fragment}"
    return params


def _cache_can_answer(cached: SearchPage, query: SearchQuery) -> bool:
    """Whether a cached page actually holds what this call asked for.

    A page the site returned short is still a valid cache entry — it is what happened.
    But serving 20 records to a request for 50, while `total` says 128 exist, reports a
    truncated list as the answer. The signature usually prevents this by making the two
    requests different; this is the belt to that braces, because a channel that uses one
    plan for both sizes would otherwise reintroduce it.
    """

    held = len(cached.records)
    if held >= query.limit:
        return True
    if cached.total is None:
        # Nothing said how many exist, so nothing proves more do. Refusing here would
        # disable caching for any channel that never reports a total, and the short
        # list plus a null `total` already tells the caller not to assume completeness.
        return True
    if (
        cached.page is not None
        and cached.page_count is not None
        and cached.page >= cached.page_count
    ):
        # A last page is legitimately short. The guard below would otherwise re-fetch
        # it every time, because 128 records over three pages of 50 leaves 28 on the
        # final page and a request for 50 there can never be satisfied.
        return True
    return cached.total <= held


def _narrow(records: Sequence[Record], query: SearchQuery) -> tuple[tuple[Record, ...], int]:
    """Apply the local filters and ordering — none of these touch the browser.

    A missing citation count is **dropped**, not kept. Keeping it meant
    `min_citations: 1000` returned a paper whose citation count was unknown, which a
    caller reads as "this paper has at least 1000 citations" — a claim the data does
    not support. Recall was the old argument, but an unverifiable record is not
    recall, it is a wrong answer with a plausible shape. The number dropped is
    reported so the caller can see the cost.

    Same for the impact-factor threshold: a journal without a metric cannot be shown
    to clear a bar, so it does not clear it.
    """

    narrowed = tuple(records)
    if query.min_citations is not None:
        threshold = query.min_citations
        narrowed = tuple(
            record
            for record in narrowed
            if record.citations is not None and record.citations >= threshold
        )
    if query.min_impact_factor is not None:
        floor = query.min_impact_factor
        narrowed = tuple(
            record
            for record in narrowed
            if record.impact_factor is not None and record.impact_factor >= floor
        )
    if query.sources_only:
        wanted = tuple(source.casefold() for source in query.sources_only)
        narrowed = tuple(
            record
            for record in narrowed
            if record.source and any(want in record.source.casefold() for want in wanted)
        )
    dropped = len(records) - len(narrowed)
    if query.sort_by == "citations":
        by_citations = sorted(narrowed, key=lambda record: record.citations or 0, reverse=True)
        return tuple(by_citations), dropped
    if query.sort_by == "year":
        by_year = sorted(narrowed, key=lambda record: record.year or 0, reverse=True)
        return tuple(by_year), dropped
    return narrowed, dropped


def _site_fields(query: SearchQuery) -> dict[str, Any]:
    """The part of a query that decides what the site is asked.

    Everything else — `limit`, `include_abstract`, `sort_by`, `local_sort`,
    `min_citations`, `min_impact_factor`, `sources_only` — acts on a page already in
    hand. They used to be part of the cache key, so asking the *same* question and
    merely re-sorting what came back sent a second full search: 24 s and 4 quota for
    a list the caller was already holding. A user report measured exactly that, and
    the "local sorting is free" line in the tool description was false as a result.

    `exclude_ut` stays: it is part of the expression typed into the site.
    `year_from`/`year_to` stay: on Web of Science they become `PY=(…)`.
    """

    return {
        "text": query.text,
        "channel": query.channel,
        "sort": query.sort,
        "page": query.page,
        "year_from": query.year_from,
        "year_to": query.year_to,
        "source_types": query.source_types,
        "exclude_ut": query.exclude_ut,
    }


def _present(page: SearchPage, query: SearchQuery) -> SearchPage:
    """Apply the caller's view to a page — identical for a fresh or a cached fetch.

    One function for both paths, because keeping them separate is how the cached
    answer and the live answer drift apart.
    """

    records = page.records
    # Before any filter and before `limit`: what the fetch actually brought back. `total` is
    # the site's claim; the two together say whether a screen was read or the result set is
    # exhausted (2026-11-26 report P2-7).
    fetched = page.fetched if page.fetched is not None else len(records)
    dropped_year = 0
    if query.year_from is not None or query.year_to is not None:
        # The site's year control is unreliable, so filter what we fetched.
        # `total` still describes the site's result set, not the subset — and a
        # page filtered to nothing does NOT mean the topic has no papers in that
        # year. A caller that reads an empty page as "no literature" draws a
        # wrong conclusion, so the number dropped is counted and reported.
        before = records
        records = tuple(
            record
            for record in records
            if record.year is not None
            and (query.year_from is None or record.year >= query.year_from)
            and (query.year_to is None or record.year <= query.year_to)
        )
        dropped_year = len(before) - len(records)
    records, dropped_filter = _narrow(records, query)
    span = query.records_span
    if span is not None:
        # A range names how many records the caller wants, and it overrides `limit` (which
        # defaults to 20). Trim to the contract: a page-turn channel can hand back more than
        # the span because its grid keeps filling while the plan runs — a 150-record range
        # returned 170 rows (measured 2026-11-22).
        records = records[: span[1] - span[0] + 1]
    elif len(records) > query.limit:
        records = records[: query.limit]
    if not query.include_abstract:
        # An abstract is roughly 85% of a record's context cost. Dropping it
        # is what keeps a fifty-record page affordable; `detail(url)` serves
        # the full record from the cache seeded above, with no second visit.
        records = tuple(replace(record, abstract=None) for record in records)

    page = replace(page, records=records, dropped_year=dropped_year, dropped_filter=dropped_filter)
    # The site had results and this page lost all of them. Reporting
    # `empty_reason: null` there left the caller to work it out from the counters —
    # and one concluded "this topic has no literature" when the filters simply did
    # not match. Which filter emptied the page matters: a year range is a different
    # mistake from a citation threshold.
    if not records and page.empty_reason is None:
        if dropped_year:
            page = replace(page, empty_reason="all_dropped_by_year")
        elif dropped_filter:
            page = replace(page, empty_reason="all_dropped_by_filter")
    return replace(
        page,
        returned=len(records),
        # What the fetch itself brought back, before the filters above and before `limit`.
        fetched=fetched,
        # "Is there more at the site than this fetch brought back?" Measured live 2026-11-24:
        # `limit: 3` against `total: 50` answered `truncated: false`, because the fetch had
        # pulled all 50 and only the *answer* was trimmed. The old test compared the answer to
        # `total`, so any local filter (a year range on a 20-record page with a 45-hit site)
        # also reported `truncated: true` and told the caller to go fetch what they already had
        # (2026-11-26 report P2-7). It compares the *fetch* now, and says `None` when the channel
        # never learnt the site's total.
        truncated=(
            False
            if query.records_span is not None
            else (None if page.total is None else fetched < page.total)
        ),
    )


def _last_url(outcomes: Sequence[ActionOutcome]) -> str | None:
    """The most recent URL any action reported, for judging where the tab ended up."""

    for outcome in reversed(outcomes):
        data = outcome.data if isinstance(outcome.data, dict) else {}
        candidate = outcome.url or data.get("url")
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def _click_landing(outcomes: Sequence[ActionOutcome]) -> tuple[str | None, bool]:
    """Where the tab was after the click, and whether the site acknowledged it.

    `settled` is the extension's report that the submit control went busy and came
    back — the site ran the query. A URL that never moved while `settled` is false
    means the click most likely did nothing, which must not be reported as an empty
    result.
    """

    for outcome in outcomes:
        if outcome.action.verb != "click":
            continue
        data = outcome.data
        if not isinstance(data, dict):
            continue
        url = data.get("url")
        # Two ways the extension reports that the click was taken: the control went busy and
        # came back (`settled`, the old "enabled" wait), or the tab's URL moved (`url_changed`,
        # the cheaper wait that WoS actually answers — 2026-11-24). Either is proof the site
        # started the query.
        settled = bool(data.get("settled")) or bool(data.get("url_changed"))
        return (url if isinstance(url, str) and url else None), settled
    return None, False


def _payloads(outcomes: Sequence[ActionOutcome]) -> list[str]:
    """Every page payload the plan produced, oldest first.

    A plan normally reads once. A record range on a channel without an export file reads
    per page instead (CNKI: turn, read, turn, read), and the pages have to be merged
    rather than silently keeping only the last one.
    """

    found: list[str] = []
    for outcome in outcomes:
        for key in ("html", "text"):
            value = outcome.data.get(key)
            if isinstance(value, str) and value:
                found.append(value)
                break
    return found


def _merge_pages(pages: Sequence[SearchPage]) -> SearchPage:
    """Join several pages of one range read into a single answer.

    A record that appears on two pages (the grid re-ordered between turns) is kept once, by
    `url` — the identifier both channels carry. `total` and `page_count` come from the first
    page that reports them: every page carries the same site-wide numbers, and the first one
    is as good as any.
    """

    records: list[Record] = []
    seen: set[str] = set()
    for page in pages:
        for record in page.records:
            marker = record.url or f"{record.title}|{record.year}"
            if marker in seen:
                continue
            seen.add(marker)
            records.append(record)
    first = pages[0]
    return replace(
        first,
        records=tuple(records),
        dropped_year=sum(page.dropped_year for page in pages),
        empty_reason=first.empty_reason if not records else None,
    )


def _html(outcomes: Sequence[ActionOutcome]) -> str:
    """Return the page payload of the last read action.

    Usually an HTML document. A channel that captures a network stream reads it
    through ``read_text`` instead and receives plain text here — from the
    kernel's point of view both are "the page".
    """

    for outcome in reversed(outcomes):
        for key in ("html", "text"):
            value = outcome.data.get(key)
            if isinstance(value, str) and value:
                return value
    raise ParseError("plan produced no page payload")
