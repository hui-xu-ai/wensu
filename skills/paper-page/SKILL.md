---
name: paper-page
description: 把「已保存的在线论文网页」（浏览器 Ctrl+S 的 .html + `_files/` 目录，或单个 .mhtml）转成 Markdown，供 AI 通读全文并回答关于正文、公式、表格、图的问题。当用户给出论文网页链接/已存文件、要求通读、总结、逐节解释或回答细节问题时使用；PDF 用 paper-reader，纯题录检索用 scholar-search。
---

# 在线论文网页通读

网页里有 PDF 拿不到的东西：图表位置、公式的 MathML 原文、参考文献链接。这个技能把它变成
一份 agent 能读的 Markdown（公式保留为 LaTeX），并明确标出**哪些地方不可靠**。

## 何时使用

- 用户给了一个论文**网页**（publisher 页面、arXiv HTML、PMC），让你读它、总结它、回答细节；
- 用户手上有 Ctrl+S 存下来的 `.html`（连同同名 `_files/` 目录）或 `.mhtml`；
- 需要引用正文原句、公式或表格数据来做回答。

## 何时不用

| 情况 | 用什么 |
|---|---|
| 手上是 PDF | `paper-reader`（英文 PDF → 双语 Markdown 精读） |
| 只要题录（标题/作者/DOI/摘要） | `scholar-search` + `scholar-detail` |
| 要批量下载 PDF | `pdfdl-ops` / `paper-pdf-fetch` |
| 知网 / WoS 站内页面 | wensu 的 `read_html`（这两站有域名白名单） |

## 三步

### 1. 先看手上有没有文件

用户已经存过就直接用（目录名带 `_files` 的那种也可以，脚本会自己找）：

```powershell
Get-ChildItem <目录> -Filter *.html     # 或 *.mhtml
```

没有文件时用 **`mcp__wensu__snapshot`**：用户把论文页在浏览器里打开，你调一次即得 MHTML
（`pageCapture` 把图片/CSS 一起写进单文件，比手存更整齐；不发任何站点请求，**不扣额度**，
也不受渠道域名白名单限制，因为它只读用户已经打开的标签页）。返回 `{path, bytes, url, title}`，
把 `path` 交给下一步。

扩展没装或没连上时（`status.bridge_ready: false`）再退回**请用户 Ctrl+S「网页，全部」**。
不要自己去访问 publisher 站点，也不要扩大扩展的域名白名单。

### 2. 转换

**`page_read` 已经把转换做完了，不用再调第二个工具**（2026-12-13 起，ADR 0045）：
它的返回体里带 `md`（`page_md` / `index_json` / `coverage` / `warnings`）与 `md_error`。
以前那一步 `page2md(mhtml_path=…)` 已下线——再调它会报"没有这个工具"。

只有手工处理**不在库里的**已存页面（例如别人给的 mhtml）时，才用命令行：

```powershell
wensu page2md --in "<页面>.html" --out "<输出目录>"
```

输出目录里：

| 文件 | 内容 |
|---|---|
| `index.json` | **先读这个**（地图）：每小节 `title`/`file`/`tokens`/`gist`/`key_sentences`/`formula_dense`/`numbers`，加顶层 `figures`（图注目录）与全文 token 合计 |
| `sections/NN-*.md` | 每个小节一个文件，按需只读你需要的那些 |
| `page.core.md` | `--mode core` 时生成：亮点 + 摘要 + 引言 + 结论（通常 2–3 k tokens） |
| `page.md` | 全文（已去掉参考文献及其后的所有尾部章节，重复段落已去重） |
| `meta.json` | 引擎、体积、公式/表格/图计数、`warnings`（保真度告警） |
| `page.html` / `page.mhtml` | 原始快照，供追溯与重跑 |
| `assets/` | 正文引用到的图片 |

**省 token 的读法**：先读 `index.json` 挑小节 → 读 `page.core.md`（或 `sections/` 里那几份）
→ 只有回答需要细节时才读对应小节或 `page.md`。不要一上来把 `page.md` 整篇读进上下文。

`index.json` 的 `numbers` 是**带原句的值**（`{"value": "19.4%", "ctx": "…relatively improved by 19.4%…"}`），
`ctx` 就是这个数所在的那句原文；直接引用它回答"提升了多少"，不要自己去猜口径。
地图体积约为 `page.md` 的 45%（实测一篇 Elsevier 论文：`index.json` 4.3 k vs 全文 9.6 k tokens）。

