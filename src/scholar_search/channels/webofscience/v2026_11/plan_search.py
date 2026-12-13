"""Build the Web of Science search plan.

One search costs exactly three network actions: ``goto``, ``type``, ``click``.
Everything the site would otherwise want clicks for — the year span, extra
conjunctions, re-running a previous search — is folded into the expression
itself (see :mod:`query`).

The payload is read from the capture node, not from the result DOM: the list
carries no abstracts, and fetching fifty detail pages to recover them would be
fifty requests instead of none.

Interaction discipline:

* every pause is a random range, never a fixed value — a constant cadence is
  the most obvious automation fingerprint there is;
* sorting is the only multi-click path left, and it is skipped entirely for the
  default ``relevance`` order;
* nothing here clicks a filter widget.
"""

from __future__ import annotations

import datetime as dt
import random

from ....core.contracts import Action, Plan, SearchQuery
from ....core.errors import ChannelError
from . import query as expression
from .selectors import (
    ADVANCED_SEARCH,
    CAPTURE,
    CAPTURE_READY,
    NEXT_PAGE,
    QUERY_INPUT,
    RESULT_READY,
    SORT,
    SORT_OPEN,
    SUBMIT,
)

# Hosts whose result list has to be read through an exported file instead of a captured
# response. Kept next to the plan rather than in `selectors` because it is a decision about
# *how to read the page*, not a CSS anchor.

# Browser timers are aligned to one-second buckets in a background tab, so a
# pause deadline has to cover the pause itself plus a reply margin — the same
# rule the CNKI channel learned the hard way.
SLEEP_REPLY_MARGIN_MS = 2_000
WAIT_REPLY_MARGIN_MS = 1_000

NAV_TIMEOUT_MS = 10_000
# 8 s 卡在实测边缘：镜像检索页常见 6–8 s 才渲染出输入框，超时就在这里误判失败
# （2026-12-05：stage wait.query-input 超时）。单动作上限是 15 s，取满即可。
# 内核给动作加了 1 s 余量（15 000 是单动作硬上限），所以这里取 14 000。
WAIT_TIMEOUT_MS = 14_000
INPUT_TIMEOUT_MS = 4_000
CLICK_TIMEOUT_MS = 2_200
READ_TIMEOUT_MS = 8_000

# How long to wait for the result list to render after the submit click.
#
# This is a **fallback deadline, not a decision**. The click itself gives up after
# 2.2 s because the extension races it against 2 s — that deadline exists so a
# click on a control that never replies cannot hang the plan. It must never be read
# as "the navigation finished, or did not happen": the site is a slow SPA and the
# navigation routinely outlives it. What actually decides is whether the result
# list exists, which is what this wait observes.
#
# 10 s: the audit trail shows about 9.5 s from the submit click to a rendered result
# list on a slow run, and two-page plans have to stay inside the kernel's 120 s budget.
RESULT_TIMEOUT_MS = 15_000

# Must exceed capture.js's standby budget (6 windows x 1.5 s = 9 s), otherwise a
# payload whose tail takes a while to parse is declared complete *after* this wait
# has already given up. Observed: 50 records captured, ready marker late, timeout.
#
# **13 s is the ceiling, not a preference.** `params.MAX_TIMEOUT_MS` caps one action at
# 15 s and the native host enforces the same bound, so adding the 1 s reply margin
# leaves 14 s — and a plan that declares 46 s is refused before it runs
# (`policy: timeout 46000ms is outside 0..15000`).
#
# That is the real reason a deliberately slow link cannot be served: the result page
# took minutes to render, and no single wait can span that. Waiting longer needs a
# kernel-level retry of the capture phase, not a bigger number here.
CAPTURE_WAIT_MS = 13_000

# A page turn reloads an application that is already warm, so it does not need the cold
# boot window. Giving it one anyway put a three-page plan at 260 s, past the kernel's
# 200 s budget; 12 s keeps three pages inside it.
CAPTURE_TURN_WAIT_MS = 12_000


