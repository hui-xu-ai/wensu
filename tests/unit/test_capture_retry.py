"""When a read keeps looking for the article body (2026-12-09 report, `10.1089`).

A publisher page that renders client-side paints its menu and footer first: 617 KB of shell at
+1 s, the 9.4 MB article at +3 s (measured with the browser's own `pageCapture`). The read used
to take exactly one extra look, and only when the shell carried no headings — a real shell has
them, so the article was never captured.

These tests pin the two decisions that fix it, without a browser:
- `_still_rendering` now asks "no body yet?", not "no headings?";
- `_capture_rank` makes "richer capture wins" a total order, so the loop keeps the article
  rather than whichever take happened to be last.
"""

from __future__ import annotations

import pytest

from scholar_search.core.service import _capture_rank, _still_rendering


def _probe(**overrides: object) -> dict[str, object]:
    probe: dict[str, object] = {
        "status": "no_html",
        "reason": "abstract_only",
        "sections": 0,
        "headings": 0,
        "prose_words": 0,
        "blocking_hits": 0,
    }
    probe.update(overrides)
    return probe


def test_a_shell_with_headings_is_still_treated_as_unfinished() -> None:
    """The exact shape that used to pass: an app shell, headings from its menu/footer."""

    assert _still_rendering(_probe(headings=14)) is True


def test_a_captured_article_is_never_looked_for_again() -> None:
    assert _still_rendering(_probe(status="ok", reason="", sections=12)) is False


@pytest.mark.parametrize(
    "probe",
    [
        _probe(reason="pdf_only"),
        _probe(blocking_hits=1),
        _probe(status="blocked", reason="challenge"),
        _probe(status="no_html", reason="doi_not_found"),
    ],
)
def test_a_page_that_will_not_grow_is_not_captured_twice(probe: dict[str, object]) -> None:
    """PDF-only, a blocking wall, a challenge, a bad DOI: waiting would change nothing."""

    assert _still_rendering(probe) is False


def test_the_richer_capture_wins() -> None:
    shell = _probe(headings=14)
    article = _probe(status="ok", reason="", sections=12, prose_words=9000)
    assert _capture_rank(article) > _capture_rank(shell)

    # Among two body-less takes, more sections — then more words — decides.
    assert _capture_rank(_probe(sections=2)) > _capture_rank(_probe(sections=1))
    assert _capture_rank(_probe(prose_words=200)) > _capture_rank(_probe(prose_words=20))
    # Missing counts are not a reason to prefer a capture.
    assert _capture_rank(_probe()) == (0, 0, 0)
