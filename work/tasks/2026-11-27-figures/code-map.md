# 图片提取重做 — 当前代码接入点地图（v0.15.0）
figures via CDP 全链已于 0.14.16 撤回（ADR 0026）。以下是重做时必须接线的现存位置。

## 1. page_read 内核（src/scholar_search/core/service.py）
- service.py:1347 — `read_page` 公开入口；:1383-1387 校验 `resume_job_id` 与 `refresh` 互斥。
- service.py:1519 — `_read_page` 主流程（选 tab → 导航 → 观察 → 捕获 → 判读）。
- service.py:1226 — `_page_goto_params` 组装 `goto` 参数（含 halt 标记，ADR 0025）。
- service.py:1250 — `_await_gate_clear` 人墙等待（只轮询 title，不发请求，ADR 0027）。
- service.py:1300 — `_follow_fulltext` 处理 `view:"full"` 的第二次导航（ACS 等）。
- service.py:2267 — `_observe_before_capture` 捕获前观察；:2302 组装 `{mode:"observe", observe_ms}`。
- service.py:2351 — `_resume_page` 按 job_id 续读，**从不导航**（0 额度，ADR 0031）。
- service.py:2060 — `_collect_chunks` 逐块索要 base64 并拼装 MHTML；:2072 用 `MAX_SNAPSHOT_BYTES` 拦截超限。
- service.py:557 — `MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024`，捕获总字节上限。
- service.py:2499/2518 — `snapshot`/`_snapshot_locked` 只读当前 tab 的抓取动词（不发请求、不导航）。
- service.py:155/190/219/289 — `_page_stage`/`_page_terminal`/`_page_evidence`/`_page_full_text` 回包组装。
- service.py:2427/2453 — `_stage_page`/`_publish_page` 落盘 page.mhtml 与 meta。
- **figures 残留：无。** `figures`/`assets` 在 core/service.py、core/params.py、core/browser.py 零命中；仅 page2md.py（下游 HTML 侧）与 cli.py:333 `force_assets`（bootstrap 资源刷新，无关）出现。

## 2. 桥协议
- src/scholar_search/core/params.py:38 — `ALLOWED_KEYS` 动作词表（动词 → 允许参数）。
- src/scholar_search/core/params.py:71 — `snapshot` 允许键 `{token, offset, tab, tab_id, mode, observe_ms}`；**`assets` 参数已不存在**。
- src/scholar_search/core/params.py:127 — `validate_params` 白名单校验实现。
- AGENTS.md §6 动作词汇封闭列 `goto…sleep`（未含 `snapshot`/`await_gate_clear`）：新增动词仍须 ADR 并同步 host+扩展。
- docs/bridge-protocol.md:61 — `snapshot` 参数/回包表（无 `assets`）；:63-65 说明它唯一免域名白名单、MHTML 1–5 MB 不走桥。
- docs/bridge-protocol.md:105-108 — §Size limits：每帧 ≤ 2 MiB，`read_html` 按 UTF-8 截断 1 MB。
- src/scholar_search/adapters/bridge/policy.py:41 — `MAX_FRAME_BYTES = 2 * 1024 * 1024`（2 MiB 帧上限常量）。
- src/scholar_search/adapters/bridge/host.py:39/52 — `read_frame` 拒收、`write_frame` 拒发超 `MAX_FRAME_BYTES` 的帧。

## 3. 扩展 worker（extension/background-0.15.0.js）
- background-0.15.0.js:747 — `onHostMessage` 动作分发入口 + 回包组装。
- background-0.15.0.js:866 — `chrome.pageCapture.saveAsMHTML({tabId})` 页面捕获。
- background-0.15.0.js:598 — `observeTab(tabId, budgetMs)` 就绪观察；:861 捕获前调用它。
- background-0.15.0.js:192/213 — `CHUNK_BYTES = 192*1024` 与 `sliceChunk` 分片；:205 `bytesToBase64`。
- background-0.15.0.js:827-843 — 分片回包 `{token,total,base64,tab_id}` 组装。
- extension/manifest.json:45 — content script 现仅 `content/capture.js`；:20/29/35 为 `content/actions.js`。
- **`extension/content/readiness.js` 已不存在**（0.14.16 删除，未恢复）；`readiness_observe` 成本仍在 worker:21，实现并入 capture.js。

