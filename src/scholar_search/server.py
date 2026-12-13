"""MCP server: four stable tools over the service facade."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import __version__, library, settings
from .core import batches, inbox
from .core.contracts import MAX_LIMIT, MAX_PAGE, MAX_RECORDS, MIN_PAGE, Record, SearchQuery
from .core.errors import (
    ActionError,
    BridgeError,
    BridgeTimeout,
    ChannelError,
    ChannelNotFound,
    ParseError,
    PolicyError,
    RiskBlocked,
    ScholarSearchError,
)
from .core.export import record_from_payload
from .core.fetchledger import MAX_FETCH_TOTAL, charge
from .core.service import ScholarService, normalise_doi
from .settings import enabled_tool_names


def _filters_payload(page: Any, query: SearchQuery) -> dict[str, Any] | None:
    """What was filtered, and how much it removed.

    A caller seeing fewer records than `total` had no way to tell whether the site
    had fewer, the year filter removed them, or an impact-factor threshold did —
    all three look like a smaller list. Only filters that were actually requested
    appear, so an absent key means "not applied" rather than "applied and empty".
    """

    applied: dict[str, Any] = {}
    dropped: dict[str, int] = {}
    if query.year_from is not None or query.year_to is not None:
        applied["year_from"] = query.year_from
        applied["year_to"] = query.year_to
        # How the year bound acted, per channel. Web of Science writes it into the
        # expression (`query_effective` shows `PY=…`), CNKI filters the fetched page.
        # Calling both "page" told a caller that `total` was unfiltered when on WoS it
        # is not.
        applied["year_scope"] = "site_and_page" if _writes_year_into_query(query) else "page"
        if page.dropped_year:
            dropped["year"] = page.dropped_year
    if query.min_citations is not None:
        applied["min_citations"] = query.min_citations
        # Stated explicitly because it changes what the threshold means: a record
        # whose count the source did not report cannot clear a bar it cannot be
        # measured against, so it is dropped rather than kept.
        applied["min_citations_drops_unmeasured"] = True
    if query.min_impact_factor is not None:
        applied["min_impact_factor"] = query.min_impact_factor
        # Channels drop journals with no metric, which lowers recall by design.
        applied["impact_factor_drops_unrated"] = True
    if query.sort_by != "none":
        # The caller's word for it: `local_sort`. `sort_by` is accepted on input as an
        # older alias, but echoing the alias left a caller who set `local_sort`
        # looking at a response that never mentions it.
        applied["local_sort"] = query.sort_by
    if query.sources_only:
        applied["sources_only"] = list(query.sources_only)
    if page.dropped_filter:
        dropped["filter"] = page.dropped_filter
    if not applied:
        return None
    if dropped:
        applied["dropped"] = dropped
    return applied


# Never dropped by a projection. `url` is what `detail` needs to follow a record;
# the quota pair is what tells the caller what the call cost. Projecting them away
# would answer "here are your three fields" and silently hide both the next step and
# the price of the one just taken.
_PROJECTION_ALWAYS = frozenset({"url", "quota_charged", "quota_remaining"})

# Valid projection keys, taken from the Record definition rather than from whatever
# a particular response happened to contain. Deriving them from the result meant a
# zero-result search reported every field as unknown — the one case where a caller
# is most likely to be running a small probe.
_PROJECTION_KEYS = (
    frozenset(Record.__dataclass_fields__) | _PROJECTION_ALWAYS | {"doc_type_unified"}
)


def _writes_year_into_query(query: SearchQuery) -> bool:
    """Whether this channel turns the year bound into part of the expression.

    Only Web of Science does. Kept as a static answer rather than a manifest lookup:
    it is used to word a response field, and a wrong manifest path must not be able to
    break a response.
    """

    return query.channel == "webofscience"


def _has_exclusion(channel: str) -> bool:
    """Whether this channel can leave records out of a query.

    Only Web of Science carries a field for it. Deliberately a static answer rather
    than a manifest lookup: the advice is cosmetic, and a wrong manifest path should
    not be able to break a response.
    """

    return channel == "webofscience"


def _check_fields(fields: list[str] | None) -> None:
    """Reject an impossible projection before anything is spent.

    Called before the search, not after: a typo used to be discovered once the page
    had been fetched, parsed and cached, so a cold request paid for a query whose
    result it then discarded.
    """

    if not fields:
        return
    wanted = {name.strip() for name in fields if name.strip()}
    unknown = wanted - _PROJECTION_KEYS
    if unknown:
        raise ValueError(
            f"unknown field(s): {', '.join(sorted(unknown))}. "
            f"available: {', '.join(sorted(_PROJECTION_KEYS))}"
        )


def _project(records: list[dict[str, Any]], fields: list[str] | None) -> list[dict[str, Any]]:
    """Keep only the requested fields, always keeping enough to identify a record.

    `include_abstract` on 25 rows is tens of kilobytes, and most callers want a
    title, a year and a DOI. Projection is applied after serialisation so the
    derived `doc_type_unified` can be requested like any other field.
    """

    if not fields:
        return records
    wanted = {name.strip() for name in fields if name.strip()}
    if not wanted:
        return records
    _check_fields(fields)
    kept = wanted | _PROJECTION_ALWAYS
    return [{k: v for k, v in record.items() if k in kept} for record in records]


def _page_payload(
    page: Any,
    query: SearchQuery | None = None,
    fields: list[str] | None = None,
    *,
    quota_charged: int | None = None,
    quota_remaining: int | None = None,
    count_only: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "records": _project([record.to_dict() for record in page.records], fields),
        "total": page.total,
        "page": page.page,
        "page_count": page.page_count,
        # Non-zero with empty records means the local year filter removed
        # everything on this page — not that the topic has no papers that year.
        "dropped_year": page.dropped_year,
        # Top level, beside `dropped_year`, because that is where a caller looks for
        # "how much did filtering remove". The nested `filters.dropped` carries the
        # same numbers next to the thresholds that produced them; the acceptance run
        # read only the top level, found `dropped_year` and no `dropped_filter`, and
        # had to be told where the second one lived.
        "dropped_filter": page.dropped_filter,
        # "no_match" means the channel proved the query matched nothing. Without it
        # an empty page is indistinguishable from a failed capture.
        "empty_reason": page.empty_reason,
        # True means nothing was spent: the answer came from the cache.
        "cache_hit": page.cache_hit,
        # The expression that actually reached the site, when it differs from the
        # query the caller typed. Absent when the channel does not reshape queries.
        "query_effective": page.query_effective,
        # How many records this answer holds, and whether the fetch stopped short of what
        # the site matched. `total == limit` used to be unreadable, and one caller spent a
        # second search resolving it (2026-11-24 report, D4).
        "returned": getattr(page, "returned", len(page.records)),
        "truncated": getattr(page, "truncated", False),
        # How many records the capture held before this tool's own filters: `total` is the
        # site's claim, this is what the fetch actually brought back. `total: 5000,
        # fetched: 50` means one screen was read, not that the site has fifty
        # (2026-11-26 report P2-7: `total` alone could not tell the two apart).
        "fetched": page.fetched if page.fetched is not None else len(page.records),
    }
    if query is not None:
        # `relevance` is not an order the channels can impose — it means "do not touch the
        # site's own order", which is often date-descending. Saying so is the difference
        # between a caller who knows why 2026 fills the page and one who calls it a bug
        # (2026-11-26 report P2-8).
        sort_was_applied = query.sort in {"date", "citation"}
        payload["sort_applied"] = sort_was_applied
        payload["effective_sort"] = query.sort if sort_was_applied else "site-default"
    if query is not None:
        applied = _filters_payload(page, query)
        if applied is not None:
            payload["filters"] = applied
    # A caller who reached for `page` on a channel that offers `exclude_ut` took the
    # more expensive route and may not know the other one exists. Say so in the answer
    # rather than only in the tool description: the choice has already been made by the
    # time a description is read again.
    if query is not None and query.page > 1 and _has_exclusion(query.channel):
        payload["advice"] = (
            f"{query.channel} can exclude records instead of turning pages: pass the UT "
            "values you already have as exclude_ut and the same query returns the ones "
            "you have not seen. Each such call is an independent request; a page turn "
            "re-submits the query and keeps one result list open."
        )
    # The price and the balance belong to every surface. They were added in the MCP
    # tool, outside this function, so the CLI silently returned neither — the fifth
    # time a field was added to one entry point and not the other.
    if quota_charged is not None:
        payload["quota_charged"] = quota_charged
    if quota_remaining is not None:
        payload["quota_remaining"] = quota_remaining
    if count_only:
        # Keep what explains the number: `total` alone cannot say whether the
        # expression failed, matched nothing, or was filtered away.
        payload["records"] = []
    return payload


def _detail_payload(
    record: dict[str, Any],
    *,
    include_abstract: bool,
    fields: list[str] | None,
    quota_charged: int | None = None,
    quota_remaining: int | None = None,
) -> dict[str, Any]:
    """Shape a detail response for either entry point.

    Exists because the CLI held its own copy of this logic and got it backwards: it
    returned the abstract when not asked and dropped it when asked. The switch lives
    here now, and both callers use it.
    """

    payload = dict(record)
    if not include_abstract:
        payload["abstract"] = None
    if quota_charged is not None:
        payload["quota_charged"] = quota_charged
    if quota_remaining is not None:
        payload["quota_remaining"] = quota_remaining
    if fields:
        payload = _project([payload], fields)[0]
    return payload


def _error_code(error: Exception) -> str:
    """A stable code a caller can branch on, independent of the message wording."""

    if isinstance(error, RiskBlocked):
        return "RISK_BLOCKED"
    if isinstance(error, PolicyError):
        return f"POLICY_{(error.rule or 'rule').upper().replace('.', '_')}"
    if isinstance(error, BridgeTimeout):
        return "BRIDGE_TIMEOUT"
    if isinstance(error, BridgeError):
        return "BRIDGE_ERROR"
    if isinstance(error, ParseError):
        return "PARSE_ERROR"
    if isinstance(error, ActionError):
        return f"ACTION_{(error.code or 'failed').upper().replace('.', '_')}"
    if isinstance(error, ChannelNotFound):
        return "CHANNEL_NOT_FOUND"
    if isinstance(error, ChannelError):
        return "CHANNEL_ERROR"
    return "ERROR"


def _retryable(error: Exception) -> bool:
    """Whether repeating the same call could plausibly succeed.

    Only a timeout qualifies: the page was slow, not wrong. Everything else is a
    state the caller cannot change by asking again:

    - a risk block is the one case where retrying is actively harmful;
    - `BridgeError` means no host is reachable — a browser has to start or an
      extension has to reconnect, and repeating the call changes neither. This used
      to return True for it, which is the field the second review caught inviting a
      retry loop that could never succeed;
    - `BridgeAmbiguous` inherits `BridgeError`: two browsers cannot be told apart, and
      the answer does not get clearer by asking twice.
    """

    if isinstance(error, RiskBlocked):
        return False
    if isinstance(error, BridgeTimeout):
        return True
    # A capture only *might* have happened: `saveAsMHTML` was sent, and the browser may still be
    # producing the file. Asking again would put a second capture on the tab, so this is only
    # repeatable when the operation provably never left — not merely because the verb is free.
    # (0.14.59 said "snapshot timeout ⇒ retryable"; that invited two overlapping captures.)
    if isinstance(error, ActionError) and getattr(error, "stage", "") == "snapshot":
        return getattr(error, "operation_issued", None) is False
    return False


def _payload(
    error: Exception, *, channel: str | None = None, quota_charged: int = 0
) -> dict[str, Any]:
    if isinstance(error, RiskBlocked):
        payload: dict[str, Any] = dict(error.to_payload())
        payload["code"] = "RISK_BLOCKED"
        payload["retryable"] = False
        payload["quota_charged"] = quota_charged
        return payload
    payload = {
        "status": "error",
        "code": _error_code(error),
        "message": str(error),
        "kind": type(error).__name__,
        "channel": channel,
        "retryable": _retryable(error),
        "quota_charged": quota_charged,
    }
    # The stage a plan stopped at, when the failure knows it. Without this a caller
    # sees `wait_for failed: timeout` and cannot tell a missing query editor from a
    # result list that never rendered from a capture stream that never arrived — the
    # acceptance run had to reconstruct that from an audit log.
    stage = getattr(error, "stage", None)
    if isinstance(stage, str) and stage:
        payload["stage"] = stage
    # What the page held when a wait ran out, when the channel could describe it. A
    # `wait.capture` timeout means "no reply in time" and nothing more: no stream, an
    # unfinished stream, and a finished stream with the flag unraised are three
    # different bugs, and only the page can say which. Absent when nothing can be said.
    diagnostics = getattr(error, "diagnostics", None)
    if isinstance(diagnostics, dict) and diagnostics:
        payload["diagnostics"] = diagnostics
    # A caller that cannot act on an error will improvise. When the bridge is the
    # problem, say what the one permitted reaction is — an agent that was left to
    # guess once killed the user's browser.
    #
    # `BridgeError` counts, not only `ActionError`: "no live host" and "two browsers
    # cannot be told apart" are raised before any action runs, so they carry no
    # `bridge.` code and fell through to `_retryable` — which reported them as worth
    # retrying.
    #
    # `BridgeTimeout` is excluded on purpose: it inherits `BridgeError`, but a slow
    # page is the one transport problem that asking again can actually fix.
    bridge_problem = isinstance(error, BridgeError) and not isinstance(error, BridgeTimeout)
    bridge_problem = bridge_problem or (
        isinstance(error, ActionError) and (error.code or "").startswith("bridge.")
    )
    if bridge_problem:
        payload["remediation"] = ScholarService.BRIDGE_REMEDIATION
        payload["retryable"] = False
        payload["requires"] = "external_state_change"
    return payload


def _assets_enabled(requested: bool | None) -> bool:
    """Should this read capture figures?

    `None` (the default) follows the setting the local page stores, so the GUI switch is
    the one place that decides it; an explicit True/False from the caller still wins.
    """

    if requested is not None:
        return requested
    return settings.load().settings.figures == "cdp"


def _fetch_limits() -> dict[str, int | str]:
    """How much this call may read, from the settings (ADR 0037).

    `batch` is the per-call record ceiling: the export path asks the site for one file of at
    most `fetchPerBatch` records (500 is the ceiling that downloads reliably), the paged path
    reads `capturePages` pages of 50. `total_cap` bounds one query's cumulative reading.
    """

    try:
        loaded = settings.load().settings
    except OSError:
        loaded = settings.DEFAULT
    pages = max(1, min(4, loaded.capture_pages))
    export = loaded.wos_mode != "capture"
    batch = max(100, min(MAX_RECORDS, loaded.fetch_per_batch)) if export else pages * 50
    return {
        "mode": "export" if export else "capture",
        "batch": batch,
        "pages": pages,
        "total_cap": MAX_FETCH_TOTAL,
    }


def _local_records(query: str) -> list[dict[str, Any]]:
    """Stored records this query already names, in the shape `search` returns.

    Zero quota and zero network: `library.match` answers only when the query carries a DOI
    the library holds, or a title fragment of at least 12 characters contained in a stored
    title. `md` and `path` are included so the caller can open the page directly.
    """

    hits = library.match(query)
    return [
        {
            "slug": record["slug"],
            "doi": record["doi"],
            "title": record["title"],
            "year": record["year"],
            "channel": "local",
            "source": "local",
            "hasMd": record["hasMd"],
            "hasMhtml": record["hasMhtml"],
            "figures": record["figures"],
            "path": record["path"],
            "md": str(Path(record["path"]) / "md" / "page.md") if record["hasMd"] else "",
            "capturedAt": record["capturedAt"],
            "quota_charged": 0,
        }
        for record in hits
    ]


def _quota(service: ScholarService) -> int | None:
    # Brief: this runs twice per search, and the full payload is mostly constants.
    value = service.status(brief=True).get("quota_remaining")
    return value if isinstance(value, int) else None


# Tool parameter types, at module level on purpose: `from __future__ import
# annotations` turns every annotation into a string that FastMCP evaluates when it
# builds `tools/list`, and a name defined inside `build_server` is not in scope for
# that evaluation. The bounds mirror `SearchQuery.validate`, which still enforces
# them — a schema-only bound would be a claim the service never checks.
PageNumber = Annotated[
    int,
    Field(
        ge=MIN_PAGE,
        le=MAX_PAGE,
        description=(
            "Page of the site's own result list. **Reach for `exclude_ut` first on "
            "Web of Science** — see below. Use `page` when a channel has no exclusion "
            "field (CNKI), or when you need a few more records and the query is "
            "already narrow. Each turn re-submits the search and opens the next page, "
            "so it is not a way to walk a large result set."
        ),
    ),
]
PageSize = Annotated[
    int,
    Field(ge=1, le=MAX_LIMIT, description=f"Records per page, 1..{MAX_LIMIT}."),
]
FieldName = Annotated[
    str,
    Field(description="A record field to keep. `url` and the quota pair are always kept."),
]


class StrictFastMCP(FastMCP):
    """FastMCP, but an unknown parameter is an error instead of being dropped.

    The SDK builds its argument model with `ConfigDict(arbitrary_types_allowed=True)`
    and calls tools with `validate_input=False`, so `search(channle="cnki")` used the
    default channel and reported success. An agent has no way to notice that — the
    filter it thought it set simply never applied.

    Both halves are needed, and only both: rejecting in `call_tool` without declaring
    it leaves the schema lying, and declaring it in `list_tools` without enforcing it
    leaves the claim untested. The accepted keys come from the tool's own schema, so
    nothing here has to be kept in sync by hand.

    `home` is the home whose `settings.json` decides which tools are switched on. It has to be
    the *service's* home: reading the default home here meant a test (or a second profile) saw
    the tool list of whatever this machine happened to configure (2026-12-13, found when
    `page2md` was retired and the suite still filtered by the developer's own settings).
    """

    home: Path | None = None

    async def list_tools(self) -> list[Any]:
        tools = await super().list_tools()
        # The whitelist is applied here, in the one place both `tools/list` and
        # `call_tool` read from: a tool the user switched off disappears from the schema
        # and stops being callable, so it also stops costing prefix tokens (0.18.0).
        allowed = enabled_tool_names(self.home)
        if allowed is not None:
            tools = [tool for tool in tools if tool.name in allowed]
        for tool in tools:
            schema = tool.inputSchema
            if schema.get("type") == "object":
                schema["additionalProperties"] = False
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        # Hiding a tool in `list_tools` is not enough: this SDK resolves the handler from
        # its own registry, so a caller that already knows the name (an older client, a
        # cached schema) would still execute a tool the user switched off.
        permitted = enabled_tool_names(self.home)
        if permitted is not None and name not in permitted:
            raise ValueError(f"tool '{name}' is switched off in settings.json (mcpTools)")
        tools = {tool.name: tool for tool in await self.list_tools()}
        tool = tools.get(name)
        if tool is not None:
            allowed = set(tool.inputSchema.get("properties", {}))
            unknown = sorted(set(arguments) - allowed)
            if unknown:
                # Raised, not returned: the client should treat a malformed call as a
                # malformed call, and nothing reaches the service.
                raise ValueError(
                    f"unknown parameter(s): {', '.join(unknown)}. "
                    f"{name} accepts: {', '.join(sorted(allowed))}"
                )
        return await super().call_tool(name, arguments)


def _load_selected(records_id: str, batch: str) -> tuple[str, dict[str, Any], str]:
    """`(id, payload, source)` for `records_select` — one place that knows where ids live.

    Three cases, and each has been a real one:

    * `records_id="r_…"` / `"latest"` → the inbox (0.20.0+);
    * `batch="r_…"` → the same inbox. A client whose tool schema predates 0.20.0 has no
      `records_id` parameter at all, so the id it pastes goes into `batch`; refusing that made
      "batch still works" a claim the code did not keep (measured 2026-12-13);
    * `batch="b_…"` → the retired `state/batches/` directory, so ids from before the move keep
      working until that directory is deleted.
    """

    wanted = (records_id or "").strip()
    legacy = (batch or "").strip()
    if legacy and legacy not in ("", "latest") and not wanted.startswith("r_"):
        if legacy.startswith("r_"):
            loaded, payload = inbox.load(legacy)
            return loaded, payload, "inbox"
        loaded, payload = batches.load(legacy)
        return loaded, payload, "legacy-batch"
    loaded, payload = inbox.load(wanted or "latest")
    return loaded, payload, "inbox"


def build_server(service: ScholarService) -> FastMCP:
    # FastMCP takes no `version` argument, and the handshake reported the SDK's
    # version (`1.30.0`) while `status.version` reported 0.12.x — two different
    # components answering the same question. The field lives on the inner Server.
    mcp = StrictFastMCP("wensu")
    mcp._mcp_server.version = __version__
    mcp.home = service.home

    def search(
        query: str,
        channel: str = "cnki",
        year_from: int | None = None,
        year_to: int | None = None,
        sort: Literal["relevance", "date", "citation"] = "relevance",
        limit: PageSize = 20,
        include_abstract: bool = False,
        fields: Annotated[
            list[FieldName] | None,
            Field(
                default=None,
                description="Project records to these keys (`url` and the quota pair are kept).",
            ),
        ] = None,
        min_citations: Annotated[int, Field(ge=0)] | None = None,
        min_impact_factor: Annotated[float, Field(ge=0)] | None = None,
        force_network: bool = False,
    ) -> dict[str, Any]:
        """Search a channel for bibliographic records. Read-only.

        The local library is consulted first: a query naming a DOI already under `pages/` or a
        title fragment matching a stored title is answered from disk (`source: "local"`, 0
        quota). Pass `force_network: true` to search the site anyway.

        `channel`: "cnki" (Chinese) or "webofscience" (English; accepts a WoS expression such
        as `TS=(ionic AND actuator) AND PY=(2021-2026)`).

        **How much is read from the site is a setting, not a parameter.** Web of Science reads
        one batch of records (default 500, capped at 5000 per query) and is then filtered
        locally; the Chinese channel pages the result list (default 4 pages, 200 records).
        Which path runs — an export file or the paged list — is also a setting, because it
        changes where impact factors come from. The answer reports `mode`, `fetched`,
        `fetch_limit` and `fetch_cap_reached`; when a cap is hit, `next` says what to do.

        Read `total` / `fetched` / `returned` together: `total` is the site's count before this
        tool's own filters, `fetched` is what was actually retrieved, `returned` is what this
        answer carries. `truncated: null` means the channel cannot say.

        Everything after the fetch — `sort`, `limit`, `include_abstract`, `fields`,
        `min_citations`, `min_impact_factor` — runs locally on records already in hand and
        costs nothing. Parameter detail lives in the bundled `scholar-search` skill."""

        # How much is read, and through which path, comes from the settings (ADR 0037); the
        # caller only states the task. One `sort` serves both layers: the export path ignores
        # the site's sort menu (it fails there) and orders the records it received, the paged
        # path clicks the menu and orders locally as well.
        limits = _fetch_limits()
        effective_site_sort = sort
        local_sort: Literal["none", "citations", "year"] = (
            "citations" if sort == "citation" else "year" if sort == "date" else "none"
        )
        # The Chinese channel walks pages, so its budget is pages × rows-per-page, and the row
        # count depends on `limit` (50 rows when limit > 20, otherwise 20). Sending it the
        # export batch would silently read only the first few pages, because the planner caps
        # page turns at MAX_PAGE. The export path ignores `limit` and reads a record range.
        record_span: tuple[int | None, int | None]
        if channel == "cnki":
            row_size = 50 if limit > 20 else 20
            record_span = (1, int(limits["pages"]) * row_size)
        elif limits["mode"] == "export":
            record_span = (1, int(limits["batch"]))
        else:
            record_span = (None, None)

        # Local first: a DOI or title this library already holds is answered from disk and
        # costs nothing. `force_network` keeps the old behaviour available.
        if not force_network:
            local_hits = _local_records(query)
            if local_hits:
                return {
                    "source": "local",
                    "channel": "local",
                    "total": len(local_hits),
                    "returned": len(local_hits),
                    "quota_charged": 0,
                    "quota_remaining": _quota(service),
                    "note": (
                        "Answered from the local library; no site request was made. "
                        "Pass force_network: true to search the channel instead."
                    ),
                    "records": local_hits,
                }

        before = _quota(service)
        # Both entry points validate before anything is spent: a typo in `fields` is
        # a local mistake and used to cost a full cold query before being noticed.
        try:
            _check_fields(fields)
        except ValueError as error:
            return _payload(error)
        # A range of one batch on either path: the export path asks the site for records
        # 1..batch in one file, the paged path walks `pages` pages of 50 (its planner reads
        # `records_span` the same way, so one set of numbers serves both).
        request = SearchQuery(
            text=query,
            channel=channel,
            sort=effective_site_sort,
            page=1,
            year_from=year_from,
            year_to=year_to,
            source_types=(),
            limit=limit,
            include_abstract=include_abstract,
            sort_by=local_sort,
            min_citations=min_citations,
            sources_only=(),
            min_impact_factor=min_impact_factor,
            exclude_ut=(),
            records_from=record_span[0],
            records_to=record_span[1],
        )
        try:
            result_page = service.search(request)
        except (RiskBlocked, ScholarSearchError) as error:
            after = _quota(service)
            charged = (before - after) if before is not None and after is not None else 0
            return _payload(error, channel=channel, quota_charged=max(0, charged))
        after = _quota(service)
        payload = _page_payload(
            result_page,
            request,
            fields,
            quota_charged=(
                max(0, before - after) if before is not None and after is not None else 0
            ),
            quota_remaining=after,
            count_only=False,
        )
        # What was actually read, and whether a cap stopped it (ADR 0037). Reported rather than
        # inferred: the caps live in settings, which the caller never sees.
        fetched = int(payload.get("fetched") or 0)
        total, over = charge(str(limits["mode"]), query, fetched, int(limits["total_cap"]))
        payload["mode"] = str(limits["mode"])
        payload["fetch_limit"] = int(limits["batch"])
        payload["fetch_total"] = total
        payload["fetch_total_cap"] = int(limits["total_cap"])
        payload["fetch_cap_reached"] = bool(over or fetched >= int(limits["batch"]))
        if over:
            payload["next"] = (
                f"本检索式累计已达上限（{limits['total_cap']} 条）。"
                "如需更多，请缩小检索范围，或在设置页调整抓取参数。"
            )
        elif payload["fetch_cap_reached"]:
            payload["next"] = (
                f"本次已读取 {fetched} 条（当前单批上限 {limits['batch']} 条）。"
                "如需更多，请在设置页调高单批抓取量，或缩小检索范围后分批读取。"
            )
        return payload

    def detail(
        url: str,
        channel: str | None = None,
        include_abstract: bool = False,
        fields: Annotated[
            list[FieldName] | None,
            Field(
                default=None,
                description=("Project records to these keys (`url` and the quota pair are kept)."),
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Fetch full metadata for one record.

        `url` may be either the URL `search` returned, or a bare DOI such as
        `10.13841/j.cnki.jxsj.2026.11.001`. CNKI detail URLs are several hundred
        characters of encrypted signature — this one has no parameters but `v=` —
        so passing them back verbatim is easy to truncate. A DOI is short, stable and
        already in every record.

        **`include_abstract` defaults to false**, matching `search`: a CNKI abstract
        runs about 1200 characters and a WoS one about 1000, which is most of what a
        detail response weighs. A caller that wants the volume, issue, pages and DOI
        should not pay for text it will not read. `fields` projects the rest, and
        always keeps `url` so the record stays followable.

        A DOI costs one extra search to resolve into a URL, because that is the only
        way to reach the detail page. A URL that is already cached costs nothing.

        `channel` is optional: it is inferred from the URL's host, or from the DOI
        prefix. Pass it only to override that inference.
        """

        identifier = url.strip()
        # `doi:…`, `https://doi.org/…` and `https://dx.doi.org/…` all name the same
        # paper. Only the bare form used to be recognised, so the others came back as
        # "no channel claims the host" — accurate, unhelpful, and easy to fix here.
        bare_doi = normalise_doi(identifier)
        is_doi = bare_doi is not None
        if bare_doi is not None:
            identifier = bare_doi
        # Before anything is fetched. `_detail_payload` raises for an unknown key, but
        # it runs after the network action — so a typo in `fields` paid for a detail
        # fetch whose result was then discarded, and in `detail_many` it aborted the
        # whole batch on the first record.
        try:
            _check_fields(fields)
        except ValueError as error:
            return _payload(error)

        before = _quota(service)
        try:
            result: dict[str, Any]
            if is_doi:
                result = service.detail_by_doi(identifier, channel=channel).to_dict()
            else:
                resolved = channel or service.channel_for_url(identifier)
                if resolved is None:
                    return {
                        "status": "error",
                        "code": "UNKNOWN_CHANNEL",
                        "message": f"no channel claims the host of {identifier!r}",
                        "channel": None,
                        "retryable": False,
                        "quota_charged": 0,
                    }
                result = service.detail(identifier, channel=resolved).to_dict()
        except (RiskBlocked, ScholarSearchError) as error:
            after = _quota(service)
            charged = (before - after) if before is not None and after is not None else 0
            return _payload(error, channel=channel, quota_charged=max(0, charged))
        after = _quota(service)
        return _detail_payload(
            result,
            include_abstract=include_abstract,
            fields=fields,
            quota_charged=(
                max(0, before - after) if before is not None and after is not None else 0
            ),
            quota_remaining=after,
        )

    def detail_many(
        urls: list[str],
        channel: str | None = None,
        include_abstract: bool = False,
        fields: Annotated[
            list[FieldName] | None,
            Field(
                default=None,
                description=(
                    "Keep only these keys on each record. `url` and the quota pair are always kept."
                ),
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Fetch several records in one call.

        Each lookup costs the same as `detail` and they run in sequence on purpose:
        the policy layer serialises network actions anyway, so firing them in
        parallel would only queue them while each held a timeout budget.

        `include_abstract` and `fields` behave as in `detail`. A batch of twelve
        abstracts is roughly 14 KB, so the default is off here too — this is the call
        that most needs it, since the cost multiplies by the batch size.

        A failure on one record does not abandon the rest — the response is
        `{"results": [{"url", "ok", "record"|"error"}], "ok_count", "failed_count"}`,
        so a caller can retry just the ones that failed.

        **A risk block is the exception**: it stops the batch. `detail` returns a
        `status: "blocked"` payload rather than raising, so this loop used to file it
        under `ok: true` and carry on — reporting a batch as successful while the
        site was asking the caller to stop. AGENTS.md requires stopping on a block,
        and a batch that keeps visiting after one is exactly the behaviour that rule
        exists to prevent.
        """

        results: list[dict[str, Any]] = []
        blocked: dict[str, Any] | None = None
        attempted = 0
        for url in urls:
            attempted += 1
            try:
                record = detail(url, channel, include_abstract, fields)
            except RiskBlocked as error:
                blocked = _payload(error)
                results.append({"url": url, "ok": False, "error": blocked})
                break
            except ScholarSearchError as error:
                results.append({"url": url, "ok": False, "error": _payload(error)})
                continue
            if record.get("status") == "blocked":
                blocked = record
                results.append({"url": url, "ok": False, "error": record})
                break
            if record.get("status") == "error":
                results.append({"url": url, "ok": False, "error": record})
            else:
                results.append({"url": url, "ok": True, "record": record})

        response: dict[str, Any] = {
            "results": results,
            "ok_count": sum(1 for item in results if item["ok"]),
            "failed_count": sum(1 for item in results if not item["ok"]),
            "attempted": attempted,
            "requested": len(urls),
        }
        if blocked is not None:
            # Surfaced at the top level, not only inside the per-item error: a caller
            # that reads `ok_count` alone must still see that the run was stopped.
            response["status"] = "blocked"
            response["blocked"] = blocked
            response["stopped_early"] = attempted < len(urls)
        return response

    @mcp.tool()
    def export(
        records: list[dict[str, Any]],
        format: Literal["ris", "endnote", "markdown", "csv"] = "ris",
        out_path: str | None = None,
        include_abstract: bool = False,
    ) -> dict[str, Any]:
        """Render records as RIS or EndNote text.

        With `out_path`, the text is written there and **not** returned: a caller
        that wants 143 records on disk should not have to pull them through its
        context to do it. Without it, the text comes back inline as before.

        `include_abstract` defaults to false here even though the records may carry
        one. An `AB` field roughly quadruples an RIS entry, and an export is usually
        for a reference manager, which fetches abstracts on its own.
        """

        try:
            typed = [record_from_payload(item) for item in records]
            if not include_abstract:
                typed = [replace(record, abstract=None) for record in typed]
            text = service.export(typed, fmt=format)
            if out_path:
                target = Path(out_path).expanduser()
                target.parent.mkdir(parents=True, exist_ok=True)
                # Replacing an existing file is allowed — the caller named the path —
                # but it is not silent. A fixed filename across several export runs
                # used to lose the previous batch with the response saying only
                # `written: true`, which reads as "a new file appeared".
                replaced = target.exists()
                # `newline=""` keeps the text byte-identical to what `text` holds.
                # Without it Python translates every "\n" to "\r\n" on Windows, and
                # the `bytes` field then reported 2004 for a 2054-byte file.
                with target.open("w", encoding="utf-8", newline="") as handle:
                    handle.write(text)
                # The body is deliberately omitted: it is on disk, and returning it
                # anyway would defeat the point of writing it there.
                return {
                    "written": True,
                    "overwritten": replaced,
                    "path": str(target.resolve()),
                    "format": format,
                    "records": len(typed),
                    "bytes": target.stat().st_size,
                    "include_abstract": include_abstract,
                }
            return {"format": format, "text": text, "records": len(typed)}
        except (RiskBlocked, ScholarSearchError, TypeError, ValueError, OSError) as error:
            return _payload(error if isinstance(error, Exception) else ValueError("bad record"))

    @mcp.tool()
    def page_read(
        url: str = "",
        doi: str = "",
        refresh: bool = False,
        view: str = "landing",
        resume_job_id: str = "",
        assets: bool = False,
    ) -> dict[str, Any]:
        """Open a publisher article page and say whether it holds the full text.

        Give `doi` (preferred: it picks the publisher) or `url`. One navigation is 1 quota
        unit; a challenge wall costs 1 and returns `status: "blocked"` with
        `full_text_reason: "verification_timeout"` — ask the user to clear it in the wensu
        browser window, then call again with the same DOI (it resumes that tab, no new
        navigation).

        `assets: true` also saves the figures the browser downloaded into
        `pages/<DOI>/assets/` (needs the extension's debugger permission); `assets: null`
        follows the local page's capture switch. `full_text_reason` distinguishes
        `paywall` / `pdf_only` / `abstract_only` / `doi_not_found` / `unsupported_site`,
        none of which proves this browser lacks institutional access.

        Then call `page2md` with `mhtml_path` (0 quota). Usage detail lives in the bundled
        `paper-page` skill."""

        try:
            return service.read_page(
                url=url,
                doi=doi,
                refresh=refresh,
                view=view,
                resume_job_id=resume_job_id,
                assets=_assets_enabled(assets),
            )
        except (RiskBlocked, ScholarSearchError, OSError, ValueError) as error:
            return _payload(error)

    @mcp.tool()
    def warm_up(targets: list[str]) -> dict[str, Any]:
        """Open one article per publisher in a tab of its own, for the user to clear verification.

        A verification page belongs to a site: clearing it once makes the batch that follows read
        that publisher's articles without asking again. Give one DOI or URL per publisher you are
        about to read (e.g. `["10.1007/s10853-020-12345-6", "10.1016/j.cej.2023.145123"]`); each
        one is opened in a **separate tab that stays open**, and `open` lists what happened.

        **Cost**: one navigation per target — 1 quota unit and one site visit each. Tell the user
        what it costs before calling it, then ask them to click through any verification page in
        those tabs.

        These tabs are not the working tab: later reads still use it, and they do not disturb the
        pages opened here.
        """

        try:
            return service.warm_up(targets)
        except (RiskBlocked, ScholarSearchError, OSError, ValueError) as error:
            return _payload(error)

    @mcp.tool()
    def navigation_status(operation_id: str) -> dict[str, Any]:
        """Report what is known about one action whose caller may have given up on it.

        Pass the `operation_id` you saw in a read's `evidence` (or in `status.last_job`). The answer
        comes from the shared ledger: it issues no browser action and costs no quota.

        **Read `known` before `navigation_issued`.** `known: false` means "no facts were archived
        here", which is not "the navigation was not issued" — an action can still be in flight, or
        its record may be gone. `navigation_issued` is tri-state: `true` (the browser was told to
        navigate), `false` (it was refused before navigating), `null` (nobody knows, which includes
        every timeout).

        This reports archived facts only; it does not look at the tab live.
        """

        try:
            return service.navigation_status(operation_id)
        except (ScholarSearchError, OSError, ValueError) as error:
            return _payload(error)

    @mcp.tool()
    def snapshot() -> dict[str, Any]:
        """Save the page the user has open as MHTML — one file with its images and CSS.

        This is the "read this paper" entry point for pages outside the two channels:
        the user opens the article in the browser, `snapshot` writes
        `wensu-pages/<title> [<host>] <time>.mhtml` into the download folder, and
        `page2md` turns that file into Markdown.

        It issues no request of its own — it reads the tab that is already open — so it
        spends **no quota** and is not limited to the channel domains. `status` still
        reports `bridge_ready`; a false value means the extension is not connected.
        """

        try:
            return service.snapshot()
        except (RiskBlocked, ScholarSearchError, OSError, ValueError) as error:
            return _payload(error)

    @mcp.tool()
    def library(
        action: Literal["list", "pending", "claim"],
        dois: list[str] | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Maintain the local paper library and its unclaimed area.

        The library is one directory (ADR 0043): `papers/<DOI>/` holds captures that have bib
        metadata, `.db/library.db` holds the index, `wiki/` holds the notes an AI writes. A
        capture whose DOI has **no bib metadata** never enters it — it waits in the unclaimed
        area instead (ADR 0045), and this tool is how that backlog is handled.

        * `action="list"` — what the library holds. Each record carries title / year / journal /
          impact factor / status (`known` = metadata only, not captured yet; `ok` = captured;
          `partial` = captured but the Markdown conversion was incomplete).
        * `action="pending"` — what is waiting to be claimed. Title here is the *page* title, not
          bibliographic data, and exists only so a human can recognise the paper.
        * `action="claim"` — move the named DOIs into the library. Requires the user's approval:
          claiming fetches bib metadata for DOIs the library does not know (a Web of Science
          lookup, which costs quota). DOIs whose lookup finds nothing stay unclaimed.

        Use `pending` **once, at the end of a task** — asking the user after every capture is
        exactly what the two-store design exists to avoid.
        """

        if action == "pending":
            return service.library_pending()
        if action == "list":
            return service.library_list(limit=max(1, min(limit, 200)))
        if not dois:
            raise ValueError("claim needs `dois`: the specific papers the user approved")
        lookups: list[dict[str, Any]] = []
        for doi in dois:
            if service.library_has_bib(doi):
                continue
            fetched = _fetch("webofscience", f'DO=("{doi}")', None, None, None)
            lookups.append(
                {
                    "doi": doi,
                    "status": fetched.get("status"),
                    "fetched": fetched.get("fetched"),
                    "quota_charged": fetched.get("quota_charged"),
                }
            )
        result = service.library_claim(dois)
        result["bib_lookups"] = lookups
        return result

    def _fetch(
        channel: str,
        query: str,
        year_from: int | None,
        year_to: int | None,
        order: Literal["relevance", "date", "cited"] | None,
    ) -> dict[str, Any]:
        """一次抓取，读法由设置决定（ADR 0037）。

        整批落盘，不按 `limit` 截断：截断是展示问题，属于 `records_select`，在这里做等于
        把调用方付过费的数据悄悄丢掉。
        """

        limits = _fetch_limits()
        if channel == "cnki":
            request = SearchQuery(
                text=query,
                channel="cnki",
                year_from=year_from,
                year_to=year_to,
                limit=MAX_LIMIT,
                include_abstract=True,
                records_from=1,
                records_to=int(limits["pages"]) * 50,
            )
        else:
            export = limits["mode"] == "export"
            request = SearchQuery(
                text=query,
                channel="webofscience",
                year_from=year_from,
                year_to=year_to,
                limit=MAX_LIMIT,
                include_abstract=True,
                sort="date" if order == "date" else "citation" if order == "cited" else "relevance",
                records_from=1 if export else None,
                records_to=int(limits["batch"]) if export else None,
            )
        before = _quota(service)
        try:
            page = service.search(request)
        except (RiskBlocked, ScholarSearchError) as error:
            after = _quota(service)
            charged = (before - after) if before is not None and after is not None else 0
            return _payload(error, channel=channel, quota_charged=max(0, charged))
        after = _quota(service)
        records = [record.to_dict() for record in page.records]
        abstracts = sum(1 for record in records if (record.get("abstract") or "").strip())
        mode = str(limits["mode"]) if channel == "webofscience" else "capture"
        # total is the site's own hit count *before* our year filter; fetched is what we
        # kept. Without this the two numbers read as "we dropped records silently".
        filtered_out = page.dropped_year
        meta = {
            "channel": channel,
            "mode": mode,
            "fetched": len(records),
            "total": page.total,
            "total_source": "site" if page.total is not None else "unknown",
            "filtered_out": filtered_out,
            # 站点 total 未按年份过滤；dropped_year 是本地筛掉的条数（契约里本来就有）。
            "impact_source": "jcr" if mode == "export" and channel == "webofscience" else "site",
            "abstracts_present": f"{abstracts}/{len(records)}",
            "query": query,
        }
        # ADR 0044 修订 2：题录随检索就进库（`known` = 有题录、未抓），抓正文时再补抓取列。
        # CNKI 没有 bib，题录只在内核里用，不入库（§10.2）。
        metadata_rows = service.remember_bib(records) if channel == "webofscience" else 0
        # §12.1/§12.2：检索结果落**临时工作区**（按日期分批、人肉清理），不再写长期批次文件。
        stored = inbox.save(records, meta)
        # 导出路径同样会先点站点排序再导出（顺序实测与页面一致），所以两种模式都算"站点排序已生效"；
        # 抓取路径的 order 是站点排序，导出路径的 order 也是——只是实现不同。
        site_order = bool(order) and channel == "webofscience"
        return {
            "status": "ok",
            "records_id": stored["records_id"],
            "day": stored["day"],
            "path": stored["path"],
            "fetched": len(records),
            "total": page.total,
            "meta": meta,
            "library_metadata": metadata_rows,
            "order_applied": site_order,
            "order_source": (
                ("site-export" if mode == "export" else "site-capture") if site_order else "none"
            ),
            "quota_charged": (
                max(0, before - after) if before is not None and after is not None else 0
            ),
            "quota_remaining": after,
            "next": (
                "用 records_select(records_id=…) 在本地筛选，不再消耗额度。"
                + (
                    f" 站点命中 {page.total} 条，本地按年份保留 {len(records)} 条"
                    f"（筛除 {filtered_out} 条）。"
                    if filtered_out
                    else ""
                )
            ),
        }

    @mcp.tool()
    def wos_fetch(
        query: str,
        year_from: int | None = None,
        year_to: int | None = None,
        order: Literal["relevance", "date", "cited"] | None = None,
    ) -> dict[str, Any]:
        """Fetch a Web of Science batch into the local library. Fetch only.

        `query` is a WoS expression (`TS=(...) AND PY=(2024-2026)`); `year_from`/`year_to` are
        shorthand appended as `PY=(...)`. `order` asks the site to sort before reading: both paths
        honour it (export clicks the sort then exports; capture sorts the live list), and the answer
        reports `order_applied` with `order_source` = `site-export` | `site-capture`.

        `total` is null in export mode — the exported file carries no result count. Use the capture
        path, or narrow the query and filter locally, when the hit count matters.

        How much is read, and whether the export file or the paged list is used, come from the
        settings (ADR 0037). The whole batch is stored under `state/batches/` so
        `records_select` can filter it later at no cost.
        """

        return _fetch("webofscience", query, year_from, year_to, order)

    @mcp.tool()
    def cnki_fetch(
        query: str,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> dict[str, Any]:
        """Fetch a CNKI batch (pages of 50, up to the configured page count) into the library."""

        return _fetch("cnki", query, year_from, year_to, None)

    @mcp.tool()
    def records_select(
        records_id: str = "latest",
        batch: str = "",
        year_from: int | None = None,
        year_to: int | None = None,
        min_impact_factor: Annotated[float, Field(ge=0)] | None = None,
        min_citations: Annotated[int, Field(ge=0)] | None = None,
        journal: str | None = None,
        sort: Literal["none", "citations", "year", "impact"] = "none",
        limit: PageSize = 20,
        fields: Annotated[
            list[FieldName] | None,
            Field(default=None, description="Keep only these keys (`url` is always kept)."),
        ] = None,
        include_abstract: bool = False,
    ) -> dict[str, Any]:
        """Filter and sort a fetched batch. Local work only: no site request, no quota.

        `records_id` is what `wos_fetch` / `cnki_fetch` answered; `"latest"` picks the newest
        fetch. `batch` is the retired name of the same thing and still works for a while: an old
        id is looked up in the previous `state/batches/` directory so a call written before
        0.20.0 keeps working until that directory is deleted.

        Records missing the field a filter needs are excluded and counted in
        `skipped_missing_field` — unknown never counts as a match. A filter the batch's
        channel never serves (`min_impact_factor` on a CNKI batch, whose records carry no
        impact factor) is reported in `filter_not_applicable` and excludes nothing.
        `sorted_within.records` says how many records the ordering covered, so a locally
        ordered top-10 is not read as a site-wide ranking.
        """

        wanted = (records_id or "").strip()
        legacy = (batch or "").strip()
        try:
            batch_id, payload, source = _load_selected(wanted, legacy)
        except (FileNotFoundError, ValueError) as error:
            return {"status": "error", "code": "NO_BATCH", "message": str(error)}
        meta = payload.get("meta") or {}
        result = batches.select(
            list(payload.get("records") or []),
            year_from=year_from,
            year_to=year_to,
            min_impact_factor=min_impact_factor,
            min_citations=min_citations,
            journal=journal,
            sort=sort,
            limit=limit,
            fields=list(fields) if fields else None,
            include_abstract=include_abstract,
            channel=meta.get("channel"),
        )
        result["status"] = "ok"
        result["records_id"] = batch_id
        result["batch"] = batch_id  # 旧字段名，同值；records_id 才是这一批的名字
        result["source"] = source
        result["meta"] = meta
        result["sorted_within"]["of_total"] = meta.get("total")
        # Local work: say so, instead of leaving the field out and letting a caller guess.
        result["quota_charged"] = 0
        return result

    @mcp.tool()
    def cnki_detail(
        urls: list[str],
        include_abstract: bool = False,
        fields: Annotated[
            list[FieldName] | None,
            Field(default=None, description="Keep only these keys (`url` is always kept)."),
        ] = None,
    ) -> dict[str, Any]:
        """Fetch one or more CNKI records from their detail pages (the list carries no abstract).

        Each record costs one network action; a failure stays with its own record. A risk block
        still stops everything, as everywhere else.
        """

        results: list[dict[str, Any]] = []
        for url in urls:
            answer = detail(
                url=url, channel="cnki", include_abstract=include_abstract, fields=fields
            )
            if answer.get("status") == "blocked":
                return {**answer, "results": results}
            results.append({"url": url, "ok": answer.get("status") != "error", "record": answer})
        ok = sum(1 for item in results if item["ok"])
        return {
            "status": "ok",
            "ok_count": ok,
            "failed_count": len(results) - ok,
            "results": results,
        }

    @mcp.tool()
    def status(brief: bool = False) -> dict[str, Any]:
        """Session state: channels, cooldown, quota, bridge readiness.

        `brief` returns `version`, `bridge_ready`, `bridge_last_seen`, `quota_remaining`,
        `cooldown_until`, and the two extension fields (`extension_version`,
        `extension_version_mismatch`) — the cheapest way to see whether the build that
        answers is the build that was installed. The full payload is about 500 tokens, more
        than a search, and three of its blocks — `channel_capabilities`,
        `detail_capabilities`, `action_cost` — are static. Poll `brief` while planning and
        read the full answer once.

        **There is a local page for all of this.** `wensu ui` serves
        `http://127.0.0.1:19872/` (fixed address, bookmarkable): version alignment, the
        local library with in-page Markdown reading and page snapshots, per-tool switches,
        the figure-capture switch and cleanup. Point the user at it instead of describing
        JSON — they cannot see this process's stdout, and the page shows the same facts on
        one screen. The user should start it themselves (`wensu ui`, or the desktop
        launcher the install writes), because an instance started by another program may
        lack write permission and its page will say `只读`.
        """

        return service.status(brief=brief)

    return mcp
