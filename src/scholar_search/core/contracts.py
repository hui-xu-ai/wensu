"""Core contracts.

This module is the only interface that channels and adapters may depend on.
It contains types and signatures only: no I/O, no site knowledge, no policy
decisions. Changing anything here is an ADR-level event.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

# --------------------------------------------------------------------------
# Action vocabulary (closed set)
#
# `snapshot` saves the page the user already has open as MHTML (ADR 0018). It is
# the one verb that needs no domain scope: it issues no request of its own, so it
# cannot reach a site the whitelist did not allow — the tab is already there.
# --------------------------------------------------------------------------

Verb = Literal[
    "goto",
    "wait_for",
    "type",
    "click",
    "select",
    "read_html",
    "read_text",
    "scroll",
    "sleep",
    "snapshot",
    "await_gate_clear",
    # ADR 0032: scroll the article once so `loading="lazy"` figures are actually requested.
    "scroll_pass",
]

VERBS: frozenset[str] = frozenset(
    {
        "goto",
        "wait_for",
        "type",
        "click",
        "select",
        "read_html",
        "read_text",
        "scroll",
        "sleep",
        "snapshot",
        # Waits for a human to clear a verification page by watching the tab's title (ADR 0027).
        # It issues no request of its own: it reads what the browser already shows.
        "await_gate_clear",
        # ADR 0032: scroll the article once so `loading="lazy"` figures are actually requested
        # before the capture. It scrolls the page; it builds no request of its own.
        "scroll_pass",
    }
)

FORBIDDEN_VERB_MARKERS: tuple[str, ...] = (
    "download",
    "upload",
    "eval",
    "script",
    "file",
    "shell",
    "exec",
)

# `probe` is a read-only look at the page after a readiness wait timed out, used to
# tell "the query matched nothing" apart from "the capture failed". It never clicks
# or navigates, so it costs no quota.
Purpose = Literal["search", "detail", "journal", "export", "probe"]
SortOrder = Literal["relevance", "date", "citation"]
# Local post-processing of already-parsed records. It never reaches the browser,
# so ordering here costs no request — unlike the site's own sort control.
LocalSort = Literal["none", "citations", "year"]
Capability = Literal["search", "detail", "journal", "export"]


@dataclass(frozen=True, slots=True)
class Action:
    """One atomic browser operation.

    ``params`` is validated by the kernel against the verb's schema and the
    channel manifest's domain allowlist. Unknown keys are rejected.
    """

    verb: Verb
    params: Mapping[str, Any] = field(default_factory=dict)
    timeout_ms: int = 15_000
    note: str = ""


@dataclass(frozen=True, slots=True)
class Plan:
    """An ordered sequence of actions produced by a channel."""

    channel: str
    purpose: Purpose
    actions: tuple[Action, ...]
    # What the spacing between these actions is defending against. `"network"` (the default)
    # is a plan that submits queries or opens pages: the 900 ms floor there is ADR 0005/0021
    # territory. `"ui"` is a plan that only drives controls on a page that is already open —
    # a dialog, a drop-down, a range input — where the site's own code answers in
    # milliseconds and a network-sized pause is pure waiting (ADR 0023; measured 3 s of
    # dialog work turning into 14 s because every click carried the floor).
    pacing: Literal["network", "ui"] = "network"


# --------------------------------------------------------------------------
# Query and record
# --------------------------------------------------------------------------


# The bounds a query must satisfy. Defined once so the MCP tool schema and
# `SearchQuery.validate` cannot disagree: the schema used to advertise no bounds at
# all, so a caller only discovered the range by failing a call.
MIN_PAGE = 1
MAX_PAGE = 3
MAX_LIMIT = 50

# How many identifiers one call may exclude. The user has run expressions carrying
# 500+ DOIs through the site, so length is not the constraint; this cap exists so a
# single request cannot grow without bound as a caller accumulates pages.
MAX_EXCLUDE_UT = 500
# The site exports up to 1000 records per file, but we stop at 500 on purpose: two 500-record
# exports are faster than one of 1000 and far less likely to fail on the download (user's
# measurement, 2026-11-24: what matters is the per-file size, not the total). "read the next
# range instead" is the documented way to go deeper (ADR 0024).
MAX_RECORDS = 500


@dataclass(frozen=True, slots=True)
class SearchQuery:
    text: str
    channel: str = "cnki"
    sort: SortOrder = "relevance"
    page: int = 1
    year_from: int | None = None
    year_to: int | None = None

    source_types: tuple[str, ...] = ()
    limit: int = 20
    # The four below run on records that were already parsed. Their purpose is
    # to keep a fifty-record page out of the caller's context: ask for a
    # shortlist now, pull the abstracts of the few that matter afterwards from
    # the cache, and never re-visit the site for data already in hand.
    include_abstract: bool = False
    sort_by: LocalSort = "none"
    min_citations: int | None = None
    sources_only: tuple[str, ...] = ()
    # Channel-specific and best-effort: only a channel that ships journal metrics
    # can honour it. A record whose journal has no metric is dropped, because the
    # caller is asking for high-impact venues and "unknown" is not that.
    min_impact_factor: float | None = None
    # Stable identifiers to leave out of the result set, so a caller can reach past
    # the pages a channel will turn.
    #
    # The alternative — clicking "next page" repeatedly — keeps one result set open
    # across several minutes and several SPA state transitions, and it is the
    # traffic pattern the cadence rules exist to avoid. Re-asking the same question
    # with "not these ones" is a fresh, independent request each time, which is both
    # safer for the account and far more robust: it does not depend on the site
    # remembering where it was.
    #
    # Ignored by a channel that has no way to express it; `search.excludes` in the
    # response says which. Values are Web of Science UT identifiers here because that
    # is the field that can be excluded; a channel without one simply does not offer
    # it.
    exclude_ut: tuple[str, ...] = ()
    # A 1-based, inclusive record range to read in one export: `records_from=1,
    # records_to=1000` asks for the first thousand hits instead of one 50-record page.
    #
    # Only a channel that reads through the site's own export file can honour it, and the
    # cap is the site's, not ours: Web of Science exports up to 1000 records for a full
    # record and 500 when cited references are included (supportcenter.clarivate.com,
    # "Limit on exporting"). Reaching record 1001 means the next range, not a new search —
    # which is why `exclude_ut` is no longer the way to go deeper.
    records_from: int | None = None
    records_to: int | None = None

    @property
    def records_span(self) -> tuple[int, int] | None:
        """The requested range, or None when the caller wants a normal page."""

        if self.records_from is None and self.records_to is None:
            return None
        start = self.records_from if self.records_from is not None else 1
        end = self.records_to if self.records_to is not None else start
        return (start, end)

    def validate(self) -> None:
        if not self.text.strip():
            raise ValueError("search text must not be empty")
        if self.page < MIN_PAGE:
            raise ValueError(f"page must be >= {MIN_PAGE}")
        if self.page > MAX_PAGE:
            raise ValueError(f"page must be <= {MAX_PAGE} (one page turn per extra page)")
        if self.limit < 1 or self.limit > MAX_LIMIT:
            raise ValueError(f"limit must be within 1..{MAX_LIMIT}")
        if self.year_from and self.year_to and self.year_to < self.year_from:
            raise ValueError("year_to must be >= year_from")
        if self.min_citations is not None and self.min_citations < 0:
            raise ValueError("min_citations must be >= 0")
        if self.min_impact_factor is not None and self.min_impact_factor < 0:
            raise ValueError("min_impact_factor must be >= 0")
        if len(self.exclude_ut) > MAX_EXCLUDE_UT:
            raise ValueError(
                f"exclude_ut accepts at most {MAX_EXCLUDE_UT} identifiers per call; "
                "batch them across calls instead"
            )
        span = self.records_span
        if span is not None:
            start, end = span
            if start < 1:
                raise ValueError("records_from must be >= 1")
            if end < start:
                raise ValueError("records_to must be >= records_from")
            if end - start + 1 > MAX_RECORDS:
                raise ValueError(
                    f"one export carries at most {MAX_RECORDS} records "
                    f"(asked for {end - start + 1}); read the next range instead"
                )
            if self.page != 1:
                raise ValueError(
                    "page and records_from/records_to are alternatives: a range already "
                    "says which records to read"
                )


# One vocabulary for document type, shared by every channel.
#
# Each site names the same thing differently: CNKI calls a journal paper `journal`,
# Web of Science calls it `article`, and WoS also has `proceedings` where CNKI says
# `conference`. Comparing `doc_type` across channels was therefore comparing words,
# not concepts. The channel's own value is preserved; this mapping adds a second
# field so a caller can filter uniformly without knowing which site answered.
DOC_TYPE_UNIFIED = {
    "journal": "article",
    "article": "article",
    "review": "review",
    "proceedings": "conference",
    "conference": "conference",
    "thesis": "thesis",
    "dissertation": "thesis",
    "book": "book",
    "newspaper": "newspaper",
    "patent": "patent",
}


def unify_doc_type(value: str | None) -> str | None:
    """Map a channel's document type onto the shared vocabulary."""

    if value is None:
        return None
    return DOC_TYPE_UNIFIED.get(value.strip().lower(), "other")


