"""`scholar_search/page2md.py` 的单元测试。
夹具全部是**自造的极简 HTML**，不含任何出版商内容（AGENTS.md：fixture 必须脱敏）。
不依赖 trafilatura：`_extract_body` 内部才 import 它，测试里只调纯 lxml 的部分。

（2026-11-24）转换器从 `tools/page2md.py` 搬进包里，随 wheel 一起发货；`tools/page2md.py`
只剩一层薄壳，所以这里改成直接 import 包内模块。
"""

from __future__ import annotations

import email.mime.base
import email.mime.multipart
import email.mime.text
import json
import shutil
import sys
import types
from pathlib import Path

import pytest

from scholar_search import page2md

SECTION_HTML = """<!DOCTYPE html>
<html><head><title>Test paper</title></head><body>
<section id="s1"><h2>1. Introduction</h2>
  <div><p>Body text of the introduction with an inline formula
  <math><msup><mi>x</mi><mn>2</mn></msup><mo>=</mo><mi>y</mi></math> inside.</p></div>
</section>
<section id="s2"><h2>2. Results</h2>
  <div><math><mfrac><mn>1</mn><mn>2</mn></mfrac></math><span>(4)</span></div>
  <div><table>
    <thead><tr><th>k</th><th>value</th></tr></thead>
    <tbody><tr><td>1</td><td><math><mn>2</mn></math></td></tr>
           <tr><td>2</td><td><math><mn>3</mn></math></td></tr></tbody>
  </table></div>
  <figure id="f1"><img src="files/fig1.jpg" alt=""/>
    <div class="caption">Fig. 1. A caption.</div></figure>
</section>
</body></html>
"""

PLAIN_HTML = """<!DOCTYPE html>
<html><body><section id="s1"><h2>1. Text only</h2>
<div><p>Only words here, no formulas at all, long enough to be kept as a paragraph.</p></div>
</section></body></html>
"""


@pytest.fixture()
def sample_dir(tmp_path: Path) -> Path:
    assets = tmp_path / "files"
    assets.mkdir()
    (assets / "fig1.jpg").write_bytes(b"\xff\xd8\xff\xd9")  # 最小 JPEG 头尾
    page = tmp_path / "page.html"
    page.write_text(SECTION_HTML, encoding="utf-8")
    return page


