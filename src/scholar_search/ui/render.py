"""Server-rendered HTML for the local UI.

The first version rendered in the browser and fetched JSON. Two independent clients
(the user's Edge and a headless Edge) showed the static shell and no data at all while
the server logged zero `/api` requests — the page's script never ran, and there was no
console to read. A local, single-user tool does not need that risk: every section is
rendered here, every action is a plain `<form>` post, and the only script left is one
`onsubmit` confirmation.

That also makes the page usable when JavaScript is disabled or a security product
blocks inline scripts, which is exactly the failure the browser showed.
"""

# ruff: noqa: E501
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from html import escape
from typing import Any
from urllib.parse import quote

TABS: tuple[tuple[str, str], ...] = (
    ("overview", "概览"),
    ("library", "本地库"),
    ("tools", "工具"),
    ("capture", "设置"),
    ("clean", "清理"),
)

STYLE = """
:root { --bg:#fff; --fg:#1b1f24; --muted:#5c6672; --line:#e3e7ec; --card:#f7f8fa; --accent:#247bbf; --warn:#b26b00; --bad:#b3261e; }
@media (prefers-color-scheme: dark) { :root { --bg:#14171a; --fg:#e6e9ed; --muted:#9aa4af; --line:#2a2f35; --card:#1b1f23; --accent:#5aa9e6; --warn:#e0a44a; --bad:#ef7a72; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:14px/1.55 "Segoe UI","Microsoft YaHei",system-ui,sans-serif; }
header { display:flex; align-items:baseline; gap:12px; padding:18px 24px; border-bottom:1px solid var(--line); }
header h1 { margin:0; font-size:17px; font-weight:600; }
header .ver { color:var(--muted); font-size:12px; }
main { display:block; min-height:calc(100vh - 62px); }
nav { display:flex; gap:8px; padding:10px 24px 0; border-bottom:1px solid var(--line); }
nav a { flex:1 1 0; text-align:center; padding:9px 6px; border:1px solid transparent; border-bottom:none; border-radius:9px 9px 0 0; color:var(--muted); text-decoration:none; }
nav a:hover { color:var(--accent); }
nav a[aria-current="page"] { background:var(--card); border-color:var(--line); color:var(--fg); font-weight:600; }
section { padding:20px 24px; }
h2 { margin:0 0 4px; font-size:15px; }
.hint { color:var(--muted); margin:0 0 16px; font-size:13px; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(230px,1fr)); gap:12px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }
.card h3 { margin:0 0 6px; font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }
.card .big { font-size:20px; font-weight:600; }
.card .sub { color:var(--muted); font-size:12px; }
.ok { color:var(--accent); } .warn { color:var(--warn); } .bad { color:var(--bad); }
table { width:100%; border-collapse:collapse; margin-top:10px; font-size:13px; }
th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--muted); font-weight:500; white-space:nowrap; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
button { white-space:nowrap; border:1px solid var(--line); background:var(--bg); color:var(--fg); border-radius:7px; padding:5px 10px; font:inherit; cursor:pointer; }
button:hover { border-color:var(--accent); color:var(--accent); }
button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
form.inline { display:inline; }
.toolbar { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px; }
input[type="search"] { padding:7px 10px; border:1px solid var(--line); border-radius:8px; background:var(--bg); color:var(--fg); font:inherit; }
.notice { border:1px solid var(--line); background:var(--card); border-radius:8px; padding:10px 12px; margin:0 0 14px; }
.doc { font-size:16.5px; line-height:1.75; max-width:78ch; }
.doc h2 { font-size:20px; margin:22px 0 8px; }
.doc h3 { font-size:17px; margin:18px 0 6px; }
.doc p { margin:10px 0; }
.doc pre.code { overflow:auto; padding:10px; border-radius:8px; background:var(--card); }
.doc img { max-width:100%; height:auto; }
.doc blockquote { margin:8px 0; padding:4px 12px; border-left:3px solid var(--line); color:var(--muted); }
footer { color:var(--muted); font-size:12px; padding:12px 24px; border-top:1px solid var(--line); }
"""


def human_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1048576:.1f} MB"
    return f"{max(1, round(size / 1024))} KB"


def _card(title: str, big: str, sub: str, tone: str = "") -> str:
    return (
        f'<div class="card"><h3>{escape(title)}</h3>'
        f'<div class="big {tone}">{escape(big)}</div>'
        f'<div class="sub">{escape(sub)}</div></div>'
    )


