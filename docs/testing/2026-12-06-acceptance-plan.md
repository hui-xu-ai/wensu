# 全量验收方案（2026-12-06，针对 0.19.15）

> 给**新会话**照做用。每条都要填"实测值"，填不出就是没测。
> 纪律：**只认实测返回**，不认注释、不认上次会话的结论；本文件里写"期望"的地方，若实测不符，
> 先记差异，不要现场改代码（先测完，再统一修）。

## 0. 开工前置（不改任何东西）

| ID | 检查 | 命令 | 期望 |
|---|---|---|---|
| P1 | 三线版本 | `& "D:\Python\Python314\Scripts\wensu.exe" doctor` | `cli`/`extension`/`bundle` 三者同版，`extension_mismatch: false` |
| P2 | 桥接 | `wensu status --brief` | `bridge_ready: true`，`quota_remaining` 有值 |
| P3 | 仓库干净 | `git -C D:\Python\DeepSeek\DateWork\scholar-search status --short` | 空输出 |
| P4 | 扩展已重载 | 浏览器 `edge://extensions` 看 wensu 扩展版本 | 与 P1 的 `extension` 同号（文件改了必须点"重新加载"） |
| P5 | 额度预算 | 记下 `quota_remaining` | 本方案合计约 **80–100**，不足 120 就别开始 |
| P6 | 工具开关 | 读 `%LOCALAPPDATA%\scholar-search\state\settings.json` 的 `mcpTools` | 本方案要测的 6 个必须在列：`wos_fetch`、`cnki_fetch`、`cnki_detail`、`records_select`、`page_read`、`page2md`。**被关掉的工具在 `list_tools` 里不出现，不等于不存在**（见 T1） |

**P4 是最容易漏的一条**：worker 文件名/内容变了而没重载，表现为 `ACTION_ACTION_UNSUPPORTED`
或明明改了逻辑却依旧旧行为。

## 1. 工具面（0 额度）

| ID | 检查 | 期望 |
|---|---|---|
| T0 | 跑 `python scripts\acceptance-probe.py`（0 额度） | 打印"工具数 / 缺失 / 多余 / 已退役工具是否仍可调用"，并把被设置关闭的工具单独列出 |
| T1 | 注册工具全集（`server.py` 里 `@mcp.tool()` 的 11 个） | `wos_fetch`、`cnki_fetch`、`cnki_detail`、`records_select`、`page_read`、`page2md`、`export`、`status`、`snapshot`、`warm_up`、`navigation_status`。`list_tools` 只返回 `settings.mcpTools` 里启用的那些（当前只有 4 个），所以"缺失"清单要对照 P6 判断是**关闭**还是**真缺** |
| T2 | 已退役的工具 | `search` / `detail` / `detail_many` 调用应抛 `ValueError`（未知工具或已关闭） |
| T3 | schema 一致 | `schemas/tools.json` 与 server 定义一致（`pytest tests/unit/test_tools_json_matches_server.py`） |

## 2. Web of Science · 导出模式（默认 `wosMode=export`）

| ID | 操作 | 期望 | 额度 |
|---|---|---|---|
| W1 | `wos_fetch("TS=(ionogel AND actuator) AND PY=(2026-2026)", order="date")` | `status ok`；`fetched ≥ 1`；`order_applied: true`；`order_source: "site-export"`；`meta.total` 为 **null**；`filtered_out` 为 0 | ~13 |
| W2 | 同批次 `records_select(batch=…, sort="year", limit=3)` | `quota_charged: 0`；`sorted_within.records` = 批次条数；年份单调 | 0 |
| W3 | 500 条上限：`wos_fetch("TS=(MXene AND hydrogel) AND PY=(2025-2026)", order="date")` | `fetched` = 设置里的单批条数（默认 500）；耗时 30–120 s；`abstracts_present` 接近 N/N | ~13 |
| W4 | 排序真实性：核对返回批次前 3 条与页面（`Date: newest first`）是否逐条一致 | 一致 | 0 |
| W5 | 本地筛选：`records_select(min_impact_factor=10, min_citations=5, sort="citations", limit=5)` | `skipped_missing_field` 如实报告缺字段条数；结果按被引降序 | 0 |
| W6 | 失败语义（可选，挑一个）：把 query 写成非法布尔式 | 返回可读错误（含站点原句或明确原因），**不得**是 `bridge.timeout` | ~13 |