@pytest.fixture(autouse=True)
def _no_pandoc(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认走自研转换器，保证测试与本机是否装 pandoc 无关。"""

    monkeypatch.setattr(page2md, "_prime_pandoc", lambda doc, limit=500: 0)
    monkeypatch.setattr(page2md, "_MATH_PANDOC", {})


def test_section_titles_sharing_a_container_are_not_reported_as_sections() -> None:
    """ACS hangs every section title off the *same* container (2026-11-26 report P1-5).

    Measured on `10.1021/jacs.6c13448`: fourteen entries, each returning the same 529 blocks.
    The de-duplicator then left the first holding the whole body and thirteen holding their
    unique leftover furniture — a table of contents that lies. One honest entry is the answer.
    """

    html = """<!DOCTYPE html><html><body><div class="body">
    <h2 class="section-title">Introduction</h2>
    <p>Ionic transport through the polymer matrix decides how a soft actuator bends under load.</p>
    <h3 class="section-title">Results</h3>
    <p>Spectroscopy of the copper alkynide cluster shows three emission bands at 620 nm.</p>
    </div></body></html>"""

    markdown, _chars, _counters, _sections, _backmatter = page2md._section_markdown(html)

    # One entry, not two copies of the whole article: the surviving one holds both paragraphs.
    assert markdown.count("## ") == 1, markdown[:400]
    assert "Ionic transport" in markdown and "Spectroscopy" in markdown, markdown[:400]
    assert markdown.count("Ionic transport") == 1, markdown[:400]


def test_a_long_document_in_one_section_says_the_split_failed(tmp_path: Path) -> None:
    """A thousand-token "Introduction" holding the whole paper is not a reading plan."""

    # Distinct words per paragraph: near-identical blocks are de-duplicated, which is a different
    # mechanism and would hide the section split from this test.
    paragraphs = "".join(
        f"<p>{' '.join(f'term{index}x{slot}' for slot in range(30))} ends here.</p>"
        for index in range(120)
    )
    html = (
        '<!DOCTYPE html><html><body><div class="body">'
        '<h2 class="section-title">Introduction</h2>' + paragraphs + "</div></body></html>"
    )
    page = tmp_path / "one-section.html"
    page.write_text(html, encoding="utf-8")

    meta = page2md.convert(page, tmp_path / "out")

    assert int(meta["sections_total"]) <= 2, meta["sections_total"]
    assert any("章节不足" in warning for warning in meta["warnings"]), meta["warnings"]


def test_a_local_image_outside_the_document_directory_is_refused(
    sample_dir: Path, tmp_path: Path
) -> None:
    """A page must not be able to copy arbitrary local files into `assets/` (audit F01).

    The reference used to be resolved and read wherever it pointed, so a synthetic HTML could
    pull any file the process can read. The check happens before any read.
    """

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    out = tmp_path / "out"
    markdown = (
        f"![escape](../secret.txt)\n\n![absolute]({secret.as_posix()})\n\n"
        "![unc](//server/share/evil.png)\n"
    )

    localised, copied, missing = page2md._localise_images(markdown, sample_dir, out)

    assert copied == 0
    assert missing == 3
    assert not (out / "assets").exists() or not any((out / "assets").iterdir())
    assert "TOP-SECRET-CONTENT" not in localised


def test_an_mhtml_resource_name_cannot_escape_the_assets_directory(tmp_path: Path) -> None:
    """The name came from `Content-Location`, split on `/` only (audit F02).

    On Windows a location carrying a backslash became a path component, and the write landed
    outside `assets/`. Names are content hashes now.
    """

    payload = b"\x89PNG\r\n\x1a\nfake"
    location = "..\\..\\evil.png"
    parts = {location: (payload, page2md._asset_name(payload, location))}
    out = tmp_path / "out"

    localised, copied, missing = page2md._localise_images(
        f"![evil]({location})", tmp_path / "doc", out, parts
    )

    assert (copied, missing) == (1, 0), (localised, copied, missing)
    written = sorted(path.name for path in (out / "assets").iterdir())
    assert len(written) == 1 and written[0].endswith(".png"), written
    assert "\\" not in written[0] and "/" not in written[0]
    assert not (tmp_path / "evil.png").exists(), "nothing may be created outside assets/"


def test_asset_names_are_content_addressed_and_never_a_path() -> None:
    """Two different resources cannot silently share a name, and no name carries a separator."""

    import hashlib

    for location in ("..\\..\\evil.png", "../../evil.png", "a/b/c.JPG?x=1", "C:/x.png", ""):
        name = page2md._asset_name(b"payload", location)
        assert name.startswith(hashlib.sha256(b"payload").hexdigest()[:16]), name
        assert not set(name) & set("/\\:"), name
    assert page2md._asset_name(b"one", "a/x.png") != page2md._asset_name(b"two", "a/x.png")


def test_mathml_to_latex_handles_fraction_and_superscript() -> None:
    from lxml import html as LH

    doc = LH.fromstring(SECTION_HTML)
    formulas = doc.xpath("//math")
    latexes = [page2md._latex_from_math_element(node) for node in formulas]
    assert latexes[0] == "{x}^{2}=y"
    assert latexes[1] == r"\frac{1}{2}"


def test_sections_keep_headings_and_inline_math() -> None:
    markdown, _chars, counters, _sections, _backmatter = page2md._section_markdown(SECTION_HTML)

    assert "## 1. Introduction" in markdown
    assert "## 2. Results" in markdown
    assert "${x}^{2}=y$" in markdown
    assert counters["math_total"] >= 3


def test_block_equation_becomes_display_math() -> None:
    markdown, _chars, _counters, _sections, _backmatter = page2md._section_markdown(SECTION_HTML)

    assert r"$$\frac{1}{2}$$" in markdown
    assert "(4)" in markdown


def test_table_becomes_pipe_table_with_math_cells() -> None:
    markdown, _chars, counters, _sections, _backmatter = page2md._section_markdown(SECTION_HTML)

    assert counters["tables_rendered"] == 1
    assert "| k | value |" in markdown
    assert "| 1 | $2$ |" in markdown


ORPHAN_TABLE_HTML = """<!DOCTYPE html>
<html><body>
<div class="html-table_show"><table>
  <thead><tr><th>k</th><th>value</th></tr></thead>
  <tbody><tr><td>1</td><td>2</td></tr>
         <tr><td>2</td><td>3</td></tr></tbody>
</table></div>
</body></html>
"""


def test_table_outside_any_section_is_adopted() -> None:
    """有表、但没有 `<section>` 容器的页型（Liebert / T&F 那一类）。

    `_adopt_orphan_tables` 把模块级 `_OWN_COUNTERS` 交给内联渲染器，而里面的
    `tables_rendered` / `math_total` 只有某个 section 渲染过才会存在，于是
    `counters["tables_rendered"] += 1` 抛 KeyError，被 `_extract_body` 吞成
    `meta["sections_error"]`——实测两篇 10.1089 的 9/16 张表整批消失
    （`10.1089/soro.2019.0115`、`10.1089/soro.2018.0136`）。
    """

    markdown, _chars, counters, sections, _backmatter = page2md._section_markdown(ORPHAN_TABLE_HTML)

    assert counters["tables_rendered"] == 1
    # 表头也算一行（与 `_adopt_orphan_tables` 里的 len(rows) 同口径）：header + 2 行数据。
    assert counters["table_rows"] == 3
    assert "| k | value |" in markdown
    assert "| 1 | 2 |" in markdown
    assert sections and sections[0][0] == "Tables"


def test_sections_error_surfaces_as_warning() -> None:
    """分节抽取失败不能只躺在 meta.json 里：`warnings` 是调用方唯一会读的地方。"""

    warnings = page2md._warnings({"sections_error": "KeyError: 'tables_rendered'"})

    assert any("分节抽取失败" in warning for warning in warnings)


HEADING_ONLY_HTML = """<!DOCTYPE html>
<html><body>
<h2>Introduction</h2>
<p>The transport resistance of a porous catalyst bed limits separation and reaction.</p>
<h2>Materials and Methods</h2>
<p>Topology optimization redistributes the porosity field to improve radial transport.</p>
<h3>Protocol</h3>
<p>Samples were prepared at three strain rates and each one was tested twice.</p>
<h2>Results</h2>
<p>The optimized bed raised the effective diffusivity by a factor of two.</p>
</body></html>
"""


def test_headings_become_sections_when_the_page_has_no_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有 `<h2>`、没有 `<section>` 的页型（Liebert 走 sage 代理、Taylor & Francis）。

    没装 trafilatura 时正文由 `_paragraph_fallback` 兜住，分节顺带就有了；装了 trafilatura
    （真实安装态的默认）正文来自它，容器遍历仍是 0–1 节 ⇒ `sections/`、`index.json`、
    按节阅读全部落空，而正文里标题排得好好的（实测 10.1089 两篇、10.1080 一篇，2026-12-10）。
    """

    body_markdown = "\n\n".join(
        [
            "## Introduction",
            INTRO,
            "## Materials and Methods",
            METHOD,
            "### Protocol",
            "Samples were prepared at three strain rates and each one was tested twice.",
            "## Results",
            "The optimized bed raised the effective diffusivity by a factor of two.",
        ]
    )
    stub = types.SimpleNamespace(
        extract_metadata=lambda html: types.SimpleNamespace(
            title="Test paper", author=None, date=None, sitename="Test site", url=""
        ),
        extract=lambda html, **kwargs: body_markdown,
    )
    monkeypatch.setitem(sys.modules, "trafilatura", stub)

    _body, info = page2md._extract_body(HEADING_ONLY_HTML)

    assert info["sections_source"] == "headings"
    assert [title for title, _level, _blocks in info["sections_found"]] == [
        "Introduction",
        "Materials and Methods",
        "Protocol",
        "Results",
    ]


def test_an_interrupted_conversion_says_in_progress_in_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """中断的转换不能留下一个"看起来完整"的目录。

    转换分几次落盘（page.md → sections/ → index.json → brief → meta.json）：实测 44 次里有 1 次
    只剩 page.md 与 sections/、没有 meta.json，也没有任何告警（2026-12-10 核查）。现在先把
    `status: in_progress` 写进 meta.json，正常结束再覆盖成 ok。
    """

    source = tmp_path / "page.html"
    source.write_text(PLAIN_HTML, encoding="utf-8")
    out = tmp_path / "out"

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("interrupted")

    monkeypatch.setattr(page2md, "_write_brief", explode)
    with pytest.raises(RuntimeError):
        page2md.convert(source, out)

    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "in_progress"


def test_a_finished_conversion_marks_meta_ok(tmp_path: Path) -> None:
    source = tmp_path / "page.html"
    source.write_text(PLAIN_HTML, encoding="utf-8")

    meta = page2md.convert(source, tmp_path / "out")

    assert meta["status"] == "ok"


def test_thin_sections_are_judged_against_the_body() -> None:
    """阈值本身也要锁住：两节但只占正文 1/10 也算法薄。"""

    two = [("A", 2, ["one two three"]), ("B", 2, ["four five six"])]
    one = [("A", 2, ["one two three"])]

    assert page2md._sections_are_thin([], "word " * 100)
    assert page2md._sections_are_thin(one, "word " * 100)
    assert page2md._sections_are_thin(two, "word " * 100)
    assert not page2md._sections_are_thin(two, " ".join(["word"] * 20))


def test_figure_is_placed_inline_and_copied(sample_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    markdown, _chars, _counters, _sections, _backmatter = page2md._section_markdown(
        sample_dir.read_text(encoding="utf-8")
    )
    localised, copied, missing = page2md._localise_images(markdown, sample_dir, out)

    assert "![Fig. 1. A caption.](files/fig1.jpg)" in markdown  # 就地出现在小节里
    # Content-addressed: the name says what the bytes are, not what the page called them.
    written = list((out / "assets").iterdir())
    assert len(written) == 1, [path.name for path in written]
    assert written[0].read_bytes() == (sample_dir.parent / "files" / "fig1.jpg").read_bytes()
    assert (copied, missing) == (1, 0)
    assert f"assets/{written[0].name}" in localised


def test_warning_when_page_has_no_math() -> None:
    _markdown, _chars, counters, _sections, _backmatter = page2md._section_markdown(PLAIN_HTML)
    meta = {"math_total": counters.get("math_total", 0), "math_pandoc": 0}

    warnings = page2md._warnings(meta)
    assert any("公式可能是图片" in warning for warning in warnings)


def test_warning_when_pandoc_unavailable() -> None:
    warnings = page2md._warnings({"math_total": 5, "math_pandoc": 0})

    assert any("自研转换器" in warning for warning in warnings)


def test_remote_images_without_a_local_copy_are_counted(tmp_path: Path) -> None:
    """远程图 + MHTML 里没有副本 = 本地没有这张图，必须计数并告警。

    实测一篇（`10.1016/j.mser.2020.100596`）72 张图全是远程链接、`images_missing: 0`、
    `warnings` 为空（2026-12-10 核查）：图片静默缺失时下游无从知道。
    """

    page = (
        '<html><body><article><section id="s1"><h2>1. Introduction</h2>'
        "<p>A body paragraph long enough to be kept as part of the article text.</p>"
        '<figure><img src="https://cdn.example.org/fig1.png" alt="Fig. 1"/></figure>'
        "</section></article></body></html>"
    )
    outer = email.mime.multipart.MIMEMultipart("related")
    outer.attach(email.mime.text.MIMEText(page, "html", "utf-8"))
    source = tmp_path / "page.mhtml"
    source.write_bytes(outer.as_bytes())

    meta = page2md.convert(source, tmp_path / "out")

    assert meta["images_missing"] >= 1
    assert any("图片" in warning for warning in meta["warnings"])


def test_mhtml_input_is_unpacked(tmp_path: Path) -> None:
    html_part = email.mime.text.MIMEText(SECTION_HTML, "html", "utf-8")
    outer = email.mime.multipart.MIMEMultipart("related")
    outer.attach(html_part)
    path = tmp_path / "page.mhtml"
    path.write_bytes(outer.as_bytes())

    html, form = page2md._read_html(path)

    assert form == "mhtml"
    assert "1. Introduction" in html


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc 未安装")
def test_pandoc_path_converts_math(monkeypatch: pytest.MonkeyPatch) -> None:
    from lxml import html as LH

    monkeypatch.undo()  # 恢复真实 _prime_pandoc
    doc = LH.fromstring(SECTION_HTML)
    hits = page2md._prime_pandoc(doc)

    assert hits >= 1
    latex = page2md._latex_from_math_element(doc.xpath("//math")[1])
    assert "frac" in latex or "1" in latex


def test_extract_body_works_without_trafilatura(monkeypatch: pytest.MonkeyPatch) -> None:
    """trafilatura 是可选的：少了它只该少一路来源，不该让整篇文章读不了（E2）。"""

    monkeypatch.setitem(sys.modules, "trafilatura", None)  # `import trafilatura` → ImportError

    body, info = page2md._extract_body(SECTION_HTML)

    assert body and "1. Introduction" in body
    assert info["trafilatura_missing"] is True
    assert info["engine"] == "sections"


def test_convert_writes_page_and_meta(
    sample_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 跳过 trafilatura：让它返回空，只用章节聚合
    monkeypatch.setattr(
        page2md, "_extract_body", lambda html: ("## 1. Introduction\n\nbody", {"title": "T"})
    )
    out = tmp_path / "out"

    meta = page2md.convert(sample_dir, out)

    assert (out / "page.md").is_file()
    assert (
        json.loads((out / "meta.json").read_text(encoding="utf-8"))["tool"] == page2md.TOOL_VERSION
    )
    assert meta["form"] == "html"
    # The capture is not copied next to the Markdown: one article keeps one capture, and
    # converting in place (`pages/<slug>` → `pages/<slug>/md`) used to double it on disk.
    assert not (out / "page.html").is_file()


def test_convert_copies_the_capture_when_the_source_lives_elsewhere(
    sample_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        page2md, "_extract_body", lambda html: ("## 1. Introduction\n\nbody", {"title": "T"})
    )
    capture = tmp_path / "capture"
    capture.mkdir()
    elsewhere = capture / "page.html"
    shutil.copy2(sample_dir, elsewhere)
    out = tmp_path / "out"

    page2md.convert(elsewhere, out)

    assert (out / "page.html").is_file()


INTRO = "The transport resistance of a porous catalyst bed limits separation and reaction."
METHOD = "Topology optimization redistributes the porosity field to improve radial transport."
TEASER = "A publisher-only teaser sentence that the section walk never reaches sits here."


def test_cut_tail_stops_where_the_extractor_starts_replaying() -> None:
    """B：尾部不是靠字面标记认的，而是靠"开始重放已出现过的段落"认的。

    真实 Byline：ScienceDirect 正文后跟一段重复的引言/图注/小节标题，再跟声明与相关文章卡片。
    那段重复没有任何 `Recommended articles` 标题，所以旧的标记匹配全部漏网（第 4 轮实测 37%）。
    """

    markdown = "\n\n".join(
        [
            "## 1. Introduction",
            INTRO,
            "## 2. Methods",
            METHOD,
            TEASER,
            INTRO,  # 重放开始
            METHOD,
            "Fig. 3. Validation of the model with experimental results.",
            "A paragraph that belongs to another paper's abstract entirely.",
        ]
    )

    cut = page2md._cut_tail(markdown)

    assert TEASER in cut  # 重放之前的独有内容要留（出版社页才有）
    assert cut.count(INTRO) == 1
    assert "Fig. 3." not in cut
    assert "another paper" not in cut


def test_cut_tail_keeps_a_one_off_repeat() -> None:
    """窗口规则：单块重复不算重放，否则正常论文里引一句前文就会把后半篇砍掉。"""

    markdown = "\n\n".join([INTRO, METHOD, INTRO, TEASER, "A closing remark that is unique."])

    cut = page2md._cut_tail(markdown)

    assert "A closing remark that is unique." in cut
    assert cut.count(INTRO) == 2


def test_cut_tail_does_not_read_caption_and_heading_duplicates_as_a_replay() -> None:
    """重放的证据只能是**正文段落**。

    Wiley 页面把同一张图的图注印三遍（行内粗体、`![…]` 图块、斜体），小节标题也会先在
    目录/导语里出现一次；旧规则把"图注重复 + 标题重复"算成两处重放，于是在节边界处截断，
    真实文章 `10.1002/adfm.202003491` 因此丢掉 3.1/3.4/4.1/5/5.1（27% 的节文本），
    `10.1002/adma.202002211` 连结论一起丢（2026-12-10 核查）。
    """

    heading = "### 3.1 Geometric Microengineering Designs for Resistive Pressure Sensors"
    caption = (
        "*Figure 7 Microengineering the active layer in resistive pressure sensors. A When "
        "compressing a micropatterned structure, the contact area increases."
    )
    image = "![Figure 7 Microengineering the active layer.](files/fig7.png)"
    markdown = "\n\n".join(
        [
            "## 3 Resistive Pressure Sensors",
            INTRO,
            heading,
            METHOD,
            caption,
            image,
            caption,
            heading,
            "A body paragraph that appears once, deep inside section 3.1, and must survive.",
            "## 6 Conclusions",
            "The closing argument that the truncation used to delete.",
        ]
    )

    cut = page2md._cut_tail(markdown)

    assert "must survive" in cut
    assert "closing argument" in cut


def test_cut_tail_drops_declarations_and_recommendation_cards() -> None:
    markdown = "\n\n".join(
        [
            INTRO,
            "The authors declare that they have no known competing financial interests.",
            "United Nations, Department of Economic and Social Affairs, Population Division.",
        ]
    )

    cut = page2md._cut_tail(markdown)

    assert INTRO in cut
    assert "declare" not in cut
    assert "Population Division" not in cut


def test_numbers_capture_bare_decimals_degrees_and_scientific_notation() -> None:
    """第 5 轮丢掉 Q2/Q4/Q8 的原因：只收"带单位的数"，`0.70`/`58.86°`/`1 × 10-3` 全不可见。"""

    paragraphs = [
        "The maximum porosity is 0.70 and the angle between the block and the axis is 58.86°.",
        "The sensitivity of the objective is only about 1 × 10-3 on average.",
        "Section 2.2.2 describes the model settings.",
    ]

    values = [fact["value"] for fact in page2md._numbers(paragraphs)]

    assert "0.70" in values
    assert "58.86°" in values
    assert "1 × 10-3" in values
    assert not any(value.startswith("2.2") for value in values)  # 节号不是事实


def test_number_ignores_a_subscripted_formula() -> None:
    """`H2 molar fraction` 里没有 "2 mol" 这个事实——左侧必须是词边界。"""

    facts = page2md._numbers(["Fig. 8. Distribution of porosity and H2 molar fraction."])

    assert facts == []


def test_numbers_carry_the_sentence_they_came_from() -> None:
    """A：裸值 `"19.4%"` 谁也用不上；值 + 所在原句，读者才能把它绑到论断上。"""

    paragraphs = [
        "In the optimized case the methane conversion is relatively improved by 19.4% at 0.6.",
        "Unrelated closing text without any figure of merit in it at all.",
    ]

    facts = page2md._numbers(paragraphs)

    assert facts and facts[0]["value"] == "19.4%"
    assert "19.4%" in facts[0]["ctx"]
    assert "relatively improved" in facts[0]["ctx"]  # 值 + 谓词，够绑到论断上


def test_gist_does_not_split_a_decimal() -> None:
    """gist 曾按小数点分句："…is 0.5, which…" 被切成 "…is 0." + "5, which…"。"""

    paragraphs = [
        "The original porosity is 0.5, which is also a lower bound on the average porosity.",
        "Nothing numeric follows in this second sentence at all.",
    ]

    gist = page2md._gist(paragraphs)

    assert gist.startswith("The original porosity is 0.5, which")  # 没被切成两句
    assert " 5," not in gist


def test_key_sentences_are_capped_on_a_word_boundary() -> None:
    paragraphs = ["A sentence " + "word " * 80 + "ends here."]

    sentences = page2md._key_sentences(paragraphs, limit=1, chars=60)

    assert len(sentences) == 1
    assert len(sentences[0]) <= 63
    assert sentences[0].endswith("…")


def test_number_inside_a_table_takes_the_table_caption() -> None:
    paragraphs = [
        "Table 2. Geometric parameters of the optimized distribution.",
        "| period | high | low |\n| --- | --- | --- |\n| 17.94 mm | 11.01 mm | 6.93 mm |",
    ]

    facts = page2md._numbers(paragraphs)
    by_value = {fact["value"]: fact["ctx"] for fact in facts}

    assert "Table 2" in by_value.get("17.94 mm", "")


def test_two_local_images_with_the_same_name_do_not_collide(tmp_path: Path) -> None:
    """Two `figure.png` in different subdirectories used to become one file (retest F10)."""

    first = tmp_path / "doc" / "a"
    second = tmp_path / "doc" / "b"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "figure.png").write_bytes(b"figure-from-a")
    (second / "figure.png").write_bytes(b"figure-from-b")
    out = tmp_path / "out"
    markdown = "![a](a/figure.png)\n\n![b](b/figure.png)"

    _localised, copied, missing = page2md._localise_images(
        markdown, tmp_path / "doc" / "p.html", out
    )

    assert (copied, missing) == (2, 0)
    written = list((out / "assets").iterdir())
    assert len(written) == 2, [path.name for path in written]
    assert {path.read_bytes() for path in written} == {b"figure-from-a", b"figure-from-b"}


def test_a_second_conversion_does_not_keep_a_stale_image(tmp_path: Path) -> None:
    """Re-converting into the same output used to keep the first run's bytes (audit F10)."""

    source_dir = tmp_path / "doc"
    (source_dir / "files").mkdir(parents=True)
    figure = source_dir / "files" / "fig1.jpg"
    figure.write_bytes(b"first bytes")
    out = tmp_path / "out"
    markdown = "![Fig. 1. A caption.](files/fig1.jpg)"

    page2md._localise_images(markdown, source_dir / "page.html", out)
    figure.write_bytes(b"\xff\xd8\xff\xe0different bytes")
    page2md._localise_images(markdown, source_dir / "page.html", out)

    written = list((out / "assets").iterdir())
    assert len(written) == 2, [path.name for path in written]  # 内容变了 ⇒ 新名字，旧的不复用
    assert {path.read_bytes() for path in written} == {
        b"first bytes",
        b"\xff\xd8\xff\xe0different bytes",
    }


def test_two_inline_resources_with_the_same_name_do_not_overwrite_each_other(
    tmp_path: Path,
) -> None:
    """Both used to resolve to `assets/img.png`, so the second was silently dropped."""

    one, two = b"first-payload", b"second-payload"
    parts = {
        "https://a.example/img.png": (one, page2md._asset_name(one, "https://a.example/img.png")),
        "https://b.example/img.png": (two, page2md._asset_name(two, "https://b.example/img.png")),
    }
    markdown = "![a](https://a.example/img.png)\n\n![b](https://b.example/img.png)"
    out = tmp_path / "out"

    localised, copied, missing = page2md._localise_images(markdown, tmp_path, out, parts)

    assert (copied, missing) == (2, 0), (localised, copied, missing)
    written = sorted((out / "assets").iterdir())
    assert len(written) == 2, [path.name for path in written]
    assert {path.read_bytes() for path in written} == {one, two}


def test_a_page_without_section_containers_keeps_its_body(tmp_path: Path) -> None:
    """ACS prints its body in none of the containers the section walk looks for.

    A 3,600-word article converted to 44 bytes of body plus "Supporting Information", with
    `status: ok` (retest 2026-11-26, 新发现二). The paragraph fallback recovers it, and the
    coverage numbers say how much of the source survived.
    """

    paragraphs = "".join(
        f"<p>Section {index} discusses {topic} with a measured value of {index + 1}.5 units, "
        f"compares it against the {other} baseline, and reports that the difference stayed "
        f"stable across {index + 2} independent runs of the same experiment.</p>"
        for index, (topic, other) in enumerate(
            [
                ("the hydrolysis pathway", "ambient condition"),
                ("the wheel geometry", "cage structure"),
                ("the ship assembly", "prior synthesis"),
                ("the counter-ion effect", "chloride variant"),
                ("the thermal stability", "room temperature"),
                ("the ligand exchange", "chelating agent"),
                ("the cage diameter", "smaller cluster"),
                ("the reaction yield", "reported value"),
                ("the solvent polarity", "aprotic medium"),
                ("the crystallisation", "slow cooling"),
                ("the NMR assignment", "shift reference"),
                ("the mass spectrum", "observed peak"),
                ("the infrared band", "stretching mode"),
                ("the electrochemical window", "reference electrode"),
                ("the surface area", "nitrogen isotherm"),
                ("the pore distribution", "micropore range"),
                ("the catalytic turnover", "control run"),
                ("the selectivity ratio", "competing product"),
                ("the kinetic profile", "pseudo-first order"),
                ("the reproducibility", "second batch"),
            ]
        )
    )
    markup = (
        "<html><head><title>An ACS paper</title></head><body>"
        '<div class="articleBody"><h2>Results</h2>' + paragraphs + "</div>"
        "<h2>Supporting Information</h2><p>Extra tables.</p>"
        "</body></html>"
    )
    source = tmp_path / "acs.html"
    source.write_text(markup, encoding="utf-8")
    out = tmp_path / "out"

    meta = page2md.convert(source, out)

    markdown = (out / "page.md").read_text(encoding="utf-8")
    assert meta["engine"] == "paragraphs", meta
    # Before the fallback this page converted to nothing: the section walk found no containers
    # and the optional supplement is not installed.
    assert "Section 0 discusses the hydrolysis pathway" in markdown, markdown[:400]
    assert "Section 1 discusses the wheel geometry" in markdown, markdown[:400]
    # The index has to come from the same body: replacing only page.md left an ACS article with
    # 16 KB of text and an index holding just "Supporting Information" (R31-02).
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    titles = [str(entry["title"]) for entry in index["sections"]]
    assert any("Results" in title for title in titles), titles
    assert int(index["core_tokens"]) > 0, index
    brief = (out / "page.brief.md").read_text(encoding="utf-8")
    assert "hydrolysis" in brief, brief[:300]
    coverage = meta["coverage"]
    assert isinstance(coverage, dict)
    assert coverage["source_words"] >= 300
    assert coverage["extracted_words"] > 0


def test_a_thin_conversion_says_the_body_may_be_missing(tmp_path: Path) -> None:
    """When the body really is lost, the answer must not be a silent `ok`."""

    filler = " ".join(f"word{index}" for index in range(700))
    markup = (
        "<html><head><title>Thin</title></head><body>"
        f'<div class="payload" style="display:none">{filler}</div>'
        "<h2>Supporting Information</h2><p>Extra tables.</p></body></html>"
    )
    source = tmp_path / "thin.html"
    source.write_text(markup, encoding="utf-8")

    meta = page2md.convert(source, tmp_path / "out")

    warnings = [str(item) for item in meta["warnings"]]
    assert any(
        "正文未提取到内容" in warning or "正文可能大量缺失" in warning for warning in warnings
    ), warnings


def test_ordinary_prose_containing_cited_by_is_not_truncated() -> None:
    """`excited by` contains `cited by`; a bare substring search cut a real Conclusion (F33-04)."""

    text = "The mode is excited by light.\n\n## Conclusion\n\nImportant result."

    assert page2md._cut_tail_markers(text) == text


def test_a_real_cited_by_heading_is_still_cut() -> None:
    text = "## Results\n\nBody text.\n\n## Cited by\n\nOther papers."

    assert page2md._cut_tail_markers(text).strip().endswith("Body text.")


def test_index_drops_bookkeeping_fields(
    sample_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C：地图是给人/模型读的，"chars/level/core/paragraphs" 是给程序看的重复信息。"""

    # The sections travel with the extraction now; this test used to pass on the sections a
    # previous test had left in the module global (audit 2026-11-26, F09).
    monkeypatch.setattr(
        page2md,
        "_extract_body",
        lambda html: (
            "## 1. Introduction\n\nbody",
            {"title": "T", "sections_found": [("1. Introduction", 2, ["body"])]},
        ),
    )
    out = tmp_path / "out"

    page2md.convert(sample_dir, out)

    raw = (out / "index.json").read_text(encoding="utf-8")
    index = json.loads(raw)
    entry = index["sections"][0]
    for gone in ("chars", "level", "core", "paragraphs", "index", "keywords"):
        assert gone not in entry
    assert len(entry["key_sentences"]) <= 2
    assert '\n  "' not in raw  # indent 1，省掉纯格式字节