def settle(ms: int) -> Action:
    """A pause with a deadline wide enough for a throttled tab to answer."""

    return Action("sleep", {"ms": ms}, timeout_ms=ms + SLEEP_REPLY_MARGIN_MS)


def jitter(low: int, high: int) -> int:
    return random.randint(low, high)


def capture_wait(*, timeout_ms: int | None = None) -> tuple[Action, ...]:
    """Wait for the captured payload to be complete.

    There is deliberately no "wait until ready disappears" phase: the first
    batch often lands during the pause after the click, so the marker is already
    set and that phase would do nothing but time out. The pause before this call
    is what gives a fresh request time to start.

    The window is per call because the two situations are not comparable. The first
    capture waits for a cold single-page application to boot, which on a slow link is
    the expensive part; a page turn reloads an application that is already warm. Giving
    both the same 45 s pushed a three-page plan to 260 s, past the kernel's budget, so
    the first capture gets the long window and page turns get a short one.
    """

    budget = CAPTURE_WAIT_MS if timeout_ms is None else timeout_ms
    return (
        Action(
            "wait_for",
            {"selector": CAPTURE_READY, "timeout_ms": budget},
            timeout_ms=budget + WAIT_REPLY_MARGIN_MS,
        ),
    )


def scroll_round() -> tuple[Action, ...]:
    """Walk down the list the way a reader would, then wait for the lazy batch.

    Two steps, not one teleport: the first scroll moves a random distance and the
    second finishes the page. A single `scrollTo(bottom)` produces identical
    positions on every run, which is exactly the kind of fingerprint automation
    detection looks for.

    No "wait until ready disappears" phase, unlike the older version: on the last
    round the list is already complete and no new request starts, so that phase
    would simply time out and kill the plan.
    """

    return (
        Action("scroll", {"by": jitter(700, 1_300)}, timeout_ms=CLICK_TIMEOUT_MS),
        settle(jitter(150, 300)),
        Action("scroll", {"to": "bottom"}, timeout_ms=CLICK_TIMEOUT_MS),
        settle(jitter(600, 900)),
        Action(
            "wait_for",
            {"selector": CAPTURE_READY, "timeout_ms": CAPTURE_WAIT_MS},
            timeout_ms=CAPTURE_WAIT_MS + WAIT_REPLY_MARGIN_MS,
        ),
    )


def sort_actions(order: str, *, capture: bool = True) -> tuple[Action, ...]:
    """Open the sort menu and pick a descending order, or nothing at all.

    `capture=False` is for the **export** host. There the result payload never passes
    through `window.fetch` (the site streams it), so `capture.js` never raises the ready
    marker and the wait can only time out — measured 2026-11-22 on `www.webofscience.com`:
    every `site_sort=date|citation` search died at step 7/19 after burning 5 quota, while
    the default `relevance` order worked because it takes no sort actions at all.
    """

    selector = SORT.get(order)
    if selector is None:
        return ()
    actions: tuple[Action, ...] = (
        Action("click", {"selector": SORT_OPEN}, timeout_ms=CLICK_TIMEOUT_MS),
        settle(jitter(700, 1_300)),
        Action("click", {"selector": selector}, timeout_ms=CLICK_TIMEOUT_MS),
        settle(jitter(250, 400)),
    )
    return (*actions, *capture_wait()) if capture else actions