@dataclass(slots=True)
class Record:
    """A bibliographic record. Field names are part of the public schema.

    `year` is the publication year the site itself reports — for Web of Science that is
    `pub_info.pubyear`. It can differ by one from a `PY=` range in the query string:
    a record indexed as online-first, or a conference proceedings volume dated for the
    following year, may carry `year=2027` while matching `PY=(2026)`. That is the site's
    own labelling, not a parsing choice, and there is no second year field to expose —
    the payload carries `pubyear` and nothing else.

    So: trust `year` for display and for grouping, and do not treat "one record outside
    the requested span" as evidence of a bug. Filtering by `year` after the fact is
    safe — that is what `dropped_year` counts.
    """

    channel: str
    title: str
    authors: list[str] = field(default_factory=list)
    institution: str | None = None
    source: str | None = None
    year: int | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    doi: str | None = None
    abstract: str | None = None
    keywords: list[str] = field(default_factory=list)
    citations: int | None = None
    downloads: int | None = None
    url: str | None = None
    fetched_at: datetime | None = None
    doc_type: str | None = None
    # Journal metric, where the channel ships one — Web of Science does, through
    # the `jcr` block. Optional so CNKI, which has no such notion, stays valid.
    impact_factor: float | None = None
    # Which JCR edition the number came from. Without it a caller cannot tell whether
    # two impact factors are comparable: a paper published in 2026 may carry a 2025
    # or a 2024 JIF, and the values are not interchangeable. The parser used to read
    # only `ImpactFactor` and drop the `Year` sitting next to it, so a fixture's year
    # could change from 2025 to 2020 with no visible difference in the record.
    impact_factor_year: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "title": self.title,
            "authors": list(self.authors),
            "institution": self.institution,
            "source": self.source,
            "year": self.year,
            "volume": self.volume,
            "issue": self.issue,
            "pages": self.pages,
            "doi": self.doi,
            "abstract": self.abstract,
            "keywords": list(self.keywords),
            "citations": self.citations,
            "downloads": self.downloads,
            "impact_factor": self.impact_factor,
            "impact_factor_year": self.impact_factor_year,
            "url": self.url,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
            "doc_type": self.doc_type,
            # The channel's own vocabulary is kept above; this is the cross-channel
            # one. A caller comparing `doc_type` across channels would otherwise be
            # comparing "journal" with "article" — the same thing under two names.
            "doc_type_unified": unify_doc_type(self.doc_type),
        }


