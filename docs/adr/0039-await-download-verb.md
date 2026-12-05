# ADR 0039 — 等下载用事件轮询（新只读动词 `await_download`），不绑定点击超时

- 状态：已接受（2026-12-05）
- 影响：动作词汇表（新增只读动词）、扩展的下载处理、`plan_export` 的尾部、`core/policy.py` 的动作预算

## 背景

导出 BibTeX 时，站点**在服务端生成文件**，500 条记录的文件（实测 2 121 KB）通常要 30–60 秒才落地，
官方上限约 2 分钟。而 wensu 的等待被绑在"导出确认点击"这一个动作上：

- 单动作超时上限 15 秒（`MAX_TIMEOUT_MS`），所以动作等不到文件就报 `bridge.timeout`；
- 扩展的 `downloadBudget` 又从动作 deadline 推导（`min(declared-3000, 55000)`），进一步截断；
- 结果：文件其实**已经下载到用户目录**（实测 `savedrecs (4).bib` 2 121 KB，能正常解析出 500 条），
  内核却报 `ACTION_EXPORT_MISSING` 或 `bridge.timeout`，白花 11–13 次额度。

参考实现（用户提供的 `WoS-BibTeX-Manager-2.0.2`）用的是 **`chrome.downloads` 事件**，不设短超时：
`search({startedAfter})` 取基线 → `onCreated` / `onChanged` → 直到 `state === "complete"` 或
`"interrupted"`，并用 `item.filename`（绝对路径）定位文件。

## 决定

1. **新增只读动词 `await_download`**（动作词汇表从 9 个增到 10 个，需同步 host 与扩展）：
   - 参数：`since`（ISO 时间或基线 id 集合）、`match`（如 `\.bib$`）；
   - 返回：`{state: "pending"|"complete"|"interrupted", filename?, bytes?, id?}`；
   - 单次最多 15 秒；计划里可重复出现，总数上限按 300 秒配置（纯兜底）。
2. **计划尾部重构**：`click 导出确认`（2 秒内返回）→ `await_download` × N → 读到 `complete` 即用
   `filename` 读取并解析；`interrupted` 或兜底到点仍未完成才报失败。
3. **不再需要下载目录配置**：`chrome.downloads` 给的 `filename` 就是绝对路径（用户改过下载位置也没关系）。
4. **失败文案**：区分"下载被中断"与"到兜底时间仍未完成"，并提示可降低单批条数。

## 后果

- 单次导出的等待上限从 15/55 秒变成 300 秒兜底，500 条不再被误判；
- 额度不受影响（`await_download` 是只读，不产生网络动作）；
- 动作词汇表扩张一次，需更新 `AGENTS.md` 的封闭词表与 host/扩展两侧的分发；
- 扩展内部要保存"本次导出的基线"，并为跨调用的 `await_download` 保留状态（扩展已有跨调用状态的做法：
  一次捕获分块回传）。

## 被否方案

- **提高单动作超时到 120 秒**：策略层按 15 秒硬上限拒绝（实测 `timeout 120000ms is outside 0..15000`）；
- **只调大 `downloadBudget`**：等待仍受动作 deadline 约束，治标不治本；
- **在下载目录里"回捞"新文件**：可行但依赖目录配置（用户可改、多 profile 会混），且无法区分
  "上一次的旧文件"；只作为 `await_download` 不可用时的降级路径保留。
