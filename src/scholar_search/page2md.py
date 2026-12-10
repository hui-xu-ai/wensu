#!/usr/bin/env python
"""把「已存下来的」文献网页转成 agent 能直接读的 Markdown。

输入两种形态，都来自浏览器：
  * Ctrl+S「网页，全部」→ 一个 .html + 同名 `_files/` 目录（图片/CSS 在磁盘上）；
  * `chrome.pageCapture`（M2 起）→ 单个 .mhtml（资源内联）。

输出 `<out>/page.md` + `<out>/page.html`（或 page.mhtml）+ `<out>/meta.json`，引用的图片拷进
`<out>/assets/`。`meta.json.warnings` 记录**保真度受损的地方**（公式/表格/图没能完整还原），
技能据此决定要不要提醒用户下载 PDF 复核。

抽取两路合并（样本实测单用任一路都缺内容）：
  1. 章节聚合 —— `section[@id]` 内标题 / `*[class~="section-title"]`，负责结构；
  2. trafilatura —— 负责长段落正文；
  3. 按段落去重合并；都失败才退 markitdown。

公式处理顺序：MathML(`<math>`) → LaTeX；`math/tex` 脚本原文；KaTeX `data-latex`；
`<img alt="…tex…">` 取 alt。表格 → GFM 管道表。

用法：
    python tools/page2md.py --in "<保存的页面>.html" --out work/tools/out/<slug>
    python tools/page2md.py --in <目录> --out <目录>
"""

from __future__ import annotations

import argparse
import csv
import email
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Sequence
from email import policy
from pathlib import Path
from typing import Any, cast

TOOL_VERSION = "0.3.0-m1"
SUFFIXES = {".html", ".htm", ".mhtml", ".mht"}
# One formula, at most this many characters. Beyond it the Markdown grows without being
# readable (and every consumer pays for it), so it is cut with an explicit warning instead.
MATH_MAX_CHARS = 4_000
NOISE = ("cookie", "subscribe", "sign in", "advertisement", "related articles", "purchase pdf")
JUNK_XPATH = "//script|//style|//noscript|//nav|//footer|//aside|//form"
BLOCK_XPATH = ".//p|.//li|.//caption|.//figcaption"
# Everything from the first of these headings onwards is dropped: it is not the paper.
BACKMATTER_MARKERS: tuple[str, ...] = (
    "references",
    "bibliography",
    "reference",
    "further reading",
    "literature cited",
    "cited by",
    "data availability",
    "data availability statement",
    "acknowledg",
    "declaration of competing",
    "competing interest",
    "conflict of interest",
    "author contribution",
    "credit authorship",
    "funding",
    "supplementary",
    "appendix",
    "about the journal",
    "related article",
    "recommended article",
)

# MathML 运算符 → LaTeX
MATH_OPS = {
    "−": "-",
    "–": "-",
    "×": r"\times",
    "·": r"\cdot",
    "÷": r"\div",
    "±": r"\pm",
    "∓": r"\mp",
    "≤": r"\le",
    "≥": r"\ge",
    "≠": r"\ne",
    "≈": r"\approx",
    "∼": r"\sim",
    "∝": r"\propto",
    "∂": r"\partial",
    "∇": r"\nabla",
    "∑": r"\sum",
    "∏": r"\prod",
    "∫": r"\int",
    "√": r"\sqrt",
    "∞": r"\infty",
    "→": r"\to",
    "←": r"\leftarrow",
    "↔": r"\leftrightarrow",
    "⇒": r"\Rightarrow",
    "∈": r"\in",
    "∉": r"\notin",
    "⊂": r"\subset",
    "∪": r"\cup",
    "∩": r"\cap",
    "α": r"\alpha",
    "β": r"\beta",
    "γ": r"\gamma",
    "δ": r"\delta",
    "ε": r"\varepsilon",
    "ζ": r"\zeta",
    "η": r"\eta",
    "θ": r"\theta",
    "κ": r"\kappa",
    "λ": r"\lambda",
    "μ": r"\mu",
    "ν": r"\nu",
    "ξ": r"\xi",
    "π": r"\pi",
    "ρ": r"\rho",
    "σ": r"\sigma",
    "τ": r"\tau",
    "φ": r"\varphi",
    "χ": r"\chi",
    "ψ": r"\psi",
    "ω": r"\omega",
    "Δ": r"\Delta",
    "Σ": r"\Sigma",
    "Ω": r"\Omega",
    "Φ": r"\Phi",
    "Ψ": r"\Psi",
    "Γ": r"\Gamma",
    "Λ": r"\Lambda",
    "Θ": r"\Theta",
    "Π": r"\Pi",
}


# --------------------------------------------------------------------------- 读入


def _read_html(path: Path) -> tuple[str, str]:
    """返回 (html 文本, 形态标签)。.mhtml 里挑第一个 text/html 部分。"""

    if path.suffix.lower() in {".mhtml", ".mht"}:
        message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
        for part in message.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                raw = payload if isinstance(payload, bytes) else str(payload).encode("utf-8")
                return raw.decode(charset, errors="replace"), "mhtml"
        raise SystemExit(f"page2md: {path.name} 里没有 text/html 部分")
    return path.read_text(encoding="utf-8", errors="replace"), "html"


# ------------------------------------------------------------------- 公式与行内渲染


def _text(node: Any) -> str:
    return " ".join(node.text_content().split())


def _mathml_to_latex(node: Any) -> str:
    """MathML → LaTeX 子集。

    覆盖 mrow/mi/mn/mo/msup/msub/msubsup/mfrac/msqrt/mroot/mfenced/mtext/mtable。
    """

    tag = node.tag if isinstance(node.tag, str) else ""

    def children_latex(element: Any) -> str:
        return "".join(_mathml_to_latex(child) for child in element if isinstance(child.tag, str))

    if tag in {"math", "mrow", "semantics", "mstyle", "mpadded", "menclose"}:
        return children_latex(node)
    if tag == "mi":
        name = _text(node)
        return name if len(name) <= 2 else rf"\mathrm{{{name}}}"
    if tag == "mn":
        return _text(node)
    if tag == "mo":
        raw = _text(node)
        return MATH_OPS.get(raw, raw)
    if tag == "mtext":
        return rf"\text{{{_text(node)}}}"
    if tag == "msup":
        parts = [child for child in node if isinstance(child.tag, str)]
        if len(parts) == 2:
            return "{" + _mathml_to_latex(parts[0]) + "}^{" + _mathml_to_latex(parts[1]) + "}"
        return children_latex(node)
    if tag == "msub":
        parts = [child for child in node if isinstance(child.tag, str)]
        if len(parts) == 2:
            return "{" + _mathml_to_latex(parts[0]) + "}_{" + _mathml_to_latex(parts[1]) + "}"
        return children_latex(node)
    if tag == "msubsup":
        parts = [child for child in node if isinstance(child.tag, str)]
        if len(parts) == 3:
            base, sub, sup = (_mathml_to_latex(part) for part in parts)
            return f"{{{base}}}_{{{sub}}}^{{{sup}}}"
        return children_latex(node)
    if tag == "mfrac":
        parts = [child for child in node if isinstance(child.tag, str)]
        if len(parts) == 2:
            return rf"\frac{{{_mathml_to_latex(parts[0])}}}{{{_mathml_to_latex(parts[1])}}}"
        return children_latex(node)
    if tag == "msqrt":
        return rf"\sqrt{{{children_latex(node)}}}"
    if tag == "mroot":
        parts = [child for child in node if isinstance(child.tag, str)]
        if len(parts) == 2:
            return rf"\sqrt[{_mathml_to_latex(parts[1])}]{{{_mathml_to_latex(parts[0])}}}"
        return children_latex(node)
    if tag == "mfenced":
        open_token = node.get("open") or "("
        close_token = node.get("close") or ")"
        return f"{open_token}{children_latex(node)}{close_token}"
    if tag == "mtable":
        rows = [children_latex(row) for row in node if isinstance(row.tag, str)]
        return r" \begin{matrix}" + r" \\ ".join(rows) + r" \end{matrix}"
    return children_latex(node)


def _latex_from_math_element(element: Any) -> str:
    """把一个公式节点变成 LaTeX；转换不出来时返回空串，由调用方给一个短标记。

    优先用 pandoc 批量转换的结果（实测在积分上下限、矩阵、括号尺寸上准确得多）；
    没有 pandoc 或没命中时退回自研的 MathML 子集转换器。
    """

    from lxml import etree

    # `with_tail=False`: the key must be the formula alone. The default serialization also
    # carries the text that FOLLOWS the element, so the pandoc primer was fed formula+prose
    # and cached "latex" that kept its `$` delimiters and swallowed sentences — the mixing
    # that survived the delimiter fix alone on the real page (2026-12-06, D3b).
    key = etree.tostring(element, encoding="unicode", with_tail=False)
    cached = _MATH_PANDOC.get(key)
    if cached:
        return cached
    return _mathml_to_latex(element).strip()


_MATH_PANDOC: dict[str, str] = {}


def _strip_math_delimiters(text: str) -> str:
    """去掉 pandoc 的外层包裹：`::: {}` 围栏、`\\[...\\]`、`\\(...\\)`、`$$…$$`、`$…$`。"""

    cleaned = text.strip()
    cleaned = re.sub(r"^:::+[^\n]*", "", cleaned).strip()
    cleaned = re.sub(r":::+$", "", cleaned).strip()
    for opening, closing in ((r"\[", r"\]"), (r"\(", r"\)"), ("$$", "$$"), ("$", "$")):
        if (
            cleaned.startswith(opening)
            and cleaned.endswith(closing)
            and len(cleaned) > len(opening) + len(closing)
        ):
            return cleaned[len(opening) : -len(closing)].strip()
    return cleaned


