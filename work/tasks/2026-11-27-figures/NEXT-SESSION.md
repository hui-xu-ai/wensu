# 下一个会话：图片提取（figure extraction）方案

日期：2026-11-27。**本文件是交接，不是方案。** 下一会话的第一件事是**出方案并等用户确认**，不是写代码。

## 目标

把论文页里的 **figure 原始图片**（出版社服务器上的原图，不是页面截图）取回来，与已有的
`pages/<DOI>/page.mhtml` 并列落盘，并让 `page2md` 的 Markdown 指向本地图片。

## 用户已备好的原型（我已核实存在）

`F:\Users\xuhui\Documents\Edge\SCI-Figure-Extractor`（MV3 扩展，v2.1.0，5 个文件约 51 KB）

| 文件 | 作用 |
|---|---|
| `manifest.json` | `permissions: ["activeTab", "debugger"]` |
| `capture.js`（42 KB，主逻辑） | `chrome.debugger.attach` → CDP `Network.*` 事件 → `Network.getResponseBody` |
| `popup.html/js`、`capture.html` | 触发与展示 |

**它的设计取舍（文件头自述，已核）**：不执行 `fetch()` / `XMLHttpRequest` / `Fetch.enable` /
`Network.setCacheDisabled` / `Network.setBypassServiceWorker` / 远程 URL 下载 —— **只读取浏览器
已经完成的图片响应**。

**但它有一处与我们的红线冲突**：`capture.js:1044` 用 `Runtime.evaluate` 注入
`collectFigureMetadata()` 收集图片元数据（alt/caption/尺寸），而 ADR 0026 明文禁止
`Runtime.evaluate`、断点、改页面。**这是方案必须解决的第一个问题**，不是实现细节。

## 必须先读的三份材料

1. `docs/adr/0026-figures-via-cdp.md` —— 已采纳的边界：只读**已下载**的响应体；禁止
   `Runtime.evaluate`/断点/改页面；被动的 `Network.getResponseBody` 是允许的形态。
2. `CHANGELOG.md` 的 **0.14.12–0.14.16** —— 上一代 CDP 抓图为什么从"9 张"退化到"0 张"，
   整条链连同 `debugger` 权限为什么被撤回。**别重复那次失败**：当时的依赖是"窗口可见性 + 缓存 +
   时序"三重条件，不可见窗口不绘制（见 HANDOFF 已知坑）。
3. `git log --oneline --all -- '*figure*'` 与 `git show <那次撤回的提交>` —— 看当时删了什么。

## 已知的现状（省得重新查）

- 代码里**已经没有** `figures` 参数或相关实现（`service.py`/`params.py`/`server.py` 全无残留）。
- MHTML 抓不到图：实测 MDPI 页面 36 个 `<img>`、进包的图片 part **0 个**（ADR 0026 背景）。
  所以"从 MHTML 里取图"这条路走不通，必须另取原图。
- 硬约束：动作词表封闭（新增动词需 ADR）；遇风控即停；只读（不下载 PDF/CAJ）；并发 1；
  900 ms 间隔；300/日；`snapshot` 不计额度，`goto/click/select/type` 各 1 单位。
- `debugger` 权限会让扩展出现"正在调试此浏览器"的提示条，**用户可见**，且扩展商店审核更严——
  这是要不要走 CDP 的核心权衡，必须在方案里写清。

## 方案里必须回答的问题

1. **用不用 `chrome.debugger`？** 备选：① 被动 `Network.getResponseBody`（ADR 0026 形态）；
   ② 只用 `pageCapture` 的 MHTML（已证明取不到图）；③ 让页面自己再加载一次（会新增请求，破坏"只读已下载"）。
   若用 ①，`debugger` 权限的可接受性、提示条对用户的影响、以及"attach 期间不能同时有别的调试器"的限制。
2. **元数据从哪来？** 不用 `Runtime.evaluate` 的替代：从已抓的 MHTML 的 `<figure>/<figcaption>` 与
   `img@src` 反查 URL → 与 CDP 抓到的响应体按 URL 对齐。这条能覆盖多少？需要抽样验证。
3. **什么时候 attach？** 必须覆盖"页面加载"那一刻（否则图早已下完、事件错过）。这与现有
   `goto → observe → snapshot` 的时序怎么嵌？attach 的窗口越小越好（只在一次读取内）。
4. **落盘结构**：`pages/<DOI>/assets/<name>.<ext>`？与 `page2md` 的 Markdown 链接如何对齐
   （现有 `_figure_block` 已产出 `![caption](src)`）？
5. **失败与边界**：拿不到图时回包怎么说；图很多时的体积上限；SVG/GIF 特殊处理（原型有
   `isSvgResource`/`isGifResource`）；图片与文章身份校验（别把广告图当 figure）。

## 验收标准（下一会话与用户对齐后再细化）

- 真机一篇 MDPI + 一篇 Elsevier：figure 数量与页面 `<figure>` 数一致（允许明确列出的跳过原因）；
- 每张图的 SHA-256 与 HTTP 响应体一致（不是重编码过的）；
- `page.md` 里图片指向本地文件，`page2md` 离线可读；
- 全程不新增导航（额度不变）；遇验证墙时 figure 提取一并停止；
- 失败时回包有明确 `reason`，不得把"没取到"写成"页面没有图"。

## 交付顺序（用户已明确要求）

1. 读原型 + 读 ADR 0026 + 读 0.14.12–0.14.16 的教训；
2. **出方案**（含 CDP/权限取舍、时序、落盘、失败语义、验证计划）；
3. 用户确认后才动代码；实现走"先测后写"，并保持"一次导航、多次榨取"的原则。
