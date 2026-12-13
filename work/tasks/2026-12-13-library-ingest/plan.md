# 方案：page_read 自动转 md + 两条落点（文献库 / 未认领区）

- 日期：2026-12-13　依据：ADR 0043 / 0044 / **0045** + 用户当日口径（§0）
- 一句话：**抓取不再打断工作**。有 bib → 直接进文献库；没有 bib → 落未认领区，活干完后一次性问用户
- 不在本步：`records_select`/临时工作区（§12.7 第 5 步）、`wiki` 工具（第 4 步）、GUI 改读 DB（第 6 步）

## 0. 用户口径（决策依据）

1. **主流程**：bib 给 DOI 与题录 → `page_read` 抓正文 → 库里一行完整（`status: ok`）。
2. **例外**：DOI 来自用户输入或 AI 其他渠道。**文件夹命名规则不变**，但**不进文献库**，
   放进未认领区。
3. **不打断**：抓取过程中不询问、不检索、不写库；补题录与入库都不影响 AI 正在做的活。
4. **一次性询问**：AI 把手上的活干完，用一条汇总问题问"这些要不要进文献库"；用户点头才搬迁 +
   按 DOI 取 bib 补题录。
5. 已定：`settings.libraryRoot` 为空时自动落 `%LOCALAPPDATA%\scholar-search\library`。

## 1. 两个落点

```
%LOCALAPPDATA%\scholar-search\
├─ library\                    ← 文献库（ADR 0043）：只含"用户确认过"的
│   ├─ papers\<slug>\           page.mhtml + assets/ + md/
│   ├─ .db\library.db          papers / doi_aliases
│   └─ wiki\                   AI 知识层
└─ pending\                    ← 未认领区（ADR 0045）：运行数据，不进库根/备份/迁移
    └─ <slug>\                 同构的 page.mhtml + assets/ + md/ + meta.json
```

`pending/<slug>/meta.json`：`{doi, captured_at, page_title, capture_sha256, has_md}` ——
页面标题只在这里给人看，**`papers.title` 仍只有 bib 一个来源**（ADR 0044 不受影响）。

## 2. 状态机

| 场景 | 落到哪 | `library.db` | 何时问用户 |
|---|---|---|---|
| `wos_fetch` 拿到 bib | 只写题录行（`rel_dir` 为空，"有题录、未抓"） | 有行 | 不问 |
| `page_read` + 库里有该 DOI 的 bib | `papers/<slug>/` | 补抓取列，`status=ok` | 不问 |
| `page_read` + 库里没有 bib | `pending/<slug>/` | **不写** | 干活结束后一次 |
| 用户同意认领 | `pending/<slug>/` → `papers/<slug>/`；先 `wos_fetch(DO=…)` 取 bib | 写行 `status=ok` | — |
| 认领时 WoS 查不到 | 留在 `pending/` | 无 | 下次再说 |
| 抓取失败 / 仅摘要 | 不落盘、不建项 | 无 | — |

## 3. 三条流程

### 3.1 主流程（有 bib，零打断）
`wos_fetch` → bib 题录进库 → `page_read(doi)` 命中题录 → 抓正文 → 自动 `page2md` 到
`papers/<slug>/md/` → 写抓取列 → `status=ok`。用户视角：检索、抓取、提问，全程没有多一个问题。

### 3.2 例外流（无 bib，落未认领区）
`page_read(doi)` → 库里查不到 bib → 抓正文 → 自动 `page2md` → 落 `pending/<slug>/` → 返回
`{pending: true, pending_path, pending_total: N}`，并附一句**给 AI 的收尾提醒**：

```
"pending_hint": "这篇已存入未认领区（尚未进文献库）。不要在任务中途询问用户；
                 交付前用 library(action='pending') 汇总一次，问用户是否需要认领。"
```

### 3.3 收尾与认领
AI 交付前 `library(action="pending")` → 得到 `[{doi, page_title, captured_at, has_md}]` →
**一条**汇总问题（不是逐篇）→ 用户挑 → `library(action="claim", dois=[…])`：
逐条 `wos_fetch(DO=("…"))`（约 4 个动作/篇的配额）→ 拿到 bib → `mkdir papers/<slug>` →
搬 `page.mhtml` / `assets/` / `md/` → 写 `papers` 行 → 删除 `pending/<slug>`。
查不到 bib 的条目原样留在 pending，并在返回里如实列出（不静默丢）。