def _prime_pandoc(doc: Any, limit: int = 500) -> int:
    """一次 pandoc 调用把整页 MathML 批量转成 LaTeX，填进 `_MATH_PANDOC`。返回转换成功的条数。"""

    from lxml import etree

    _MATH_PANDOC.clear()
    if shutil.which("pandoc") is None:
        return 0
    keys: list[str] = []
    seen: set[str] = set()
    for node in doc.xpath("//math"):
        text = etree.tostring(node, encoding="unicode", with_tail=False)
        if text in seen or len(text) > 20000:
            continue
        seen.add(text)
        keys.append(text)
        if len(keys) >= limit:
            break
    if not keys:
        return 0

    blocks = [f"<p>WENSUMARK{i}END</p>\n<div>{key}</div>" for i, key in enumerate(keys)]
    document = "<html><body>\n" + "\n".join(blocks) + "\n</body></html>"
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as handle:
        handle.write(document)
        path = handle.name
    try:
        completed = subprocess.run(
            ["pandoc", "-f", "html", "-t", "markdown", "--wrap=none", path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    finally:
        Path(path).unlink(missing_ok=True)
    output = completed.stdout or ""
    if "WENSUMARK" not in output:
        return 0

    for index, key in enumerate(keys):
        marker = f"WENSUMARK{index}END"
        start = output.find(marker)
        if start < 0:
            continue
        start += len(marker)
        following = output.find("WENSUMARK", start)
        chunk = output[start : following if following > 0 else len(output)]
        latex = _strip_math_delimiters(chunk)
        latex = re.sub(r"\s*\n\s*", " ", latex).strip()
        if latex:
            _MATH_PANDOC[key] = latex
    return len(_MATH_PANDOC)


def _render_inline(element: Any, counters: dict[str, int]) -> str:
    """把节点渲染成 markdown 行内文本：公式成 `$…$`，强调/上下标保留。"""

    pieces: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node.tag, str) and node.tag == "math":
            latex = _latex_from_math_element(node)
            counters["math_total"] += 1
            if not latex:
                # A short marker, not the flattened tree: a matrix or an aligned system
                # flattens into hundreds of characters of symbol soup, which inflates the
                # Markdown (and every token bill that reads it) without being readable.
                # 2026-11-24: the unbounded `_text()` fallback did exactly that.
                counters["math_failed"] += 1
                pieces.append(" [math] ")
                return
            if len(latex) > MATH_MAX_CHARS:
                counters["math_truncated"] += 1
                latex = latex[:MATH_MAX_CHARS].rstrip() + "…"
            if element is not node and node.get("display") == "block":
                # Opened `$$`, closed with one `$`: an odd count that mispairs every formula
                # after it and swallows prose (2026-12-06, D3b). Both ends are `$$`.
                pieces.append(f" $${latex}$$ ")
            else:
                pieces.append(f" ${latex}$ ")
            return
        if isinstance(node.tag, str) and node.tag in {"script", "style", "noscript"}:
            return
        if isinstance(node.tag, str) and node.tag == "img":
            source = node.get("src") or ""
            alt = re.sub(r"[\[\]()\r\n]+", " ", node.get("alt") or "image").strip()[:120]
            if source and not source.startswith("data:"):
                pieces.append(f"![{alt}]({source})")
            counters["images_inline"] += 1
            return
        if isinstance(node.tag, str) and node.tag == "table":
            counters["tables_skipped_inline"] += 1
            return
        if isinstance(node.tag, str) and node.tag in {"em", "i"}:
            inner = "".join(
                _render_inline(child, counters) for child in node if isinstance(child.tag, str)
            )
            inner = inner or _text(node)
            pieces.append(f" *{inner.strip()}* ")
            return
        if isinstance(node.tag, str) and node.tag in {"strong", "b"}:
            inner = "".join(
                _render_inline(child, counters) for child in node if isinstance(child.tag, str)
            )
            inner = inner or _text(node)
            pieces.append(f" **{inner.strip()}** ")
            return
        if isinstance(node.tag, str) and node.tag == "sub":
            inner = "".join(
                _render_inline(child, counters) for child in node if isinstance(child.tag, str)
            )
            pieces.append(f"<sub>{inner.strip() or _text(node)}</sub>")
            return
        if isinstance(node.tag, str) and node.tag == "sup":
            inner = "".join(
                _render_inline(child, counters) for child in node if isinstance(child.tag, str)
            )
            pieces.append(f"<sup>{inner.strip() or _text(node)}</sup>")
            return

        if node.text:
            pieces.append(node.text)
        for child in node:
            if isinstance(child.tag, str):
                walk(child)
            if child.tail:
                pieces.append(child.tail)

    if element.text:
        pieces.append(element.text)
    for child in element:
        if isinstance(child.tag, str):
            walk(child)
        if child.tail:
            pieces.append(child.tail)

    text = "".join(pieces)
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)  # 行内块里的换行一律拍平成空格
    text = re.sub(r"\s+([,.;:)\]])", r"\1", text)
    return text.strip()


def _table_markdown(table: Any, counters: dict[str, int]) -> str:
    """`<table>` → GFM 管道表；`<math>` 等行内元素照常转换。

    Rowspans occupy the columns of the rows below them: a continuation row is short
    because its leading columns are taken, not because the row lacks them. Right-padding
    such a row put every value in the wrong column (MDPI 2026-12-06, D3a), so the occupied
    columns are carried per row and the cells that remain are placed after them.
    """

    def span_of(cell: Any, attribute: str) -> int:
        try:
            return max(1, min(20, int(cell.get(attribute) or 1)))
        except ValueError:
            return 1

    rows: list[list[str]] = []
    occupied: dict[int, int] = {}
    for row in table.xpath(".//tr"):
        cells = row.xpath("./th|./td")
        if not cells:
            continue
        rendered: list[str] = []
        carried: dict[int, int] = {}
        column = 0
        for cell in cells:
            while occupied.get(column, 0) > 0:
                rendered.append(" ")
                if occupied[column] > 1:
                    carried[column] = occupied[column] - 1
                column += 1
            colspan = span_of(cell, "colspan")
            value = _render_inline(cell, counters).replace("|", r"\|").strip() or " "
            rendered.append(value)
            rendered.extend([" "] * (colspan - 1))
            rowspan = span_of(cell, "rowspan")
            if rowspan > 1:
                for offset in range(colspan):
                    carried[column + offset] = rowspan - 1
            column += colspan
        # Spans that reach past this row's last cell still cover the rows below it.
        for index, remaining in occupied.items():
            if index >= column and remaining > 1:
                carried[index] = remaining - 1
        occupied = carried
        rows.append(rendered)
    if len(rows) < 1:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [" "] * (width - len(row)) for row in rows]
    header, body = rows[0], rows[1:]
    counters["tables_rendered"] += 1
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join([" --- "] * width) + "|"]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)


# --------------------------------------------------------------------- 章节聚合


BLOCK_CONTAINER_XPATH = "./div|./p|./section|./table|./ol|./ul|./figure|./figcaption|./dl"


def _own_blocks(section: Any) -> list[str]:
    """按文档顺序把 section 变成 markdown 块；跳过嵌套 section（外层不吞子节）。

    为什么不能只扫 `<p>`：实测这份 Elsevier 全文里 `<p>` 只有 13 个、**0 个含公式**，
    114 个公式散在 `div`/`span` 里。所以这里递归下钻，只要"块级容器里最内层"的节点。
    """

    counters = {
        "math_total": 0,
        "math_failed": 0,
        "math_truncated": 0,
        "tables_rendered": 0,
        "tables_skipped_inline": 0,
        "images_inline": 0,
    }
    blocks: list[str] = []

    def walk(element: Any) -> None:
        for child in element:
            if not isinstance(child.tag, str):
                continue
            tag = child.tag
            # A publisher's own figure container: a `<div class="figure">` wrapping an `<img>` is a
            # figure in every way that matters (Wiley keeps its four figures there, measured
            # 2026-12-02 — only `<figure>` was recognised, so none of them reached the Markdown).
            is_figure_box = tag == "figure" or (
                tag == "div"
                and child.xpath(".//img")
                and (
                    "figure" in (child.get("class") or "")
                    or "-fig" in (child.get("id") or "")
                    or "fig-" in (child.get("class") or "")
                )
            )
            if is_figure_box:
                markdown = _figure_block(child)
                if markdown:
                    blocks.append(markdown)
                continue
            if tag in {"script", "style", "noscript", "form", "button"}:
                continue
            if tag == "table":
                markdown = _table_markdown(child, counters)
                if markdown:
                    blocks.append(markdown)
                continue
            if tag in {"h1", "h2", "h3", "h4"}:
                continue  # 标题由 _section_entries 负责
            if (
                tag == "section"
                and child.get("id")
                and child.xpath(".//*[self::h1 or self::h2 or self::h3][1]")
            ):
                continue  # 有标题的子节会被独立枚举，这里跳过去免得内容被外层吞掉
            if child.xpath('.//*[contains(@class, "section-title")]'):
                # 同上，但 ACS 用的是 `class="section-title"` 而不是 `<section id>`：外层标题的
                # 容器把 13 个子节的正文全吞了进去（2026-11-26 报告 P1-5，`01-introduction`
                # 24,576 tokens、其余各 613）。两种嵌套形式必须一视同仁。
                continue
            if child.xpath(BLOCK_CONTAINER_XPATH):
                walk(child)
                continue
            text = _render_inline(child, counters)
            if len(text) < 2 or text.lower().startswith("download"):
                continue
            # 整块基本只有一个公式（可能带 "(4)" 这类编号）→ 输出行间公式
            single = re.fullmatch(
                r"(?P<pre>[^$]{0,12}?)(?P<math>\$[^$]{2,}\$)(?P<post>[^$]{0,12}?)", text
            )
            if single and len(text) < 800:
                latex = single.group("math").strip("$ ")
                label = " ".join(
                    part
                    for part in (single.group("pre").strip(), single.group("post").strip())
                    if part
                )
                blocks.append(f"$${latex}$$" + (f" {label}" if label else ""))
                continue
            if len(text) >= 12:
                blocks.append(text)

    walk(section)
    _OWN_COUNTERS.update(
        {key: _OWN_COUNTERS.get(key, 0) + value for key, value in counters.items()}
    )
    return blocks


_OWN_COUNTERS: dict[str, int] = {}
# One conversion at a time uses the module-level counters and the pandoc cache. The lock does not
# make those values good design — it makes them unobservable across documents, which is what the
# concurrent-conversion bug needed (audit 2026-11-26, F09). Sections no longer live here at all.
_CONVERT_LOCK = threading.RLock()


def _section_entries(doc: Any) -> list[tuple[str, int, list[str]]]:
    entries: list[tuple[str, int, list[str]]] = []
    seen_titles: set[str] = set()

    for section in doc.xpath("//section[@id]"):
        heads = section.xpath(".//*[self::h1 or self::h2 or self::h3][1]")
        if not heads:
            continue
        title = _text(heads[0])
        if not title or title in seen_titles:
            continue
        seen_titles.add(title)
        level = 2 if heads[0].tag in {"h1", "h2"} else 3
        entries.append((title, level, _own_blocks(section)))

    for title_element in doc.xpath('//*[contains(@class, "section-title")]'):
        title = _text(title_element)
        if not title or title in seen_titles:
            continue
        seen_titles.add(title)
        container = title_element.getparent()
        level = 2 if title_element.tag in {"h1", "h2"} else 3
        paragraphs = _own_blocks(container) if container is not None else []
        if not paragraphs and container is not None:
            sibling = container.getnext()
            while sibling is not None and len(paragraphs) < 40:
                if sibling.xpath('.//*[contains(@class, "section-title")]'):
                    break
                paragraphs.extend(_own_blocks(sibling))
                sibling = sibling.getnext()
        entries.append((title, level, paragraphs))

    # Elsevier puts the abstract and the highlights outside any `<section>`: the abstract
    # is `div.abstract` (with the heading as a `section-title` sibling that the walk above
    # never reaches), the highlights are `div.author-highlights` with `<li>` bullets. Both
    # are the cheapest part of the paper to read, so they are pulled in explicitly.
    front: list[tuple[str, int, list[str]]] = []
    for highlight_block in doc.xpath(
        '//*[contains(@class, "author-highlights") or contains(@class, "highlights")]'
    )[:1]:
        bullets = [_text(item) for item in highlight_block.xpath(".//li") if len(_text(item)) >= 12]
        if bullets:
            front.append(("Highlights", 2, bullets))
    if "abstract" not in {title.casefold() for title, _level, _items in entries}:
        for abstract_block in doc.xpath('//*[contains(@class, "abstract")]')[:1]:
            paragraphs = [
                text
                for text in (_text(node) for node in abstract_block.xpath(BLOCK_XPATH))
                if len(text) >= 12
            ]
            if paragraphs:
                front.append(("Abstract", 2, paragraphs))

    return _without_shared_container_duplicates(front + entries)


def _without_shared_container_duplicates(
    entries: list[tuple[str, int, list[str]]],
) -> list[tuple[str, int, list[str]]]:
    """Keep one entry per distinct block list.

    ACS hangs every section title off the *same* container, so `getparent()` returns the whole
    article for each of them: all fourteen entries came back with the same 529 blocks (measured
    2026-11-26 on `10.1021/jacs.6c13448`). The de-duplicator downstream then left the first entry
    holding the entire body and thirteen behind holding their unique leftover furniture — which
    is what "正文集中在 01-introduction" looked like from outside. Keeping one entry is the honest
    result: the split did not work, and the caller is told so in `warnings`.
    """

    seen: list[list[str]] = []
    unique: list[tuple[str, int, list[str]]] = []
    for entry in entries:
        if entry[2] in seen:
            continue
        seen.append(entry[2])
        unique.append(entry)
    return unique


def _normalise(text: str) -> str:
    """Fingerprint text for duplicate detection: letters and digits only, lowercased."""

    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text.casefold())


def _is_backmatter(title: str) -> bool:
    """References and everything that follows them is not part of the paper's argument.

    A publisher page ends with a long bibliography, funding notes, competing-interest
    statements and "further reading" — on a real Elsevier article that tail was 60 % of the
    bytes and none of the meaning. The list is matched on the heading text, so a section
    called "References and notes" is caught as well.
    """

    lowered = re.sub(r"^[\d.\s]+", "", title).casefold()
    return any(marker in lowered for marker in BACKMATTER_MARKERS)


