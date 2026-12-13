"""Contract tests for the Web of Science channel.

These run offline against the desensitised fixture and are the first gate before
the channel may be loaded.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

import jsonschema
import pytest

from scholar_search.channels.webofscience.v2026_11 import parse_records, plan_search
from scholar_search.core.config import HARD
from scholar_search.core.contracts import VERBS, SearchQuery
from scholar_search.core.errors import ChannelError, ParseError
from scholar_search.core.policy import NETWORK_VERBS
from scholar_search.core.registry import ChannelRegistry

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "webofscience" / "records.ndjson"
SCHEMA = ROOT / "schemas" / "record.json"

CAPTURE = FIXTURE.read_text(encoding="utf-8")

#: The tests in this module describe the **capture** path — its cost in network actions and
#: the shape of its waits. That path only runs on the mirror: the global site never lets the
#: result payload through the page's `fetch`, so it is read through an export file instead
#: (`test_channel_webofscience_export.py`). Pinning the host here keeps these tests about
#: what they claim to be about, instead of silently testing whichever host is configured.
MIRROR_HOST = "https://webofscience.clarivate.cn/wos/woscc/advanced-search"


@pytest.fixture(autouse=True)
def _capture_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Select the paged path through the setting, the way a user does since ADR 0037."""

    monkeypatch.setattr(plan_search, "uses_export", lambda: False)
    assert not plan_search.uses_export()


def _channel():  # type: ignore[no-untyped-def]
    return ChannelRegistry().load("webofscience")


def _query(**kwargs):  # type: ignore[no-untyped-def]
    payload = {"text": "actuator", "channel": "webofscience"}
    payload.update(kwargs)
    return SearchQuery(**payload)


def test_channel_is_discoverable() -> None:
    spec = ChannelRegistry().select("webofscience")
    assert spec.manifest.channel == "webofscience"
    assert "search" in spec.manifest.capabilities


def test_manifest_domains_are_bare_hosts() -> None:
    for domain in _channel().manifest.domains:
        assert "/" not in domain and ":" not in domain and "*" not in domain


def test_plan_uses_only_declared_verbs() -> None:
    manifest = _channel().manifest
    plan = plan_search.build(_query())
    assert plan.actions, "plan must not be empty"
    for action in plan.actions:
        assert action.verb in VERBS
        assert action.verb in manifest.verbs


def test_plan_only_navigates_inside_declared_domains() -> None:
    manifest = _channel().manifest
    plan = plan_search.build(_query())
    # A reload carries no URL: it re-navigates to wherever the tab already is, so
    # there is nothing to check against the allowlist.
    urls = [a.params["url"] for a in plan.actions if a.verb == "goto" and "url" in a.params]
    assert urls, "plan must navigate somewhere"
    for url in urls:
        host = urlparse(url).hostname
        assert host is not None
        assert any(host == d or host.endswith("." + d) for d in manifest.domains)


def test_plan_reloads_the_result_page() -> None:
    """A reload is how the whole result set arrives; scrolling must not be needed."""

    plan = plan_search.build(_query())
    reloads = [a for a in plan.actions if a.verb == "goto" and a.params.get("reload") is True]
    assert reloads, "the plan must reload the result page"
    assert not [a for a in plan.actions if a.verb == "scroll"], "reloading replaces scrolling"


def test_plan_stays_within_kernel_budget() -> None:
    for query in (_query(), _query(page=2), _query(sort="date")):
        plan = plan_search.build(query)
        assert len(plan.actions) <= HARD.max_actions_per_plan
        assert sum(a.timeout_ms for a in plan.actions) <= HARD.max_plan_seconds * 1000


def test_worst_case_budget_holds_across_random_pacing() -> None:
    """Pauses are randomised, so the ceiling must hold for every draw, not on average."""

    for _ in range(25):
        plan = plan_search.build(_query(page=2))
        assert len(plan.actions) <= HARD.max_actions_per_plan
        assert sum(a.timeout_ms for a in plan.actions) <= HARD.max_plan_seconds * 1000


