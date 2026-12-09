"""`snapshot`'s optional `activate` flag (2026-12-09, `10.1089` report follow-up).

A tab the browser is not painting can serialize as the page frame only: the same URL was
complete in the reader's own tab (9.4 MB) and a 604 KB shell in the tab the read owned, and
neither waiting nor a forced reload changed that while the read's tab stayed in the background.
The kernel therefore asks for activation on a *re*-capture; the first capture never steals focus.
"""

from __future__ import annotations

from scholar_search.core.params import validate_params


def test_a_plain_capture_needs_no_extra_parameter() -> None:
    assert validate_params("snapshot", {}) is None
    assert validate_params("snapshot", {"tab": "work"}) is None


def test_activation_is_allowed_and_typed() -> None:
    assert validate_params("snapshot", {"tab": "work", "activate": True}) is None
    assert validate_params("snapshot", {"tab": "work", "activate": False}) is None
    # Anything but a boolean would silently mean "no activation", so it is refused.
    assert validate_params("snapshot", {"activate": "yes"}) == "policy.params"
    assert validate_params("snapshot", {"activate": 1}) == "policy.params"
