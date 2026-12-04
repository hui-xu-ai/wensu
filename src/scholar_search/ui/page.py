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
    <button data-tab="capture">抓取与保存</button>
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
    <p class="hint">关掉的工具不再注册给 agent，也就不再占用每次请求的前缀；命令行始终可用。</p>
    <div class="toolbar">
      <span class="sub" id="toolstats"></span>
      <button class="act" id="tools-recommend">恢复推荐集合</button>
      <button class="primary" id="tools-save">保存</button>
    </div>
    <div id="tools"></div>
    <p class="hint" id="tools-msg"></p>
  </section>

  <section data-tab="capture">
    <h2>抓取与保存</h2>
    <p class="hint">参数存进 <code>state/settings.json</code>，下一次抓取生效。</p>
    <div class="grid">
      <div class="card">
        <h3>图片抓取</h3>
        <select id="figures">
          <option value="cdp">CDP（推荐，最全）</option>
          <option value="mhtml">MHTML 兜底</option>
          <option value="off">关闭（只转文字）</option>
        </select>
      </div>
      <div class="card">
        <h3>附加调试器</h3>
        <label><input type="checkbox" id="cdpAttach"> CDP 抓图时挂调试器</label>
        <div class="sub">验证页上会自动 detach</div>
      </div>
      <div class="card">
        <h3>采集窗口 (ms)</h3>
        <input type="number" id="settleMs" min="300" max="3000" step="100">
        <div class="sub">有图没响应时，等这么久再采一次</div>
      </div>
      <div class="card">
        <h3>保存位置</h3>
        <input type="text" id="libraryRoot" placeholder="留空＝默认 pages 目录" style="min-width:0;width:100%">
        <div class="sub" id="libraryRootNow"></div>
      </div>
      <div class="card">
        <h3>保留历史</h3>
        <label><input type="checkbox" id="keepHistory"> 同一 DOI 再抓时归档旧结果</label>
      </div>
    </div>
    <div class="toolbar" style="margin-top:14px">
      <button class="primary" id="capture-save">保存</button>
      <span class="sub" id="capture-msg"></span>
    </div>
  </section>

  <section data-tab="clean">
    <h2>清理</h2>
    <p class="hint">按 DOI 删除本地结果。删除前先出清单（含绝对路径），要输入 <code>DELETE</code> 才会真的删。</p>
    <div class="toolbar">
      <button class="act" id="clean-plan">生成清单</button>
      <input type="text" id="clean-confirm" placeholder="输入 DELETE 确认" aria-label="确认删除">
      <button class="primary" id="clean-run">执行清理</button>
      <span class="sub" id="clean-msg"></span>
    </div>
    <div id="clean-pick"></div>
    <div id="clean-preview"></div>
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
    <td>
      <button class="act" data-md="${esc(r.slug)}" ${r.hasMd ? '' : 'disabled'}>打开 md</button>
      <button class="act" data-doi="${esc(r.doi || r.slug)}">复制 DOI</button>
      <button class="act" data-pathcopy="${esc(r.path)}">复制路径</button>
      <button class="act" data-open="${esc(r.path)}">文件夹</button>
    </td>
  </tr>`).join('');
  document.getElementById('libempty').hidden = rows.length > 0;
  const total = cached.reduce((n, r) => n + r.bytes, 0);
  document.getElementById('libstats').textContent = `${cached.length} 篇 · ${bytes(total)}`;
}

async function loadLibrary() {
  const data = await api('/api/library');
  cached = data.records;
  renderLibrary();
  renderCleanPick();
}

document.addEventListener('click', async (event) => {
  const tab = event.target.closest('nav button');
  if (tab) {
    for (const button of document.querySelectorAll('nav button')) button.setAttribute('aria-current', String(button === tab));
    for (const section of document.querySelectorAll('section')) section.dataset.active = String(section.dataset.tab === tab.dataset.tab);
    if (tab.dataset.tab === 'library') await loadLibrary().catch(showError);
    return;
  }
  const md = event.target.closest('[data-md]');
  if (md) {
    try { await api('/api/open-file', { method: 'POST', body: JSON.stringify({ slug: md.dataset.md }) }); }
    catch (error) { alert(`打不开：${error.message}`); }
    return;
  }
  const doi = event.target.closest('[data-doi]');
  if (doi) {
    try { await navigator.clipboard.writeText(doi.dataset.doi); doi.textContent = '已复制'; }
    catch (error) { alert(`复制失败：${error.message}`); }
    return;
  }
  const copy = event.target.closest('[data-pathcopy]');
  if (copy) {
    try { await navigator.clipboard.writeText(copy.dataset.pathcopy); copy.textContent = '已复制'; }
    catch (error) { alert(`复制失败：${error.message}`); }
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
loadCapture().catch(() => {});

let toolRows = [];
let recommended = [];

function renderTools() {
  const enabled = toolRows.filter((tool) => tool.enabled);
  const cost = enabled.reduce((sum, tool) => sum + tool.tokens, 0);
  document.getElementById('toolstats').textContent = `已启用 ${enabled.length}/${toolRows.length} · 常驻 ≈${cost} tokens`;
  document.getElementById('tools').innerHTML = `<table><thead><tr>
      <th>开</th><th>工具</th><th>用途</th><th class="num">常驻≈tokens</th>
    </tr></thead><tbody>${toolRows.map((tool, index) => `<tr>
      <td><input type="checkbox" data-tool="${index}" ${tool.enabled ? 'checked' : ''} aria-label="启用 ${esc(tool.name)}"></td>
      <td><code>${esc(tool.name)}</code></td>
      <td>${esc(tool.purpose)}</td>
      <td class="num">${tool.tokens}</td>
    </tr>`).join('')}</tbody></table>`;
}

async function loadTools() {
  const data = await api('/api/tools');
  toolRows = data.tools;
  recommended = data.recommended;
  renderTools();
  if (data.warnings && data.warnings.length) document.getElementById('tools-msg').textContent = data.warnings.join('；');
}

document.addEventListener('change', (event) => {
  const box = event.target.closest('[data-tool]');
  if (!box) return;
  toolRows[Number(box.dataset.tool)].enabled = box.checked;
  renderTools();
});

document.getElementById('tools-recommend').addEventListener('click', () => {
  for (const tool of toolRows) tool.enabled = recommended.includes(tool.name);
  renderTools();
});

document.getElementById('tools-save').addEventListener('click', async () => {
  const msg = document.getElementById('tools-msg');
  msg.textContent = '保存中…';
  try {
    const result = await api('/api/settings', {
      method: 'PUT',
      body: JSON.stringify({ patch: { mcpTools: toolRows.filter((tool) => tool.enabled).map((tool) => tool.name) } }),
    });
    msg.textContent = result.warnings.length ? result.warnings.join('；') : (result.restartHint || '已保存');
  } catch (error) {
    msg.textContent = `保存失败：${error.message}`;
  }
});

async function loadCapture() {
  const data = await api('/api/settings');
  const value = data.settings;
  document.getElementById('figures').value = value.figures;
  document.getElementById('cdpAttach').checked = Boolean(value.cdpAttach);
  document.getElementById('settleMs').value = value.settleMs;
  document.getElementById('libraryRoot').value = value.libraryRoot || '';
  document.getElementById('keepHistory').checked = Boolean(value.keepHistory);
  document.getElementById('libraryRootNow').textContent = value.libraryRoot ? '当前：自定义目录' : '当前：默认 pages 目录';
  if (data.warnings.length) document.getElementById('capture-msg').textContent = data.warnings.join('；');
}

document.getElementById('capture-save').addEventListener('click', async () => {  const msg = document.getElementById('capture-msg');
  msg.textContent = '保存中…';
  const patch = {
    figures: document.getElementById('figures').value,
    cdpAttach: document.getElementById('cdpAttach').checked,
    settleMs: Number(document.getElementById('settleMs').value) || 800,
    libraryRoot: document.getElementById('libraryRoot').value.trim(),
    keepHistory: document.getElementById('keepHistory').checked,
  };
  try {
    const result = await api('/api/settings', { method: 'PUT', body: JSON.stringify({ patch }) });
    msg.textContent = result.warnings.length ? result.warnings.join('；') : '已保存';
  } catch (error) {
    msg.textContent = `保存失败：${error.message}`;
  }
});
document.getElementById('clean-plan').addEventListener('click', async () => {
  const msg = document.getElementById('clean-msg');
  const picked = [...document.querySelectorAll('[data-pick]:checked')].map((box) => box.dataset.pick);
  if (!picked.length) { msg.textContent = '先勾选要删的条目'; return; }
  msg.textContent = '生成清单…';
  try {
    const plan = await api('/api/clean/plan', { method: 'POST', body: JSON.stringify({ slugs: picked }) });
    document.getElementById('clean-preview').innerHTML = `<table><thead><tr>
        <th>将删除</th><th class="num">占用</th></tr></thead><tbody>
        ${plan.items.map((item) => `<tr><td><code>${esc(item.path)}</code></td><td class="num">${bytes(item.bytes)}</td></tr>`).join('')}
        ${plan.rejected.map((item) => `<tr><td class="bad">已拒绝：<code>${esc(item.slug)}</code></td><td class="num">${esc(item.reason)}</td></tr>`).join('')}
      </tbody></table><p class="hint">合计 ${plan.count} 项 · ${bytes(plan.bytes)}。不可恢复，但可以重新抓取。</p>`;
    msg.textContent = '';
  } catch (error) {
    msg.textContent = `生成失败：${error.message}`;
  }
});

document.getElementById('clean-run').addEventListener('click', async () => {
  const msg = document.getElementById('clean-msg');
  const picked = [...document.querySelectorAll('[data-pick]:checked')].map((box) => box.dataset.pick);
  const confirm = document.getElementById('clean-confirm').value.trim();
  if (!picked.length) { msg.textContent = '先勾选要删的条目'; return; }
  if (confirm !== 'DELETE') { msg.textContent = '确认框里要原样输入 DELETE'; return; }
  msg.textContent = '删除中…';
  try {
    const result = await api('/api/clean', { method: 'POST', body: JSON.stringify({ slugs: picked, confirm }) });
    msg.textContent = `已删 ${result.removed.length} 项 · ${bytes(result.bytes)}`
      + (result.failed.length ? ` · 失败 ${result.failed.length} 项` : '');
    document.getElementById('clean-preview').innerHTML = '';
    document.getElementById('clean-confirm').value = '';
    await loadLibrary();
    renderCleanPick();
  } catch (error) {
    msg.textContent = `删除失败：${error.message}`;
  }
});

function renderCleanPick() {
  document.getElementById('clean-pick').innerHTML = cached.length
    ? `<table><thead><tr>
        <th><input type="checkbox" id="clean-all" aria-label="全选"></th>
        <th>DOI / 文件夹</th><th>标题</th><th class="num">占用</th></tr></thead><tbody>
        ${cached.map((row) => `<tr>
          <td><input type="checkbox" data-pick="${esc(row.slug)}" aria-label="选择 ${esc(row.slug)}"></td>
          <td><code>${esc(row.doi || row.slug)}</code></td>
          <td>${esc(row.title || '（无标题）')}</td>
          <td class="num">${bytes(row.bytes)}</td>
        </tr>`).join('')}</tbody></table>`
    : '<p class="empty">本地库是空的。</p>';
}

document.addEventListener('change', (event) => {
  if (event.target.id === 'clean-all') {
    for (const box of document.querySelectorAll('[data-pick]')) box.checked = event.target.checked;
  }
});
</script>
</body>
</html>
"""
