---
name: scholar-search
description: 通过 wensu MCP 抓取文献题录并在本地筛选。抓取用 wos_fetch（Web of Science，导出或翻页由设置决定）或 cnki_fetch（知网，翻页）；抓取会把整批落到本地批次文件，随后用 records_select 在本地按年份/影响因子/被引/期刊筛选排序，不消耗额度。只返回题录，不下载全文。
---

# 抓取与本地筛选（wensu）

## 两步，不要混在一起

1. **抓取**（消耗额度）：`wos_fetch(query, order?)` 或 `cnki_fetch(query, year_from, year_to)`
   - 只负责"按检索式和年份把结果尽量抓全"，整批落盘 `state/batches/<id>.json`；
   - 抓多少、走导出还是翻页，由 GUI 设置决定，调用方不需要也不应该传这类参数；
   - 响应 `meta` 说明这批的来源：`mode`、`fetched`、`total`、`filtered_out`、`impact_source`、
     `abstracts_present`。
2. **本地筛选**（0 配额）：`records_select(batch?, year_from, year_to, min_impact_factor,
   min_citations, journal, sort, limit, fields, include_abstract)`
   - `batch` 默认 `latest`；缺字段的记录会被排除并计入 `skipped_missing_field`
     （"未知"不等于"达标"）；
   - `sorted_within.records` 说明排序覆盖了多少条——本地排出来的"第一名"只在这批之内，
     不是全库第一。

## total / fetched / filtered_out 的口径

- `total`：站点命中数。**导出模式恒为 `null`**（导出文件里没有总数）；抓取模式取站点显示值。
- `fetched`：本次真正拿回并保存的条数（已按年份过滤，且受单批上限约束）。
- `filtered_out`：被本地年份过滤掉的条数（来自 `SearchPage.dropped_year`）。非零不是错误，
  它只说明"站点命中的记录里有些年份不符"。

## 三个层次的"收窄"，成本完全不同

| 层次 | 做法 | 成本 | 两种模式 |
|---|---|---|---|
| 检索式内收窄 | `PY=(2024-2026)`、`DT=(Article)`、`SO=(Nature)` 写进 query | 0 | 都可用 |
| 站点排序 | `order="date"` / `"cited"` | 多 2 次额度（导出点排序后导出；抓取排页面列表） | 都可用 |
| 本地处理 | `records_select` 的筛选与排序 | 0 | 都可用 |

## 排序：站点排序与本地排序

- 站点排序：抓取时传 `order="date"` 或 `"cited"`，读取前让站点先重排，**多 2 次额度**。
  实测导出文件的顺序与页面一致（地址栏 `date-descending`，前三条逐条对应）。
- 本地排序：`records_select(sort="year"|"citations"|"impact")`，0 额度，但只排已抓回的批次。

## 摘要与影响因子从哪来

- 摘要：导出模式来自 BibTeX 文件；抓取模式来自站点响应。是否齐全看 `meta.abstracts_present`
  （如 `492/500`）。CNKI 列表页没有摘要，需用 `cnki_detail` 逐条取。
- 影响因子：导出模式取**本地 JCR 库**；抓取模式取**站点显示值**，可能为空——为空的记录会被
  `min_impact_factor` 排除并计入 `skipped_missing_field`。

## 导出模式等待多久

导出点击后由只读动作 `await_artifact` 轮询下载状态（每次最多 13 秒、共 12 次，总约两分半），
该动作不消耗额度。成功以"文件落地"为准；失败区分 `interrupted`（浏览器错误码）、
`rejected`（页面报错原文）、`timeout`（两分半仍未完成，可降低单批条数后重试）。

## 硬约束

- 遇验证码 / 登录跳转立即停手，把页面留给用户点一下，再用同一请求复读（同一标签页免费）；
- 403 / 429 / 拒绝页冷却 24 小时，禁止重试、换 IP、延时重试；
- 抓取量由设置控制：导出单批 ≤500、累计 ≤5000；翻页 ≤4 页（200 条）。