def reload_and_wait(
    *, expect_navigation: bool = True, capture_timeout_ms: int | None = None
) -> tuple[Action, ...]:
    """Wait for the result list, then reload it and wait for the payload.

    Measured on the live site: a reload answers with all 50 records through three
    ``runQueryGetRecordsStream`` batches and never issues ``runQuerySearch`` at all.
    Scrolling for the same records costs four more actions and two more requests, so
    the plan reloads instead of walking down the list.

    **The wait is not decoration.** `goto` with `reload` navigates to the tab's
    *current* URL. The previous version reloaded immediately after the click, using
    whatever URL was current at that instant — and because the click had given up
    after 2.2 s while the site was still navigating, that URL was still
    `advanced-search`. The reload then refreshed the search form: a page load that
    accomplishes nothing, followed by waiting for a capture stream the query had
    already sent elsewhere. The audit trail showed exactly this.

    `expect_navigation` is False after a page turn: the result list is already on
    screen and only its contents change, so waiting for it to "appear" would burn the
    deadline for nothing — and two of those would push a two-page plan past the
    kernel's 120 s budget.
    """

    wait: tuple[Action, ...] = (
        (
            Action(
                "wait_for",
                {"selector": RESULT_READY, "state": "present", "timeout_ms": RESULT_TIMEOUT_MS},
                # The reply must be allowed to arrive *after* the selector's own budget, or a
                # wait that simply found nothing is reported as `bridge.timeout` — the honest
                # "the result list never appeared" never surfaces, and `_site_diagnosis` is
                # skipped because that path only runs for `wait.result-list` (LESSONS L02:
                # the client always waits longer than the server).
                timeout_ms=RESULT_TIMEOUT_MS + WAIT_REPLY_MARGIN_MS,
            ),
        )
        if expect_navigation
        else ()
    )
    return (
        *wait,
        Action("goto", {"reload": True}, timeout_ms=NAV_TIMEOUT_MS),
        settle(jitter(1_500, 2_500)),
        *capture_wait(timeout_ms=capture_timeout_ms),
    )


def pagination(page: int) -> tuple[Action, ...]:
    """One page turn per extra page, each followed by the reload that fills it."""

    actions: list[Action] = []
    for _ in range(max(0, page - 1)):
        actions.append(Action("click", {"selector": NEXT_PAGE}, timeout_ms=CLICK_TIMEOUT_MS))
        actions.append(settle(jitter(1_500, 2_500)))
        actions.extend(
            reload_and_wait(expect_navigation=False, capture_timeout_ms=CAPTURE_TURN_WAIT_MS)
        )
    return tuple(actions)


def build_until_click(query: SearchQuery, *, today: dt.date | None = None) -> Plan:
    """Everything up to and including the click that submits the search.

    Split from the rest so the caller can look at where the tab ended up before
    deciding whether a reload makes sense. A query that matches nothing does not
    navigate: the tab stays on `/wos/woscc/advanced-search`, and reloading there
    throws away the only evidence the site gives. See `build_after_click`.
    """

    if query.source_types:
        raise ChannelError(
            "source-type filters are not implemented for the webofscience channel yet; "
            "express them in the search expression instead (e.g. SO=(...) )"
        )

    text = expression.build(query, today=today)

    return Plan(
        channel="webofscience",
        purpose="search",
        actions=(
            Action("goto", {"url": ADVANCED_SEARCH}, timeout_ms=NAV_TIMEOUT_MS),
            settle(jitter(250, 400)),
            Action(
                "wait_for",
                {"selector": QUERY_INPUT, "timeout_ms": WAIT_TIMEOUT_MS},
                timeout_ms=WAIT_TIMEOUT_MS + WAIT_REPLY_MARGIN_MS,
            ),
            # `clear` is the default in actions.js, but stating it keeps the intent
            # explicit: the editor remembers the previous expression across visits.
            Action(
                "type",
                {"selector": QUERY_INPUT, "text": text, "clear": True},
                timeout_ms=INPUT_TIMEOUT_MS,
            ),
            settle(jitter(300, 500)),
            # A plain click. The site used to be given a `wait_until` hint here so it could
            # tell us when the query had started, but the transition it waits for
            # ("the submit button goes busy and comes back") does not happen on this site:
            # the click burned its whole 10 s budget while the result list was already up
            # (measured 2026-11-24). What the site actually answers is the result list, which
            # the tail plan waits for, and the kernel judges "did the query start" after
            # that (see `_search_locked`) instead of before it.
            Action("click", {"selector": SUBMIT}, timeout_ms=CLICK_TIMEOUT_MS),
            # Give the in-page route change a moment to land before the URL is read.
            settle(jitter(150, 300)),
        ),
    )


