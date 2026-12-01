# 方案：重做图片提取（`page_read(figures=true)`）

状态：**已确认（2026-12-01）**，待执行 S0 探测。本文件不含实现代码。
用户裁决：① 接受 `debugger` 权限，`figures` 默认关闭；② 元数据走 MHTML 侧解析（不上 content script）；
③ 上限沿用 12 张 / 1.2 MB / 8 MB。日期 2026-12-01。
上游：`NEXT-SESSION.md`（交接）、`docs/adr/0026-figures-via-cdp.md`、`CHANGELOG.md` 0.14.12–0.14.16、
原型 `F:\Users\xuhui\Documents\Edge\SCI-Figure-Extractor`。
证据地图：`prototype-map.md`（原型 1980 行通读）、`code-map.md`（当前代码接入点）。

## S0 探测结果（2026-12-01，离线，零额度）——**推翻了本方案的原假设**

样本取自本机 89 份已抓 `page.mhtml`：

| 样本 | `<figure>` | 页面 img | MHTML 图片 part | 现存 page2md 产出 | 缺口在哪 |
|---|---|---|---|---|---|
| Elsevier `j.cej.2023.144222` | 7 | 19 | 17 | **7 张全部本地化**（assets 7、外链 0） | 无 |
| Elsevier `j.sna.2024.116038` | 6 | 25 | 23 | — | 无 |
| ACS `jacs.6c13448` | 22 | 45 | 31 | **34 个本地链接 / 12 个文件** | 无 |
| MDPI `s26041303` | **0** | 41 | 9（含 4 张 figure，webp 550px） | **0 张**（`图 0/0`） | ① 页面没有 `<figure>`，`_figure_markdown` 出不了图块；② `img src` 与 `Content-Location` 只有 16/24 精确匹配，4 张 figure 全落在"主干匹配"里 |
| Wiley `pen.23634` | 13 | 43 | 13（全是 logo） | 24 个外链、0 本地 | figure 是 `loading=lazy`，**从未被下载** |
| Springer `s11468-024-02246-z` | 19 | 13 | 2（logo） | — | 同上：11 个 `img` 没有对应 part |

结论：
1. **"MHTML 抓不到图"在今天的 0.15.0 上不成立**：Elsevier / ACS 的 figure 已在包里，`page2md` 已经本地化。
2. MDPI 的缺口是**两处纯 Python 缺陷**（无 `<figure>` 容器、URL↔Content-Location 只按整串匹配），与 CDP 无关；按主干匹配即可命中 4 张。
3. Wiley / Springer 的缺口是**图从未被下载**（`loading=lazy`），CDP 同样拿不到——这是"没有字节"，不是"取不到字节"。
4. CDP 的预期价值只剩"已下载但没进 MHTML"这一类；本批样本里**一例都没有**。

**修订后的分期**：
- **A（零权限，先做）**：`page2md` 认非 `<figure>` 的图容器（MDPI 的 `div.html-fig-wrap` + `div.html-caption`）+ 主干匹配 + 覆盖率如实报告（"未加载" vs "没匹配上"）。预期 MDPI / Elsevier / ACS 全绿，Wiley / Springer 如实说"页面没加载"。
- **B（条件触发）**：只有 A 之后仍存在"图已下载却没进包"的实测样本，才上 CDP；§1–§7 就是 B 的完整设计，暂缓不动权限。


## 0. 为什么现在重做可能成（与 0.14.16 撤回时的差别）

| 上次的三个不稳前提 | 现在（0.15.0）有的东西 |
|---|---|
| 抓取时机靠 `sleep` 猜（0.14.13「抓早了」、0.14.15「等 MathJax 挤掉滚动」） | ADR 0031：`snapshot(mode=observe)` 按标签页元数据判就绪，抓取由证据触发 |
| 字节按索引取回，连续三次 `snapshot.expired` | `_collect_chunks`（`service.py:2060`）通用分片，上限 64 MiB；捕获有回执 |
| 元数据只能靠 `Runtime.evaluate`（原型 1044 行） | 改为从已抓 MHTML 解析 `<figure>/<figcaption>`，**零注入** |
| 「前 12 张图」就是 figure，信标吃掉配额 | 资格由 DOM 决定：只有 `<figure>` 内的 `<img>` 有资格 |
| 撤回理由：窗口必须可见、缓存必须冷 | **未解决** → 本次的前置探测（S0-1 / S0-2） |