CORE_MARKERS: tuple[str, ...] = (
    "abstract",
    "summary",
    "highlights",
    "keywords",
    "introduction",
    "background",
    "conclusion",
    "conclusions",
    "concluding",
    "outlook",
)


def _core_titles(sections: list[tuple[str, int, list[str]]]) -> set[str]:
    """Which section titles count as "core reading".

    Normally the abstract/introduction/conclusion ones. A body recovered by the paragraph
    fallback has whatever headings the page used and may match none of them — an ACS article
    whose index was rebuilt from the body still reported `core_tokens: 0` (audit 2026-11-26,
    R31-02). When nothing matches, the first section is the honest stand-in: it is the only
    body text there is, and reporting zero hides the article from a core reading.
    """

    chosen = {title for title, _level, _paragraphs in sections if _is_core(title)}
    if not chosen and sections:
        chosen = {sections[0][0]}
    return chosen


def _is_core(title: str) -> bool:
    lowered = re.sub(r"^[\d.\s]+", "", title).casefold()
    return any(marker in lowered for marker in CORE_MARKERS)


def _similar(left: str, right: str) -> bool:
    """Two paragraphs that only differ by a few characters are the same paragraph.

    `_merge_markdown` deduplicated on an exact prefix, so the same sentence with one word
    changed (a citation number, a line-wrap hyphen) survived twice. That is where the
    repeated content in the first real run came from.
    """

    if not left or not right:
        return False
    if abs(len(left) - len(right)) > max(40, len(left) // 4):
        return False
    from difflib import SequenceMatcher

    return SequenceMatcher(None, left, right).quick_ratio() > 0.9 and (
        SequenceMatcher(None, left, right).ratio() > 0.85
    )


def _collect_sections(doc: Any) -> tuple[list[tuple[str, int, list[str]]], list[str]]:
    """Sections in document order, backmatter handed back separately, near-duplicates removed.

    The backmatter is cut from the body exactly as before, but no longer thrown away: the
    bibliography it holds goes to `references.csv`, so a caller can look a citation up
    without the paper's Markdown paying for it on every read (user decision 2026-12-06).
    """

    collected: list[tuple[str, int, list[str]]] = []
    backmatter: list[str] = []
    fingerprints: list[str] = []
    cut = False
    for title, level, paragraphs in _section_entries(doc):
        if _is_backmatter(title):
            cut = True
        if cut:
            backmatter.extend(paragraphs)
            continue
        kept: list[str] = []
        for text in paragraphs:
            if text == title:
                continue
            key = _normalise(text)
            # Tables, block equations and images are short after normalisation but carry
            # structure, not prose: never drop those on a length test.
            structural = text.startswith(("|", "$$", "![", "<"))
            if len(key) < 12 and not structural:
                continue
            if len(key) >= 20 and any(
                key == previous or _similar(key, previous) for previous in fingerprints
            ):
                continue
            fingerprints.append(key)
            kept.extend(_split_long(_fix_decimals(text)))
        if kept:
            collected.append((title, level, kept))
    return _adopt_orphan_tables(doc, collected), backmatter


def _adopt_orphan_tables(
    doc: Any, collected: list[tuple[str, int, list[str]]]
) -> list[tuple[str, int, list[str]]]:
    """Body tables that sit **outside** every section, folded into the section above them.

    MDPI wraps each table in a `<div class="html-table_show …">` that is a sibling of the section
    containers, so `_own_blocks(section)` never reaches them: the acceptance capture produced
    `tables_rendered: 0` and `table_rows: 0` while three body tables (5, 12 and 5 rows) were on the
    page, and nothing warned (real-browser acceptance 2026-11-27, F53-01). Figures had the same
    shape of problem and got `_figure_markdown`; tables now get the same treatment, but attached to
    the section they belong to instead of piled at the end.
    """

    orphans = doc.xpath(
        "//table[not(ancestor::section[@id]) and not(ancestor::figure) and not(ancestor::thead)]"
    )
    if not orphans:
        return collected

    # Its own counters, merged at the end like `_own_blocks` does: the module-level
    # `_OWN_COUNTERS` only carries the keys a *section* render produced, so a page with
    # tables but no `<section>` container (Liebert / Taylor & Francis shape) died on the
    # first `counters["tables_rendered"] += 1` with a KeyError that `_extract_body`
    # swallowed into `meta["sections_error"]` — both 10.1089 captures lost every table
    # that way (measured 2026-12-10: 9 and 16 body tables, 0 rows in the Markdown).
    counters = {
        "math_total": 0,
        "math_failed": 0,
        "math_truncated": 0,
        "tables_rendered": 0,
        "tables_skipped_inline": 0,
        "images_inline": 0,
    }
    remaining = list(collected)
    trailing: list[str] = []
    for table in orphans:
        rows = table.xpath(".//tr")
        if len(rows) < 2:
            # A one-row table is layout (MDPI uses one for the licence banner), not content.
            counters["tables_layout"] = int(counters.get("tables_layout", 0)) + 1
            continue
        markdown = _table_markdown(table, counters)
        if not markdown.strip():
            counters["tables_unplaced"] = int(counters.get("tables_unplaced", 0)) + 1
            continue
        counters["table_rows"] = int(counters.get("table_rows", 0)) + len(rows)
        heading = table.xpath("preceding::*[self::h1 or self::h2 or self::h3 or self::h4][1]")
        anchor = _text(heading[0]) if heading else ""
        placed = False
        if anchor:
            for index, (title, level, paragraphs) in enumerate(remaining):
                if title == anchor or anchor.startswith(title) or title.startswith(anchor):
                    remaining[index] = (title, level, [*paragraphs, markdown])
                    placed = True
                    break
        if not placed:
            trailing.append(markdown)
    if trailing:
        remaining.append(("Tables", 3, trailing))
    _OWN_COUNTERS.update(
        {key: _OWN_COUNTERS.get(key, 0) + value for key, value in counters.items()}
    )
    return remaining


def _cut_tail(markdown: str) -> str:
    """Drop the publisher furniture the extractor merged in after the article.

    The section walk stops at the backmatter, but trafilatura's own body still carried the
    publisher's tail. Matching on literal headings was not enough: ScienceDirect prints no
    "Recommended articles" heading, it just re-exports the introduction, the section titles
    and every figure caption again, then the declarations and the recommendation cards — on
    the acceptance article that replayed tail was 37 % of `page.md` (round 4).

    So the cut is structural: backmatter phrases end the document, and so does a *replay* —
    a block that repeats earlier text while at least one of the next blocks repeats too.
    A single repeat is left alone: quoting an earlier paragraph is normal prose.
    """

    blocks = [block for block in markdown.split("\n\n") if block.strip()]
    kept: list[str] = []
    fingerprints: list[str] = []
    for start, block in enumerate(blocks):
        if _is_furniture_block(block):
            break
        key = _normalise(block)
        window = blocks[start : start + _TAIL_WINDOW]
        if _repeats(key, fingerprints) and _replays(window, fingerprints):
            break
        kept.append(block)
        if len(key) >= 20:
            fingerprints.append(key)
    if len(kept) == len(blocks):
        return _cut_tail_markers(markdown)
    return _cut_tail_markers("\n\n".join(kept) + "\n")


def _cut_tail_markers(text: str) -> str:
    """Cut the publisher's furniture that appears *as a heading*, and nothing else.

    The fallback used to look for the marker anywhere in the text, and "cited by" is a substring
    of ordinary prose: the real Springer capture that read "The mode is excited by light" lost its
    Fabrication Steps and Conclusion sections, with `terminal: ok` and `coverage: 0.365` — high
    enough not to warn (P5 acceptance 2026-11-26, F33-04). A marker now has to start a line.
    """

    cut = len(text)
    for marker in _TAIL_MARKERS:
        for pattern in (f"## {marker}", f"# {marker}", marker):
            found = re.search(rf"(?m)^[#\s]*{re.escape(pattern)}\s*$", text, re.IGNORECASE)
            if found is None:
                continue
            if found.start() < cut:
                cut = found.start()
    return text[:cut].rstrip() + "\n" if cut < len(text) else text


def _is_furniture_block(block: str) -> bool:
    """Blocks that are never part of the paper's argument, whatever their heading."""

    text = block.strip()
    if len(text) > _FURNITURE_MAX_CHARS:
        return False
    lowered = re.sub(r"^[#\s]+", "", text.casefold())
    return any(lowered.startswith(marker) for marker in _FURNITURE_MARKERS)


def _repeats(key: str, fingerprints: list[str]) -> bool:
    if len(key) < 20:
        return False
    for previous in fingerprints:
        if key == previous or _similar(key, previous):
            return True
        # A sentence re-exported on its own, out of a paragraph that already had it.
        if len(key) >= 60 and len(previous) >= 60 and (key in previous or previous in key):
            return True
    return False


def _is_replay_evidence(block: str) -> bool:
    """只有正文段落能证明"提取器在重放"，标题与图注不能。

    Wiley 把同一张图的图注印三遍（行内粗体、`![…]` 图块、斜体），分节遍历也会输出页面目录里
    已经出现过的标题。旧规则把"图注重复 + 标题重复"当成两处重放证据，于是在节边界截断，
    `10.1002/adfm.202003491` 因此丢掉 3.1/3.4/4.1/5/5.1（27% 的节文本），
    `10.1002/adma.202002211` 连结论一起丢（2026-12-10 核查）。
    """

    text = block.strip()
    if text.startswith("#") or text.startswith("!["):
        return False
    return not _CAPTION_LEAD.match(text)


def _replays(window: list[str], fingerprints: list[str]) -> bool:
    """Two repeating *paragraphs* inside one window = the extractor is replaying, not quoting."""

    repeats = sum(
        1
        for block in window
        if _is_replay_evidence(block) and _repeats(_normalise(block), fingerprints)
    )
    return repeats >= 2


def _dedupe_blocks(markdown: str) -> str:
    """Drop paragraphs that repeat one already kept.

    Two extractors are merged, so the same sentence can arrive twice with a different
    literal (a citation number, a soft hyphen). Comparing on the normalised form catches
    those, which the earlier exact-prefix check did not: the first real page carried 14
    repeated paragraphs out of 108.
    """

    kept: list[str] = []
    fingerprints: list[str] = []
    for block in markdown.split("\n\n"):
        text = block.strip()
        if not text:
            continue
        if text.startswith("#") or text.startswith("![") or text.startswith("$$"):
            kept.append(text)
            continue
        key = _normalise(text)
        if len(key) >= 20 and any(
            key == previous or _similar(key, previous) for previous in fingerprints
        ):
            continue
        if len(key) >= 20:
            fingerprints.append(key)
        kept.append(text)
    return "\n\n".join(kept)


def _section_markdown(
    html: str,
) -> tuple[str, int, dict[str, int], list[tuple[str, int, list[str]]], list[str]]:
    """The body as Markdown, plus everything the caller needs, returned — not stashed.

    Sections used to travel through the module-level `_LAST_SECTIONS`, which `convert` read
    *after* this call returned. Two conversions in parallel therefore produced one document's
    `page.md` next to the other document's `index.json` (audit 2026-11-26, F09). They are a
    return value now, and the counters that remain module state (`_OWN_COUNTERS`,
    `_MATH_PANDOC`) are used only while the conversion lock is held.
    """

    from lxml import html as LH

    with _CONVERT_LOCK:
        _OWN_COUNTERS.clear()
        doc = LH.fromstring(html)
        for junk in doc.xpath(JUNK_XPATH):
            parent = junk.getparent()
            if parent is not None:
                parent.remove(junk)

        _OWN_COUNTERS["math_pandoc"] = _prime_pandoc(doc)
        # MathJax keeps a machine-readable copy of each formula in `mjx-assistive-mml` for screen
        # readers — and on the Wiley sample (2026-11-24) those copies are **empty**
        # (`data-semantic-type="empty"`, no children) while the real formula is drawn inside
        # `mjx-container` as an SVG. Counting them said "6 formulas failed" when nothing was
        # there to convert, and no marker could ever appear in the Markdown. Count what is real,
        # and count the drawings separately so the warning can say which case it is.
        for assistive in doc.xpath("//mjx-assistive-mml"):
            parent = assistive.getparent()
            if parent is not None:
                parent.remove(assistive)
        _OWN_COUNTERS["mathjax_graphics"] = len(doc.xpath("//mjx-container"))

        sections, backmatter = _collect_sections(doc)
        blocks: list[str] = []
        characters = 0
        for title, level, paragraphs in sections:
            blocks.append(f"{'#' * level} {title}\n\n" + "\n\n".join(paragraphs))
            characters += sum(len(text) for text in paragraphs)
        return "\n\n".join(blocks), characters, dict(_OWN_COUNTERS), sections, backmatter


# ------------------------------------------------------------------------ 图片


# A caption is worth a line of its own in the Markdown: the alt text of `![…](…)` is
# invisible in most renderers, which is why a converted article looked caption-less
# (reported 2026-12-04). These helpers find the page's own caption text and put it under
# the image, in addition to keeping it as the alt text.
_GENERIC_ALT = re.compile(
    r"^(?:fig(?:ure)?\.?\s*\d*|image|img|photo|picture|graphic|chart|table\s*\d*)?$",
    re.IGNORECASE,
)
_CAPTION_CHROME = re.compile(
    r"open in figure viewer|powerpoint|download|details are in the caption following the image",
    re.IGNORECASE,
)
_IMAGE_LINE = re.compile(r"^!\[(?P<alt>[^\]]*)\]\((?P<url>[^)\s]+)")
_IMAGE_TARGET = re.compile(r"!\[[^\]]*\]\(([^)\s]+)")


def _clean_caption(text: str) -> str:
    text = _CAPTION_CHROME.sub(" ", text or "")
    text = re.sub(r"[\[\]()\r\n]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:250]


def _caption_text(container: Any) -> str:
    """The caption the page itself gives, or "" when there is nothing readable.

    Candidates are scored rather than taken in document order, because publishers label
    figures in wildly different places: MDPI puts the whole caption in the `alt`
    attribute, Wiley in `div.figure__caption`, ACS in `figcaption`. A bare identifier
    ("Sensors 26 01303 g001") must lose to a real sentence (measured 2026-12-04).
    """

    try:
        nodes = container.xpath(
            './/figcaption | .//*[contains(@class, "caption")]'
            ' | .//*[contains(@class, "description")] | .//*[contains(@class, "legend")]'
        )
    except AttributeError:
        return ""
    candidates: list[str] = []
    for node in nodes:
        candidates.append(_clean_caption(_text(node)))
    for image in container.xpath(".//img"):
        for attribute in ("alt", "title"):
            candidates.append(_clean_caption(image.get(attribute) or ""))

    best, best_score = "", 0
    for candidate in candidates:
        score = _caption_score(candidate)
        if score > best_score:
            best, best_score = candidate, score
    return best


_LABEL_START = re.compile(r"^(?:figure|fig\.?|scheme|table|chart|graph)\s*\d", re.IGNORECASE)
_LOOKS_LIKE_ID = re.compile(
    r"\b[gf]\d{3}\b|^[\w.-]+-f\d+$|^[\w ]{0,30}\b[gf]\d{3}\b", re.IGNORECASE
)


def _caption_score(caption: str) -> int:
    if len(caption) < 6 or _GENERIC_ALT.match(caption):
        return 0
    score = 0
    if _LABEL_START.match(caption):
        score += 3
    if len(caption) >= 40:
        score += 2
    if _LOOKS_LIKE_ID.search(caption):
        score -= 4
    if caption.lower().startswith(("download", "open in", "view ")):
        score -= 4
    return max(0, score)


def _image_captions(html: str) -> dict[str, str]:
    """Map every image reference to the caption that belongs to it.

    Looked up by full URL and by file-name stem, because the Markdown may point at a
    localised copy (`assets/…`) while the page's `src` is still remote.
    """

    from lxml import html as LH

    try:
        doc = LH.fromstring(html)
    except (ValueError, TypeError):
        return {}
    found: dict[str, str] = {}
    for image in doc.xpath("//img"):
        source = image.get("src") or ""
        if not source or source.startswith("data:"):
            continue
        caption = ""
        node = image
        for _ in range(5):
            node = node.getparent()
            if node is None:
                break
            caption = _caption_text(node)
            if caption:
                break
        if not caption:
            continue
        found.setdefault(source, caption)
        stem = _stem_of(source)
        if stem:
            found.setdefault(stem, caption)
    return found


def _captionise_images(markdown: str, html: str) -> str:
    """Give every image its caption text underneath, and as alt text when it had none."""

    if not markdown or "![" not in markdown:
        return markdown
    captions = _image_captions(html)
    if not captions:
        return markdown
    lines = markdown.splitlines()
    out: list[str] = []
    used: set[str] = set()
    for index, line in enumerate(lines):
        match = _IMAGE_LINE.match(line.strip())
        if not match:
            out.append(line)
            continue
        url = match.group("url")
        caption = captions.get(url) or captions.get(_stem_of(url)) or ""
        if not caption:
            out.append(line)
            continue
        if _GENERIC_ALT.match(match.group("alt").strip()):
            line = f"![{caption}]({url})"
        out.append(line)
        # A caption line that is already there (from `_figure_block`, or a previous run)
        # must not be added a second time; the same holds for a publisher that repeats one
        # figure as several images (MDPI serves a desktop and a mobile variant).
        following = ""
        for candidate in lines[index + 1 :]:
            if candidate.strip():
                following = candidate.strip()
                break
        if following.startswith(f"*{caption}") or caption in used:
            used.add(caption)
            continue
        used.add(caption)
        out.append("")
        out.append(f"*{caption}*")
    return "\n".join(out)


# `_stem_of` strips punctuation, so the size marker arrives as `…g001550`, not `…-g001-550`.
_SIZE_SUFFIX = re.compile(r"(g\d{3})\d{1,4}$")


def _figure_key(url: str) -> str:
    """Identity of a picture across its size variants (`…-g001-550.webp` == `…-g001.png`)."""

    stem = _stem_of(url) or url
    return _SIZE_SUFFIX.sub(r"\1", stem)


def _drop_repeated_figures(markdown: str) -> str:
    """Keep one entry per figure.

    The section walk and the trailing `## Figures` block each describe the same picture
    (one localised, one remote), so the same figure used to appear twice with the same
    caption (measured 2026-12-04 on an MDPI capture: 9 caption lines for 4 figures).
    Matching is by file-name stem, which survives the localisation step.
    """

    lines = markdown.splitlines()
    out: list[str] = []
    seen: set[str] = set()
    index = 0
    while index < len(lines):
        match = _IMAGE_LINE.match(lines[index].strip())
        if not match:
            out.append(lines[index])
            index += 1
            continue
        key = _figure_key(match.group("url"))
        if key in seen:
            index += 1
            # Drop the caption line that belongs to the skipped image.
            while index < len(lines) and not lines[index].strip():
                index += 1
            if index < len(lines) and lines[index].strip().startswith("*"):
                index += 1
            continue
        seen.add(key)
        out.append(lines[index])
        index += 1
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
    # A "## Figures" heading left without pictures is noise once the duplicates are gone.
    head, marker, tail = text.partition("## Figures")
    if marker and "![" not in tail:
        text = head.rstrip()
    return text


def _figure_block(figure: Any) -> str:
    """单个图容器 → `![caption](src)` 加一行可见的图注。位置由调用方决定。"""

    images = figure.xpath(".//img")
    if not images:
        return ""
    source = images[0].get("src") or ""
    if not source or source.startswith("data:"):
        return ""
    caption = _caption_text(figure)
    if not caption:
        # No readable caption on the page: keep its own label so the image is findable.
        label = f"figure {figure.get('id') or ''}".strip()
        return f"![{label}]({source})"
    # The alt text alone is invisible in most renderers, so the caption also gets a line
    # of its own underneath (reported 2026-12-04: "md 里没有图注").
    return f"![{caption}]({source})\n\n*{caption}*"


def _image_urls(markdown: str) -> frozenset[str]:
    """Every image target already written, so a figure is not listed twice."""

    return frozenset(match.strip() for match in _IMAGE_TARGET.findall(markdown or ""))


def _figure_markdown(html: str, limit: int = 40, skip: frozenset[str] = frozenset()) -> str:
    """兜底：**不在任何 section 里**的图（表头/版面图），统一收到文末。

    Wiley 的图不是 `<figure>`，而是 `<div id="…-fig-0001" class="figure">`；只认 `<figure>`
    时四张正文图一张都不进 Markdown（`page.md` 里只剩摘要图那一行，实测 2026-12-02）。
    所以容器按"有 `<figure>`，或 class/id 里说的是图、里面确实有 `<img>`"来认，
    同一张图只写一次。
    """

    from lxml import html as LH

    doc = LH.fromstring(html)
    containers = doc.xpath(
        "//figure[not(ancestor::section[@id])] | "
        # Deliberately *not* filtered by `ancestor::section[@id]`: Wiley wraps each figure in
        # `<section class="article-section__inline-figure">` inside an id'd section, and the
        # section walker never descends far enough to reach it — with the filter, all four figures
        # were in the capture and none were in the Markdown (measured 2026-12-02).
        "//*[not(self::figure)][.//img]"
        "[contains(@class, 'figure') or contains(@id, '-fig') or contains(@class, 'fig-')]"
    )
    lines: list[str] = []
    seen: set[str] = set()
    for figure in containers[:limit]:
        markdown = _figure_block(figure)
        if not markdown:
            continue
        key = markdown.split("](", 1)[-1].rstrip(")")
        if key in seen:
            continue
        seen.add(key)
        lines.append(markdown)
    return "\n\n".join(lines)


# ----------------------------------------------------------------------- 合并


def _merge_markdown(
    sections: str, main_body: str | None, *, min_chars: int = 60, keep_headings: bool = False
) -> str:
    """按顺序合并"容器分节"与 trafilatura 正文，重复段落只留一份。

    `keep_headings` 默认关闭：分节正常时，trafilatura 的标题与分节标题是同一批，留下只会重复。
    但分节太薄时（Liebert/T&F 页型）它的标题就是页面上唯一的结构，必须留下——否则 `page.md`
    连 `## Introduction` 都没有，`_sections_from_markdown` 也无从重建分节。
    """

    if not main_body:
        return sections
    if not sections:
        return main_body

    def fingerprint(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip().lower()[:160]

    seen = {fingerprint(block) for block in sections.split("\n\n") if block.strip()}
    extra: list[str] = []
    for block in main_body.split("\n\n"):
        text = block.strip()
        if not text:
            continue
        if text.startswith("#"):
            if not keep_headings:
                continue
        elif text.startswith("![") or len(text) < min_chars:
            continue
        if fingerprint(text) in seen:
            continue
        seen.add(fingerprint(text))
        extra.append(text)
    return sections + ("\n\n" + "\n\n".join(extra) if extra else "")


# ------------------------------------------------------------------------ 抽取


def _source_words(markup: str) -> int:
    """Roughly how much prose the capture holds, before any extraction.

    Deliberately crude and dependency-free: strip scripts/styles/tags and count tokens. It is a
    yardstick for "did the body survive", not a word count to show a reader.
    """

    stripped = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", markup)
    text = re.sub(r"(?s)<[^>]+>", " ", stripped)
    text = text.replace("&nbsp;", " ")
    return len([token for token in re.split(r"\s+", text) if len(token) > 1])


def _word_count(text: str | None) -> int:
    """Whitespace tokens worth counting, ignoring Markdown furniture."""

    if not text:
        return 0
    stripped = re.sub(r"(?m)^#{1,6} .*$", " ", text)
    stripped = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", stripped)
    return len([token for token in re.split(r"\s+", stripped) if len(token) > 1])


def _sections_are_thin(found: list[tuple[str, int, list[str]]], body: str) -> bool:
    """容器分节是否薄到"等于没分节"。

    Liebert（10.1089，走 sage 代理）与 Taylor & Francis 都印了真正的小节标题，却没有任何
    `<section>` 容器：容器遍历只拿到 0–1 节，`sections/`、`index.json`、按节阅读全部落空，
    而正文里的 `## Introduction` 一排标题就在那儿（2026-12-10 核查）。分节数 ≤1、或分节正文
    不到整体正文的四分之一时，都算薄。
    """

    if len(found) <= 1:
        return True
    section_words = sum(len(" ".join(blocks).split()) for _title, _level, blocks in found)
    body_words = len(body.split())
    return body_words > 0 and section_words * 4 < body_words


def _sections_from_markdown(markdown: str) -> list[tuple[str, int, list[str]]]:
    """Sections from the merged body, so every output derives from one representation.

    Used when the fallback replaced the body: a document with no headings becomes a single
    honest block titled 正文 rather than an empty index that silently hides the text.
    """

    sections: list[tuple[str, int, list[str]]] = []
    title, level = "", 2
    paragraphs: list[str] = []
    for block in [part.strip() for part in markdown.split("\n\n") if part.strip()]:
        heading = re.match(r"^(#{1,6})\s+(.*)$", block)
        if heading:
            if title or paragraphs:
                sections.append((title or "正文", level, paragraphs))
            level = len(heading.group(1))
            title = heading.group(2).strip()
            paragraphs = []
            continue
        paragraphs.append(block)
    if title or paragraphs:
        sections.append((title or "正文", level, paragraphs))
    return sections


def _paragraph_fallback(markup: str) -> str:
    """Headings and paragraphs straight from the document, when sections found nothing.

    The section walk needs the publisher's own containers. ACS prints its body in none of the
    shapes it recognises, so a 3,600-word article converted to 44 bytes of body plus "Supporting
    Information" (measured 2026-11-26 on 10.1021/acs.inorgchem.1c03019) — with `status: ok`.
    `trafilatura` is the documented supplement and it is optional, so the default install had
    nothing to fall back on. This is that fallback: no containers required.
    """

    from lxml import html as LH

    try:
        doc = LH.fromstring(markup)
    except (ValueError, TypeError):
        return ""
    for junk in doc.xpath(JUNK_XPATH):
        parent = junk.getparent()
        if parent is not None:
            parent.remove(junk)
    blocks: list[str] = []
    for element in doc.iter("h2", "h3", "h4", "p"):
        text = " ".join(element.text_content().split())
        if not text:
            continue
        tag = str(element.tag).lower()
        if tag in {"h2", "h3", "h4"}:
            level = {"h2": 2, "h3": 3, "h4": 4}[tag]
            blocks.append(f"{'#' * level} {text}")
            continue
        # Short fragments are captions and labels more often than prose, and the merged body is
        # what keeps a page usable when the containers are unhelpful.
        if len(text) >= 60:
            blocks.append(text)
    return "\n\n".join(blocks)


def _extract_body(html: str) -> tuple[str | None, dict[str, object]]:
    """Sections first, trafilatura as the supplement, markitdown as the last resort.

    `trafilatura` is optional: it is a heavy dependency and nothing the tool guarantees
    needs it (the section walk is its own code). Importing it unguarded made a missing
    package surface as `ModuleNotFoundError` before the documented markitdown fallback
    could ever run (reported 2026-11-22, E2).
    """

    info: dict[str, object] = {}
    main_body: str | None = None
    try:
        import trafilatura
    except ImportError:
        info["trafilatura_missing"] = True
    else:
        metadata = trafilatura.extract_metadata(html)
        info.update(
            {
                "title": getattr(metadata, "title", None),
                "authors": getattr(metadata, "author", None),
                "date": getattr(metadata, "date", None),
                "sitename": getattr(metadata, "sitename", None),
                "url": getattr(metadata, "url", None),
            }
        )
        main_body = trafilatura.extract(
            html,
            output_format="markdown",
            include_tables=True,
            include_images=True,
            include_links=True,
            include_formatting=True,
            favor_precision=True,
        )
        info["bytes_trafilatura"] = len(main_body.encode("utf-8")) if main_body else 0

    sections, counters = "", dict[str, int]()
    found_sections: list[tuple[str, int, list[str]]] = []
    backmatter: list[str] = []
    try:
        sections, _section_chars, counters, found_sections, backmatter = _section_markdown(html)
    except Exception as error:
        info["sections_error"] = f"{type(error).__name__}: {error}"
    info["bytes_sections"] = len(sections.encode("utf-8"))
    info["sections_found"] = found_sections
    info["sections_source"] = "containers"
    # Side-channel out of `_extract_body`: `convert` pops it before meta.json is written,
    # so these paragraphs land in references.csv only, never in the metadata.
    info["backmatter_paragraphs"] = backmatter
    info.update(counters)

    body = _cut_tail(_dedupe_blocks(_merge_markdown(sections, main_body)))
    if sections and main_body:
        info["engine"] = "sections+trafilatura"
    else:
        info["engine"] = "sections" if sections else ("trafilatura" if main_body else "none")

    # A publisher whose pages carry no section containers leaves the walk with almost nothing,
    # and the optional supplement is not installed in a default install. Rather than report a
    # 3,600-word article as 44 bytes of body with `status: ok`, take the paragraphs themselves
    # (retest 2026-11-26, 新发现二).
    source_words = _source_words(html)
    info["source_words"] = source_words
    if source_words >= 300 and _word_count(body) < min(200, source_words // 4):
        fallback = _paragraph_fallback(html)
        if _word_count(fallback) > _word_count(body):
            body = _cut_tail(_dedupe_blocks(fallback))
            info["engine"] = "paragraphs"
            info["paragraph_fallback"] = True
            # The sections have to come from the body too: the walk above failed for this page,
            # and `index.json`, the brief, the selection and `page.core.md` are all built from
            # `sections_found`. Replacing only `page.md` left an ACS article with 16 KB of body
            # and an index holding "Supporting Information" (audit 2026-11-26, R31-02).
            info["sections_found"] = _sections_from_markdown(body)
            info["sections_source"] = "paragraphs"

    # 有标题、没容器的那一类站点（Liebert 走 sage 代理、T&F）：容器遍历拿到 0–1 节，但正文
    # 里 `## Introduction` 一排标题就在那里。分节太薄时保留 trafilatura 的标题重合并一次，
    # 用正文自带的标题重建分节——page.md 同时也补回了结构（2026-12-10 核查）。
    if _sections_are_thin(found_sections, body) and main_body:
        with_headings = _cut_tail(
            _dedupe_blocks(_merge_markdown(sections, main_body, keep_headings=True))
        )
        rebuilt = _sections_from_markdown(with_headings)
        if len(rebuilt) > len(found_sections):
            body = with_headings
            found_sections = rebuilt
            info["sections_found"] = rebuilt
            info["sections_source"] = "headings"

    figures = ""
    try:
        # Figures the body already shows inline are not listed again at the end.
        figures = _figure_markdown(html, skip=_image_urls(body))
    except Exception as error:
        info["figures_error"] = f"{type(error).__name__}: {error}"
    if figures:
        body = (body + "\n\n## Figures\n\n" + figures).lstrip()

    if not body:
        try:
            from markitdown import MarkItDown

            body = MarkItDown().convert_string(html, file_extension=".html").text_content
            info["engine"] = "markitdown"
        except ImportError:
            info["engine"] = "none"
            info["warning"] = "章节聚合没取到正文，且未安装 markitdown（trafilatura 可装可不装）"
    return body, info


# ------------------------------------------------------------------ 图片落盘


def _mhtml_parts(path: Path) -> dict[str, tuple[bytes, str]]:
    """MHTML 里内联的资源：`Content-Location` → (bytes, 文件名)。

    `pageCapture` 打出的 MHTML 把图片存成独立 part，而 `<img src>` 仍保留原始绝对 URL。
    要保住图片，就得按 `Content-Location` 建索引，再把 markdown 里的同 URL 换成 `assets/`。
    """

    if path.suffix.lower() not in {".mhtml", ".mht"}:
        return {}
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    parts: dict[str, tuple[bytes, str]] = {}
    for part in message.walk():
        if part.get_content_maintype() == "text" and part.get_content_subtype() == "html":
            continue
        location = (part.get("Content-Location") or "").strip()
        payload = part.get_payload(decode=True)
        if not location or not isinstance(payload, bytes):
            continue
        # The name comes from the content, never from the page: a location with a Windows
        # separator used to become a path component and the write landed outside `assets/`
        # (audit 2026-11-26, F02). A hash cannot contain a separator and cannot collide.
        parts[location] = (payload, _asset_name(payload, location))
    return parts


def _asset_name(payload: bytes, location: str) -> str:
    """A safe, content-addressed file name for an inline asset."""

    digest = hashlib.sha256(payload).hexdigest()[:16]
    suffix = Path(re.sub(r"[?#].*$", "", location)).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,5}", suffix or ""):
        suffix = ""
    return f"{digest}{suffix}"


def _inside(base: Path, candidate: Path) -> bool:
    """Whether `candidate` really sits under `base` once links are resolved."""

    try:
        candidate.resolve().relative_to(base.resolve())
    except (ValueError, OSError):
        return False
    return True


def _fetched_figures(source: Path) -> list[dict[str, Any]]:
    """The figures the read wrote beside the page (`assets/index.json`, ADR 0026)."""

    index = source.parent / "assets" / "index.json"
    if not index.is_file():
        return []
    try:
        entries = json.loads(index.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("file")]


def _count_fetched(source: Path) -> int:
    return len(_fetched_figures(source))


def _count_remote(markdown: str) -> int:
    """How many images still point at the network (i.e. the CDP capture did not have them)."""

    return len(re.findall(r"!\[[^\]]*\]\(https?://", markdown))


def _stem_of(target: str) -> str:
    """The file-name stem a URL and its stored copy share (`…/fig-3` for both)."""

    name = re.sub(r"[?#].*$", "", target).rsplit("/", 1)[-1]
    name = re.sub(r"\.(?:png|jpe?g|webp|gif|svg|avif|bmp)$", "", name, flags=re.IGNORECASE)
    return re.sub(r"[^0-9a-z]+", "", name.casefold())


def _adopt_figures(markdown: str, source: Path, out: Path) -> str:
    """Point the Markdown at the figures the read fetched, when the page's own URL matches one.

    A fetched figure is matched by full URL first and by file-name stem second — a size variant
    (`…-g001-550.webp`) shares the stem of the original the page references. Bytes are copied,
    never re-encoded: the digest in `index.json` is what the acceptance check compares against.
    """

    entries = _fetched_figures(source)
    if not entries:
        return markdown
    page_assets = source.parent / "assets"
    by_url: dict[str, Path] = {}
    by_stem: dict[str, Path] = {}
    for entry in entries:
        candidate = page_assets / str(entry.get("file") or "")
        if not candidate.is_file():
            continue
        url = str(entry.get("url") or "")
        by_url[url] = candidate
        stem = _stem_of(url)
        if stem:
            by_stem.setdefault(stem, candidate)

    assets = out / "assets"

    def rewrite(match: re.Match[str]) -> str:
        alt, target = match.group(1), match.group(2).strip()
        if not re.match(r"^https?://", target):
            return match.group(0)
        stem = _stem_of(target)
        found = by_url.get(target) or by_stem.get(stem)
        if found is None and stem:
            # A size variant appends the width to the stem (`…Fig1_HTML-550.webp`), so the page's
            # address is the stored figure's stem plus digits — not a different figure.
            for known, candidate in by_stem.items():
                if known and stem.startswith(known) and stem[len(known) :].isdigit():
                    found = candidate
                    break
        if found is None:
            return match.group(0)
        assets.mkdir(parents=True, exist_ok=True)
        destination = assets / found.name
        if not _inside(assets, destination):
            return match.group(0)
        shutil.copy2(found, destination)
        return f"![{alt}](assets/{destination.name})"

    return re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", rewrite, markdown)


_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<![\w/\"'=(])https?://[^\s<>\"'）)\]]+")
# Query parameters that carry no bibliographic meaning: advertising and cache-busting stamps.
_NOISE_PARAMS = re.compile(
    r"(?:[?&](?:utm_[^=&]+|af0|adroll_[^=&]+|gclid|fbclid|ref|ref_src|spm|from)=[^&#]*)", re.I
)


def _clean_url(url: str) -> str:
    """Drop the fragment and the tracking parameters; keep everything that identifies the target."""

    text = url.split("#", 1)[0]
    text = _NOISE_PARAMS.sub("", text)
    text = re.sub(r"[?&]+$", "", text)
    text = re.sub(r"\?&", "?", text)
    return text


def _strip_links(markdown: str) -> tuple[str, list[dict[str, str]]]:
    """Replace外部链接 with `[^n]` and return the number → URL map for `links.csv`.

    A reader (especially a model) pays for every URL character and almost never needs the URL it
    is not clicking: measured 2026-12-03, URLs were 9.6 % of `page.md` (23.8 % on one MDPI paper).
    The mapping keeps them recoverable by number instead of gone.
    """

    entries: list[dict[str, str]] = []
    numbers: dict[str, int] = {}

    def claim(target: str, text: str) -> int:
        clean = _clean_url(target)
        if clean in numbers:
            return numbers[clean]
        entries.append({"n": str(len(entries) + 1), "text": text.strip(), "url": clean})
        numbers[clean] = len(entries)
        return numbers[clean]

    def on_link(match: re.Match[str]) -> str:
        text, target = match.group(1), match.group(2)
        number = claim(target, text)
        label = text.strip()
        # A link whose text *is* its URL (reference lists are full of them) would put the whole URL
        # back into the body — the one thing this pass exists to remove.
        if not label or label.startswith(("http://", "https://")) or label == target:
            return f"[^{number}]"
        return f"{label}[^{number}]"

    def on_bare(match: re.Match[str]) -> str:
        number = claim(match.group(0), "")
        return f"[^{number}]"

    stripped = _LINK_RE.sub(on_link, markdown)
    stripped = _BARE_URL_RE.sub(on_bare, stripped)
    return stripped, entries


def _write_links(entries: list[dict[str, str]], out: Path) -> Path:
    """`links.csv`: n, text, url — the index an agent greps when it actually needs to follow one."""

    destination = out / "links.csv"
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["n", "text", "url"])
        writer.writeheader()
        writer.writerows(entries)
    return destination


_REFERENCE_NUMBER = re.compile(r"^(\d{1,4})[.、）\]]\s*(.*)$")


def _reference_entries(paragraphs: list[str]) -> list[dict[str, str]]:
    """Numbered bibliography items from the backmatter the body cut off.

    A page that prints its items as "1. …" (or CNKI's "1、…") gives one row per item; a page
    whose numbers are CSS-generated gives no numbered line at all, and the non-empty lines
    are the honest fallback, numbered continuously so the CSV stays greppable.
    """

    numbered: list[dict[str, str]] = []
    for paragraph in paragraphs:
        for line in paragraph.split("\n"):
            match = _REFERENCE_NUMBER.match(line.strip())
            if match and match.group(2).strip():
                numbered.append({"n": match.group(1), "text": match.group(2).strip()})
    if numbered:
        return numbered
    plain = [" ".join(block.split()) for block in paragraphs if block.strip()]
    return [{"n": str(index), "text": text} for index, text in enumerate(plain, start=1)]


def _write_references(entries: list[dict[str, str]], out: Path) -> Path:
    """`references.csv`: n, text — the bibliography an agent opens only when it needs one."""

    destination = out / "references.csv"
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["n", "text"])
        writer.writeheader()
        writer.writerows(entries)
    return destination


def _dedupe_images(markdown: str) -> str:
    """Drop a repeated image line: one figure printed twice is not two figures.

    A publisher page often carries the same figure as a thumbnail and as the full image; the
    Markdown showed `![Fig. 1]` twice because both `<img>` pointed at the same file.
    """

    kept: list[str] = []
    seen: set[str] = set()
    for line in markdown.split("\n"):
        match = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", line.strip())
        if match:
            key = f"{match.group(1)}|{match.group(2)}"
            if key in seen:
                continue
            seen.add(key)
        kept.append(line)
    return "\n".join(kept)


def _prune_assets(markdown: str, out: Path) -> None:
    """Keep only the files the Markdown points at; a leftover from an earlier build is a lie."""

    assets = out / "assets"
    if not assets.is_dir():
        return
    referenced = set(re.findall(r"\]\(assets/([^)]+)\)", markdown))
    for item in assets.iterdir():
        if not item.is_file() or item.name in referenced:
            continue
        try:
            item.unlink()
        except OSError:
            continue


def _localise_images(
    markdown: str,
    source: Path,
    out: Path,
    parts: dict[str, tuple[bytes, str]] | None = None,
) -> tuple[str, int, int]:
    assets = out / "assets"
    copied = missing = 0
    inline = parts or {}

    def rewrite(match: re.Match[str]) -> str:
        nonlocal copied, missing
        alt, target = match.group(1), match.group(2).strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1].strip()
        if target in inline:
            payload, name = inline[target]
            assets.mkdir(parents=True, exist_ok=True)
            destination = assets / name
            if not _inside(assets, destination):
                missing += 1
                return match.group(0)
            if not destination.exists():
                destination.write_bytes(payload)
            copied += 1
            return f"![{alt}](assets/{name})"
        if re.match(r"^(https?:|data:)", target):
            return match.group(0)
        # A local image must stay inside the document's own directory: the reference used to be
        # resolved and read wherever it pointed, so a synthetic page could copy any file the
        # process can read into `assets/` (audit 2026-11-26, F01). Checked before any read.
        if (
            Path(target).is_absolute()
            or re.match(r"^[A-Za-z]:", target)
            or target.startswith(("\\\\", "//"))
        ):
            missing += 1
            return match.group(0)
        candidate = (source.parent / target).resolve()
        if not _inside(source.parent, candidate) or not candidate.is_file():
            missing += 1
            return match.group(0)
        assets.mkdir(parents=True, exist_ok=True)
        # Content-addressed like the inline resources: two different figures called
        # `figure.png` (a perfectly normal thing for two subdirectories to hold) used to resolve
        # to one file and the second silently replaced the first (retest 2026-11-26, F10). The
        # name is less readable on purpose — a wrong picture is worse than an opaque name.
        destination = assets / _asset_name(candidate.read_bytes(), candidate.name)
        if not _inside(assets, destination):
            missing += 1
            return match.group(0)
        # Copied every time: a second conversion into the same output directory used to keep the
        # first run's bytes, so a changed figure stayed stale (audit 2026-11-26, F10).
        shutil.copy2(candidate, destination)
        copied += 1
        return f"![{alt}](assets/{destination.name})"

    return re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", rewrite, markdown), copied, missing