def test_three_pages_fit_and_a_fourth_is_refused() -> None:
    """The cap is a channel decision measured against the kernel's budget.

    Measured marginal cost per page turn is ~32 s, so three pages land near 155 s
    against a 200 s ceiling (ADR 0014). A fourth would still fit the clock but is
    refused on traffic grounds: it is a fourth re-submission of the same query, and
    the kernel's `max_pages_per_call` is 3.
    """

    for page in (1, 2, 3):
        plan = plan_search.build(_query(page=page))
        assert sum(a.timeout_ms for a in plan.actions) <= HARD.max_plan_seconds * 1000
        assert len(plan.actions) <= HARD.max_actions_per_plan

    with pytest.raises(ChannelError):
        plan_search.build(_query(page=4))


def test_pages_and_sort_may_share_one_call() -> None:
    """No refusal any more: the budget is a watchdog, not a feature gate (ADR 0038).

    What must hold is that such a plan still fits the ceiling and the action cap — the policy
    layer is the single place that decides.
    """

    plan = plan_search.build(_query(page=2, sort="date"))

    assert sum(a.timeout_ms for a in plan.actions) <= HARD.max_plan_seconds * 1000
    assert len(plan.actions) <= HARD.max_actions_per_plan


def test_plan_costs_four_network_actions() -> None:
    """goto, type, click and the reload that fetches the whole page."""

    plan = plan_search.build(_query())
    assert sum(1 for a in plan.actions if a.verb in NETWORK_VERBS) == 4


def test_type_clears_the_editor_first() -> None:
    typing = [a for a in plan_search.build(_query()).actions if a.verb == "type"]
    assert len(typing) == 1
    assert typing[0].params["clear"] is True


def test_capture_wait_only_waits_for_the_payload() -> None:
    waits = [a for a in plan_search.build(_query()).actions if a.verb == "wait_for"]
    ready = [a for a in waits if a.params.get("selector") == "#wensu-wos-capture[data-ready='1']"]
    hidden = [a for a in waits if a.params.get("state") == "hidden"]
    assert ready, "the plan must wait for the captured payload"
    assert not hidden, "a ready marker that is often already set cannot be waited out"


def test_result_ready_is_waited_for_by_presence_not_visibility() -> None:
    """6 hits fit one page, so the search must not depend on the pager being on screen.

    The pager sits at the foot of the results page. Waiting for it to be *visible* made a
    6-hit search (pager present but off-screen, and disabled because there is only one page)
    burn its whole 15 s deadline and then charge 3 units for a timeout (2026-12-06).
    """

    waits = [
        a
        for a in plan_search.build(_query()).actions
        if a.verb == "wait_for" and "next-page-button" in str(a.params.get("selector"))
    ]
    assert waits, "the plan must still wait for the result list to render"
    assert all(a.params.get("state") == "present" for a in waits), waits
    assert all("timeout_ms" in a.params for a in waits), "the wait must carry its own budget"


def test_one_hit_also_counts_as_a_rendered_result_list() -> None:
    """A single-hit search renders no pager at all — a DOI lookup timed out on a visible result.

    2026-12-13: `wos_fetch(query='DO=("…")')` returned exactly one record, the page showed it,
    and the plan still burned its deadline twice (3 units each) because `RESULT_READY` was the
    pager. The record element is present for any count ≥ 1, so the wait now accepts either.
    """

    from scholar_search.channels.webofscience.v2026_11 import selectors

    assert "app-record" in selectors.RESULT_READY, selectors.RESULT_READY
    waits = [
        a
        for a in plan_search.build(_query()).actions
        if a.verb == "wait_for" and a.params.get("selector") == selectors.RESULT_READY
    ]
    assert waits, "the plan must wait on the disjunction, not only on the pager"
    # The zero-hit/refusal alert must NOT satisfy this wait: that answer is diagnosed later.
    assert "search-error" not in selectors.RESULT_READY


def test_export_plan_waits_for_presence_too() -> None:
    """Same marker, same rule, on the export path (it has two such waits)."""

    from scholar_search.channels.webofscience.v2026_11 import plan_export

    waits = [
        a
        for a in plan_export.build_after_click(_query()).actions
        if a.verb == "wait_for" and "next-page-button" in str(a.params.get("selector"))
    ]
    assert waits, waits
    assert all(a.params.get("state") == "present" for a in waits), waits


def test_default_page_and_sort_add_no_clicks() -> None:
    clicks = [a for a in plan_search.build(_query()).actions if a.verb == "click"]
    assert len(clicks) == 1, "only the submit click should remain on the default path"


