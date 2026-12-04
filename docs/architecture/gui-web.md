# 本地 Web GUI：功能设计（定案）

> **状态（2026-12-04）**：概览 / 本地库 / 工具 / 抓取与保存 / 清理 五个分区均已实现并通过
> 853 项单测与 `release-check` 11 门；`docs/architecture/gui-implementation.md` 是当时的实施路线。
> 打开方式：`wensu ui` → 书签 `http://127.0.0.1:19872/?t=<token>`（token 跨重启复用）。

> 为什么是"本地网页"而不是"插件里的页面"：GUI 只需要一个**任何客户端都能打开的固定地址**。
> 这样 DSH 升版、换 Codex/Claude、只用终端，入口都只有一个——浏览器书签。**零宿主耦合**。
> md 预览本轮不做（用系统默认程序打开，见 §5）。

## 1. 打开方式（这就是"最合适"的答案）

| 场景 | 入口 | 说明 |
|---|---|---|
| 日常 | **浏览器书签 `http://127.0.0.1:19872/`** | 固定端口（可配）；服务没起时页面提示一行命令 |
| 首次 / 服务没起 | `wensu ui` | 先起服务再自动打开默认浏览器；也可 `--no-open` |
| 任何客户端里 | agent 回答里给同一地址 | MCP/指令都能返回它，不依赖宿主 UI |
| 想更省事 | 「创建桌面快捷方式」按钮 | 页面生成一个 `.url` 文件到桌面 |

服务化：`wensu ui` 前台运行，或 `wensu ui --background` 写 `state/ui.json`（pid/port/token）后退出；
再次访问时若服务未运行，页面显示"点此启动"（调用 `wensu ui --background` 的按钮由本地服务自己提供，
浏览器在服务未运行时无法启动它，所以首页做成**静态兜底页**：`file://` 快捷方式先跑 `wensu ui`，再重定向）。

## 2. 安全边界（本地网页必须有）

- 只绑 `127.0.0.1`；启动时生成一次性 token，写 `state/ui.json`，URL 形如 `/?t=<token>`，页面存 `sessionStorage`；
- 所有 `/api/*` 要求 `X-Wensu-Token` 头且校验 `Origin`/`Referer` 必须是本服务自身（挡掉其它本地网页的 CSRF）；
- 无 token / 错 token → 401；`/api/clean` 还要求 body 里 `confirm: "DELETE"`；
- 审计：每次写操作与删除都追加到既有 `audit/`。

## 3. 页面结构（四个分区，单页无路由）

### ① 概览
- 三行版本对齐：CLI / 扩展 / DSH bundle（不等则标黄 + 一句怎么修）+ 「重新检查」；
- 桥接：`bridge_ready`、原生宿主 PID、扩展版本、最近握手；
- 额度：今日剩余/300、冷却截止倒计时；
- 本地库：`N 篇 · 占用 X MB`，**「打开文献文件夹」**按钮（见 §5）；
- 快捷：打开扩展管理页、复制诊断命令（`wensu doctor`）。

### ② 工具（这是省 token 的地方）
- 表格：`工具名 · 一句话用途 · schema≈tokens · 开关`；顶部实时统计 `已启用 5/10 · 常驻 ≈2.5k tokens`；
- 「恢复推荐集合」= `search, detail, detail_many, page_read, page2md`；
- 保存后提示：`已写入设置 · 需重启 MCP 进程生效`，并给一条可复制的命令
  （`wensu mcp restart` 或在本机 `plugin_manager` 里停/启 wensu bundle），
  服务能自己重启 MCP 就自动做（`wensu mcp restart` 由 `serve` 的父进程决定，见实现时确认）。

### ③ 抓取与保存
- 图片抓取：CDP / MHTML / 关闭（三选一，带一句说明与"推荐"标记）；
- 附加调试器开关（仅 CDP）、采集窗口 300–3000 ms；
- **文献保存位置**：显示当前绝对路径 + 「选择文件夹」（后端弹系统文件夹选择框）+「打开」+「恢复默认」；
- 保留历史开关（同一 DOI 归档旧处理结果）。

### ④ 本地库
- 工具条：搜索（DOI/标题/年份/渠道）、排序（时间/标题/体积）、「重新索引」「刷新」；
- 表格：DOI · 标题 · 年份 · 渠道 · 抓取时间 · 占用（mhtml+图）· 图数 · 操作；
- 行操作：**打开文件夹**、复制路径、重新抓取（要额度，需确认）、删除；
- 批量：勾选 → 底部 `已选 12 篇 · 37.4 MB` → 「清理」→ 弹层列出**绝对路径**并要求输入 `DELETE`；
- 只读区：`cache/`（16.5 MB）、`state/`、`host/` 只显示体积 + "不允许在此删除"。

## 4. 后端接口（Python，`wensu/ui/`）

| 方法 路径 | 作用 |
|---|---|
| `GET /api/status` | 版本三方、桥接、额度、库统计 |
| `GET /api/settings` / `PUT /api/settings` | 读/写 `state/settings.json`（非法值回落 + `warnings`） |
| `GET /api/library` | 扫描 `pages/`：slug/doi/title/year/channel/capturedAt/bytes/figures/hasMd |
| `GET /api/tools` | 十个工具 + 用途 + schema 成本 + 是否启用 + 推荐集合 |
| `PUT /api/settings` | `{patch}` → 合并写入 `state/settings.json`，返回校验后的值与 `warnings` |
| `POST /api/clean/plan` | `{slugs}` → 绝对路径 + 体积 + 被拒项（只读，不删） |
| `POST /api/clean` | `{slugs, confirm:"DELETE"}` → 删除并写 `audit/`（缺 confirm 返回 403） |
| `POST /api/open-file` | `{slug}` → 用系统默认程序打开 `pages/<slug>/md/page.md` |
| `POST /api/clean` | `{slugs:[], confirm}` → 删 `pages/<slug>` 与指定 `exports/`；写 audit |
| `POST /api/pick-folder` | 弹系统文件夹选择框，返回绝对路径（tkinter / PowerShell 兜底） |
| `POST /api/open-folder` | `{path}` → `explorer.exe <path>`（macOS/Linux 用 `open`/`xdg-open`） |

`wensu ui` 是唯一新增子命令；`wensu library ls|reindex|prune` 供命令行与 API 共用同一份实现。

## 5. 打开文件与文件夹（本轮不含 md 预览）

- **「打开文献文件夹」**：页面按钮 → `/api/open-folder` → 系统资源管理器打开 `pages/`（或某篇的目录）；
- **单个文件**：行内「打开」= 用系统默认程序打开 `md/page.md`（资源管理器双击等价）；
- 需要 md 渲染时仍回到客户端自带预览：会话里贴文件链接、或 agent 用 `present` 给文件卡 —— 与本 GUI 互不影响。

## 6. 与 DSH bundle 的关系（回到零耦合）

bundle 只做一件事：把 `wensu serve --stdio` 挂成 MCP 工具，**不注册任何 slot**、不含 client.js。
DSH 升版只受 ADR 0033 的版本闸门影响；GUI 完全在 Python 侧，DSH 换版本不受任何影响。
将来若想要"在 DSH 里点一下就打开"，只需在 `sidebar.footer.action` 放一个指向 `http://127.0.0.1:19872/`
的**链接按钮**（不写 React 逻辑，20 行以内），仍然与 DSH 版本弱耦合。
