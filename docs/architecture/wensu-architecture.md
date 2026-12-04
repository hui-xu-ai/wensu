# wensu 总体架构（C4-lite，2026-12-03 版）

> 口径：本文件描述**加入 GUI、设置中心与本地文献库之后**的目标形态；已实现/待实现用 ✅/⬜ 标注。
> 决策依据见 `docs/adr/0033…0035`，目录规约见本文末"数据布局"。

## L1 · Context（谁在用、和谁说话）

```
        用户（DSH 桌面端 GUI / 终端）
                  │ 点界面               │ 提需求
                  ▼                     ▼
        ┌──────────────────┐   ┌──────────────────────┐
        │ DSH 桌面端        │   │ Agent（会话内）        │
        │ 右侧栏 md 预览 ✅  │   │ 通过 MCP 调用工具      │
        └────────┬─────────┘   └──────────┬───────────┘
                 │ HTTP 127.0.0.1+token    │ stdio (MCP)
                 ▼                         ▼
        ┌────────────────────────────────────────────┐
        │            wensu（Python，本机）             │
        └───────┬───────────────────────────┬────────┘
                │ 本机 HTTP（bridge.json）    │ 文件
                ▼                           ▼
     ┌──────────────────┐        ┌──────────────────────┐
     │ 浏览器 + 扩展      │        │ 本地文献库（磁盘）      │
     │ 用户已登录的 Edge  │        │ pages/ + library.db  │
     └────────┬─────────┘        └──────────────────────┘
              │ 只读页面/点击
              ▼
     学术站点（CNKI、Web of Science）与出版社页面
```

## L2 · Container（进程与职责）

| # | 容器 | 职责 | 边界 |
|---|---|---|---|
| 1 | **浏览器 + 扩展（MV3）** ✅ | 唯一会点击、读页面、抓图（CDP）的地方；动作词汇封闭为 10 个 | 不识别验证码；遇验证码/`/verify/home`/登录跳转即停（ADR 0022） |
| 2 | **原生宿主**（`scholar-host.exe` → `python -m …`） ✅ | 扩展 ⇄ 内核的桥；机器级单实例锁，端点写 `host/bridge.json` | 只转动作，无站点逻辑（ADR 0029） |
| 3 | **内核 `core/service.py`** ✅ | 计划编排、额度/冷却、风控处置、抓取、CDP 图采集、落盘 | 只读；不写第三方文献库 |
| 4 | **渠道 `channels/<name>/<ver>/`** ✅ | `manifest.json` + 解析（cnki / webofscience） | 新增渠道不改内核 |
| 5 | **CLI `wensu`** ✅ | `search/detail/page2md/export/status/doctor/setup/browser/jcr/assets/reset` | 人用入口 |
| 6 | **MCP 服务 `wensu serve --stdio`** ✅ | 供 agent 调用的工具集；**新**：按 `settings.json` 的 `mcp.tools` 白名单只注册选中的工具 | 进 agent 前缀，必须精简 |
| 7 | **设置中心 `wensu ui`（新，⬜）** | 127.0.0.1 + 一次性 token 的本地 HTTP，端点 `GET/POST /settings`、`GET /library`、`GET /status`、`POST /clean` | 只监听回环；无 token 一律 403 |
| 8 | **文献库 `library/`（新，⬜）** | `pages/<slug>/` 落盘 + `library.sqlite3` 索引；**本地优先检索** | 索引可从磁盘重建，不是唯一真相 |
| 9 | **DSH bundle：host half** ✅ | 一行 `mcp-client` 行 → 拉起 `wensu serve --stdio` | 不含业务逻辑 |
| 10 | **DSH bundle：client half（新，⬜）** | `sidebar.footer.action`（常驻「文溯」按钮）+ `settings.plugins.tab`（完整设置页）；只画界面，数据走 #7 | 不写 md 渲染器：预览交给右侧栏 |

## 三条关键数据流

1. **检索（本地优先）**：请求 → `library.sqlite3`（DOI/标题/作者/年份 LIKE/FTS）→ 命中则返回
   `source: "local"` + 文件路径；未命中或 `force_network` 才走"计划 → 扩展动作 → 解析"→ 落库 + 更新索引。
   额度只对**网络**动作计数；命中本地为零额度。
2. **抓取 → 入库**：`page_read(assets=true)` → `page.mhtml` + CDP 图 → `pages/<slug>/`；`page2md` →
   `md/page.md` + `links.csv` + `meta.json`；任一写入后更新 `library.sqlite3`（upsert by doi）。
3. **GUI**：client half 读 `state/ui.json` 拿端口/token → `GET /settings`、`GET /library` → 渲染；
   点条目**只返回文件路径**，由 DSH 右侧栏默认预览打开；清理走 `POST /clean`（清单→确认→删→audit）。

## 设置模型（单一来源：`state/settings.json`，schema_version + 默认值合并）

```jsonc
{
  "schema_version": 1,
  "library": { "root": "%LOCALAPPDATA%/scholar-search/pages", "keep_history": true },
  "capture": { "figures": "cdp",        // cdp | mhtml | off
               "cdp_attach": true, "settle_ms": 800 },
  "mcp":     { "tools": ["search","detail","detail_many","page_read","page2md"] },
  "search":  { "local_first": true, "min_local_hits": 1 }
}
```

写入口：GUI（`POST /settings`）、CLI（`wensu config set …`）、手改文件三种；改 `mcp.tools` 后需停/启 bundle
（MCP 握手时读一次）。校验：未知键保留原样、非法值回落默认并在 `GET /settings` 的 `warnings` 里报出。

## 数据布局（文献库；`/`→`_` 已由 `_page_slug_for` 实现 ✅）

```
%LOCALAPPDATA%\scholar-search\
├─ library.sqlite3          # ⬜ 目录索引（doi, title, year, channel, captured_at, path, figures）
├─ state\settings.json      # ⬜ 设置单一来源
├─ state\ui.json            # ⬜ {pid, port, token, started_at}
├─ host\bridge.json         # ✅ 扩展桥端点（ADR 0029 已有）
├─ pages\<doi_slug>\        # ✅ 一个 DOI 一个文件夹：10.1021/jacs.6c13448 → 10.1021_jacs.6c13448
│   ├─ meta.json            #    标题/DOI/URL/渠道/抓取时间/图统计/source
│   ├─ page.mhtml           #    原始抓取（只留最新）
│   ├─ assets\              #    CDP 抓到的图（fig-NN.ext + index.json）
│   ├─ md\page.md           #    处理结果（可重复生成）
│   ├─ md\links.csv, meta.json
│   └─ history\<ts>\md\     #    ⬜ 同一 DOI 再次抓取时旧 md 归档（keep_history 控制）
├─ exports\  cache\  audit\  logs\  tmp\   # ✅ 现状不变；GUI 只显示体积，cache/state 不允许删
```

## 与既有红线的对应

- 只读红线不变：库里的东西全部来自"用户已登录浏览器里读到的页面"，不下载 PDF/CAJ。
- 遇风控即停：本地命中不触发网络，天然规避；网络路径行为不变。
- 用户目录只读：GUI 的删除只允许 `pages/<slug>` 与 `exports/` 子项，必须清单+确认+audit。
- 最小介入：GUI 只新增 `ui/` 与 `library/` 两个包、client half 一个文件；内核与渠道不动。