结论：机制可借，前提必须实测。**先探测，再决定做不做**。

## 1. 通道与权限取舍（ADR 0026 修订 2 的核心）

| 备选 | 判定 |
|---|---|
| **A `chrome.debugger` + 被动 `Network.*`（选中）** | 唯一「读已下载字节、不向站点发新请求」的通道 |
| B `pageCapture` MHTML | 已实测：36 个 `<img>` → **0** 个图片 part（ADR 0026 背景） |
| C 页面自声明清单 + 再请求取字节 | 新增请求，破坏只读与「额度不变」 |
| D 本地 MITM 代理 | 要装 CA、接管全流量，信任模型整体改变 |
| E 解析磁盘缓存 | 私有格式、随版本变、被驱逐 |
| F 原型原样照搬 | `Runtime.evaluate`（1044）越过 ADR 0026 红线；`finally` 不 detach（1363）；body 无超时 |

权限代价（必须让用户看见）：
- `manifest.json` 加 `"debugger"`——本项目至今最大一次权限扩张；Edge 升级后可能要求重新确认扩展，商店审核更严；
- 抓取期间该标签页显示「正在调试此浏览器」，**对站点不可见**（服务器日志无新请求）；
- 与他人调试器互斥：用户开着 DevTools 时 `attach` 失败 → `figures.reason=unavailable`，抓取照常、无图；
- **默认关闭**：不开 `figures` 时一次都不碰调试器。

## 2. attach 时机（一次读取 = 一个附着窗口）

```
goto(url, assets:true)                 attach → Network.enable → tabs.update
   ↓（内核等就绪：snapshot(mode=observe)，流程不变）
snapshot(mode=capture, assets:true)    逐张 getResponseBody → 存图 → finally detach
```

硬规则：
1. **attach 必须在 `tabs.update` 之前**（`getResponseBody` 只认附着期发生的请求）；attach 与导航之间不做任何其它 await。
2. `Network.enable({maxTotalBufferSize:16MB, maxResourceBufferSize:4MB})`——够 12 张图，不做无上限（原型是 128/25 MB）。
3. **看门狗 25 s**：`snapshot` 没来时 worker 自动 detach，提示条不残留；gate / 风控 / 任何异常 → 立即 detach；`onDebuggerDetach` 只记录不重试。
4. **resume（零导航）路径不支持 figures**：页面早已加载完，附着无意义 → `figures.reason=no_navigation`，抓取照常。
5. 附着窗口内不执行其它动词。`assets` 是 `goto`/`snapshot` 的**新参数**，不是新动词（动作词表仍封闭）。

## 3. 落盘结构

```
pages/<DOI>/page.mhtml
pages/<DOI>/assets/figure-01.webp … figure-12.png
pages/<DOI>/assets/index.json
```

`index.json`：`[{n, url, file, mime, bytes, sha256, role: "figure"|"inline", caption?, reason?}]`

- 命名按页面文档顺序（`figure-01` = Figure 1）；`sha256` 写进 index，供验收逐张比对；
- **不重编码**：落盘字节与 HTTP 响应体逐字节一致；
- `page2md` 读 `index.json`，按**文件名主干**匹配 `<img src>`（0.14.14 教训：页面写 `.jpg`、浏览器下载 `.webp`），再走现有 `_localise_images`（`page2md.py:1197`）拷进产物 `assets/` 并改写为 `![caption](assets/…)`；
- 上限沿用 ADR 0026：**12 张 / 单张 1.2 MB / 合计 8 MB**；
- SVG/GIF 默认不收（`unsupported_type`）。若 S0-3 证明出版社用 SVG 画图（Nature 是 SVG），改为「`<figure>` 内的 SVG 放行，仍不重编码」。

