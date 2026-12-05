---
name: scholar-search
description: 通过 wensu MCP 抓取文献题录并在本地筛选。抓取用 wos_fetch（Web of Science，导出或翻页由设置决定）或 cnki_fetch（知网，翻页）；抓取会把整批落到本地批次文件，随后用 records_select 在本地按年份/影响因子/被引/期刊筛选排序，不消耗额度。只返回题录，不下载全文。
---

# 抓取与本地筛选（wensu）

## 两步，不要混在一起

1. **抓取**（消耗额度）：wos_fetch(query, year_from, year_to, order?) / cnki_fetch(query, year_from, year_to)
   - 只负责"按检索式和年份把结果尽量抓全"，整批落盘 state/batches/<id>.json；
   - 抓多少、走导出还是翻页，由 GUI 设置决定，调用方不需要也不应该传这类参数；
   - 响应里的 meta 说明这批的来源：mode、etched、	otal、impact_source、
     bstracts_present；摸到上限时 etch_cap_reached 为真。
2. **本地筛选**（0 配额）：
ecords_select(batch?, year_from, year_to, min_impact_factor,
   min_citations, journal, sort, limit, fields, include_abstract)
   - atch 默认 latest；缺字段的记录会被排除并计入 skipped_missing_field
     （"未知"不等于"达标"）；
   - sorted_within.records 说明排序覆盖了多少条——本地排出来的"第一名"只在这批之内，
     不是全库第一。

## 三个层次的"收窄"，成本完全不同

| 层次 | 做法 | 成本 | 两种模式可用 |
|---|---|---|---|
| 检索式内收窄 | PY=(2024-2026)、DT=(Article)、SO=(Nature) 写进 query | 0 | 是 |
| 站点操作 | order="date"/"cited" 让站点先排序 | 抓取模式 2 次点击；导出模式不支持（响应里 order_applied: false） | 部分 |
| 本地处理 | 
ecords_select 的筛选与排序 | 0 | 是 |

## 摘要与影响因子从哪来

- 摘要：导出模式来自 BibTeX 文件；抓取模式来自站点响应（实测 3/3 有），是否齐全看
  meta.abstracts_present（如 495/500）；
- 影响因子：导出模式取**本地 JCR 库**（wensu jcr import 导入的 Excel），抓取模式取
  **站点显示值**，可能为空（实测 3 条均为空）——为空的记录会被 min_impact_factor 排除。

## 排序：站点排序与本地排序

- 站点排序：抓取时传 order="date"（或 cited），读取前先让站点重排，**多 2 次额度**；
  导出与抓取两种模式都生效，导出文件的顺序与页面一致（2026-12-05 实测：地址栏
  date-descending，导出批次前三条与页面逐条对应）。
- 本地排序：
ecords_select(sort="year"|"citations"|"impact")，0 额度，但只能排已抓回的批次。

## 导出模式等待多久

导出点击后由只读动作 wait_artifact 轮询下载状态（每次最多 13 秒、共 12 次，总约两分半）。
成功以"文件落地"为准；失败会明确区分：interrupted（浏览器报错）、
ejected（页面报错）、
	imeout（两分半仍未完成，可降低单批条数后重试）。

## 硬约束

- 遇验证码 / 登录跳转立即停手，把页面留给用户点一下，再用同一请求复读（同一标签页免费）；
- 403 / 429 / 拒绝页冷却 24 小时，禁止重试、换 IP、延时重试；
- 抓取量由设置控制：导出单批 ≤500、累计 ≤5000；翻页 ≤4 页（200 条）。

