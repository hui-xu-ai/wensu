# plan · wensu GUI + 设置中心 + 本地文献库

依据：`work/tasks/wensu-gui/intake.md`（G0）、`docs/adr/0033…0035`（G1）、
`docs/architecture/wensu-architecture.md`（C4-lite）。
目标：常驻 schema 5,476 t → ≈2.5k t；用户可开关工具、抓图方式、库路径；本地库可浏览/预览/清理；
检索默认先查本地。

## 改动面（逐个说清为什么必须改）

| 文件/目录 | 为什么必须动 |
|---|---|
| `src/scholar_search/server.py` | 按 `settings.json → mcp.tools` 只注册选中的工具；`search` 增加 `force_network` 与 `source` 字段 |
| `src/scholar_search/cli.py` | 新增 `wensu ui`、`wensu config get/set`、`wensu library ls/reindex/prune` |
| `src/scholar_search/settings.py`（新） | 单一设置来源：默认值合并、非法值回落 + `warnings` |
| `src/scholar_search/ui/`（新） | 本地 HTTP 服务：`/settings` `/library` `/status` `/clean`，127.0.0.1 + token |
| `src/scholar_search/library/`（新） | `library.sqlite3` catalog、reindex、本地优先检索、`history/<ts>/` 归档 |
| `src/scholar_search/core/service.py` | 落盘后 upsert 索引；重复 DOI 时归档旧 `md/` |
| `packages/dsh-wensu/package.json` + `client.js`（新） | `dsh.client` 半边：侧栏按钮 + 设置页 + 引导条 |
| `packages/dsh-wensu/cordis.patch.yml` | 说明默认白名单与"改后需重启" |
| `tests/unit/test_tool_whitelist.py`、`test_settings_merge.py`、`test_library_index.py`（新） | 三处行为各一组断言 |
| `scripts/check-bundle-compat.py` | 增加 `dsh.client.inject` 与两个 slot 名（`settings.plugins.tab`、`sidebar.footer.action`）检查 |
| `CHANGELOG.md` / bundle README / `docs/market/index.json` | 发版例行 |

## 任务表

| 编号 | 子任务 | 依赖 | 并行 | 委派 | 产物与 verify |
|---|---|---|---|---|---|
| T0 | **工具描述瘦身**：`search`/`page_read` 的长说明搬进 `scholar-search` 技能 | — | ✅ | 主线 | `python .tmp/mcp-cost-report.py`：`search` ≤1,000 t、合计 ≤3,900 t |
| T1 | 设置模型 `state/settings.json` + `wensu config get/set` | — | ✅ | 子代理 | `pytest tests/unit/test_settings_merge.py`；`wensu config set mcp.tools search,detail` 后文件变化、非法值进 `warnings` |
| T2 | `wensu serve` 按 `mcp.tools` 注册工具 | T1 | — | 主线 | 白名单 2 条 → 停/启 bundle → `Tool/listTools` 里 `mcp__wensu__*` 计数 = 2；删设置文件 → 回到全开 |
| T3 | 文献库目录规约 + 归档 + `wensu library ls/reindex/prune` | T1 | ✅ | 子代理 | 同一 DOI 抓两次 → `page.mhtml` 一份、`history/<ts>/md/` 两份；`reindex` 幂等 |
| T4 | `library.sqlite3` catalog + 本地优先检索 | T2,T3 | — | 主线 | `pytest tests/unit/test_library_index.py`；本地命中返回 `source:"local"` 且额度不变；`force_network:true` 走网络 |
| T5 | 宿主半边路由 `/_wensu/{health,settings,library,status,clean}`（取代原设想的独立 `wensu ui` 服务；只有非 DSH 客户端才需要独立服务） | T1,T3 | — | 主线 | `pytest tests/unit/test_gui_contract.py`；`/_wensu/health` 同源 200；`/clean` 缺 `confirm` → 400；`/library` 条数与磁盘一致 |
| T6 | client half：`sidebar.footer.action` 常驻按钮 + `settings.plugins.tab` 设置页 | T5 | — | 主线（新形态，先做最小可跑） | DSH 侧栏出现「文溯」；设置页改工具开关后 `settings.json` 与界面一致 |
| T7 | 一次性引导条（`conversation.composer.dock`）+ `ui.onboarded` | T6 | ✅ | 子代理 | 首次出现、点"知道了"后不再出现；`wensu ui` 未启动时按钮显示启动提示 |
| T8 | 文件页与清理：列表→预览（右侧栏）→确认删除→`audit/` | T5 | ✅ | 主線 | 点条目右侧栏渲染 `md/page.md`；假目录 `zz-test` 走完流程被删且 audit 有记录；取消则仍在 |
| T9 | 文档与发版：CHANGELOG、README、market index、五处版本号 0.18.0 | T6–T8 | — | 主线 | `python scripts/release-check.py` 11 门全绿；`wensu doctor` = ok |

## 分批（每批都可独立交付）

1. **第一批（零 UI、纯收益）**：T0 + T1。常驻从 5,476 t → ≈3.9k；设置文件就位。
2. **第二批（能力面）**：T2 + T3 + T4。白名单生效（≈2.5k t）+ 本地库可用 + 本地优先检索。
   这一步做完，命令行与 MCP 侧的价值已经完整，GUI 只是"更好用"。
3. **第三批（界面）**：T5 + T6 + T7 + T8。服务、设置页、侧栏入口、引导、文件页与清理。
4. **第四批（发版）**：T9，0.18.0。

## 风险与对策

- **T6 是首例自研 UI**：先按官方模板 `templates/decoration/` 渲染一个只显示"10 个工具/5 个开启"的最小页，
  跑通再扩功能；DSH 升版时 slot 名可能变 ⇒ 已纳入 `check-bundle-compat.py`。
- **本地优先可能被误读为"查过网络"**：结果必须带 `source` 与 `captured_at`，GUI/CLI 提供"重新联网抓取"。
- **清理误删**：只允许 `pages/<slug>` 与 `exports/` 子项；`cache/`、`state/`、`host/` 只显示体积不许删。
- **重启代价**：改 `mcp.tools` 需停/启 bundle（数秒）；UI 明确提示。
- **索引漂移**：磁盘为真相，命中时 `exists()` 校验，`wensu library reindex` 随时重建。