## 4. 失败语义

回包恒带 `figures` 字段（未请求时 `null`）：

```json
{"figures": {"requested": true, "saved": 4, "bytes": 146831,
             "dir": "…/assets", "index": "…/assets/index.json",
             "skipped": [{"url": "…", "reason": "too_large"}],
             "reason": null}}
```

`reason` 枚举：`unavailable`（attach 失败 / DevTools 占用 / 权限缺失）、`no_navigation`（resume）、
`no_body`（响应体被驱逐）、`not_a_figure`（不在 `<figure>` 内）、`too_many`、`too_large`、
`total_cap`、`frame_budget`、`unsupported_type`、`stopped_by_risk`。

铁律：
- **拿不到 ≠ 页面没有图**：`page.md` 保留外链 + `meta.warnings` 如实写，不得把失败写成「页面没有图」；
- 遇墙 / 403 / 验证码：figures 一并停，audit 记 `figures.stopped_by_risk`，**不重试、不换路、不加请求**；
- 时间预算：抓图 ≤5 s、单张 ≤1 s，超出记 `frame_budget`；
- 额度：不新增导航 ⇒ `quota_charged` 不变（audit 里只能看到原有的那一次 `goto`）；
- 身份校验：捕获页 DOI 与请求一致才落图（复用 `citation_doi`）。

## 5. 验证计划（三档，汇报时声明档位）

**S0 前置探测（先做；不改 `src/`、不改 `manifest.json`；任一 no-go 就停）**

| 探测 | 问题 | 判定 |
|---|---|---|
| S0-1 | 温缓存（ADR 0028 的常态）下，附着期导航的图片响应体还能不能取到 | 记录温/冷可取比例；温缓存 <50% ⇒ 回包如实 `no_body`，或（需你批准）figures 读取改用 `bypassCache` 导航 |
| S0-2 | 窗口状态（正常聚焦 / 正常不聚焦 / 最小化）对图片加载的影响 | 必须存在**不抢焦点**且能拿到全部 figure 的状态；只有抢焦点可行 ⇒ 停下来问你 |
| S0-3 | MHTML 的 `<figure>/<figcaption>/img@src` 对三家（MDPI / Elsevier / Nature）的覆盖 | ≥80% 的 figure 能按主干对齐 |

**T1 单测（开发自证）**：`tests/js/figures_probe.js`（假 `chrome.debugger`：导航前 attach、只收 Image、超限记 reason、必然 detach、attach 失败不影响抓取）；`tests/unit/test_page_read_figures.py`（脚本化 adapter：上限、reason 枚举、`figures` 字段恒在）；`tests/unit/test_page2md_figures.py`（`.jpg` 页 vs `.webp` 体、离线可读）。
**T2 真实链路**：MDPI + Elsevier 各一篇（冷/温各一次）：sha256 与响应体一致、figure 数 = 页面 `<figure>` 数（或列明跳过原因）、audit 无新增导航、离线打开 `page.md` 图能显示。
**T3 用户验收**：你离线打开产物目录看图。
**回归**：`scripts/release-check.py` 11 门全绿；`test_response_budget.py`（提示 ≤300 字符）；`test_service_worker_cache_busting.py`（worker 改名）。

