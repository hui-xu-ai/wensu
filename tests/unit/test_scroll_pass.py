"""ADR 0032: a read may walk the page once so `loading="lazy"` figures are requested.

The verb is only useful if the places that keep their own copy of the vocabulary agree, and if
the extension is injected exactly where the kernel may go — and no further, because every site in
that list becomes a switch a reader has to grant by hand after an update.
"""

from __future__ import annotations

import json
from pathlib import Path

from scholar_search.adapters.bridge.policy import VERBS
from scholar_search.core.params import ALLOWED_KEYS, validate_params
from scholar_search.core.publishers import publisher_domains

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "extension" / "manifest.json"

# The sites where a measurement (62 captures, 2026-12-01) showed figures that were declared but
# never downloaded because they sit below the fold with `loading="lazy"`. Deliberately not all 26
# curated publishers: an update that adds `host_permissions` makes each one a manual switch.
LAZY_LOADERS = frozenset(
    {
        "onlinelibrary.wiley.com",
        "link.springer.com",
        "nature.com",
        "sciencedirect.com",
        "pubs.acs.org",
        "pubs.rsc.org",
        "mdpi.com",
        "pnas.org",
    }
)
SCRIPT_SITES = frozenset(f"https://*.{domain}/*" for domain in LAZY_LOADERS)


def _manifest() -> dict[str, object]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def test_the_verb_is_known_to_the_kernel_and_the_host() -> None:
    assert "scroll_pass" in ALLOWED_KEYS
    assert "scroll_pass" in VERBS


def test_it_takes_a_tab_and_a_budget_and_nothing_else() -> None:
    assert validate_params("scroll_pass", {}) is None
    assert validate_params("scroll_pass", {"tab": "work", "tab_id": 7, "budget_ms": 6000}) is None
    assert validate_params("scroll_pass", {"url": "https://example.com/article"}) is not None


def test_the_scroll_script_runs_exactly_on_the_measured_publishers() -> None:
    entries = [
        entry for entry in _manifest()["content_scripts"] if "content/scroll.js" in entry["js"]
    ]

    assert len(entries) == 1
    assert set(entries[0]["matches"]) == SCRIPT_SITES


def test_the_script_never_runs_where_the_kernel_may_not_go() -> None:
    curated = {f"https://*.{domain}/*" for domain in publisher_domains()}
    declared = {match for match in _manifest()["host_permissions"]}

    assert SCRIPT_SITES <= curated
    assert SCRIPT_SITES <= declared