# --------------------------------------------------------------------- 主流程


def _warnings(meta: dict[str, Any]) -> list[str]:
    """保真度告警：有这些情况时，细节问题应提示用户拿 PDF 复核。"""

    found: list[str] = []
    failed = int(meta.get("math_failed") or 0)
    if failed:
        # "未能转成 LaTeX" is all that is known: some of these nodes are rendered as a
        # `[math]` marker, others sit in blocks the extractor drops. Claiming a marker
        # exists where the Markdown has none would send a reader looking for it (measured
        # on the Wiley sample, 2026-11-24: 6 failures, 0 markers in page.md).
        found.append(f"{failed} 个公式未能转成 LaTeX（复杂公式可能失真，建议看 PDF 复核）")
    truncated = int(meta.get("math_truncated") or 0)
    if truncated:
        found.append(f"{truncated} 个公式过长，已在 {MATH_MAX_CHARS} 字符处截断")
    graphics = int(meta.get("mathjax_graphics") or 0)
    if graphics:
        found.append(
            f"{graphics} 个公式由 MathJax 渲染为图形：页面未提供 MathML，Markdown 里没有对应 LaTeX"
            "（要精确公式请看 PDF；本地 OCR 尚未启用）"
        )
    if not meta.get("math_total"):
        if not graphics:
            found.append("页面没有 MathML 公式；公式可能是图片，需看 PDF 或 OCR")
    elif not meta.get("math_pandoc"):
        found.append("公式由自研转换器渲染（未找到 pandoc），复杂公式可能失真")
    if int(meta.get("tables_skipped_inline") or 0):
        found.append(f"{meta['tables_skipped_inline']} 个表格嵌在段落里未能单独成表")
    if meta.get("sections_error"):
        # 分节是 page.md、index.json、sections/ 的唯一来源；它整体失败时上面那些计数都会是 0，
        # 而 meta.json 不是调用方会读的东西（实测两篇 10.1089 就这么静默丢了 9/16 张表）。
        found.append(
            f"分节抽取失败（{meta['sections_error']}）：正文小节与表格可能缺失，请核对原文"
        )
    if meta.get("images_missing"):
        found.append(f"{meta['images_missing']} 张图片在本地找不到文件")
    if meta.get("noise_hits"):
        found.append(f"疑似残留导航/广告词：{', '.join(meta['noise_hits'])}")
    return found