## 6. 改动面（逐个说明为什么必须改）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `extension/background-0.16.0.js`（改名） | CDP 采集 + `goto`/`snapshot` 的 `assets` 分支 + 看门狗 | 采集与导航必须同处一个 worker；改名是缓存破坏规则 |
| `extension/manifest.json` | `"debugger"` 权限 + worker 文件名 | 权限与版本 |
| `src/scholar_search/core/params.py` | `goto.assets`、`snapshot.assets` | 词表封闭：新参数必须过校验 |
| `src/scholar_search/adapters/bridge/policy.py` | 同上（host 侧） | 内核与宿主各一份规则，漏一处 = 装好的宿主拒参数 |
| `schemas/tools.json` | `page_read` 加 `figures` | 工具契约由 `scripts/dump-tools.py` 生成 |
| `src/scholar_search/server.py` | `page_read(figures=…)` + docstring | MCP 入口 |
| `src/scholar_search/core/service.py` | `read_page(figures)`、`_page_goto_params` 带 assets、取图 + 写盘 + 回包 | 编排所在 |
| `src/scholar_search/core/page_nav.py` | 导航动作带 `assets` | 唯一决定导航形状的模块 |
| `src/scholar_search/page2md.py` | 读 `index.json`、主干匹配、拷贝 | 链接改写 |
| `docs/adr/0026-figures-via-cdp.md` | 修订 2 | 决策落盘 |
| `docs/bridge-protocol.md` | `assets` 参数与图字节通道 | 协议文档 |
| `tests/js/figures_probe.js`、`tests/unit/test_page_read_figures.py`、`tests/unit/test_page2md_figures.py` | 新增 | 行为变更必补测试 |
| `CHANGELOG.md`、`skills/scholar-search/SKILL.md` | 条目 + 一句用法 | 发版与调用方 |

**不做**：不改动作词汇（不加动词）、不注入脚本、不设断点、不改页面、不禁用缓存、不重试。

## 7. 步骤与 verify（确认后执行）

| # | 动作 | verify |
|---|---|---|
| S0 | 三个 probe 落 `work/scratch/`，报告落 `work/reports/2026-12-01-figures-spikes.md` | 报告含三行 go/no-go 数字；任一 no-go 即停 |
| S1 | ADR 0026 修订 2（备选表 + S0 数据） | `git diff --stat docs/adr/0026-figures-via-cdp.md`；四段齐全 |
| S2 | 契约三处同步（params / policy / tools.json）+ 协议文档 | `pytest tests/unit/test_tools_json_matches_server.py tests/unit/test_tool_schema_contract.py -q`；`python scripts/check-plan.py` |
| S3 | worker：attach/detach、采集、看门狗、`assets` 分支 | `node tests/js/figures_probe.js`（exit 0） |
| S4 | 内核：取图、落盘、`figures` 回包 | `pytest tests/unit/test_page_read_figures.py -q` |
| S5 | page2md：`index.json` → 主干匹配 → 拷贝改写 | `pytest tests/unit/test_page2md_figures.py -q` |
| S6 | 真机两篇（MDPI / Elsevier，冷/温） | `work/scratch/verify-figures-0.16.0.py` 输出 sha256 对照 + audit 无新增 goto |
| S7 | 回归 + 发版准备（版本号五处、CHANGELOG） | `python scripts/release-check.py` 全绿；`pwsh -NoProfile -File tools/memory-gate.ps1` 无 `[OVER]` |

**回滚点**：S2 之后（纯契约，无行为变化）；S3/S4 各自提交后 `git revert` 即可；`assets/` 是新增目录，无迁移。

## 8. 已知坑（每条都在本项目踩过）

- 宿主按 `python-path.txt` import **安装版**包校验参数：新增 `assets` 必须装一次，否则宿主拒 `policy.params`。
- 帧上限 2 MiB（`policy.py:41`）：图字节必须走 `_collect_chunks` 分片（192 KiB/片），不能塞进 capture 回包。
- capture 条目 TTL 120 s（`background-0.15.0.js:885`）：12 张图必须在 120 s 内读完。
- `_page_next` 提示 ≤300 字符（`test_response_budget`）。
- 不可见窗口不绘制（HANDOFF）：S0-2 决定是否要在抓图时恢复窗口——那会打断用户，需单独确认。

## 9. 需要你拍板（三件）

- **Q1** `debugger` 权限：接受（推荐）/ 不做 figures / 只出清单不取字节。
- **Q2** 元数据来源：MHTML 侧解析（推荐，零注入）/ 另加声明式 content script（覆盖更好，但要在出版社域名上加脚本与 `host_permissions`）。
- **Q3** 默认关闭 + 上限 12 张 / 1.2 MB / 8 MB 沿用：是（推荐）/ 默认开启 / 调整上限。
