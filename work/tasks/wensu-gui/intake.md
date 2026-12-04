# intake · wensu GUI 设置页 + 文件管理页

状态: proposed ｜ 日期: 2026-12-03 ｜ 提出人: 用户 ｜ 记录: lead

## 问题

1. **常驻 schema 太重**：10 个 MCP 工具每次请求占 ~5,476 tokens（`search` 一个就 2,192），其中
   `status` / `export` / `navigation_status` / `snapshot` / `warm_up` 的用途是"人看一眼、点一下"，
   却要 agent 每轮为它们付前缀租金。
2. **开关不在用户手里**：`@deepseek-ai/dsh-mcp-client` 0.2.2-rc.5 的 Config schema 里**没有**任何
   per-tool 过滤字段（已 grep 抽取源码确认），所以"这次只要 search+page_read"目前无法表达。
3. **文件看不见、清不了**：`%LOCALAPPDATA%\scholar-search` 下已有 64 篇 `pages/`（单篇 MHTML 可达 3 MB）、
   `exports/`、`cache/cache.sqlite3`（16.5 MB）。用户只能在资源管理器里翻，或让 agent 用 fs 工具删——
   后者违反"删除前列清单"的操作习惯。

## 用户

- 直接使用者与验收人：本机用户（DSH 桌面端 + 已登录浏览器）。

## 约束

- **只读红线不变**：不下载 PDF/CAJ，不写第三方文献库。
- **用户目录只读**：清理必须"列清单 → 二次确认 → 删除"，并留审计；不得静默删。
- **不改 DSH 本体**：只用 bundle 的 `dsh.client` 扩展点 + 官方 slot；Markdown/图片渲染复用客户端默认
  预览（右侧栏），不新写渲染器。
- **不引入新的常驻成本**：GUI 不得再注册额外 MCP 工具；工具描述瘦身优先于新增能力。
- bundle 必须仍在 DSH 0.2.2-rc.5 上装得上（`engines.dsh` 精确钉，ADR 0017）。

## 非目标

- 不做独立 Web 应用 / 第二个窗口 / 自己的 Markdown 渲染器。
- 不做 PDF 下载、不做全文检索索引、不做多用户或远程访问。
- 不改 DSH 主题、不替换 app root、不读其它插件的 DOM。
- 不在本迭代解决"抓图质量问题"（MDPI 宽扁图仍暂缓）。

## 验收（可执行）

| # | 判据 | 怎么跑 |
|---|---|---|
| 1 | 白名单落盘并生效：改设置后只注册选中的工具 | 写 `mcp-tools.json` → `plugin_manager` 停/启 wensu → `cordis_inspect_query(host/Tool/listTools)` 里 `mcp__wensu__*` 计数 == 白名单条数 |
| 2 | 常驻 schema 下降可量化 | 同一测量脚本复测：默认关闭 5 个工具后 ≤ 4,300 t（现状 5,476 t） |
| 3 | 设置页可读写 | DSH 设置 → 插件 → wensu：勾选/取消并保存，重开页面后状态保持 |
| 4 | 文件页能列、能开 | 列出 `pages/<DOI>` 与体积；点条目在右侧栏显示 `md/page.md`（复用 DSH 预览，不新增渲染器） |
| 5 | 清理要二次确认 | 勾选条目 → 弹确认（含将被删的绝对路径与体积）→ 确认后删除；`%LOCALAPPDATA%\scholar-search\audit\` 有记录 |
| 6 | 不回归 | `scripts/release-check.py` 11 门全绿；`wensu doctor` 仍 `ok` |
