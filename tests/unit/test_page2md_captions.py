"""Figure captions must survive the conversion, visibly.

Reported 2026-12-04: "md 文件内部没有图注". The caption existed only as the alt text of
`![…](…)`, which most renderers never show, and pages that keep the caption outside a
`<figure>` (Wiley) produced nothing at all.
"""

from __future__ import annotations

from scholar_search import page2md

WILEY_LIKE = """
<html><body>
<p>Body paragraph long enough to survive the short-fragment filter, describing the work.</p>
<div class="figure" id="fig-0001">
  <img src="https://onlinelibrary.wiley.com/cms/asset/f1.png">
  <div class="figure__caption">Figure 1. Turn-on luminescence of silver clusters.</div>
</div>
<p>Another paragraph of the article body, also long enough to be kept by the converter.</p>
</body></html>
"""


def test_figure_block_emits_a_visible_caption_line() -> None:
    from lxml import html as LH

    doc = LH.fromstring(WILEY_LIKE)
    block = page2md._figure_block(doc.xpath("//div[@class='figure']")[0])

    assert "![Figure 1. Turn-on luminescence" in block
    assert "*Figure 1. Turn-on luminescence" in block


def test_image_captions_are_found_by_url_and_by_stem() -> None:
    captions = page2md._image_captions(WILEY_LIKE)

    assert captions["https://onlinelibrary.wiley.com/cms/asset/f1.png"].startswith("Figure 1.")
    assert captions["f1"].startswith("Figure 1.")


def test_generic_alt_text_is_replaced_and_caption_appended() -> None:
    markdown = "![figure](https://onlinelibrary.wiley.com/cms/asset/f1.png)"

    result = page2md._captionise_images(markdown, WILEY_LIKE)

    assert result.startswith("![Figure 1.")
    assert "\n\n*Figure 1." in result


def test_image_without_a_caption_is_left_alone() -> None:
    markdown = "![chart](https://example.org/logo.png)"

    result = page2md._captionise_images(
        markdown, "<html><body><img src='https://example.org/logo.png'></body></html>"
    )

    assert result == markdown


def test_caption_is_not_duplicated_when_already_present() -> None:
    caption = "Figure 1. Turn-on luminescence of silver clusters."
    markdown = f"![{caption}](https://onlinelibrary.wiley.com/cms/asset/f1.png)\n\n*{caption}*"

    result = page2md._captionise_images(markdown, WILEY_LIKE)

    assert result.count(f"*{caption}*") == 1