def _reject_too_many_pages(query: SearchQuery) -> None:
    """Refuse a page count the plan cannot fit inside the kernel's budget.

    One place, called by both builders. Having this check in two functions meant
    raising the limit in one of them left the other still refusing — which is exactly
    what happened when the ceiling moved from 120 s to 200 s.

    Three pages fit: measured marginal cost per turn is ~32 s, so 93 + 32 + 32 ≈ 157 s
    against a 200 s ceiling (ADR 0014). It stops at three because the kernel's
    `max_pages_per_call` is 3, and because a fourth turn would be a fourth
    re-submission of the same query — the traffic pattern the cadence rules exist to
    avoid.
    """

    if query.page > 3:
        raise ChannelError(
            "the webofscience channel supports at most 3 pages per call: each page "
            "re-submits the search and waits for the capture stream to refill (~32 s "
            "per turn). Narrow the query or change the year range instead of asking "
            "for a later page — there is no continuation interface, so repeating the "
            "same page number returns the same records."
        )


def uses_export() -> bool:
    """Whether this search reads the site through an export file (ADR 0037).

    The two paths are not interchangeable — the export path can carry hundreds of records but
    cannot sort, the capture path pages the result list and can sort — so which one runs is a
    user setting, not a caller parameter. A missing or unreadable settings file keeps the
    previous behaviour (export), because that is the default the GUI ships with.
    """

    try:
        from ....settings import load as load_settings

        return load_settings().settings.wos_mode != "capture"
    except OSError:
        return True


def build_after_click(query: SearchQuery) -> Plan:
    """Reload for the full result set, then read it.

    Safe only when the click actually navigated to `/summary/...`; on a search form
    a reload would discard the "no results" state the page is showing.
    """

    if uses_export():
        from . import plan_export

        if query.page > 1:
            raise ChannelError(
                "the export path reads one page per export; going deeper is what "
                "`exclude_ut` is for — it reruns the expression without the records you "
                "already have instead of paying for a page turn"
            )
        return plan_export.build_after_click(query)

    # Page turns and an explicit sort may share a call: the refusal that used to live here
    # cited a budget that is a watchdog, not a feature gate (ADR 0038). The policy layer still
    # refuses a plan whose worst-case sum exceeds the ceiling, which is the honest check.
    _reject_too_many_pages(query)

    actions: list[Action] = [
        # The click navigates in-page. A reload navigates to the *current* URL, so
        # the new route has to be in place first. The kernel caps a single sleep at
        # 3 s, hence two pauses rather than one long one.
        *reload_and_wait(),
        *sort_actions(query.sort),
        *pagination(query.page),
        Action(
            "read_text",
            {"selector": CAPTURE, "mode": "text"},
            timeout_ms=READ_TIMEOUT_MS,
        ),
    ]
    return Plan(channel="webofscience", purpose="search", actions=tuple(actions))


def build(query: SearchQuery, *, today: dt.date | None = None) -> Plan:
    """The whole search in one plan. Kept for callers that cannot split it."""

    # Page turns and an explicit sort may share a call: the refusal that used to live here
    # cited a budget that is a watchdog, not a feature gate (ADR 0038). The policy layer still
    # refuses a plan whose worst-case sum exceeds the ceiling, which is the honest check.
    # Kept in one place: `build_after_click` enforces the same cap, and two copies of
    # this check meant raising the limit in one spot left the other refusing.
    _reject_too_many_pages(query)
    if query.records_span is not None and not uses_export():
        raise ChannelError(
            "records_from/records_to read the site's export file, which only the global "
            "site needs; this host streams the results into the page, so use page/limit"
        )

    head = build_until_click(query, today=today)
    tail = build_after_click(query)
    return Plan(channel="webofscience", purpose="search", actions=head.actions + tail.actions)
