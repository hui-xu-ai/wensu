"""Read the result list by asking the site for a BibTeX export.

Used on `www.webofscience.com`, where the result payload never passes through the page's
`fetch`/`XMLHttpRequest` and so cannot be captured. The mirror still uses the capture path;
nothing here runs there.

The head of the plan — open the advanced search form, type the expression, submit — is
identical either way, so this module only supplies the tail. That keeps one place that
knows how a search is started.

Every selector below was observed on the live site; none was guessed. The chain is four
clicks because each step reveals the next: the export menu does not exist until the toolbar
button is clicked, and the dialog does not exist until a format is chosen.
"""

from __future__ import annotations

import datetime as dt

from ....core.contracts import Action, Plan, SearchQuery
from . import selectors
from .plan_search import (
    CLICK_TIMEOUT_MS,
    RESULT_TIMEOUT_MS,
    WAIT_TIMEOUT_MS,
    jitter,
    settle,
    sort_actions,
)

# The confirm click both submits and waits for the file, so its budget is the download
# budget. `MAX_TIMEOUT_MS` caps one action at 15 s; the extension reserves what is left
# after the click itself returns.
# A file of 500 records arrived inside 15 s (2026-11-22), which is why the range cap used to be
# 500. Clarivate carries 1000 records per export and that file needs longer, so the click that
# waits for it gets the download ceiling instead (ADR 0024). The wait ends when the file lands;
# this is a ceiling, not a pause.
# 这是「等下载」的上限，不是点击本身的超时（点击很快就返回）。站点在服务端生成导出文件，
# 500 条以上经常要一分多钟才落地；按 55 s 判失败会把还在下载的文件当成"没有文件"
# （2026-12-05 实测：500 条两次 ACTION_EXPORT_MISSING，100 条秒成）。官方上限约 2 分钟。
EXPORT_TIMEOUT_MS = 120_000


def _range_actions(query: SearchQuery) -> tuple[Action, ...]:
    """Ask for a record range instead of "everything on this page" (up to 1000 records).

    The dialog defaults to `fromWholePage` (页面上的所有记录), i.e. the fifty records the
    list happens to be showing. Picking 记录: reveals two number inputs that stay
    `disabled` until the radio is chosen, so the order below is not cosmetic.

    This is what makes `exclude_ut` unnecessary for reading past the first page: the site
    will hand over records 1–1000 in one export, and 1001–2000 in the next.
    """

    span = query.records_span
    if span is None:
        return ()
    start, end = span
    return (
        Action("click", {"selector": selectors.EXPORT_RANGE_RADIO}, timeout_ms=CLICK_TIMEOUT_MS),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_RANGE_FROM, "state": "visible"},
            timeout_ms=WAIT_TIMEOUT_MS,
        ),
        settle(jitter(60, 120)),
        Action("type", {"selector": selectors.EXPORT_RANGE_FROM, "text": str(start)}),
        Action("type", {"selector": selectors.EXPORT_RANGE_TO, "text": str(end)}),
        settle(jitter(60, 120)),
    )


def build_after_click(query: SearchQuery, *, today: dt.date | None = None) -> Plan:
    """Everything from "the result list is on screen" to "a .bib file exists"."""

    _ = today
    actions: list[Action] = [
        Action(
            "wait_for",
            {"selector": selectors.RESULT_READY, "state": "visible"},
            timeout_ms=RESULT_TIMEOUT_MS,
        ),
        # Sort before exporting: a human can sort the list and then export, so the scripted run
        # should too. `capture=False` keeps the sort clicks **without** the capture-ready wait —
        # that wait is what used to burn five units and die at step 7/19 on this host (the export
        # host never raises the marker). What replaces it is a wait on the result list itself,
        # which is where a re-sort actually shows up.
        *sort_actions(query.sort, capture=False),
        *(
            (
                Action(
                    "wait_for",
                    {"selector": selectors.RESULT_READY, "state": "visible"},
                    timeout_ms=RESULT_TIMEOUT_MS,
                ),
                settle(jitter(600, 1_000)),
            )
            if query.sort != "relevance"
            else ()
        ),
        Action("click", {"selector": selectors.EXPORT_TRIGGER}, timeout_ms=CLICK_TIMEOUT_MS),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_BIBTEX, "state": "visible"},
            timeout_ms=WAIT_TIMEOUT_MS,
        ),
        Action("click", {"selector": selectors.EXPORT_BIBTEX}, timeout_ms=CLICK_TIMEOUT_MS),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_CONTENT_COMBO, "state": "visible"},
            timeout_ms=WAIT_TIMEOUT_MS,
        ),
        settle(jitter(60, 120)),
        # The dialog opens on its least complete option, which carries neither DOI nor
        # abstract. Selecting 完整记录 is what makes the file usable at all.
        Action(
            "click",
            {"selector": selectors.EXPORT_CONTENT_COMBO},
            timeout_ms=CLICK_TIMEOUT_MS,
        ),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_CONTENT_FULL, "state": "visible"},
            timeout_ms=WAIT_TIMEOUT_MS,
        ),
        Action(
            "click",
            {"selector": selectors.EXPORT_CONTENT_FULL},
            timeout_ms=CLICK_TIMEOUT_MS,
        ),
        # 参考实现（WoS-BibTeX-Manager）在点区间单选后，先等 from/to 从 disabled 变成可用再填值，
        # 填完还要等站点校验通过才点导出。我们以前直接填、直接点，按钮一直灰着，于是一直等到超时。
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_RANGE_FROM, "state": "visible"},
            timeout_ms=WAIT_TIMEOUT_MS,
        ),
        settle(jitter(700, 1_100)),
        *_range_actions(query),
        Action(
            "wait_for",
            {"selector": selectors.EXPORT_CONFIRM, "state": "visible"},
            timeout_ms=WAIT_TIMEOUT_MS,
        ),
        settle(jitter(800, 1_300)),
        # `expect_download` is what turns the reply into a file path; without it the
        # extension reports only that the click happened. `timeout_ms` travels in the
        # params as well as on the action because the download wait is budgeted from the
        # params the extension can see — the action-level field never reaches it.
        Action(
            "click",
            {
                "selector": selectors.EXPORT_CONFIRM,
                "wait_until": "enabled",
                "expect_download": True,
                "timeout_ms": EXPORT_TIMEOUT_MS,
            },
            # 等下载：策略层对带 expect_download 的点击放宽到 max_download_ms（120 s），
            # 其余动作仍是 15 s，所以这里可以直接用导出预算。
            timeout_ms=EXPORT_TIMEOUT_MS,
        ),
    ]
    # Every action here drives controls on a page that is already open: the dialog answers
    # in milliseconds, so this plan takes the UI slot instead of the network floor
    # (ADR 0023). Measured 2026-11-24: the whole dialog flow is ~1-3 s by hand, while 900 ms
    # per action made it ~14 s.
    return Plan(channel="webofscience", purpose="search", actions=tuple(actions), pacing="ui")
