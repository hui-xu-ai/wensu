"""A very small Markdown reader for the local UI.

The GUI has to show the converted article *somewhere*: opening it with the OS default
program failed for this user (no desktop session for the service process), and the client
preview only exists inside a chat. So the page renders the Markdown itself.

This is deliberately not a general Markdown implementation. It covers what `page2md`
writes: headings, paragraphs, lists, fenced code, block quotes, tables, and inline
`code`, **bold**, *italic*, links and images.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from pathlib import Path

_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_ITEM = re.compile(r"^(\s*)([-*+]|\d+\.)\s+(.*)$")
_TABLE_ROW = re.compile(r"^\|(.+)\|$")


# `page2md` writes real inline HTML for chemistry (`Ag<sup>18</sup>`, `<i>cis</i>`). Those
# few tags survive escaping because the alternative is showing the tags as text.
# Only *balanced* pairs are honoured: the converted Markdown occasionally carries a stray
# `<sup>` with no closing tag, and letting that through swallowed a whole paragraph (it
# rendered inside the superscript element, visibly tiny).
_PAIRS = re.compile(r"<(sup|sub|i|b|em|strong)>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)


def _inline(text: str) -> str:
    slots: list[str] = []

    def hold(match: re.Match[str]) -> str:
        slots.append(match.group(0))
        return f"\x00{len(slots) - 1}\x00"

    def hold_pair(match: re.Match[str]) -> str:
        tag = match.group(1).lower()
        slots.append(f"<{tag}>{html.escape(match.group(2), quote=False)}</{tag}>")
        return f"\x00{len(slots) - 1}\x00"

    text = _PAIRS.sub(hold_pair, text)
    text = _BREAK.sub(lambda _match: hold(_match), text)
    text = html.escape(text, quote=False)
    for index, tag in enumerate(slots):
        text = text.replace(f"\x00{index}\x00", tag)
    text = _INLINE_CODE.sub(lambda m: f"<code>{m.group(1)}</code>", text)
    text = _IMAGE.sub(
        lambda m: f'<img src="{html.escape(m.group(2))}" alt="{html.escape(m.group(1))}">', text
    )
    text = _LINK.sub(
        lambda m: f'<a href="{html.escape(m.group(2))}" rel="noreferrer noopener">{m.group(1)}</a>',
        text,
    )
    text = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", text)
    return _ITALIC.sub(lambda m: f"<em>{m.group(1)}</em>", text)


def _table(rows: list[str]) -> str:
    cells = [[cell.strip() for cell in row.strip().strip("|").split("|")] for row in rows]
    if len(cells) >= 2 and set(cells[1][0]) <= {"-", ":", " "}:
        header, body = cells[0], cells[2:]
    else:
        header, body = [], cells
    pieces = ["<table>"]
    if header:
        pieces.append(
            "<thead><tr>"
            + "".join(f"<th>{_inline(cell)}</th>" for cell in header)
            + "</tr></thead>"
        )
    pieces.append("<tbody>")
    for row in body:
        pieces.append("<tr>" + "".join(f"<td>{_inline(cell)}</td>" for cell in row) + "</tr>")
    pieces.append("</tbody></table>")
    return "".join(pieces)


def to_html(markdown: str) -> str:
    """Convert the subset `page2md` emits. Unknown constructs become paragraphs."""

    lines = markdown.splitlines()
    out: list[str] = []
    paragraph: list[str] = []
    list_open = False
    ordered = False
    fence: str | None = None
    table_rows: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            out.append("<p>" + _inline(" ".join(paragraph)) + "</p>")
            paragraph = []

    def flush_list() -> None:
        nonlocal list_open
        if list_open:
            out.append("</ol>" if ordered else "</ul>")
            list_open = False

    def flush_table() -> None:
        nonlocal table_rows
        if table_rows:
            out.append(_table(table_rows))
            table_rows = []

    for raw in lines:
        line = raw.rstrip()
        if fence is not None:
            if line.strip().startswith("```"):
                out.append("</code></pre>")
                fence = None
            else:
                out.append(html.escape(line))
            continue
        if line.strip().startswith("```"):
            flush_paragraph()
            flush_list()
            flush_table()
            fence = line.strip()
            out.append('<pre class="code"><code>')
            continue
        if not line.strip():
            flush_paragraph()
            flush_list()
            flush_table()
            continue
        if _TABLE_ROW.match(line):
            flush_paragraph()
            flush_list()
            table_rows.append(line)
            continue
        flush_table()
        heading = _HEADING.match(line)
        if heading:
            flush_paragraph()
            flush_list()
            level = min(6, len(heading.group(1)) + 1)
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            continue
        item = _LIST_ITEM.match(line)
        if item:
            flush_paragraph()
            now_ordered = item.group(2).endswith(".")
            if not list_open or now_ordered != ordered:
                flush_list()
                ordered = now_ordered
                out.append("<ol>" if ordered else "<ul>")
                list_open = True
            out.append(f"<li>{_inline(item.group(3))}</li>")
            continue
        if line.startswith(">"):
            flush_paragraph()
            flush_list()
            out.append(f"<blockquote>{_inline(line.lstrip('> ').strip())}</blockquote>")
            continue
        paragraph.append(line.strip())
    flush_paragraph()
    flush_list()
    flush_table()
    if fence is not None:
        out.append("</code></pre>")
    return "\n".join(out)


def read_markdown(path: Path, limit: int = 400_000) -> tuple[str, bool]:
    """Read up to `limit` characters; the second value says whether it was cut."""

    text = path.read_text(encoding="utf-8", errors="replace")
    if len(text) > limit:
        return text[:limit], True
    return text, False


def assets_of(path: Path) -> Iterable[Path]:
    folder = path.parent / "assets"
    if folder.is_dir():
        yield from sorted(entry for entry in folder.iterdir() if entry.is_file())