## 4. 改动清单（每步带 verify）

| # | 文件 | 改动 | verify |
|---|---|---|---|
| S1 | `core/librarydb.py` | `upsert_bib()`（只写题录列）/ `attach_capture()`（只写抓取列）；`rel_dir` 放宽为可空；`check()` 跳过未抓行；新增 `page_title` **不进库**（留在 pending meta） | 单测：两条写入路径互不覆盖；先 bib 后抓 / 先抓后认领 的状态迁移 |
| S2 | 新 `core/pending.py` | 未认领区：`save(slug, meta)` / `list()` / `get(slug)` / `move_to_library()` / `clear()`；slug 规则复用 `librarydb.slug_for_doi` | 单测：落盘可列举、搬迁后源目录消失、`clear` 需确认、非法 slug 拒绝 |
| S3 | `core/service.py` + `server.py` | `page_read` 成功分支：自动 `page2md`（固定落到落点的 `md/`）→ 有 bib 则 `attach_capture`、无 bib 则 `pending.save` → 返回体加 `md` / `pending` / `pending_total` / `pending_hint`；`_page_next()`（`service.py:146`）改写 | fixture 抓取：两种情况落点正确、`papers` 行数不变（无 bib 时） |
| S4 | `server.py:976-993` | 删除 `@mcp.tool() page2md` 注册（`service.page2md()` 保留给内部与 CLI） | `schemas/tools.json` 不含 page2md |
| S5 | 新工具 `library`（`server.py`） | `action: pending \| claim \| list`；claim 必须显式给 `dois`，且不自动认领 | 单测：claim 调用 WoS 的路径可被 fake 替换；无 doi 报错 |
| S6 | `settings.py:53-75` | `RECOMMENDED_TOOLS` 去 `page2md`、加 `library`；老配置写 `page2md` → 告警"已下线，已忽略" | 单测：老配置无异常 + 一条 warning |
| S7 | `cli.py` | `wensu library pending [--clear]`、`wensu library claim <doi>…` | 真机：pending 列表与清理 |

预算：净增约 400–500 行（含 `pending.py` 与测试），零新依赖。

## 5. 明确不做

- `page_read` 内部自动检索 WoS（花配额、绕过用户决定）。
- 从网页解析题录（ADR 0044 备选 A/B 已否）。
- 自动认领、自动清 pending、给 pending 设 TTL。
- 笔记写进 DB（笔记在 `wiki/`）。

## 6. 风险

- **工具面 +1**（`-page2md +wiki +library`，净 +1）：这是这条需求直接带来的；若不接受，退路是把
  `pending`/`claim` 挂成 `page_read` 的参数（净 0，但 `page_read` 语义变重）。**这条需要你确认。**
- **pending 会累积**（每篇约 3 MB）：不设 TTL 是有意的（自动删要审批、会打断工作流）；
  出口是"看到计数 → 人决定"。
- **转换失败不等于抓取失败**：`md: null` + `md_error`、`has_md=0`，源文件照常落点。
- **列混写**：`upsert_bib` 不收抓取键、`attach_capture` 不收题录键，用参数断言挡住。

## 7. 验收（三档）

1. **单测**：S1/S2/S5/S6 全绿；`ruff` + `mypy --strict` 干净。
2. **真实链路（安装态，约 6–10 配额）**：① 主流程——`wos_fetch` 一条 → `page_read` → 库里
   `status=ok` 且 md 在 `papers/`；② 例外流——直接 `page_read` 一个没查过的 DOI →
   **库行数不变**、`pending/` 多一项、返回 `pending: true`；③ 认领——`library(claim)` →
   `papers/` 出现该项、`status=ok`、`pending/` 少一项。
3. **用户验收**：`wensu library list` 里只出现你确认过的；`wensu library pending` 里是还没认领的；
   AI 在你没说"认领"之前不会自己去查 WoS，也不会在任务中途问你。