## 3. Web of Science · 抓取模式（翻页）

前置：GUI 设置页把"检索方式"切到**直接抓取**，保存。

| ID | 操作 | 期望 | 额度 |
|---|---|---|---|
| C1 | 同上 W1 的查询，`order="date"` | `meta.mode: "capture"`；`order_applied: true`；`order_source: "site-capture"`；`total` 为站点数值（非 null） | ~10 |
| C2 | `wos_fetch` 不带 order | `order_applied: false`，`order_source: "none"` | ~10 |
| C3 | 测完把设置切回导出模式 | `wosMode: "export"` | 0 |

## 4. 知网

| ID | 操作 | 期望 | 额度 |
|---|---|---|---|
| N1 | `cnki_fetch("离子凝胶", 2025, 2026)` | `fetched > 0`；`meta.mode: "capture"`；`total` 为站点值（如 1195）；年份都在范围内 | ~8 |
| N2 | 年份收窄：`cnki_fetch("钠离子电池 固态电解质", 2026, 2026)` | `fetched` 明显小于 `total`；`meta.filtered_out > 0`；`next` 里出现"站点命中 N 条，本地按年份保留 M 条（筛除 K 条）" | ~8 |
| N3 | 空结果口径：`cnki_fetch("离子凝胶 柔性驱动器", 2024, 2026)` | 允许 `fetched: 0`；若 `total: 1` 必须能在 `filtered_out` 或 `next` 上解释（真机已知：唯一命中是 2023 年） | ~8 |
| N4 | 详情：从 N1 批次取一条 `url`，`cnki_detail([url], include_abstract=true)` | `ok_count: 1`；`abstract` 长度 > 200 字；`authors`/`institution`/`keywords` 非空 | ~1 |
| N5 | 列表页摘要为空是设计 | N1 的 `abstracts_present` 应为 `0/N`（要摘要走 `cnki_detail`） | 0 |

## 5. `records_select`（全 0 额度）

| ID | 操作 | 期望 |
|---|---|---|
| R1 | `batch` 省略 | 用最新批次，返回 `batch` 字段 |
| R2 | `year_from/year_to` | 结果年份均在范围内 |
| R3 | `min_citations` | 低于阈值的被排除；缺 `citations` 的计入 `skipped_missing_field` |
| R4 | `journal` 子串 | 只返回匹配该子串的记录 |
| R5 | `fields` 裁剪 | 只返回指定字段 + `url` |
| R6 | `sort="impact"` | 按影响因子降序；`filter_not_applicable` 说明哪些筛选在该渠道不适用（如 CNKI 的 `min_impact_factor`：报 `filter_not_applicable: ["min_impact_factor"]` 且**不排除**记录） |
| R7 | 每次都核 `quota_charged: 0` | 0 |

## 6. 网页阅读（`page_read` / `page2md` / `snapshot`）