def _estimate_tokens(text: str) -> int:
    """Rough budget: ~4 characters per token in English, ~1.6 for CJK."""

    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = len(text) - cjk
    return int(cjk / 1.6 + other / 4)


_SENTENCE = re.compile(r"[^.!?。！？]+[.!?。！？]?")
# Sentence ends that are safe to split on: not after Fig./Eq./Ref./et al./e.g., and not
# immediately before a digit ("Fig. 9b" must not become "Fig." + "9b, the performance…").
_SENTENCE_END = re.compile(
    r"(?<!\bFig)(?<!\bEq)(?<!\bRef)(?<!\bal)(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\bNo)"
    r"(?<=[.!?。！？])\s+(?![\d‥])",
)
_TAIL_MARKERS = ("recommended articles", "cited by", "related articles", "further reading")
# Furniture that starts a block: the publisher prints no heading above these.
_FURNITURE_MARKERS = (
    "the authors declare",
    "declaration of competing",
    "competing interest",
    "acknowledg",
    "funding",
    "data availability",
    "credit author",
    "recommended articles",
    "cited by",
    "related articles",
    "further reading",
    "supplementary data",
)
_FURNITURE_MAX_CHARS = 400
_TAIL_WINDOW = 4
# A block that opens with a figure or table caption, with or without the `*…*` emphasis the
# publishers wrap it in. Captions repeat because of layout, so they never prove a replay.
_CAPTION_LEAD = re.compile(r"^\*{0,2}\s*(?:figure|fig\.|table)\s*\d", re.IGNORECASE)
_EQ_LABEL = re.compile(r"\(\d{1,2}\)\s*[A-Za-z∇∂⇀]")
_STOPWORD_TEXT = (
    "the and for with that this from were was are has have not but its their which these those "
    "into than then also such can may using used use between under over more most only both each "
    "however therefore thus here there when while where been being does did doing our we they"
)
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())