@dataclass(frozen=True, slots=True)
class SearchPage:
    records: tuple[Record, ...]
    total: int | None = None
    page: int | None = None
    page_count: int | None = None
    # How many records the local year filter removed from this page. Non-zero with
    # an empty `records` means "nothing on THIS page matched", not "the topic has no
    # papers that year" — a distinction a caller cannot otherwise make, and one that
    # has already produced a wrong conclusion in practice.
    dropped_year: int = 0
    # Set when the channel proved the query matched nothing. Without it an empty
    # page is indistinguishable from a capture failure or a filter that removed
    # everything, all three of which look like `records: []`.
    empty_reason: str | None = None
    # How many records the local filters removed — the citation threshold, the
    # impact-factor threshold, the source list. Separate from `dropped_year` because
    # the two answer different questions, and a caller seeing an empty page needs to
    # know which filter emptied it.
    #
    # These filters are applied to a page already in hand, so they cost nothing and
    # never re-open the browser: the cached page is the site's own result set, and
    # every call re-presents it under its own filters.
    dropped_filter: int = 0
    # True when this answer came from the cache, so nothing was spent. Without it a
    # caller cannot tell a free repeat from a charged search.
    cache_hit: bool = False
    # The expression that actually went to the site, when it differs from what the
    # caller typed. A bare keyword becomes `SU='…'` on CNKI, and Web of Science
    # appends `AND PY=(…)` when no year range was given. Without this echo, a
    # zero-result search gives the caller nothing to diagnose: the query it sent is
    # not the query that ran.
    query_effective: str | None = None
    # How many records this answer carries, and whether the request stopped at its own
    # `limit`. Web of Science's page path reports the number it returned as `total`, so
    # `total == limit` cannot distinguish "the site has exactly this many" from "cut at the
    # limit" — a caller spent a second search (8 quota points, a whole cycle) resolving
    # that doubt (2026-11-24 report, D4). `truncated` says "you got exactly what you asked
    # for, so there may be more"; a range request (`records_from`/`records_to`) is not
    # truncated by definition and reports False.
    returned: int = 0
    # True: the fetch stopped short of what the site matched. False: the fetch is whole (a range
    # request is whole by definition). None: this channel cannot say — Web of Science answers
    # from a BibTeX export, which carries the records but not the hit count (2026-11-26 P2-7).
    truncated: bool | None = None
    # How many records the fetch itself brought back, before this tool's own filters and
    # `limit`. `total` is the site's claim about the whole result set; without this number a
    # caller cannot tell "the site has fifty" from "the site has five thousand and I read one
    # screen" (2026-11-26 report P2-7).
    fetched: int | None = None