### 3. 先读 `meta.json`，再读 `page.md`

`warnings` 非空就记在心里，它决定你回答时的措辞（见下）。

## 遇到人机验证 / 登录墙 / 拿到摘要页

- `page_read` 返回 `status: "blocked"`（例如 Cloudflare 的「请稍候…」）：**工具在导航完成后立刻
  停下，不会抓取那张验证页**（`mhtml_path` 为 null、只记 1 个动作的额度），这是 ADR 0004 的要求，
  所以没有任何“验证页被保存成文件”的副作用。接下来的顺序是
  1. 请用户在那个浏览器窗口里过验证（一次点击），**不要自己重试 `page_read`** —— 再调一次会把
     标签页带回验证页（2026-11-24 实测，报告 D1/D2）；
  2. 用户确认后调 `snapshot`（0 额度）抓当前页；
  3. 用返回的 `posted` 路径；需要 Markdown 时用命令行 `wensu page2md --in <页面> --out <目录>`
     （`snapshot` 不像 `page_read` 那样自动转换）。
- `snapshot` 的返回里若出现 `status: "blocked"` 或 `code: "RISK_CAPTCHA"`，说明当前标签页
  正显示验证码或人机验证：**存下来的是验证页，不是论文**。此时：
  1. **不要重试**、不要刷新、不要点页面上的任何东西（ADR 0004：遇风控即停）；
  2. 告诉用户"这页要你先在浏览器里完成验证/登录"，请他做完再说一声；
  3. 用户确认后再调一次 `snapshot`。
- 判断"读到了没有"只看 **`full_text`**（`true`／`false`）：`false` 时**不要**推断成"没有机构权限"。
  `full_text_reason` 才说明情况：`paywall`（有付费墙）、`pdf_only`（站点只给 PDF、没有网页正文）、
  `abstract_only`（只有摘要）、`doi_not_found`、`unsupported_site`、`blocked`（撞验证）。
  这几种都属"**未读到全文**"，措辞就按这个说，别替用户下"你没权限"的结论。
  下一步按返回的 `next` 走：有 `pdf_url` 就给 PDF 路线（`paper-reader`），否则换渠道或换一篇。
  只有 `paywall` ＋ 用户自己说没登录时，才可以提议他去**那个浏览器窗口**登录出版社
  （机构账号 / 校园网 / CARSI），确认后再调一次 `page_read`；**不要自己重试**。
  判据也在返回里：`headings`（编号文章标题数）为 0、`prose_words` 低于阈值 —— 摘要页也会带
  `<section id=…>` 外壳，所以"有 section"不代表"有正文"。
- 这个动词**永远不会**替你过验证，也不读取会话 Cookie；页面能看到什么，完全取决于用户自己
  在浏览器里的登录状态。
- 如果同一篇反复被挡，就换一条路：请用户下载 PDF，然后用 `paper-reader`。

## 回答纪律（重要）

1. **公式、数值、表格数据一律照抄** `page.md` 里的 LaTeX/表格原文，不要自己改写或换算。
2. `warnings` 出现下列情况时，**只要用户问的细节落在受影响范围，就在回答里加一句"这部分建议对照 PDF 复核"**，并说明是哪一类：
   - `页面没有 MathML 公式；公式可能是图片` → 公式没进 Markdown，只能靠 PDF 或截图；
   - `公式由自研转换器渲染（未找到 pandoc）` → 复杂公式（积分上下限、矩阵）可能失真；
   - `N 个公式退化成线性文本` / `表格嵌在段落里未能单独成表` / `图片在本地找不到文件`。
3. 不要声称"已完整读取全文"——说清读了哪份文件、多少小节、哪些部分可能不准。
4. 需要引用页码、图版细节或关键数值定论时，主动建议用户下载 PDF；PDF 到手后用 `paper-reader`。

## 省 token 的读法（建议，不是硬约束）

工具只保证两件事：`page.md`（结构化全文，已去参考文献与重复）和 `index.json`（地图，带每节
`tokens`/`gist`/`keywords`）。**怎么读由你决定**，下面只是经验：

1. **只想知道这篇讲什么**：读 `page.brief.md`（一张地图，约 600 tokens）。
2. **要写摘要/综述**：派一个**子代理**读原文（它可以自己 `read` 任意 `sections/*.md`），只让它
   返回结构化结论 + 出处（`节号#pN`）；主上下文只收那份 JSON。子代理读完即弃，主上下文不膨胀。
   建议字段：`problem / method / key_numbers[{value,meaning,where}] / conclusions / figures /
   sections[{title,topic,tokens}] / uncertain / fidelity_warnings`。
   任何数字都要求它逐字引用并带 `where`；主代理引用前用 `--slice` 只取那一段核对。