_BROKEN_DECIMAL = re.compile(r"(?<=\d)\.\s+(?=\d)")
# Two kinds of facts are worth a line in the map: a value with a unit / percentage, and a
# quantity only physics papers write that way — 0.70, 58.86°, 1 × 10⁻³. Round 5 lost Q2, Q4,
# Q8 and Q9 because only the first kind was captured: numbers regex matched "19.4%" but not
# "0.32", so the table bounds, the sensitivity 1×10⁻³ and α = 0 stayed invisible.
_NUMBER_FACT = re.compile(
    r"(?<![A-Za-z0-9-])"
    r"(?:[A-Za-zα-ωΑ-Ω]{1,3}\s*=\s*)?"
    r"(?:"
    r"\d+(?:\.\d+)?\s*[×x]\s*10[-−]?\d+"  # 1 × 10-3
    r"|\d+(?:\.\d+)?\s*-?\s*"  # a value keeps its unit when it has one
    r"(?:%|J·mol⁻¹|J/mol|K|MPa|kPa|W·m⁻²|W/m2|m·s⁻¹|mm|μm|nm|µm|mol|kg|mg|g/L|mL|grids)"
    r"|\d+\.\d{2,}\s*°?"  # 0.70, 58.86°, 0.31 — a bare quantity, no unit
    r")",
)
_MAX_PARAGRAPH_CHARS = 1200
_NUMBER_CTX_CHARS = 64
_GIST_CHARS = 130
_KEY_SENTENCE_CHARS = 200
_TABLE_CAPTION = re.compile(r"^Table\s+\d+[.:]")