# --------------------------------------------------------------------------
# Channel contract
# --------------------------------------------------------------------------


# Which record fields a channel may declare support for. Deliberately a closed set:
# an unknown key is a typo that would silently never be reported to callers.
FIELD_SUPPORT_KEYS = frozenset({"abstract", "keywords", "doi", "volume", "pages", "paging"})


@dataclass(frozen=True, slots=True)
class ChannelManifest:
    channel: str
    site_version: str
    schema_version: int
    min_core: str
    domains: tuple[str, ...]
    verbs: tuple[str, ...]
    capabilities: tuple[str, ...]
    detail_url_prefixes: tuple[str, ...] = ()
    # Which record fields this channel can actually fill. A list row on CNKI has a
    # title, authors and a year but no abstract, keywords or DOI — that is a
    # property of the site, not a bug. Declaring it lets a caller choose a different
    # channel or accept the gap, instead of asking for `include_abstract` and
    # silently receiving nulls.
    field_support: Mapping[str, bool] = field(default_factory=dict)
    # The same question for the *detail* endpoint, which often knows more than the
    # list row does. CNKI's search rows carry no abstract, yet its detail page holds
    # the complete one; declaring only `field_support` told a caller that CNKI
    # "cannot do abstracts", which is false at the endpoint they would use.
    detail_field_support: Mapping[str, bool] = field(default_factory=dict)
    # Whether a search row is itself a usable record. A Web of Science search
    # captures full records — authors, DOI, volume, pages, keywords — so caching the
    # row is not a downgrade. A CNKI list row is a title and a link, so caching it
    # would make a later `detail` answer with strictly less than the page holds.
    #
    # This field exists because the seeding rule was `url and abstract`: a WoS paper
    # with no abstract was not cached, and since that channel implements no detail
    # plan, the record became unreachable even though every other field was in hand.
    search_seeds_detail: bool = False

    def validate(self) -> None:
        unknown = set(self.verbs) - VERBS
        if unknown:
            raise ValueError(f"manifest declares unknown verbs: {sorted(unknown)}")
        if not self.domains:
            raise ValueError("manifest must declare at least one domain")
        for domain in self.domains:
            if "/" in domain or ":" in domain or domain.startswith("*."):
                raise ValueError(f"domain must be a bare host name: {domain!r}")
        # `search` and `detail` are not listed as capabilities: every channel must
        # implement them, so declaring them would be a tautology. Capabilities mark
        # what is *optional* — journal metadata, export, a journal lookup — and the
        # kernel is expected to refuse a request for one that is absent.
        for cap in self.capabilities:
            if cap not in {"search", "detail", "journal", "export", "journal_metrics"}:
                raise ValueError(f"unknown capability: {cap!r}")
        for name in (*self.field_support, *self.detail_field_support):
            if name not in FIELD_SUPPORT_KEYS:
                raise ValueError(f"unknown field_support entry: {name!r}")


