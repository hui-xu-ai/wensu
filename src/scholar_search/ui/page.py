"""The one page the local UI serves, with no build step and no dependencies.

Kept as a Python string so the wheel needs no asset plumbing: a missing static file
would be a silent 404 in the browser, which is exactly the class of bug that made the
extension assets get shipped out of date.

The embedded HTML/CSS/JS keeps its natural line breaks, so the 100-column rule would
only force meaningless concatenations here.
"""

# ruff: noqa: E501

from __future__ import annotations

PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>文溯 · 设置与本地库</title>
<style>
:root {
  --bg: #ffffff; --fg: #1b1f24; --muted: #5c6672; --line: #e3e7ec;
  --card: #f7f8fa; --accent: #247bbf; --warn: #b26b00; --bad: #b3261e;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #14171a; --fg: #e6e9ed; --muted: #9aa4af; --line: #2a2f35;
    --card: #1b1f23; --accent: #5aa9e6; --warn: #e0a44a; --bad: #ef7a72;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 14px/1.55 "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
}
header {
  display: flex; align-items: baseline; gap: 12px;
  padding: 18px 24px; border-bottom: 1px solid var(--line);
}
header h1 { margin: 0; font-size: 17px; font-weight: 600; }
header .ver { color: var(--muted); font-size: 12px; }
main { display: grid; grid-template-columns: 168px 1fr; gap: 0; min-height: calc(100vh - 62px); }
nav { border-right: 1px solid var(--line); padding: 14px 10px; }
nav button {
  display: block; width: 100%; text-align: left; padding: 8px 10px; margin-bottom: 4px;
  border: 0; border-radius: 8px; background: transparent; color: var(--fg);
  font: inherit; cursor: pointer;
}
nav button[aria-current="true"] { background: var(--card); font-weight: 600; }
section { padding: 20px 24px; display: none; }
section[data-active="true"] { display: block; }
h2 { margin: 0 0 4px; font-size: 15px; }
.hint { color: var(--muted); margin: 0 0 16px; font-size: 13px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
.card h3 { margin: 0 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
.card .big { font-size: 20px; font-weight: 600; }
.card .sub { color: var(--muted); font-size: 12px; }
.ok { color: var(--accent); } .warn { color: var(--warn); } .bad { color: var(--bad); }
table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }
th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 500; white-space: nowrap; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
tr:hover td { background: var(--card); }
button.act {
  border: 1px solid var(--line); background: var(--bg); color: var(--fg);
  border-radius: 7px; padding: 4px 9px; font: inherit; cursor: pointer;
}
button.act:hover { border-color: var(--accent); color: var(--accent); }
button.primary { background: var(--accent); border-color: var(--accent); color: #fff; padding: 7px 14px; border-radius: 8px; }
input[type="search"], input[type="text"] {
  padding: 7px 10px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--bg); color: var(--fg); font: inherit; min-width: 220px;
}
.toolbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 6px; }
.empty { color: var(--muted); padding: 26px 0; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
footer { color: var(--muted); font-size: 12px; padding: 12px 24px; border-top: 1px solid var(--line); }
</style>
</head>
<body>
<header>
  <h1>文溯 · 设置与本地库</h1>
  <span class="ver" id="ver">读取中…</span>
</header>
<main>
  <nav>
    <button data-tab="overview" aria-current="true">概览</button>
    <button data-tab="library">本地库</button>
    <button data-tab="tools">工具</button>
    <button data-tab="clean">清理</button>
  </nav>

  <section data-tab="overview" data-active="true">
    <h2>概览</h2>
    <p class="hint">版本、桥接与额度。数据来自 <code>wensu doctor</code> 与本地状态文件。</p>
    <div class="grid" id="overview"></div>
  </section>

  <section data-tab="library">
    <h2>本地库</h2>
    <p class="hint">一个 DOI 一个文件夹，<code>/</code> 已替换为 <code>_</code>。文件用系统默认程序打开。</p>
    <div class="toolbar">
      <input type="search" id="q" placeholder="搜索 DOI / 标题 / 年份 / 渠道">
      <button class="act" id="refresh">刷新</button>
      <button class="act" id="open-root">打开文献文件夹</button>
      <span class="sub" id="libstats"></span>
    </div>
    <table id="libtable">
      <thead><tr>
        <th>DOI / 文件夹</th><th>标题</th><th class="num">年份</th><th>渠道</th>
        <th class="num">占用</th><th class="num">图</th><th>抓取时间</th><th>操作</th>
      </tr></thead>
      <tbody></tbody>
    </table>
    <p class="empty" id="libempty" hidden>还没有抓取过文献。</p>
  </section>

  <section data-tab="tools">
    <h2>工具</h2>
    <p class="hint">开关要等实现下一步：现在先显示已经挂上的工具与各自的常驻成本。</p>
    <div id="tools"></div>
  </section>

  <section data-tab="clean">
    <h2>清理</h2>
    <p class="hint">按 DOI 删除本地结果。删除前会列出绝对路径，并要求输入 DELETE 确认。</p>
    <p class="empty">下一步实现。</p>
  </section>
</main>
<footer>只监听 127.0.0.1；关闭本页不影响命令行与 MCP。</footer>

<script>
const token = sessionStorage.getItem('wensu-token') || new URLSearchParams(location.search).get('t') || '';
if (token) sessionStorage.setItem('wensu-token', token);

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { 'X-Wensu-Token': token, 'content-type': 'application/json', ...(options.headers || {}) },
  });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}