def _fix_decimals(text: str) -> str:
    """`30. 9%` → `30.9%`: publishers split a number across spans, and a gist that keeps the
    space both reads wrong and hides the value from a later search."""

    return _BROKEN_DECIMAL.sub(".", text)


def _split_long(text: str, limit: int = _MAX_PARAGRAPH_CHARS) -> list[str]:
    """Break a very long block at sentence ends so no reader truncates it silently.

    One paragraph in the acceptance article ran 2 443 characters; a reader capped at 2 000
    lost the two percentages at its end. Splitting keeps every number addressable.
    """

    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(text):
        candidate = (current + " " + sentence).strip()
        if len(candidate) > limit and current:
            pieces.append(current)
            current = sentence.strip()
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces or [text]


def _numbers(
    paragraphs: list[str], limit: int = 8, *, ctx_chars: int = _NUMBER_CTX_CHARS
) -> list[dict[str, str]]:
    """Verbatim numeric facts **with the sentence they came from**.

    A bare `"15.5%"` is unusable: round 4 of the acceptance showed a reader that got the
    value could not tell what it measured and silently dropped the whole pool (4 of 10
    questions lost that way). The context sentence is copied, never paraphrased.

    Percentages and unit-bearing values are kept before the bare decimals: on the acceptance
    article the six slots of §3.1 filled up with `0.70`/`58.86°` and silently dropped
    `19.4%`/`26.4%` — the two numbers the section's claim actually rests on (round 6).
    """

    found: list[dict[str, str]] = []
    seen: set[str] = set()
    claimed: list[dict[str, str]] = []
    bare: list[dict[str, str]] = []
    table_caption = ""
    for text in paragraphs:
        stripped = text.strip()
        if _TABLE_CAPTION.match(stripped):
            table_caption = stripped
        for match in _NUMBER_FACT.findall(text):
            value = match.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            fact = {"value": value, "ctx": _number_context(value, text, table_caption)}
            (claimed if _is_claim_number(value) else bare).append(fact)
    found = (claimed + bare)[:limit]
    return found


def _is_claim_number(value: str) -> bool:
    """A percentage or a unit-bearing quantity states something; `0.70` may be geometry."""

    return "%" in value or "× 10" in value or bool(re.search(r"\d\s*(?:[A-Za-zμµ°]|·)", value))


def _number_context(value: str, text: str, table_caption: str) -> str:
    """The room the value stands in: its own sentence, or the caption of its table."""

    if text.lstrip().startswith("|"):
        return _clip_around(table_caption, value, _NUMBER_CTX_CHARS)
    for sentence in _SENTENCE_END.split(text):
        if value in sentence:
            return _clip_around(sentence.strip(), value, _NUMBER_CTX_CHARS)
    return _clip_around(text.strip(), value, _NUMBER_CTX_CHARS)