| ID | 操作 | 期望 | 额度 |
|---|---|---|---|
| D1 | `page_read(doi="10.3390/s26041303")` | `full_text: true`；`paywall_hits: 0`；返回 `mhtml_path`；`quota_charged: 1` | 1 |
| D2 | 对 D1 的 `mhtml_path` 调 `page2md` | `status ok`；`page_md` 文件存在且 > 20 KB；`warnings: []`；抽查上下标（`<sub>`）保留；正文 `$` 个数为**偶数**（奇数会在 warnings 里报 `math delimiters unbalanced`） | 0 |
| D3 | 打开 `page.md` 抽查结构 | 标题/摘要/章节标题/表格都在，且表格续行**列对齐**（rowspan 续行不右移）；参考文献**不在** md 里而在同目录 `references.csv`（响应字段 `references_csv`/`references`；用户 2026-12-06 决定：AI 有需要时才读） | 0 |
| D4 | 付费墙文章（任选一篇非 OA 的 Wiley/Elsevier） | 返回 `paywall` 类原因而非崩溃；**不重试、不换 IP** | ~1 |
| D5 | `snapshot`（可选） | 保存当前标签页；非网页标签返回 `no_page` | 0–1 |

## 7. GUI（`wensu ui`）

| ID | 检查 | 期望 |
|---|---|---|
| G1 | 起页 `http://127.0.0.1:<port>/` | 概览显示版本、判定、写权限、额度 |
| G2 | 设置页 | 检索方式（导出/直接抓取）、单批条数（100–500）、翻页页数（1–4）可存可读；保存后重启仍在 |
| G3 | 本地库 | 列出 `state/batches/`（抓取批次表，最新在前）与 `pages/<DOI>/`；每行能打开 md/mhtml，能打开文件夹 |
| G4 | 工具页 | 11 个工具可逐个开关，保存后 `status` 反映 |
| G5 | 清理 | 需同页确认 + 服务端校验 `confirm:"DELETE"`；写权限只读时给出明确提示而不是静默失败 |
| G6 | 文案 | 写明"两种模式都返回摘要""导出最多等约两分半""影响因子来源按模式区分" |

## 8. 失败与红线（挑条件触发，别硬凑）

| ID | 场景 | 期望 |
|---|---|---|
| F1 | 出现验证码/登录页 | 立即 `blocked` + `human_step_required`；**不冷却**；同一标签页复读 0 额度 |
| F2 | 403/429 | 冷却 24 h，禁止重试/换 IP |
| F3 | 下载被取消（导出时手动取消） | `await_artifact` 返回 `interrupted` + 浏览器错误码 |
| F4 | 站点拒绝导出（范围超限等） | 返回 `rejected` + 页面原文 |
| F5 | 两分半内文件没落地 | 返回 `timeout`（兜底），提示可降低单批条数 |

**回归红线**：任何路径出现 `bridge.timeout` 或 `ACTION_EXPORT_MISSING`，一律记为回归（ADR 0041 之后
不该再出现）。

## 9. 记录方式（必须照做）

每条测试记录五行：`ID | 实测值（原样粘贴关键字段） | 期望 | 结论(通过/差异) | 额度前后`。
证据落盘：`DateWork\.tmp\acceptance-<date>\` 下每次调用的 JSON 原文（`record_*` 直接存），
不要只写"通过"。

## 10. 收尾

1. 三线版本再核一次（P1），确认没在中途被动升级；
2. 额度用完情况对照第 5 节预算，偏差 >30% 要说明原因；
3. 把差异清单按严重度排序（阻塞 / 功能 / 文案），**只报告，不当场乱改**；
4. 全部通过后，把本文件末尾追加一行"验收结论 + 日期 + 版本"，并更新 `.dsh-memory/HANDOFF.md` 的
   "本轮验收"表。

## 新会话开场白话术（复制给 agent）

> 按 `docs/testing/2026-12-06-acceptance-plan.md` 逐条执行全量验收。要求：
> 1) 每条都把实测返回的关键字段原样贴出来，不要写"通过"了事；
> 2) 严格按顺序做，先 0 额度项（工具面、records_select、GUI），再做耗额度项；
> 3) 发现差异先记录，不要途中改代码；
> 4) 每完成一节，回报该节的表格总结（ID / 实测 / 结论 / 额度）。
> 当前版本应为 0.19.15，额度预计够 80–100 次调用。