def _shell(title: str, version: str, tab: str, body: str) -> str:
    links = "".join(
        f'<a href="/?tab={key}"{" aria-current=page" if key == tab else ""}>{escape(label)}</a>'
        for key, label in TABS
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>文溯 · 设置与本地库</title><style>{STYLE}</style></head>
<body>
<header><h1>文溯 · 设置与本地库</h1><span class="ver">{escape(version)}</span></header>
<main><nav>{links}</nav><section>{body}</section></main>
<footer>仅监听 127.0.0.1。关闭本页不影响命令行与 MCP。</footer>
</body></html>"""


def render_overview(status: Mapping[str, Any], tab: str = "overview") -> str:
    verdict = str(status.get("verdict") or "unknown")
    tone = "ok" if verdict == "ok" else "bad" if verdict == "mismatch" else "warn"
    bridge = status.get("bridge") or {}
    quota = status.get("quota") or {}
    library = status.get("library") or {}
    body = [
        "<h2>概览</h2>",
        '<p class="hint">版本、桥接与额度。数据来源：wensu doctor、本地状态文件。</p>',
        '<div class="grid">',
        _card(
            "版本对齐",
            verdict,
            f"CLI {status.get('cli')} / 扩展 {status.get('extension') or '未检测'} / "
            f"bundle {status.get('bundle') or '未安装'}",
            tone,
        ),
        _card(
            "桥接",
            "已连接" if bridge.get("alive") else "未连接",
            f"PID {bridge.get('pid')} · 端口 {bridge.get('port')}"
            if bridge.get("alive")
            else "浏览器扩展未运行",
            "ok" if bridge.get("alive") else "warn",
        ),
        _card(
            "今日额度",
            f"{quota.get('remaining')} / {quota.get('limit')}",
            f"冷却至 {quota.get('cooldown_until')}" if quota.get("cooldown_until") else "无冷却",
            "bad" if quota.get("cooldown_until") else "",
        ),
        _card(
            "本地库",
            f"{library.get('count')} 篇",
            f"占用 {human_bytes(int(library.get('bytes') or 0))}",
        ),
        _card(
            "写权限",
            "可删除" if status.get("writable") else "只读",
            "删除与保存可正常写入"
            if status.get("writable")
            else "删除与保存将失败。请在您自己的终端中运行 wensu ui。",
            "ok" if status.get("writable") else "bad",
        ),
        "</div>",
        f'<p class="hint">文献目录：{escape(str(library.get("root") or ""))}</p>',
        _readonly_help(status),
    ]
    return _shell("概览", f"CLI {status.get('cli')}", tab, "".join(body))


def _readonly_help(status: Mapping[str, Any]) -> str:
    """The one-click path back to a full-privilege instance.

    A restricted process cannot promote itself — anything it launches inherits the same
    token. So the page offers the only two steps that actually work: release the port, then
    double-click the launcher (which runs in the user's own session).
    """

    if status.get("writable"):
        return ""
    launcher = status.get("launcher") or {}
    shortcut = str(launcher.get("shortcut") or "")
    command = str(launcher.get("command") or "")
    where = (
        f"双击桌面上的「文溯设置页」快捷方式（{escape(shortcut)}）"
        if shortcut
        else "在你自己的 PowerShell 窗口里运行下面的命令"
    )
    return f"""<div class="notice bad" style="margin-top:16px">
<strong>本实例无写权限</strong>
本实例由其他程序在后台启动，删除与保存将失败。受限进程无法自行提升权限，请按以下两步操作：
<ol style="margin:8px 0 0 18px">
  <li>点下面的按钮：本实例退出、端口释放；</li>
  <li>{where}。</li>
</ol>
</div>
<div class="toolbar">
<form method="post" action="/do/step-aside" style="display:inline">
<button class="primary">1. 释放端口并退出本实例</button></form>
</div>
<p class="hint">等效命令：<br><code>{escape(command)}</code></p>"""


def _pager(page: int, pages: int, total: int, base_query: str, size: int) -> str:
    """Prev/next links plus the page-size control, all plain links and forms."""

    def link(target: int) -> str:
        return f'<a href="/?{base_query}&amp;page={target}&amp;size={size}">'

    pieces = [f'<span class="sub">{total} 条 · 第 {page}/{max(1, pages)} 页</span>']
    if page > 1:
        pieces.append(f"{link(page - 1)}上一页</a>")
    if page < pages:
        pieces.append(f"{link(page + 1)}下一页</a>")
    sizes = "".join(
        f'<option value="{option}"{" selected" if option == size else ""}>{option} 条/页</option>'
        for option in (20, 50, 100)
    )
    pieces.append(
        f'<form class="inline" method="get" action="/"><input type="hidden" name="tab" value="{base_query.split("=")[1]}">'
        f'<select name="size" onchange="this.form.submit()">{sizes}</select></form>'
    )
    return '<div class="toolbar">' + " ".join(pieces) + "</div>"


def render_inbox(
    groups: Sequence[Mapping[str, Any]],
    source: str = "",
    legacy_batches: Sequence[Mapping[str, Any]] = (),
    legacy_root: str = "",
    legacy_count: int = 0,
) -> str:
    """检索历史：按日期分组，两个清理动作放在顶部（§12.3）。

    The list answers "AI 检索过什么"，按钮回答"怎么一键清掉"。删除只在这里发生，不暴露成 AI 工具
    ——`page2md` 那次教训：能清库的动作不该挂在会被顺手调用的地方。
    """

    if not groups:
        head = '<h2>检索历史</h2><p class="hint">还没有检索记录。</p>'
    else:
        total_bytes = sum(int(group.get("bytes") or 0) for group in groups)
        head = (
            "<h2>检索历史</h2>"
            f'<p class="hint">抓回来的题录放在 <code>{escape(source)}</code>，按日期分批，'
            "不设过期、不自动清理——下面两个按钮由你决定。<b>删除不影响文献库</b>："
            f"这批只是本地筛选用的副本。当前共 {len(groups)} 天 / "
            f"{sum(int(group.get('count') or 0) for group in groups)} 批 / "
            f"{human_bytes(total_bytes)}。</p>"
            f'<form class="inline" method="post" action="/do/inbox-plan">'
            f'<input type="hidden" name="scope" value="before">'
            f"<button>清理今天以前</button></form> "
            f'<form class="inline" method="post" action="/do/inbox-plan">'
            f'<input type="hidden" name="scope" value="all">'
            f"<button>清理全部</button></form>"
        )
    rows: list[str] = []
    for group in groups:
        rows.append(
            f'<tr><th colspan="5">{escape(str(group.get("day") or ""))}　'
            f"{int(group.get('count') or 0)} 批　{human_bytes(int(group.get('bytes') or 0))}</th></tr>"
        )
        for item in group.get("items") or ():
            query = str(item.get("query") or "")
            if len(query) > 60:
                query = query[:60] + "…"
            when = str(item.get("created_at") or "")[11:19]
            error = str(item.get("error") or "")
            rows.append(
                "<tr>"
                f"<td>{escape(when)}</td>"
                f"<td>{escape(str(item.get('channel') or ''))}</td>"
                f"<td>{escape(query)}</td>"
                f'<td class="num">{escape(str(item.get("records") or 0))}</td>'
                f'<td class="num">{human_bytes(int(item.get("bytes") or 0))}</td>'
                "</tr>"
                if not error
                else (
                    "<tr>"
                    f'<td>{escape(when)}</td><td colspan="4" class="bad">'
                    f"读不出来：{escape(error)}</td></tr>"
                )
            )
    table = (
        "<table><thead><tr><th>时间</th><th>渠道</th><th>检索式</th>"
        '<th class="num">命中</th><th class="num">大小</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table>"
        if rows
        else ""
    )
    legacy = ""
    legacy_total = legacy_count or len(legacy_batches)
    if legacy_total:
        legacy = (
            f'<p class="notice bad">旧批次目录还有 {legacy_total} 份：'
            f"<code>{escape(legacy_root)}</code>。0.20.0 起不再写入，"
            "<code>records_select</code> 仍能按旧 id 读；确认不需要后整目录删除即可。</p>"
        )
    return head + table + legacy


def render_batches(batches: Sequence[Mapping[str, Any]], source: str = "") -> str:
    """The fetched batches, newest first (acceptance gap G3b).

    A batch is the thing `records_select` filters; before this section the page showed only
    `pages/<slug>/`, so quota spent on a fetch left nothing visible to revisit (2026-12-06).
    """

    if not batches:
        return ""
    rows = []
    for entry in batches:
        name = escape(str(entry.get("batch") or ""))
        channel = escape(str(entry.get("channel") or ""))
        mode = escape(str(entry.get("mode") or ""))
        query = escape(str(entry.get("query") or ""))
        count = entry.get("records")
        total = entry.get("total")
        size = int(entry.get("bytes") or 0)
        error = str(entry.get("error") or "")
        created = str(entry.get("created_at") or "")[:16].replace("T", " ")
        if error:
            # Still a row: "it vanished" would read worse than "it is broken".
            rows.append(
                f'<tr><td><code>{name}</code></td><td colspan="6" class="sub bad">'
                f"读不出来：{escape(error[:120])}</td>"
                f'<td class="num">{human_bytes(size)}</td><td></td></tr>'
            )
            continue
        rows.append(
            f"<tr><td><code>{name}</code></td><td>{channel}</td><td>{mode}</td>"
            f"<td>{query}</td>"
            f'<td class="num">{"" if count is None else count}</td>'
            f'<td class="num">{"" if total is None else total}</td>'
            f'<td class="num">{human_bytes(size)}</td>'
            f"<td>{escape(created)}</td></tr>"
        )
    open_dir = (
        '<form class="inline" method="post" action="/do/open-folder">'
        f'<input type="hidden" name="path" value="{escape(source)}">'
        "<button>打开批次文件夹</button></form>"
        if source
        else ""
    )
    return (
        "<h3>抓取批次</h3>"
        f'<p class="hint">共 {len(batches)} 批（最新在前，最多显示 50 批）。'
        "用 <code>records_select(batch=&lt;id&gt;)</code> 在本地筛选，不消耗额度。</p>"
        f'<div class="toolbar">{open_dir}</div>'
        "<table><thead><tr><th>批次</th><th>渠道</th><th>模式</th><th>检索式</th>"
        '<th class="num">条数</th><th class="num">站点命中</th><th class="num">占用</th>'
        f"<th>时间</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def render_library(
    records: Sequence[Mapping[str, Any]],
    root: str,
    tab: str = "library",
    query: str = "",
    page: int = 1,
    size: int = 50,
    opened: str = "",
    failed: str = "",
    batches: Sequence[Mapping[str, Any]] = (),
    batches_root: str = "",
    pending: Sequence[Mapping[str, Any]] = (),
    unclaimed_root: str = "",
    legacy: int = 0,
    legacy_root: str = "",
    inbox_groups: Sequence[Mapping[str, Any]] = (),
    inbox_root: str = "",
    legacy_batches: int = 0,
) -> str:
    total = len(records)
    pages = max(1, (total + size - 1) // size)
    page = min(max(1, page), pages)
    window = records[(page - 1) * size : page * size]
    rows = []
    for record in window:
        slug = escape(str(record.get("slug") or ""))
        doi = escape(str(record.get("doi") or record.get("slug") or ""))
        title = escape(str(record.get("title") or "（无标题）"))
        has_md = bool(record.get("hasMd"))
        status = str(record.get("status") or "")
        read = (
            f'<a class="inline" href="/doc/{quote(slug, safe="")}">'
            f'<button type="button">阅读</button></a>'
            if has_md
            # "题录有了、正文还没抓" and "抓了但没转成 md" are different states; both used to
            # read as "无 md", which told the user nothing about what to do next (0.20.4).
            else (
                '<span class="sub">未抓正文</span>'
                if status == "known"
                else '<span class="sub">无 md</span>'
            )
        )
        # Acceptance gap G3a/P6: the /do/open-* routes in server.py worked, but no page
        # ever posted to them, so opening a file meant copying the path by hand. These
        # plain forms wire each row back to those routes, gated on the same flags as
        # 阅读/快照: a missing file offers nothing to click, not a button that always fails.
        mhtml = (
            f'<a class="inline" href="/doc/{quote(slug, safe="")}/snapshot" target="_blank">'
            f'<button type="button">快照</button></a>'
            if record.get("hasMhtml")
            else ""
        )
        open_md = (
            f'<form class="inline" method="post" action="/do/open-md">'
            f'<input type="hidden" name="slug" value="{slug}">'
            f"<button>打开 md</button></form>"
            if has_md
            else ""
        )
        open_mhtml = (
            f'<form class="inline" method="post" action="/do/open-mhtml">'
            f'<input type="hidden" name="slug" value="{slug}">'
            f"<button>打开 mhtml</button></form>"
            if record.get("hasMhtml")
            else ""
        )
        open_folder = (
            f'<form class="inline" method="post" action="/do/open-folder">'
            f'<input type="hidden" name="path" value="{escape(str(record.get("path") or ""))}">'
            f"<button>打开文件夹</button></form>"
        )
        rows.append(
            f"<tr><td><code>{doi}</code></td><td>{title}</td>"
            f'<td class="num">{escape(str(record.get("year") or ""))}</td>'
            f"<td>{escape(str(record.get('channel') or ''))}</td>"
            f'<td class="num">{human_bytes(int(record.get("bytes") or 0))}</td>'
            f'<td class="num">{record.get("figures")}</td>'
            f"<td>{escape(str(record.get('capturedAt') or '')[:16].replace('T', ' '))}</td>"
            f"<td>{read} {open_md} {mhtml} {open_mhtml} {open_folder}</td></tr>"
        )
    head = [
        "<h2>本地库</h2>",
        f'<p class="notice">已在系统里打开：{escape(opened)}</p>' if opened else "",
        f'<p class="notice bad">打开失败：{escape(failed)}</p>' if failed else "",
        '<p class="hint">每个 DOI 对应一个目录，DOI 中的 <code>/</code> 以 <code>_</code> 表示。</p>',
        '<div class="toolbar">',
        f'<form class="inline" method="get" action="/"><input type="hidden" name="tab" value="library">'
        f'<input type="search" name="q" value="{escape(query)}" placeholder="搜索 DOI / 标题 / 年份 / 渠道"> '
        f"<button>搜索</button></form>",
        "</div>",
        _pager(
            page, pages, total, "tab=library" + (f"&amp;q={quote(query)}" if query else ""), size
        ),
    ]
    tail = _render_unclaimed(pending, unclaimed_root, legacy, legacy_root) + render_inbox(
        inbox_groups, inbox_root, batches, batches_root, legacy_batches
    )
    if not rows:
        head.append('<p class="hint">没有匹配的条目。</p>')
        return _shell("本地库", root, tab, "".join(head) + tail)
    table = (
        '<table><thead><tr><th>DOI / 文件夹</th><th>标题</th><th class="num">年份</th><th>渠道</th>'
        '<th class="num">占用</th><th class="num">图</th><th>抓取时间</th><th>操作</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table>"
    )
    return _shell("本地库", f"共 {total} 篇", tab, "".join(head) + table + tail)


def _render_unclaimed(
    pending: Sequence[Mapping[str, Any]],
    root: str,
    legacy: int,
    legacy_root: str,
) -> str:
    """What is captured but not in the library yet, plus what an older build left behind.

    Two separate paragraphs on purpose (ADR 0045): an unclaimed capture is a paper waiting for
    the user's decision, while a folder still under the retired `pages/` layout belongs to an
    older release and needs `wensu library import`. Merging them into one "others" bucket would
    make the page unable to say which action applies.
    """

    parts: list[str] = ["<h2>未认领区</h2>"]
    if not pending:
        parts.append('<p class="hint">没有待认领的抓取。</p>')
    else:
        parts.append(
            '<p class="hint">这些抓到了正文，但库里没有它们的 bib 题录，所以<b>没有</b>进文献库。'
            f'认出哪篇要收，先问过用户，再 <code>library(action="claim")</code> 或 '
            f"<code>wensu library claim &lt;doi&gt;</code>。目录：<code>{escape(root)}</code></p>"
        )
        rows = []
        for item in pending:
            doi = escape(str(item.get("doi") or ""))
            title = escape(str(item.get("page_title") or "（无页面标题）"))
            when = escape(str(item.get("captured_at") or "")[:16].replace("T", " "))
            slug = escape(str(item.get("slug") or ""))
            folder = escape(str(item.get("path") or ""))
            # The routes already resolve a slug across library → unclaimed → legacy
            # (`ui.find_capture`), so the capture is readable and openable today; without these
            # links the section was a dead list (0.20.4).
            actions = [
                f'<a class="inline" href="/doc/{quote(slug, safe="")}"><button type="button">阅读</button></a>'
                if item.get("has_md")
                else '<span class="sub">无 md</span>',
                f'<form class="inline" method="post" action="/do/open-folder">'
                f'<input type="hidden" name="path" value="{folder}">'
                f"<button>打开文件夹</button></form>",
            ]
            rows.append(
                f"<tr><td>{doi}</td><td>{title}</td><td>{when}</td><td>{''.join(actions)}</td></tr>"
            )
        parts.append(
            "<table><thead><tr><th>DOI</th><th>页面标题</th><th>抓取时间</th><th>操作</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        )
    if legacy:
        parts.append(
            f'<p class="notice bad">还有 {legacy} 个旧结构的目录在 <code>{escape(legacy_root)}</code>'
            "：0.19.23 之前抓的都落在那里，界面与库里都看不到。运行 "
            f"<code>wensu library import &lt;该目录&gt;</code> 把它们搬进未认领区。</p>"
        )
    return "".join(parts)


def render_tools(
    tools: Iterable[Mapping[str, Any]],
    recommended: Sequence[str],
    warnings: Sequence[str],
    tab: str = "tools",
    saved: bool = False,
    skills: Sequence[Mapping[str, str]] = (),
) -> str:
    tools = list(tools)
    enabled = [tool for tool in tools if tool.get("enabled")]
    cost = sum(int(tool.get("tokens") or 0) for tool in enabled)
    rows = "".join(
        f'<tr><td><input type="checkbox" name="tools" value="{escape(str(tool["name"]))}"'
        f"{' checked' if tool.get('enabled') else ''}></td>"
        f"<td><code>{escape(str(tool['name']))}</code></td>"
        f"<td>{escape(str(tool.get('purpose') or ''))}</td>"
        f'<td class="num">{tool.get("tokens")}</td></tr>'
        for tool in tools
    )
    notice = (
        '<p class="notice">已保存。重启 DSH 里的 wensu 插件（或重启 DSH）后，工具开关才生效。</p>'
        if saved
        else ""
    )
    warn = f'<p class="hint bad">{escape("；".join(warnings))}</p>' if warnings else ""
    # A second, non-nested form posts the recommended set straight back to /do/tools:
    # one click instead of re-ticking the checkboxes by hand (acceptance gap P6).
    restore = (
        '<form method="post" action="/do/tools">'
        + "".join(
            f'<input type="hidden" name="tools" value="{escape(name)}">' for name in recommended
        )
        + "<button>恢复推荐组合</button></form>"
    )
    body = f"""<h2>工具</h2>
<p class="hint">关闭的工具不再注册给 agent，因而不再计入每次请求的固定前缀；命令行不受影响。</p>
{notice}{warn}
<form method="post" action="/do/tools">
<p class="hint">已启用 {len(enabled)}/{len(tools)} · 常驻 ≈{cost} tokens</p>
<table><thead><tr><th>开</th><th>工具</th><th>用途</th><th class="num">常驻≈tokens</th></tr></thead>
<tbody>{rows}</tbody></table>
<div class="toolbar" style="margin-top:12px">
<button class="primary">保存</button>
<span class="sub">推荐组合：{escape(", ".join(recommended))}</span>
</div></form>
{restore}
<h3 style="margin:22px 0 4px; font-size:14px">内置技能（不是工具）</h3>
<p class="hint">技能是文件：仅在 agent 判断需要时读入上下文，不产生常驻开销，因此不提供开关。
工具则在每次请求中占用固定前缀，这也是上表列出 token 数的原因。</p>
{_skill_rows(skills)}"""
    return _shell("工具", "MCP", tab, body)


def _skill_rows(skills: Sequence[Mapping[str, str]]) -> str:
    if not skills:
        return '<p class="sub">当前安装未包含技能文件。</p>'
    rows = "".join(
        f"<tr><td><code>{escape(str(skill.get('name') or ''))}</code></td>"
        f"<td>{escape(str(skill.get('description') or ''))}</td>"
        f"<td><code>{escape(str(skill.get('path') or ''))}</code></td></tr>"
        for skill in skills
    )
    return (
        "<table><thead><tr><th>技能</th><th>何时会被读到</th><th>路径</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def render_capture(
    values: Mapping[str, Any],
    warnings: Sequence[str],
    tab: str = "capture",
    saved: bool = False,
) -> str:
    figures = str(values.get("figures") or "cdp")
    options = "".join(
        f'<option value="{value}"{" selected" if value == figures else ""}>{label}</option>'
        for value, label in (
            ("cdp", "开启（CDP，图片存进 assets/）"),
            ("off", "关闭（md 里只留远程链接）"),
        )
    )
    notice = '<p class="notice">已保存，下一次 page_read 生效。</p>' if saved else ""
    warn = f'<p class="hint bad">{escape("；".join(warnings))}</p>' if warnings else ""
    root = escape(str(values.get("libraryRoot") or ""))
    pages = escape(str(values.get("pagesRoot") or ""))
    mode = str(values.get("wosMode") or "export")
    batch = escape(str(values.get("fetchPerBatch") or 500))
    capture_pages = escape(str(values.get("capturePages") or 4))
    mode_options = "".join(
        f'<option value="{value}"{" selected" if value == mode else ""}>{label}</option>'
        for value, label in (
            ("export", "导出 BibTeX（单次 ≤500 条，可续取）"),
            ("capture", "直接抓取（≤4 页，200 条）"),
        )
    )
    body = f"""<h2>设置</h2>
<p class="hint">以下设置直接影响抓取行为：检索方式与抓取量决定网页端的读取范围，
抓图开关决定 <code>page_read</code> 是否附带 <code>assets</code>，文献目录决定新抓取的保存位置。</p>
{notice}{warn}
<form method="post" action="/do/capture">
<div class="grid">
  <div class="card"><h3>检索方式</h3><select name="wosMode">{mode_options}</select>
    <div class="sub">导出 BibTeX：单次最多 500 条，逐批续取；影响因子取自本地 JCR 库。
    直接抓取：单次最多 4 页、200 条；影响因子取自站点显示值。
    导出最多等待约两分半（每 15 秒检查一次下载状态，成功以文件落地为准）。
    两种方式都返回摘要。两种方式都可先按站点排序再读取（多 2 次额度）；影响因子：导出模式取自本地 JCR 库，抓取模式取自站点显示值。</div></div>
  <div class="card"><h3>抓取量</h3>
    <label class="sub">单批条数（导出模式，100–500）<input type="number" name="fetchPerBatch"
      min="100" max="500" value="{batch}"></label>
    <label class="sub">抓取页数（抓取模式，1–4）<input type="number" name="capturePages"
      min="1" max="4" value="{capture_pages}"></label>
    <div class="sub">网页端按此范围读取，返回前在本地按年份、影响因子、被引次数筛选。
    同一检索式累计读取上限为 5000 条。</div></div>
  <div class="card"><h3>抓图</h3><select name="figures">{options}</select>
    <div class="sub">关闭时 Markdown 仅保留远程图片链接；开启时图片保存到
    <code>&lt;文献目录&gt;/&lt;DOI&gt;/assets/</code>，Markdown 使用本地路径，且不额外消耗额度。</div></div>
  <div class="card"><h3>文献目录</h3>
    <input type="text" name="libraryRoot" style="width:100%" value="{root}"
           placeholder="{pages}">
    <div class="sub">留空表示使用默认目录 <code>{pages}</code>。修改后仅影响新抓取的文献，
    已有文献保持原位。</div></div>
</div>
<div class="toolbar" style="margin-top:14px"><button class="primary">保存</button></div>
</form>"""
    return _shell("设置", "settings", tab, body)


def render_clean(
    records: Sequence[Mapping[str, Any]],
    selected: set[str],
    tab: str = "clean",
    message: str = "",
    page: int = 1,
    size: int = 20,
    confirm_items: Sequence[Mapping[str, Any]] = (),
    writable: bool = True,
) -> str:
    total = len(records)
    pages = max(1, (total + size - 1) // size)
    page = min(max(1, page), pages)
    window = records[(page - 1) * size : page * size]
    rows = "".join(
        f'<tr><td><input type="checkbox" name="slugs" value="{escape(str(record.get("slug") or ""))}"'
        f"{' checked' if str(record.get('slug')) in selected else ''}></td>"
        f"<td><code>{escape(str(record.get('doi') or record.get('slug') or ''))}</code></td>"
        f"<td>{escape(str(record.get('title') or '（无标题）'))}</td>"
        f'<td class="num">{human_bytes(int(record.get("bytes") or 0))}</td></tr>'
        for record in window
    )
    notice = f'<p class="notice">{escape(message)}</p>' if message else ""
    if not writable:
        notice += (
            '<p class="notice bad">当前进程对文献目录没有写权限，删除一定会失败。'
            "请在你自己的终端窗口里运行 wensu ui，再刷新本页。</p>"
        )
    # Which slugs this page shows: the server can then tell "unchecked here" from
    # "selected on another page" when a form comes back without JavaScript.
    page_hidden = "".join(
        f'<input type="hidden" name="page_slugs" value="{escape(str(record.get("slug") or ""))}">'
        for record in window
    )
    if confirm_items:
        # Same page, one button more: the click turns "删除选中" into "确认 / 取消" instead of
        # sending the user to another screen.
        paths = "".join(
            f"<tr><td><code>{escape(str(item['path']))}</code></td>"
            f'<td class="num">{human_bytes(int(item.get("bytes") or 0))}</td></tr>'
            for item in confirm_items
        )
        hidden = "".join(
            f'<input type="hidden" name="slugs" value="{escape(str(item["slug"]))}">'
            for item in confirm_items
        )
        total_bytes = sum(int(item.get("bytes") or 0) for item in confirm_items)
        toolbar = f"""<div class="toolbar" style="margin-bottom:10px">
<form method="post" action="/do/clean" style="display:inline">
{hidden}<input type="hidden" name="confirm" value="DELETE">
<button class="primary">确认删除 {len(list(confirm_items))} 项（{human_bytes(total_bytes)}）</button>
</form>
<a href="/?tab=clean"><button type="button">取消</button></a>
</div>"""
        listing = (
            '<table><thead><tr><th>将删除的绝对路径</th><th class="num">占用</th></tr></thead>'
            f"<tbody>{paths}</tbody></table>"
        )
    else:
        toolbar = f"""<div class="toolbar" style="margin-bottom:10px">
<button name="action" value="select-page">全选本页</button>
<button name="action" value="select-all">全选所有（{total}）</button>
<button name="action" value="clear">清空选择</button>
<button name="action" value="plan" class="primary">删除选中（已选 {len(selected)} 篇）</button>
</div>"""
        listing = ""
    body = f"""<h2>清理</h2>
<p class="hint">勾选要删除的条目，点击「删除选中」后出现确认与取消按钮，确认后执行删除。</p>
<p class="hint">这里只处理 <b>0.19.23 之前的旧目录</b>。文献库（<code>papers/</code>）与未认领区
（<code>pending/</code>）不在这里删除：前者用 <code>wensu library</code> 维护，后者用
<code>wensu library pending --clear</code> 或库页的入口。</p>
{notice}
{_pager(page, pages, total, "tab=clean", size)}
<form method="post" action="/do/clean-select">
<input type="hidden" name="page" value="{page}"><input type="hidden" name="size" value="{size}">
{page_hidden}
{toolbar}
<table><thead><tr><th>选</th><th>DOI / 文件夹</th><th>标题</th><th class="num">占用</th></tr></thead>
<tbody>{rows or '<tr><td colspan="4" class="hint">本地库是空的。</td></tr>'}</tbody></table>
</form>
{listing}"""
    return _shell("清理", "local", tab, body)


def render_confirm(
    items: Sequence[Mapping[str, Any]],
    rejected: Sequence[Mapping[str, str]],
    total_bytes: int,
    action: str = "/do/clean",
    heading: str = "确认删除",
    note: str = "",
    extra_hidden: Mapping[str, str] | None = None,
) -> str:
    listing = "".join(
        f"<tr><td><code>{escape(str(item['path']))}</code></td>"
        f'<td class="num">{human_bytes(int(item.get("bytes") or 0))}</td></tr>'
        for item in items
    )
    refused = "".join(
        f'<tr><td class="bad">已拒绝：<code>{escape(str(item.get("slug")))}</code></td>'
        f'<td class="num">{escape(str(item.get("reason") or ""))}</td></tr>'
        for item in rejected
    )
    hidden = "".join(
        f'<input type="hidden" name="slugs" value="{escape(str(item["slug"]))}">' for item in items
    )
    extra = "".join(
        f'<input type="hidden" name="{escape(name)}" value="{escape(value)}">'
        for name, value in (extra_hidden or {}).items()
    )
    body = f"""<h2>{escape(heading)}</h2>
<p class="hint">以下内容将被永久删除，无法恢复。</p>
<p class="hint">{escape(note)}</p>
<table><thead><tr><th>位置</th><th class="num">占用</th></tr></thead>
<tbody>{listing}{refused}</tbody></table>
<p class="hint">合计 {len(list(items))} 项 · {human_bytes(total_bytes)}。</p>
<form method="post" action="{action}">
{hidden}{extra}<input type="hidden" name="confirm" value="DELETE">
<div class="toolbar"><button class="primary">确认删除 {len(list(items))} 项</button>
<a href="/?tab=clean"><button type="button">取消</button></a></div>
</form>"""
    return _shell(heading, "cleanup", "clean", body)


def render_document(
    title: str,
    slug: str,
    body_html: str,
    source: str,
    truncated: bool,
    has_mhtml: bool,
    folder: str,
) -> str:
    # Acceptance gap G3a/P6: the /do/open-* routes work, so the page posts to them with
    # plain forms. `folder` is the resolved pages/<slug> path the caller already computed;
    # 打开 md/文件夹 need no gate (the page renders only when the directory and
    # md/page.md exist), 打开 mhtml is gated like the snapshot link above it.
    actions = []
    if has_mhtml:
        actions.append(
            f'<a class="inline" href="/doc/{quote(slug, safe="")}/snapshot" target="_blank">'
            f'<button type="button">看网页快照</button></a>'
        )
        actions.append(
            f'<form class="inline" method="post" action="/do/open-mhtml">'
            f'<input type="hidden" name="slug" value="{escape(slug)}">'
            f"<button>打开 mhtml</button></form>"
        )
    actions.append(
        f'<form class="inline" method="post" action="/do/open-md">'
        f'<input type="hidden" name="slug" value="{escape(slug)}">'
        f"<button>打开 md</button></form>"
    )
    actions.append(
        f'<form class="inline" method="post" action="/do/open-folder">'
        f'<input type="hidden" name="path" value="{escape(folder)}">'
        f"<button>打开文件夹</button></form>"
    )
    note = '<p class="notice">内容较长，仅显示前 400,000 个字符。</p>' if truncated else ""
    body = f"""<h2>{escape(title)}</h2>
<p class="hint">{escape(source)}</p>
<div class="toolbar">
{"".join(actions)}
<a href="/?tab=library"><button type="button">返回本地库</button></a>
</div>
{note}
<article class="doc">{body_html}</article>"""
    return _shell(title, "本地文献", "library", body)


def render_notice(title: str, message: str, hint: str = "") -> str:
    """Feedback page for an action whose OS effect cannot be seen from the browser."""

    body = f'<h2>{escape(title)}</h2><p class="notice">{escape(message)}</p>'
    if hint:
        body += f'<p class="hint">{escape(hint)}</p>'
    body += '<div class="toolbar"><a href="/?tab=library"><button type="button">返回本地库</button></a></div>'
    return _shell(title, "", "library", body)


def redirect(target: str) -> str:
    return f'<meta http-equiv="refresh" content="0;url={quote(target, safe="?=&/")}">'