def _clip_around(text: str, anchor: str, limit: int) -> str:
    """Shorten `text` to `limit` chars, never cutting `anchor` out, and stay on words.

    The window starts at the sentence's own beginning whenever the value fits there: a value
    quoted without its subject ("…are relatively improved by 19.4% and 26.4%") tells a reader
    nothing about what was improved.
    """

    if len(text) <= limit:
        return text
    position = text.find(anchor)
    if position < 0:
        return text[:limit].rstrip()
    if position + len(anchor) <= limit:
        start = 0
    else:
        start = max(0, position - (limit - len(anchor)) // 2)
        space = text.find(" ", start, position)
        if space > 0:
            start = space + 1
    end = min(len(text), start + limit)
    if end < len(text):
        space = text.rfind(" ", position + len(anchor), end)
        if space > 0:
            end = space
    return text[start:end].strip()


def _key_sentences(
    paragraphs: list[str], limit: int = 3, *, chars: int = _KEY_SENTENCE_CHARS
) -> list[str]:
    """2–3 sentences that carry the section: numbers, domain words, and the last sentence.

    The first gist was "the first sentence", which for a methods section says nothing
    (Q6/Q10 of the acceptance were lost exactly there). Scoring the sentences keeps the
    verbatim text and still fits a map.
    """

    joined = " ".join(paragraphs)
    sentences = [
        s.strip() for s in _SENTENCE_END.split(joined) if len(s.strip()) > 30 and "](http" not in s
    ]
    if not sentences:
        return []
    keywords = set(_keywords(paragraphs, limit=12))
    scored: list[tuple[float, int, str]] = []
    for index, sentence in enumerate(sentences):
        score = 0.0
        if re.search(r"\d", sentence):
            score += 2.0
        lowered = sentence.casefold()
        score += sum(0.5 for word in keywords if word in lowered)
        if any(
            word in lowered
            for word in ("assum", "neglect", "ideal", "hypothes", "model", "constant")
        ):
            score += 2.5
        # Mechanism/direction sentences carry no number, so nothing else in the map would hold
        # them: round 6 lost Q9 ("the distribution tends to a radial gradient when α = 0").
        if any(
            word in lowered
            for word in ("gradient", "uniform", "tends to", "shift", "evolve", "increases with")
        ):
            score += 2.0
        if index == 0:
            score += 0.5
        if index == len(sentences) - 1:
            score += 0.3
        scored.append((score, index, sentence))
    top = sorted(scored, key=lambda item: (-item[0], item[1]))[:limit]
    kept = [sentence for _score, _index, sentence in sorted(top, key=lambda item: item[1])]
    return [_truncate_words(sentence, chars) for sentence in kept]


def _truncate_words(text: str, chars: int) -> str:
    """Cut at a word boundary; a map line must never end mid-word."""

    if len(text) <= chars:
        return text
    head = text[:chars].rsplit(" ", 1)[0].rstrip(",;:")
    return head + " …"


def _gist(paragraphs: list[str], limit: int = _GIST_CHARS) -> str:
    """One-line "what is this section about", built only from sentences that exist.

    No rewriting: the first sentence, any sentence carrying a number, and the last one.
    A reader can decide from this whether the section is worth its tokens. Truncation only
    happens at a sentence end, so a value is never cut in half.
    """

    if not paragraphs:
        return ""
    sentences = [s.strip() for s in _SENTENCE_END.split(" ".join(paragraphs)) if s.strip()]
    if not sentences:
        return ""
    picked = [sentences[0]]
    for sentence in sentences[1:-1]:
        if re.search(r"\d", sentence) and sentence not in picked:
            picked.append(sentence)
            break
    if len(sentences) > 1:
        picked.append(sentences[-1])
    gist = " ".join(dict.fromkeys(picked)).strip()
    if len(gist) <= limit:
        return gist
    cut = gist.rfind(". ", 0, limit)
    if cut > 0:
        return gist[: cut + 1].strip()
    # No sentence ends before the limit: take the next one instead of cutting mid-word,
    # otherwise a gist ends with "…synergistically enha".
    following = gist.find(". ", limit)
    if 0 < following < limit * 2:
        return gist[: following + 1].strip()
    return gist[:limit].strip()


def _keywords(paragraphs: list[str], limit: int = 8) -> list[str]:
    """Frequency keywords, no model: ASCII words ≥4 letters and CJK bigrams."""

    text = " ".join(paragraphs).casefold()
    counts: dict[str, int] = {}
    for word in re.findall(r"[a-z][a-z-]{3,}", text):
        if word in _STOPWORDS:
            continue
        counts[word] = counts.get(word, 0) + 1
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for index in range(len(run) - 1):
            bigram = run[index : index + 2]
            counts[bigram] = counts.get(bigram, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [word for word, count in ranked[:limit] if count >= 2]


def _flat_paragraphs(sections: list[tuple[str, int, list[str]]]) -> list[str]:
    return [text for _title, _level, paragraphs in sections for text in paragraphs]


def _figures_of(sections: list[tuple[str, int, list[str]]]) -> list[dict[str, str]]:
    """Figure labels and captions, so a map can answer "what does Fig. 5 show"."""

    found: list[dict[str, str]] = []
    for title, _level, paragraphs in sections:
        for text in paragraphs:
            match = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", text)
            if not match:
                continue
            caption = " ".join(match.group(1).split())
            label = re.match(r"(Fig(?:ure)?\.?\s*\d+[a-z]?)", caption, re.IGNORECASE)
            found.append(
                {
                    "label": label.group(1) if label else f"figure-{len(found) + 1}",
                    "caption": caption[:260],
                    "section": title,
                }
            )
    return found


def _write_brief(out: Path, sections: list[tuple[str, int, list[str]]], title: str) -> None:
    """`page.brief.md`: the map in one small file (title + one gist per section)."""

    lines = [f"# {title}", ""]
    for index, (section_title, level, paragraphs) in enumerate(sections, start=1):
        gist = _gist(paragraphs)
        marks = f"[{index:02d}] {'#' * level} {section_title} — {len(' '.join(paragraphs))} chars"
        lines.append(marks)
        if gist:
            lines.append(f"  {gist}")
        for sentence in _key_sentences(paragraphs, limit=2):
            lines.append(f"  · {sentence}")
        numbers = _numbers(paragraphs)
        if numbers:
            lines.append("  values: " + " | ".join(fact["value"] for fact in numbers))
    figures = _figures_of(sections)
    if figures:
        lines.extend(["", f"## Figures ({len(figures)})"])
        for figure in figures:
            lines.append(f"  {figure['label']} [{figure['section']}] {figure['caption']}")
    (out / "page.brief.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_selection(
    out: Path,
    sections: list[tuple[str, int, list[str]]],
    *,
    query: str = "",
    window: str = "",
) -> None:
    """`--slice a:b` / `--query text` → `page.slice.md`, paragraphs prefixed with `[pN]`."""

    paragraphs = _flat_paragraphs(sections)
    selected: list[tuple[int, str]] = []
    if window:
        start_text, _, end_text = window.partition(":")
        start = max(0, int(start_text or 0))
        end = int(end_text) if end_text.strip() else len(paragraphs)
        selected = [(index, text) for index, text in enumerate(paragraphs) if start <= index < end]
    else:
        needle = query.casefold()
        hits = [index for index, text in enumerate(paragraphs) if needle in text.casefold()]
        wanted: set[int] = set()
        for hit in hits:
            wanted.update({hit - 1, hit, hit + 1})
        selected = [
            (index, paragraphs[index]) for index in sorted(wanted) if 0 <= index < len(paragraphs)
        ]
    lines = [f"<!-- {len(selected)} paragraphs of {len(paragraphs)} -->", ""]
    for index, text in selected:
        lines.append(f"[p{index}] {text}")
    (out / "page.slice.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_chunks(out: Path, sections: list[tuple[str, int, list[str]]]) -> dict[str, object]:
    """One file per section plus an index, so a reader can take only what it needs.

    Reading a whole paper costs ~15–25 k tokens; the abstract, introduction and conclusion
    are a tenth of that and carry the claim. The index carries the price of each part so the
    caller can choose instead of guessing.
    """

    directory = out / "sections"
    directory.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, object]] = []
    core_tokens = 0
    figures = _figures_of(sections)
    captions = [_normalise(figure["caption"]) for figure in figures]
    core_titles = _core_titles(sections)
    for index, (title, level, paragraphs) in enumerate(sections, start=1):
        text = "\n\n".join(paragraphs)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", title)[:60].strip("-").lower() or f"section-{index}"
        name = f"{index:02d}-{slug}.md"
        (directory / name).write_text(f"{'#' * level} {title}\n\n{text}\n", encoding="utf-8")
        tokens = _estimate_tokens(text)
        core = title in core_titles
        if core:
            core_tokens += tokens
        numbers = _numbers(paragraphs)
        # A section that states four or more values is a results section: it needs the third
        # key sentence (the mechanism sentence usually quotes no number, so nothing else
        # would carry it — round 6 lost Q9 exactly there).
        limit = 4 if len(numbers) >= 4 else (3 if core else 2)
        key_sentences = [
            sentence
            for sentence in _key_sentences(paragraphs, limit=limit)
            # A figure caption is already in `figures`; repeating it as a key sentence is noise.
            if not any(
                len(_normalise(sentence)) >= 30 and _normalise(sentence) in caption
                for caption in captions
            )
        ]
        numbers = _numbers(paragraphs)
        joined_key = " ".join(key_sentences)
        for number in numbers:
            # Already visible in a key sentence: the context would just be the same text twice.
            if number["value"] in joined_key:
                number["ctx"] = ""
        entries.append(
            {
                "title": title,
                "file": f"sections/{name}",
                "tokens": tokens,
                "gist": _gist(paragraphs),
                "key_sentences": key_sentences,
                "formula_dense": bool(_EQ_LABEL.search(text))
                or len(re.findall(r"[∇∂∑∫]", text)) >= 3,
                "numbers": numbers,
            }
        )
    payload = {
        "sections": entries,
        "total_tokens": sum(int(cast(int, entry["tokens"])) for entry in entries),
        "core_tokens": core_tokens,
        "figures": figures,
    }
    (out / "index.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return payload


def _core_markdown(sections: list[tuple[str, int, list[str]]]) -> str:
    titles = _core_titles(sections)
    blocks = [
        f"{'#' * level} {title}\n\n" + "\n\n".join(paragraphs)
        for title, level, paragraphs in sections
        if title in titles
    ]
    return "\n\n".join(blocks)


def convert(
    source: Path,
    out: Path,
    *,
    mode: str = "full",
    query: str = "",
    window: str = "",
) -> dict[str, object]:
    html, form = _read_html(source)
    # Which bytes this conversion is about, and whether they were still the same bytes when it
    # finished. One article has one capture file, and a later read replaces it, so a conversion
    # that outlived its input must say so instead of looking complete (audit 2026-11-26, R31-04).
    capture_sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    body, info = _extract_body(html)
    # Not metadata: the popped paragraphs belong in references.csv, never in meta.json.
    backmatter = cast(list[str], info.pop("backmatter_paragraphs", []))
    out.mkdir(parents=True, exist_ok=True)
    # 转换分几次落盘（page.md → sections/ → index.json → brief → meta.json），中途被杀掉会留下
    # 一个"看起来完整"的目录：实测 44 次里有 1 次只剩 page.md 与 sections/、没有 meta.json，
    # 也没有任何告警（2026-12-10 核查）。先把 in_progress 写进 meta.json，正常结束再覆盖成 ok：
    # 中断时下游读到的是"进行中"，而不是"文件不存在"。
    (out / "meta.json").write_text(
        json.dumps(
            {"status": "in_progress", "source": str(source), "tool": TOOL_VERSION},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    # One capture per article. When the caller converts the capture that already lives in
    # `pages/<slug>/page.mhtml` into `pages/<slug>/md/`, copying it next to the Markdown
    # doubles every article on disk (measured 2026-12-04: two identical 3 MB files per
    # paper). The copy only makes sense when the source is elsewhere.
    if source.parent != out.parent:
        shutil.copy2(source, out / ("page.mhtml" if form == "mhtml" else "page.html"))

    markdown = ""
    references: list[dict[str, str]] = []
    if body:
        # One source for images, never two: when the read captured figures through CDP, those are
        # the images (the MHTML parts are the same bytes the browser already downloaded, and mixing
        # them made "where did this picture come from" unanswerable — measured 2026-12-03). Without
        # a CDP index the page is converted on its own, exactly as before.
        if _fetched_figures(source):
            markdown = _adopt_figures(body, source, out)
            copied, missing = 0, _count_remote(markdown)
            info["images_source"] = "cdp"
        else:
            markdown, copied, missing = _localise_images(body, source, out, _mhtml_parts(source))
            info["images_source"] = "mhtml"
            # 远程链接且 MHTML 里没有对应副本：本地就是没有这张图，必须算进 missing。
            # 以前这种静默通过——实测一篇 72 张远程图、`images_missing: 0`、无告警
            # （`10.1016/j.mser.2020.100596`，2026-12-10 核查）。
            missing += _count_remote(markdown)
        markdown = _dedupe_images(markdown)
        # Every image gets the page's own caption under it; alt text alone is invisible.
        markdown = _captionise_images(markdown, html)
        markdown = _drop_repeated_figures(markdown)
        markdown, links = _strip_links(markdown)
        info["links"] = len(links)
        if links:
            _write_links(links, out)
        references = _reference_entries(backmatter)
        info["figures_fetched"] = _count_fetched(source)
        info["images_copied"] = copied
        info["images_missing"] = missing
    info["references"] = len(references)
    info["references_csv"] = str(_write_references(references, out)) if references else ""
    title = info.get("title") or source.stem
    header = f"# {title}\n\n"
    facts = [
        f"{key}: {info[key]}" for key in ("authors", "date", "sitename", "url") if info.get(key)
    ]
    if facts:
        header += "> " + " · ".join(str(fact) for fact in facts) + "\n\n"
    (out / "page.md").write_text(header + (markdown or ""), encoding="utf-8")
    if body:
        _prune_assets(header + (markdown or ""), out)

    meta: dict[str, Any] = {
        **info,
        "source": str(source),
        "form": form,
        "tool": TOOL_VERSION,
        "sha256": capture_sha256[:16],
        # The full digest of the input, so a caller can prove which capture produced this output.
        "capture_sha256": capture_sha256,
        "bytes_in": source.stat().st_size,
        "bytes_md": len(markdown.encode("utf-8")),
        "headings": len(re.findall(r"(?m)^#{1,6} ", markdown)),
        "table_rows": len(re.findall(r"(?m)^\|", markdown)),
        "math_inline": int(cast(int, info.get("math_total") or 0)),
        "math_engine": "pandoc" if info.get("math_pandoc") else "builtin",
        "math_blocks": len(re.findall(r"\$\$", markdown)),
        "noise_hits": sorted({word for word in NOISE if word in markdown.lower()}),
    }
    # Recomputed after the work: a different digest means another capture replaced this file
    # while it was being read, so the Markdown may mix two versions of the page.
    input_changed = hashlib.sha256(source.read_bytes()).hexdigest() != capture_sha256
    meta["input_changed"] = input_changed
    meta["warnings"] = _warnings(meta)
    if input_changed:
        # After the assignment, not before it: the old order appended into a key that did
        # not exist yet, so the very condition this reports raised KeyError instead of
        # warning (2026-12-06 acceptance follow-up, leftover #15).
        cast(list[str], meta["warnings"]).append(
            "转换期间输入文件被替换（同一次读取被新的捕获覆盖），Markdown 可能混合两个版本；"
            "请重新转换一次。"
        )
    # Delimiters that cannot pair off: one unbalanced display formula flips the pairing of
    # every formula after it and swallows prose (2026-12-06, D3b). `math_failed` keeps its
    # own meaning — this is a different defect, and the warning names the document to re-check.
    dollars = markdown.count("$")
    if dollars % 2:
        cast(list[str], meta["warnings"]).append(f"math delimiters unbalanced ({dollars} odd)")
    # How much of the capture actually reached the Markdown. A conversion can succeed, save a
    # file and still carry almost none of the article — ACS's 3,600 words became 44 bytes of
    # body while the answer said `ok` (retest 2026-11-26, 新发现二). State the coverage so a
    # caller can refuse to draw conclusions from a body that is mostly missing.
    extracted_words = _word_count(markdown)
    counted = info.get("source_words")
    source_words = counted if isinstance(counted, int) and counted > 0 else _source_words(html)
    meta["coverage"] = {
        "source_words": source_words,
        "extracted_words": extracted_words,
        "ratio": round(extracted_words / source_words, 3) if source_words else None,
    }
    ratio = meta["coverage"]["ratio"] if isinstance(meta["coverage"], dict) else None
    # Nothing at all out of a page that had text is always worth saying, whatever its size: the
    # 500-word floor let a 404-word page convert to 0 words in silence (audit 2026-11-26, R31-08).
    if source_words > 0 and extracted_words == 0:
        cast(list[str], meta["warnings"]).append(
            f"正文未提取到内容：源页面约 {source_words} 词，转换结果为空。请核对原文或改用 PDF。"
        )
    elif source_words >= 300 and isinstance(ratio, float) and ratio < 0.3:
        cast(list[str], meta["warnings"]).append(
            f"正文可能大量缺失：源页面约 {source_words} 词，转换后仅 {extracted_words} 词"
            f"（{ratio:.0%}）。请核对原文，必要时看 PDF。"
        )
    # The sections of *this* document, handed back by the extraction that produced them.
    sections = list(cast(list[Any], info.get("sections_found") or []))
    chunks = _write_chunks(out, sections)
    _write_brief(out, sections, str(info.get("title") or source.stem))
    if query or window:
        _write_selection(out, sections, query=query, window=window)
    if mode == "core":
        (out / "page.core.md").write_text(_core_markdown(sections), encoding="utf-8")
    meta["sections_total"] = len(cast(list[Any], chunks["sections"]))
    meta["tokens_total"] = chunks["total_tokens"]
    meta["tokens_core"] = chunks["core_tokens"]
    # A long document in one or two sections is not a reading plan: the site gave no usable
    # section containers, so say so instead of letting a caller page through a heading that
    # holds the whole paper (2026-11-26 report P1-5).
    if (
        int(cast(int, meta["tokens_total"])) >= 5_000
        and int(cast(int, meta["sections_total"])) <= 2
    ):
        cast(list[str], meta["warnings"]).append(
            "正文章节不足：站点没有提供可用的章节容器，正文集中在少数小节里，按节阅读的效果有限"
        )
    # 覆盖开头那份 in_progress：同一路径上的最终元数据，`status: ok` 表示这次转换走完了全程。
    meta["status"] = "ok"
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="文献网页 → Markdown")
    parser.add_argument(
        "--in", dest="source", required=True, help=".html/.mhtml 文件，或包含它们的目录"
    )
    parser.add_argument("--out", dest="out", required=True, help="输出目录")
    parser.add_argument(
        "--mode", choices=("full", "core"), default="full", help="core 另写 page.core.md"
    )
    parser.add_argument("--query", default="", help="只导出命中段落 ±1 句（page.slice.md）")
    parser.add_argument("--slice", dest="window", default="", help="按段号区间导出，如 12:30")
    arguments = parser.parse_args(argv)
    source = Path(arguments.source)
    out = Path(arguments.out)

    targets = (
        sorted(p for p in source.iterdir() if p.suffix.lower() in SUFFIXES)
        if source.is_dir()
        else [source]
    )
    if not targets:
        print(f"page2md: {source} 下没有 .html/.mhtml", file=sys.stderr)
        return 2

    for target in targets:
        destination = out if source.is_file() else out / target.stem[:80]
        meta = convert(
            target, destination, mode=arguments.mode, query=arguments.query, window=arguments.window
        )
        print(
            f"{target.name}: {meta['bytes_md']} B md · 标题 {meta['headings']} · 表格行 "
            f"{meta['table_rows']} · 公式 {meta['math_inline']} · 图 "
            f"{meta.get('images_copied', 0)}/{meta.get('images_missing', 0)} 缺 · "
            f"噪声 {meta['noise_hits'] or '无'} · 引擎 {meta['engine']}"
        )
        for warning in cast(list[str], meta["warnings"]):
            print(f"    ! {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
