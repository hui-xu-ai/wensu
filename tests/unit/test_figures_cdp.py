"""ADR 0032: figures come from CDP network bodies, and the answer says what it got.

The point of these tests is the contract around the bytes, not the browser: the flag has to be a
parameter of the verbs that already exist (`goto`, `snapshot`), the extension must actually hold
the permission that makes it possible, and a figure that cannot be read must be *named*, because
"not saved" and "the page has no figures" are different answers.
"""

from __future__ import annotations

import json
from pathlib import Path

from scholar_search.core.params import validate_params
from scholar_search.core.service import _figure_name, _figure_suffix, _figures_saved
from scholar_search.page2md import _adopt_figures, _count_fetched

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "extension" / "manifest.json"


def test_the_flag_is_a_parameter_of_the_existing_verbs() -> None:
    assert validate_params("goto", {"url": "https://example.org/a", "assets": True}) is None
    assert validate_params("snapshot", {"assets": True}) is None
    # No new verb: a typo must still be refused.
    assert validate_params("goto", {"figures": True}) is not None


def test_the_extension_holds_the_permission_the_reader_needs() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    assert "debugger" in manifest["permissions"]
    assert "pageCapture" in manifest["permissions"]


def test_links_move_out_of_the_body_and_into_a_numbered_index() -> None:
    from scholar_search.page2md import _strip_links

    body = (
        "See [the sensor paper](https://doi.org/10.1007/x) and "
        "[https://doi.org/10.1007/x](https://doi.org/10.1007/x?utm_source=cnki#frag).\n"
        "![Fig. 1](assets/fig-01.webp)\n"
        "Also <https://example.org/a>.\n"
    )

    stripped, links = _strip_links(body)

    # The link text survives, the URL does not; the same target keeps one number.
    assert stripped.startswith("See the sensor paper[^1] and [^1].")
    # An image pointing at a local file is not an external link and stays untouched.
    assert "![Fig. 1](assets/fig-01.webp)" in stripped
    assert "utm_source" not in stripped and "#frag" not in stripped
    assert len(links) == 2
    assert links[0] == {"n": "1", "text": "the sensor paper", "url": "https://doi.org/10.1007/x"}
    assert links[1]["url"] == "https://example.org/a"


def test_a_read_is_repeated_only_when_figures_had_no_response() -> None:
    cached = {"figures": {"saved": 2, "stats": {"no_response": 3, "kept": 2}}}
    complete = {"figures": {"saved": 5, "stats": {"no_response": 0, "kept": 5}}}
    no_figures = {"figures": None}

    assert _figures_saved(cached) == 2
    assert _figures_saved(complete) == 5
    assert _figures_saved(no_figures) == 0
    assert _figure_name("Figure 6Open in figure viewer", 5, "") == "fig-06"
    assert _figure_name("", 1, "https://x/sensors-26-01303-g002-550.jpg") == "fig-02"
    assert _figure_name("", 3, "https://x/photo.jpg") == "figure-03"


def test_a_figure_keeps_the_suffix_the_bytes_have() -> None:
    assert _figure_suffix("https://cdn.example/f1.png?x=1", "image/png") == ".png"
    assert _figure_suffix("https://cdn.example/f1", "image/jpeg") == ".jpg"
    assert _figure_suffix("https://cdn.example/f1", "image/unknown") == ".bin"
    # Springer serves `…_Fig1_HTML.png?as=webp`: the URL says png, the bytes are WebP, and the file
    # name has to describe the bytes.
    assert (
        _figure_suffix("https://cdn.example/11468_Fig1_HTML.png?as=webp", "image/webp") == ".webp"
    )


def _page(tmp_path: Path) -> Path:
    page = tmp_path / "pages" / "10.1000_x"
    (page / "assets").mkdir(parents=True)
    (page / "assets" / "figure-01.png").write_bytes(b"png-bytes")
    (page / "assets" / "index.json").write_text(
        json.dumps(
            [
                {
                    "n": 1,
                    "url": "https://cdn.example/lw685/springer-static/image/art%3A10.1000/s11468-024-02246-z/MediaObjects/11468_2024_2246_Fig1_HTML.png",
                    "file": "figure-01.png",
                    "mime": "image/png",
                    "bytes": 9,
                    "sha256": "0" * 64,
                }
            ]
        ),
        encoding="utf-8",
    )
    return page / "page.mhtml"


def test_a_fetched_figure_replaces_the_publishers_url(tmp_path: Path) -> None:
    source = _page(tmp_path)
    markdown = (
        "![Fig. 1](https://cdn.example/lw685/springer-static/image/art%3A10.1000/"
        "s11468-024-02246-z/MediaObjects/11468_2024_2246_Fig1_HTML.png)\n"
        "![Fig. 2](https://cdn.example/lw685/springer-static/image/art%3A10.1000/"
        "s11468-024-02246-z/MediaObjects/11468_2024_2246_Fig2_HTML.png)\n"
    )
    out = tmp_path / "md"

    adopted = _adopt_figures(markdown, source, out)

    assert "![Fig. 1](assets/figure-01.png)" in adopted
    # Fig. 2 was never fetched, so its link stays: silence here would be a lie.
    assert "![Fig. 2](https://cdn.example" in adopted
    assert (out / "assets" / "figure-01.png").read_bytes() == b"png-bytes"
    assert _count_fetched(source) == 1


def test_a_size_variant_still_adopts(tmp_path: Path) -> None:
    source = _page(tmp_path)
    markdown = (
        "![Fig. 1](https://cdn.example/lw685/springer-static/image/art%3A10.1000/"
        "s11468-024-02246-z/MediaObjects/11468_2024_2246_Fig1_HTML-550.webp)\n"
    )

    adopted = _adopt_figures(markdown, source, tmp_path / "md2")

    assert "assets/figure-01.png" in adopted
