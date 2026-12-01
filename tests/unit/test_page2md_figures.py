"""Figures a captured page carries but never showed up in `page.md`.

Two measured defects (S0-3, 2026-12-01): sites without `<figure>` (MDPI) produced no figure
block at all, and a part whose URL differs only by suffix (`…-g001-550.jpg` on the page,
`…-g001-550.webp` in the capture) was never matched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scholar_search import page2md

MDPI_FIGURE = """
<html><body>
  <section id="accordion-panel-0">
    <div class="html-fig-wrap" id="sensors-26-01303-f001">
      <div class="html-fig_img">
        <img src="https://mdpi-res.com/images/sensors-26-01303-g001-550.jpg?v=1">
      </div>
      <div class="html-caption">Figure 1. Steps involved in the preparation.</div>
    </div>
  </section>
</body></html>
"""


def test_a_captioned_container_is_a_figure() -> None:
    markdown = page2md._figure_markdown(MDPI_FIGURE)

    assert "![Figure 1. Steps involved in the preparation.]" in markdown
    assert "sensors-26-01303-g001-550.jpg" in markdown


def test_a_body_paragraph_mentioning_a_figure_is_not_one() -> None:
    html = """
    <html><body><section id="s1">
      <p>Figure 1 shows the layout.</p>
      <img src="https://cdn.example.com/decorative.png">
    </section></body></html>
    """

    assert page2md._figure_markdown(html) == ""


def test_the_same_figure_is_emitted_once_per_stem() -> None:
    html = """
    <html><body>
      <div class="html-fig-wrap"><img src="https://cdn/x-g001-550.jpg">
        <div class="html-caption">Figure 1. First copy.</div></div>
      <section id="FiguresandTables">
        <div class="html-fig-wrap"><img src="https://cdn/x-g001-550.jpg">
          <div class="html-caption">Figure 1. Second copy.</div></div>
      </section>
    </body></html>
    """

    assert page2md._figure_markdown(html).count("![") == 1


def test_a_part_is_found_by_stem_when_the_suffix_differs(tmp_path: Path) -> None:
    markdown = "![Figure 1](https://mdpi-res.com/x-g001-550.jpg?v=1)"
    parts = {"03/article_deploy/images/x-g001-550.jpg?v=1": (b"RIFF....WEBP", "abc123.webp")}

    rewritten, copied, missing = page2md._localise_images(
        markdown, tmp_path / "page.mhtml", tmp_path, parts
    )

    assert rewritten == "![Figure 1](assets/abc123.webp)"
    assert (copied, missing) == (1, 0)
    assert (tmp_path / "assets" / "abc123.webp").read_bytes() == b"RIFF....WEBP"


def test_a_size_variant_is_matched_when_the_original_was_not_downloaded(
    tmp_path: Path,
) -> None:
    markdown = "![Figure 1](https://mdpi-res.com/x-g001.png)"
    parts = {"images/x-g001-550.jpg?v=1": (b"WEBP", "def456.webp")}

    rewritten, copied, _missing = page2md._localise_images(
        markdown, tmp_path / "page.mhtml", tmp_path, parts
    )

    assert rewritten == "![Figure 1](assets/def456.webp)"
    assert copied == 1


def test_two_size_variants_of_one_original_are_left_remote(tmp_path: Path) -> None:
    markdown = "![Figure 1](https://mdpi-res.com/x-g001.png)"
    parts = {
        "a/x-g001-550.jpg": (b"one", "one.jpg"),
        "b/x-g001-lrg.jpg": (b"two", "two.jpg"),
    }

    rewritten, copied, _missing = page2md._localise_images(
        markdown, tmp_path / "page.mhtml", tmp_path, parts
    )

    assert rewritten == markdown
    assert copied == 0


def test_an_ambiguous_stem_is_left_as_a_remote_link(tmp_path: Path) -> None:
    markdown = "![table](https://cdn.example.com/table.png)"
    parts = {
        "a/table.png": (b"one", "one.png"),
        "b/table.png": (b"two", "two.png"),
    }

    rewritten, copied, _missing = page2md._localise_images(
        markdown, tmp_path / "page.mhtml", tmp_path, parts
    )

    assert rewritten == markdown
    assert copied == 0
    assert page2md._count_remote(rewritten) == 1


def test_a_captionless_remote_image_is_counted_not_silently_dropped(tmp_path: Path) -> None:
    markdown = "![fig](https://cdn.example.com/pen23634-fig-0001-m.png)"

    rewritten, copied, missing = page2md._localise_images(
        markdown, tmp_path / "page.mhtml", tmp_path, {}
    )

    assert rewritten == markdown
    assert (copied, missing) == (0, 0)
    assert page2md._count_remote(rewritten) == 1


@pytest.mark.parametrize(
    ("target", "expected"), [("https://cdn/x.jpg", 1), ("data:image/png;base64,AAAA", 0)]
)
def test_data_uris_are_never_counted_as_remote(tmp_path: Path, target: str, expected: int) -> None:
    rewritten, _copied, _missing = page2md._localise_images(
        f"![x]({target})", tmp_path / "page.mhtml", tmp_path, {}
    )

    assert page2md._count_remote(rewritten) == expected


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        ("sensors-26-01303-g001-550", (1, "figure")),
        ("1-s2.0-s1385894723029534-gr3", (3, "figure")),
        ("1-s2.0-s1385894723029534-ga1", (0, "")),
        ("pen23634-fig-0007-m", (7, "figure")),
        ("11468_2024_2246_fig5_html", (5, "figure")),
        ("m_ja6c13448_0011", (0, "")),
    ],
)
def test_the_file_name_number_is_read_and_a_graphical_abstract_is_not_one(
    stem: str, expected: tuple[int, str]
) -> None:
    assert page2md._file_figure_number(stem) == expected


def test_the_figure_list_is_ordered_by_number_not_by_page_position() -> None:
    html = """
    <html><body>
      <figure><img src="https://cdn/x-g003.png"><figcaption>Figure 3. Third.</figcaption></figure>
      <figure><img src="https://cdn/x-g001.png"><figcaption>Figure 1. First.</figcaption></figure>
    </body></html>
    """

    blocks = page2md._figure_markdown(html).split("\n\n")

    assert [block[2:11] for block in blocks] == ["Figure 1.", "Figure 3."]


def test_the_remote_images_are_named_by_figure_number() -> None:
    markdown = (
        "![Figure 5](https://cdn/x-g005-550.jpg)\n\n"
        "![image](https://cdn/pen23634-fig-0003-m.png)\n\n"
        "![logo](https://cdn/mdpi-logo.svg)\n"
    )

    assert page2md._remote_figure_numbers(markdown) == [3, 5]


def test_a_figure_inside_a_section_is_not_lost() -> None:
    # ACS and Wiley put figures inside `<section id=…>`; the section walk does not always place
    # them inline, so the fallback list must still see them (measured: 10 of 22 ACS figures).
    html = """
    <html><body><section id="s1"><h2>Results</h2>
      <figure><img src="https://cdn/x-g004.png">
        <figcaption>Figure 4. Inside a section.</figcaption></figure>
    </section></body></html>
    """

    assert page2md._figure_markdown(html).startswith("![Figure 4. Inside a section.]")


def test_a_formula_picture_is_not_a_figure() -> None:
    html = """
    <html><body>
      <figure><img src="https://cdn/pen23634-math-0001.gif">
        <span>urn:x-wiley:1:math-0001</span></figure>
      <figure><img src="https://cdn/x-g001.png">
        <figcaption>Figure 1. A real one.</figcaption></figure>
    </body></html>
    """

    markdown = page2md._figure_markdown(html)

    assert markdown == "![Figure 1. A real one.](https://cdn/x-g001.png)"


def test_the_figure_viewer_furniture_is_stripped_from_the_caption() -> None:
    html = """
    <html><body><figure>
      <img src="https://cdn/pen23634-fig-0001-m.png">
      <figcaption>Figure 1 Open in figure viewer PowerPoint A typical chemistry figure.</figcaption>
    </figure></body></html>
    """

    markdown = page2md._figure_markdown(html)

    assert "Open in figure viewer" not in markdown
    assert "Figure 1 A typical chemistry figure." in markdown


def test_the_file_name_supplies_the_number_when_no_caption_text_exists() -> None:
    html = '<html><body><figure><img src="https://cdn/x-g002-550.jpg"></figure></body></html>'

    assert page2md._figure_markdown(html) == "![Figure 2](https://cdn/x-g002-550.jpg)"


def test_a_label_outside_the_caption_is_put_back() -> None:
    # RSC prints "Fig. 1  View large  Download slide" inside the figure; the caption node itself
    # starts at the description.
    html = """
    <html><body><figure>
      <span>Fig. 2  View large  Download slide</span>
      <img src="https://cdn/x-g002.png">
      <figcaption class="caption fig-caption">The structure representation.</figcaption>
    </figure></body></html>
    """

    markdown = page2md._figure_markdown(html)

    assert markdown.startswith("![Fig. 2. The structure representation.]")


def test_the_file_name_labels_a_caption_that_has_no_number() -> None:
    # PNAS never prints the number in the caption, only in the file name.
    html = """
    <html><body><figure>
      <img src="https://cdn/pnas.1912719116fig06.jpeg">
      <figcaption>The library of M29 nanoclusters.</figcaption>
    </figure></body></html>
    """

    markdown = page2md._figure_markdown(html)

    assert markdown.startswith("![Figure 6. The library of M29 nanoclusters.]")