3. **回答具体问题**：`--query "关键词"` 或 `--slice 12:20` 只导出相关段落（几百 token 起）。
4. **一次调研多篇**：每篇一个子代理，主代理只合并各篇 JSON；不要在自己的上下文里逐篇读全文。
5. 压缩（图注/公式/表格）默认**不做**；需要时显式开开关，并留意 `meta.json.compressed`。

## 硬约束

- 快照与转换产物只写 `SCHOLAR_SEARCH_HOME`（默认 `%LOCALAPPDATA%\scholar-search`），**不进 git**；
  仓库的 `.gitignore` 已排除 `pages/` 与 `work/tools/out/`。
- MHTML 体积常见 1–5 MB：**不要**通过 wensu 的桥传输文件本体（桥是「一行一个 JSON」且 `read_html` 在 1 MB 截断），
  由浏览器自己写盘、桥只回报路径。
- 转换需要 `pandoc`（公式质量最好，没装会自动回退）、`trafilatura`（正文抽取）；依赖清单见
  `tools/requirements-page2md.txt`。
- 单页转换失败时按序降级：章节聚合 → trafilatura → markitdown → 提示用户手动存或直接给 PDF。

## 参数细读（原工具描述）

从 `page_read` 描述里搬过来的内容。

```text
Open a publisher article page and say whether it holds the full text.
 Give `doi` (preferred — it also decides the publisher) or an article `url`. The
browser opens that address directly, then saves the page as MHTML. Quota is charged per
navigation: one `goto` is **1** unit and the capture is free, so a direct read costs 1 —
a build that opens the publisher's home page first costs 2, and a challenge wall costs
only the navigations that ran. `quota_charged` / `quota_reason` say what it was.
 `assets: true` also asks the extension for the **figure bytes the browser already
downloaded** (CDP `Network.getResponseBody`, ADR 0032): they are written to
`<page_dir>/assets/` and `figures` reports `{saved, bytes, skipped}` — `skipped` names
the images that could not be read, so a missing figure never reads as "no figure".
Off by default: the extension needs the `debugger` permission for it.
 Read `full_text` first: it is `true` only when the article body was actually read. When it
is `false`, `full_text_reason` says why — `paywall`, `pdf_only`, `abstract_only`,
`doi_not_found`, `unsupported_site` or `blocked` — and **none of those is proof that this
browser lacks institutional access**. `status` keeps its older meanings:
 * `ok` — `mhtml_path` holds the article and `md` already points at its Markdown;
* `no_html` — the page holds no article body; `reason` narrows it (`paywall`,
  `abstract_only`, `pdf_only`, `doi_not_found`), and `pdf_url` may offer the PDF route;
* `unsupported_site` — the DOI belongs to a publisher this build does not visit
  (the curated list is in `core/publishers.py`, ADR 0019), so nothing was opened;
* `blocked` — the site showed a human-verification wall. It is recognized from the
  tab title right after the navigation, so **the wall is never captured or saved**
  (ADR 0004): `mhtml_path` is null. Ask the user to solve it in that browser window,
  then call `page_read(resume_job_id=<that answer's job_id>)`: a resume captures the
  page the person already cleared and **never navigates**, so it costs 0 units and does
  not refresh away what they just let through (ADR 0031). Calling `page_read` again
  *without* `resume_job_id` is a new read: it navigates and is charged as one;
* `no_page` — the browser was not showing a usable page: `reason: "tab_not_a_page"` when
  the tab holds something that is not a web page, or `reason: "capture_mismatch"` when
  the captured page names a different DOI than the one requested (the tab moved between
  the navigation and the capture). Nothing was kept.
 Nothing is clicked or typed, and a page that only shows a preview is reported as
such rather than passed off as the article.
 `refresh: true` ignores a cached capture and navigates again — use it when the caller has
independent evidence the cached verdict is wrong (the reader can see the article in that
window). It costs another navigation, so it is off by default.
 `view: "full"` reads the landing page, then follows the page's own
`citation_fulltext_html_url` once more when the landing page holds no body — ACS lands on
an abstract-only tab and only injects the article in its full-text view. That is a second
navigation (one more quota unit) and it is opt-in; `view_applied` says whether the second
look produced the article, and `fulltext_url` names the address that was tried.
```
