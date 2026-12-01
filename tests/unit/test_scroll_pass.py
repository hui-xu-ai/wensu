"""ADR 0032: a read may walk the page once so `loading="lazy"` figures are requested.

The verb is only useful if all three places that keep their own copy of the vocabulary agree,
and if the extension is actually injected where articles live.
"""

from __future__ import annotations

import json
from pathlib import Path

from scholar_search.adapters.bridge.policy import VERBS
from scholar_search.core.params import ALLOWED_KEYS, validate_params
from scholar_search.core.publishers import publisher_domains

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "extension" / "manifest.json"


def test_the_verb_is_known_to_the_kernel_and_the_host() -> None:
    assert "scroll_pass" in ALLOWED_KEYS
    assert "scroll_pass" in VERBS


def test_it_takes_a_tab_and_a_budget_and_nothing_else() -> None:
    assert validate_params("scroll_pass", {}) is None
    assert validate_params("scroll_pass", {"tab": "work", "tab_id": 7, "budget_ms": 6000}) is None
    assert validate_params("scroll_pass", {"url": "https://example.com/article"}) is not None


def test_the_extension_may_run_on_every_curated_publisher() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    expected = {f"https://*.{domain}/*" for domain in publisher_domains()}

    assert expected <= set(manifest["host_permissions"])


def test_the_scroll_script_is_injected_on_the_publishers_only() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    entries = [entry for entry in manifest["content_scripts"] if "content/scroll.js" in entry["js"]]

    assert len(entries) == 1
    assert set(entries[0]["matches"]) == {f"https://*.{domain}/*" for domain in publisher_domains()}
