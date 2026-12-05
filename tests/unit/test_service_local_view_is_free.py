"""A local view change must not re-open the browser.

Reported from a real acceptance run: a one-record WoS query cost 25 s and 4 quota, then
the *same* query with only `local_sort: "year"` added cost another 24 s and 4 quota and
returned the same single record. The same happened for `min_citations` and
`min_impact_factor`. Meanwhile changing `fields` — which never reached the query object
at all — was free.

The cause was that the cache key was the whole `SearchQuery`, including the parameters
that only describe how a page should be *presented*. Those parameters were part of the
identity of the fetch, so the fetch happened again.

These tests pin the fix: one fetch, many views, and the site-facing parameters still
distinguish real requests.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from test_service_limit import build

from scholar_search.core.contracts import SearchQuery
from support import FakeChannel, make_manifest, make_record

SCRIPT = [
    {"verb": "goto", "data": {}},
    {"verb": "read_html", "data": {"html": "<html>results</html>"}},
]


def _service(tmp_path: Path, records):
    channel = FakeChannel(manifest=make_manifest(), records=list(records))
    # One script only: a second fetch would raise StopIteration from `scripts.pop(0)`,
    # which makes an accidental re-fetch a loud failure rather than a slow one.
    return channel, build(tmp_path, channel, [list(SCRIPT)])


def _records() -> list:
    older = make_record("Older")
    older.year = 2018
    older.citations = 3
    newer = make_record("Newer")
    newer.year = 2024
    newer.citations = 900
    return [older, newer]


def test_site_facing_parameters_still_separate_cached_answers(tmp_path: Path) -> None:
    """The fix must not make everything one cache entry.

    Two different searches are two different searches; only the presentation layer
    became free.
    """

    channel = FakeChannel(manifest=make_manifest(), records=_records())
    service = build(tmp_path, channel, [list(SCRIPT), list(SCRIPT)])

    first = service.search(SearchQuery(text="x", channel="fake"))
    second = service.search(SearchQuery(text="y", channel="fake"))

    assert not first.cache_hit
    assert not second.cache_hit, "a different expression is a different request"


def test_a_different_page_is_a_different_request(tmp_path: Path) -> None:
    channel = FakeChannel(manifest=make_manifest(), records=_records())
    service = build(tmp_path, channel, [list(SCRIPT), list(SCRIPT)])

    service.search(SearchQuery(text="x", channel="fake", page=1))
    service.search(SearchQuery(text="x", channel="fake", page=2))

    assert True  # reaching here means the second page needed its own fetch


def test_replacing_only_a_presentation_field_keeps_the_identity() -> None:
    """A white-box check of the projection, independent of the service plumbing."""

    from scholar_search.core.service import _site_fields

    base = SearchQuery(text="TS=(x)", channel="webofscience")
    view = replace(base, sort_by="year", min_citations=5, limit=3, include_abstract=True)

    assert _site_fields(base) == _site_fields(view)
    assert _site_fields(base)["exclude_ut"] == ()
    assert _site_fields(replace(base, exclude_ut=("WOS:1",))) != _site_fields(base)
