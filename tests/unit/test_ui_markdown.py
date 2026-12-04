"""The in-page article reader: what `page2md` writes must come out readable, and safe."""

from __future__ import annotations

from scholar_search.ui.markdown import to_html


def test_headings_paragraphs_and_lists() -> None:
    markup = to_html("# Title\n\nBody text here.\n\n- one\n- two\n\n1. first\n2. second")
    assert "<h2>Title</h2>" in markup  # level +1: the page already has an h1
    assert "<p>Body text here.</p>" in markup
    assert "<ul><li>one</li><li>two</li></ul>"
    assert "<ol><li>first</li><li>second</li></ol>"


def test_chemistry_tags_survive_escaping() -> None:
    """`page2md` emits real inline HTML for superscripts; showing it as text is wrong."""

    markup = to_html("Ag<sup>18</sup> and <i>cis</i> & trans")
    assert "Ag<sup>18</sup>" in markup
    assert "<i>cis</i>" in markup
    assert "&amp; trans" in markup


def test_unbalanced_tag_does_not_swallow_the_paragraph() -> None:
    markup = to_html("Ag<sup>18 clusters without a closing tag")
    assert "&lt;sup&gt;" in markup
    assert "<sup>" not in markup


def test_untrusted_html_is_escaped() -> None:
    markup = to_html('<script>alert("x")</script> and <div onclick="x">y</div>')
    assert "<script>" not in markup
    assert "&lt;script&gt;" in markup


def test_code_fences_are_kept_verbatim() -> None:
    markup = to_html("```python\nx = '<b>'\n```")
    assert '<pre class="code"><code>' in markup
    assert "&lt;b&gt;" in markup


def test_tables_render() -> None:
    markup = to_html("| a | b |\n| --- | --- |\n| 1 | 2 |")
    assert "<th>a</th>" in markup
    assert "<td>1</td>" in markup


def test_images_and_links() -> None:
    markup = to_html("![fig](assets/f1.png) and [site](https://example.org)")
    assert 'src="assets/f1.png"' in markup
    assert 'href="https://example.org"' in markup
    assert "rel=" in markup