def test_page_turns_and_sort_each_add_clicks() -> None:
    turn = [a for a in plan_search.build(_query(page=2)).actions if a.verb == "click"]
    ordered = [a for a in plan_search.build(_query(sort="date")).actions if a.verb == "click"]
    assert len(turn) >= 2, "a page turn is one extra click"
    assert len(ordered) >= 3, "sorting opens the menu and picks an option"


def test_parse_reads_the_fixture() -> None:
    page = parse_records.parse(CAPTURE)
    assert len(page.records) == 4
    assert page.total == 50
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for record in page.records:
        jsonschema.validate(record.to_dict(), schema)


def test_primary_batch_is_ordered_first() -> None:
    """The fixture puts the runQuerySearch block last on purpose.

    The site sends the primary batch first, but a lazy batch can beat it. With no
    primary block in the fixture the ordering was a no-op that no test could catch;
    putting it last makes a broken ordering show up as a wrong first record.
    """

    page = parse_records.parse(CAPTURE)
    assert page.records[0].title == "Synthetic primary-batch record"


def test_parse_keeps_records_with_missing_fields() -> None:
    first = parse_records.parse(CAPTURE).records[1]
    assert first.keywords == [], "record 1 carried no keywords_plus block"
    assert first.title.startswith("Synthetic")
    assert first.channel == "webofscience"
    assert first.url is not None and "full-record" in first.url


def test_parse_flattens_abstract_markup() -> None:
    record = parse_records.parse(CAPTURE).records[2]
    assert record.abstract is not None
    assert "<p>" not in record.abstract


def test_page_is_none_when_the_stream_reports_none() -> None:
    """The stream carries no page number, and guessing one hides a failed turn.

    The kernel used to overwrite whatever the channel returned with the requested
    page number, so `page=2` came back as 2 even when the site had served page 1.
    """

    page = parse_records.parse(CAPTURE, query=SearchQuery(text="x", channel="webofscience", page=2))
    assert page.page is None


def test_impact_factor_is_returned_with_each_record() -> None:
    page = parse_records.parse(CAPTURE)
    factors = [record.impact_factor for record in page.records]
    # The primary record clones record 1 (5.0); record 4 carries no jcrKey.
    assert factors == [5.0, 5.0, 2.0, None]


def test_the_parser_does_not_apply_the_impact_factor_threshold() -> None:
    """The threshold is a view over a fetched page, not part of fetching it.

    Filtering during the parse stored the page already filtered, so a caller who
    held the page and changed only the threshold triggered a whole new search —
    measured at 24 s and 4 quota for a list they already had. The parser now returns
    everything it found, with each record's metric attached, and the caller's
    threshold is applied where every other view is applied.
    """

    page = parse_records.parse(
        CAPTURE,
        query=SearchQuery(text="x", channel="webofscience", min_impact_factor=3.0),
    )
    # Every record survives the parse, including the one in the 2.0 journal, the one
    # with no jcrKey at all, and the primary-batch clone of record 1.
    assert len(page.records) == 4
    metrics = {record.title: record.impact_factor for record in page.records}
    assert metrics["Synthetic example record 1"] == 5.0
    assert metrics["Synthetic example record 2"] == 2.0
    assert metrics["Synthetic example record 3"] is None
    assert metrics["Synthetic primary-batch record"] == 5.0


def test_an_impact_threshold_of_99_no_longer_empties_the_parse() -> None:
    """An impossible threshold is a filter question, not a capture question."""

    page = parse_records.parse(
        CAPTURE,
        query=SearchQuery(text="x", channel="webofscience", min_impact_factor=99.0),
    )
    assert page.records, "the parser must not decide what the caller's threshold means"


def test_zero_results_is_an_empty_page_not_an_error() -> None:
    capture = '{"id": 0, "key": "searchInfo", "payload": {"RecordsFound": 0}}'
    page = parse_records.parse(capture)
    assert page.records == ()
    assert page.total == 0


def test_parse_rejects_non_json() -> None:
    with pytest.raises(ParseError):
        parse_records.parse("not json at all")


def test_parse_rejects_empty_capture() -> None:
    with pytest.raises(ParseError):
        parse_records.parse("")
    with pytest.raises(ParseError):
        parse_records.parse('{"key": "searchInfo", "payload": {}}')