## 4. page2md（src/scholar_search/page2md.py）
- page2md.py:909 — `_figure_block` 单图 → markdown（:463/:939 两处调用）。
- page2md.py:931 — `_figure_markdown` 收集最多 40 张图；:1129-1135 拼 `## Figures` 段。
- page2md.py:1197/1203 — `_localise_images`，建立 `assets/` 目录。
- page2md.py:1214-1222 — 按名字写入 `assets/<name>` 并改写链接为 `![](assets/name)`。
- page2md.py:1239-1254 — 内容寻址命名（`_asset_name(bytes, name)` 保主干）后 `re.sub` 批量改写。
- page2md.py:1577 — `_figures_of` 供 index/brief 的图清单。

## 5. 测试
- **tests/unit/test_page_read_figures.py 不存在**：现有 tests/unit/*.py 全量清单无此文件；`git show --stat v0.14.16` 记 `test_page_read_figures.py | 119 ------`。
- 捕获/回包预算相关：test_snapshot_verb.py、test_snapshot_timeout.py、test_response_budget.py、test_capture_diagnostics.py、test_capture_lease.py、test_capture_unconfirmed.py、test_worker_observation.py、test_page_readiness.py、test_readiness_contract.py、test_real_capture_findings.py、test_diagnostic_budgets.py、test_page_paths_unique.py、test_page_resume.py。

## 6. 参数白名单/额度（新增参数须同步）
- 安装版包侧：params.py:38/71/127 + service.py:1347 签名与 service.py:542 `_page_spec` 的 verbs（`goto, read_html, wait_for, sleep, snapshot, await_gate_clear`，无 `assets`）。
- host 侧：native-host/main.py 按 `python-path.txt` import 安装版包；校验入口 policy.py:91 `validate_request` → :105 `validate_params`。
- 第三处易漏：schemas/tools.json:429 `page_read` 工具 schema（:453 `resume_job_id` 为范例）。

## 7. git 考古（只读）
- `git tag --list 'v0.14.1*'` → v0.14.1/10/11/12/13/14/15/16/17/18/19（抓图窗口 = 0.14.14–0.14.16）。
- v0.14.14（图片随回包返回）：CHANGELOG.md +28、NOTICE、docs/adr/0026 +19、background-0.14.13→0.14.14.js +66、extension/content/readiness.js +78、manifest.json +61、packages/dsh-wensu/package.json、pyproject.toml、core/service.py +64、page2md.py +38、tests/js/figures_probe.js、test_page_figure_files.py +28、test_page_figures.py +13。
- v0.14.15（公式修正）：CHANGELOG.md +28、NOTICE、background 改名 0 行、readiness.js +24、manifest.json、packages/dsh-wensu/package.json、pyproject.toml、page2md.py 6、test_page2md_math_budget.py、work/scratch/probe-math.py。
- v0.14.16（撤回）：CHANGELOG.md +35、NOTICE、docs/adr/0026 +20、background-0.14.15→0.14.16.js −225、readiness.js −96、manifest.json −63、packages/dsh-wensu/package.json、pyproject.toml、schemas/tools.json −7、core/browser.py +3、core/params.py −16、core/service.py 201、page2md.py −72、server.py −11、tests/js/figures_probe.js −242、test_page_figure_files.py −107、test_page_figures.py −78、test_page_read_figures.py −119。
- 验证档位：只读静态取证（读 params.py/host.py/policy.py/manifest/bridge-protocol/扩展 worker 行号 + 4 条只读 git 命令），未跑测试、未触浏览器链路。