@runtime_checkable
class Channel(Protocol):
    """A site knowledge pack. Implementations live under channels/<name>/."""

    manifest: ChannelManifest

    def plan_search(self, query: SearchQuery) -> Plan: ...

    def parse_search(self, html: str, *, query: SearchQuery) -> SearchPage: ...

    def plan_detail(self, url: str) -> Plan: ...

    def parse_detail(self, html: str, *, url: str) -> Record: ...

    def plan_journal(self, *, issn: str, year: int, issue: str) -> Plan: ...

    def parse_journal(self, html: str, *, issn: str, year: int, issue: str) -> SearchPage: ...


# --------------------------------------------------------------------------
# Execution and adapters
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    action: Action
    ok: bool
    data: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None
    duration_ms: int = 0
    url: str | None = None


class BrowserAdapter(Protocol):
    """Executes one action. The kernel owns sequencing, policy and risk checks."""

    name: str

    def execute(self, action: Action, *, timeout_ms: int) -> ActionOutcome: ...

    def close(self) -> None: ...


# --------------------------------------------------------------------------
# Risk
# --------------------------------------------------------------------------


class RiskSignal(StrEnum):
    CAPTCHA = "captcha"
    VERIFY_REDIRECT = "verify_redirect"
    HTTP_403 = "http_403"
    LOGIN_REDIRECT = "login_redirect"
    TEXT_MARKER = "text_marker"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True, slots=True)
class RiskDecision:
    blocked: bool
    signal: RiskSignal | None = None
    reason: str = ""
    cooldown_until: datetime | None = None


# --------------------------------------------------------------------------
# Service surface used by transports
# --------------------------------------------------------------------------


class Service(Protocol):
    """Transport-agnostic facade. MCP tools are thin wrappers over this."""

    def search(self, query: SearchQuery) -> SearchPage: ...

    def detail(self, url: str, *, channel: str) -> Record: ...

    def journal(self, *, issn: str, year: int, issue: str, channel: str) -> SearchPage: ...

    def export(self, records: Sequence[Record], *, fmt: Literal["ris", "endnote"]) -> str: ...

    def status(self) -> Mapping[str, Any]: ...


class Transport(Protocol):
    name: str

    def serve(self, service: Service) -> None: ...