const bytes = (n) => n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

function card(title, big, sub, tone = '') {
  return `<div class="card"><h3>${title}</h3><div class="big ${tone}">${esc(big)}</div><div class="sub">${esc(sub)}</div></div>`;
}

async function loadStatus() {
  const s = await api('/api/status');
  document.getElementById('ver').textContent = `CLI ${s.cli} · 扩展 ${s.extension ?? '未检测'} · bundle ${s.bundle ?? '未安装'}`;
  const tone = s.verdict === 'ok' ? 'ok' : s.verdict === 'mismatch' ? 'bad' : 'warn';
  document.getElementById('overview').innerHTML = [
    card('版本对齐', s.verdict, `CLI ${s.cli} / 扩展 ${s.extension ?? '?'} / bundle ${s.bundle ?? '?'}`, tone),
    card('桥接', s.bridge.alive ? '已连接' : '未连接', s.bridge.alive ? `PID ${s.bridge.pid} · 端口 ${s.bridge.port}` : '浏览器扩展未在运行', s.bridge.alive ? 'ok' : 'warn'),
    card('今日额度', `${s.quota.remaining} / ${s.quota.limit}`, s.quota.cooldown_until ? `冷却至 ${s.quota.cooldown_until}` : '无冷却', s.quota.cooldown_until ? 'bad' : ''),
    card('本地库', `${s.library.count} 篇`, `占用 ${bytes(s.library.bytes)}`, ''),
  ].join('');
}

let cached = [];
function renderLibrary() {
  const q = document.getElementById('q').value.trim().toLowerCase();
  const rows = cached.filter((r) => !q || [r.doi, r.title, r.year, r.channel, r.slug].some((v) => String(v ?? '').toLowerCase().includes(q)));
  const tbody = document.querySelector('#libtable tbody');
  tbody.innerHTML = rows.map((r) => `<tr>
    <td><code>${esc(r.doi || r.slug)}</code></td>
    <td>${esc(r.title || '（无标题）')}</td>
    <td class="num">${esc(r.year || '')}</td>
    <td>${esc(r.channel || '')}</td>
    <td class="num">${bytes(r.bytes)}</td>
    <td class="num">${r.figures}</td>
    <td>${esc((r.capturedAt || '').slice(0, 16).replace('T', ' '))}</td>
    <td><button class="act" data-open="${esc(r.path)}">打开文件夹</button></td>
  </tr>`).join('');
  document.getElementById('libempty').hidden = rows.length > 0;
  const total = cached.reduce((n, r) => n + r.bytes, 0);
  document.getElementById('libstats').textContent = `${cached.length} 篇 · ${bytes(total)}`;
}

async function loadLibrary() {
  const data = await api('/api/library');
  cached = data.records;
  renderLibrary();
}

document.addEventListener('click', async (event) => {
  const tab = event.target.closest('nav button');
  if (tab) {
    for (const button of document.querySelectorAll('nav button')) button.setAttribute('aria-current', String(button === tab));
    for (const section of document.querySelectorAll('section')) section.dataset.active = String(section.dataset.tab === tab.dataset.tab);
    if (tab.dataset.tab === 'library') await loadLibrary().catch(showError);
    return;
  }
  const open = event.target.closest('[data-open]');
  if (open) {
    try { await api('/api/open-folder', { method: 'POST', body: JSON.stringify({ path: open.dataset.open }) }); }
    catch (error) { alert(`打不开：${error.message}`); }
  }
});

document.getElementById('refresh').addEventListener('click', () => loadLibrary().catch(showError));
document.getElementById('q').addEventListener('input', renderLibrary);
document.getElementById('open-root').addEventListener('click', async () => {
  try { await api('/api/open-folder', { method: 'POST', body: JSON.stringify({ path: '' }) }); }
  catch (error) { alert(`打不开：${error.message}`); }
});

function showError(error) {
  document.getElementById('ver').textContent = `出错：${error.message}`;
}

loadStatus().catch(showError);
loadLibrary().catch(showError);
loadTools().catch(() => {});
async function loadTools() {
  const data = await api('/api/tools');
  document.getElementById('tools').innerHTML = `<table><thead><tr><th>工具</th><th>用途</th><th class="num">常驻≈tokens</th></tr></thead><tbody>
    ${data.tools.map((t) => `<tr><td><code>${esc(t.name)}</code></td><td>${esc(t.purpose)}</td><td class="num">${t.tokens}</td></tr>`).join('')}
  </tbody></table><p class="hint">合计 ${data.tools.reduce((n, t) => n + t.tokens, 0)} tokens（每次请求都要付，命中缓存时约十分之一）。</p>`;
}
</script>
</body>
</html>
"""
