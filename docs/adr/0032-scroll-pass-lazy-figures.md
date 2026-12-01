# ADR 0032：读取前把页面滚一遍，让懒加载的图真的被请求

- 状态：**已采纳**（2026-12-01）
- 相关：ADR 0019（出版社白名单）、ADR 0026（CDP 抓图，已撤回）、ADR 0031（抓取时机）

## 背景

`pageCapture` 只带走**渲染进程里已经有的**资源。同一篇 Wiley（`10.1002/pen.23634`）：

| 观测 | 结果 |
|---|---|
| 2026-11-26 自动读取的抓取 | 13 个图片 part，**0 张 figure** |
| 2026-12-01 自动重读（refresh） | 18 个图片 part，**1 张 figure**（`fig-0001`） |
| 用户手动会话的网络面板 | **12 张 figure 全部 200** |
| 用户手动会话（打开扩展后刷新） | 12 张全被扩展取到，无遗漏 |

页面里 12 个 `figure__image` 全部是 `loading="lazy"`（全页 27 张 lazy）。用户的观察与之一致：
**"配合快速滚动可以加速图片加载"**。也就是说，图不是"抓不到"，而是"没被请求"——
我们的自动读取从不滚动，而 `chrome.debugger` 也只能读到已下载的字节（ADR 0026 的结论依然成立）。

本机 89 份抓取里另有 3 份**被滚过的** Wiley 系页面确实带出了 figure part
（`anie202100006-fig-0004-m.jpg` 等），证明"滚过 → 进包"这条路是通的。

## 备选

### 备选 A：维持现状，接受缺图
- 优点：零改动、零权限。
- 被否理由：51 份声明了图的抓取里 19 份一张都没有（37%），缺的几乎全是懒加载页；这是用户可见的缺陷。

### 备选 B：`scroll_pass` —— 声明式 content script 滚一遍（选中）
- 优点：只做页面本来就该发生的滚动，**不发任何页面没有声明的请求**；不需要 `debugger`；
  能力可由 `FEATURES` 协商，老 worker 不认就跳过；可回滚（删脚本 + 还原 manifest）。
- 代价：`manifest.json` 增加 `host_permissions` 与一条 `content_scripts`（26 个出版社域名，
  来自 ADR 0019 的名单）；滚动对站点可见（等同于读者翻看）。

### 备选 C：`chrome.debugger` + `Emulation.setDeviceMetricsOverride`（拉高视口逼出懒加载）
- 优点：不改页面 DOM，一次调用可能让全部图进入视口。
- 被否理由：又要把本项目"最大的一次权限扩张"（`debugger`，0.14.16 才刚撤回）加回来，
  且视口变化会改变页面渲染，风险大于收益；ADR 0026 的教训是这条链依赖太多不稳前提。

### 备选 D：让用户手动滚动后再 `snapshot`
- 优点：零权限（`snapshot` 本就不限域名）。
- 被否理由：可以手动用，但自动化链路仍然缺图；只能是兜底，不能是默认。

## 决策

采用备选 B：新增动作 **`scroll_pass`**（无参数，预算由动作自身的 deadline 决定），
由 `content/scroll.js` 在出版社域名上逐屏滚动一遍（0.9×视口，220 ms/步，最多 40 步或 6 s），
滚到底后等图片加载稳定（≤2 s）再滚回顶部并回报 `{steps, height, images, loaded, elapsed_ms}`。

- `page_read(assets=true)` 时，在**就绪判定之后、抓取之前**执行一次 `scroll_pass`；
  默认关闭，不改变现有读取行为。
- worker 在 `FEATURES` 广告 `scroll_pass: 1`；内核只在协商到该特性时才发这个动作，
  老 worker 上如实记 `scroll: "unsupported"`。
- 失败（无 content script / 超时）**不阻断读取**：抓取照做，答案里写明
  `scroll.reason`，缺图由 `page2md` 的"仍是外链"告警继续如实报告。

## 后果

- 权限面：`host_permissions` + `content_scripts` 覆盖 26 个出版社域名，**不含 `debugger`**；
  比 ADR 0026 那次扩张小一个量级，但仍需用户重新确认扩展。
- 时间：每次 `assets=true` 的读取多 1–7 s（滚动 + 等图），不占额度（不新增导航）。
- 站点侧：请求的是页面自身声明的图片，与读者翻看一致；不新增任何页面没有的请求。
- 回滚：删 `content/scroll.js` 与 manifest 中对应两条，`params.py`/`policy.py` 删 `scroll_pass`。

## 验证（2026-12-01，真机，同一篇 Wiley `10.1002/pen.23634`）

| 轮次 | 配置 | `readiness.scroll` | 抓取里的 figure part |
|---|---|---|---|
| 基线 | 无 `assets` | — | **1 / 12** |
| 1 | `scroll_pass`，只滚 `window` | `ok, steps: 1` | 1 / 12 |
| 2 | 同上，改脚本前 | `ok, steps: 1` | 1 / 12 |
| 3 | 扫所有可滚容器，停止条件改为"没动过" | `ok, steps: 30, loaded 16 → 46 / 48` | **12 / 12** |

第 3 轮抓取 5.08 MB（基线 3.12 MB），44 个图片 part，12 个 figure part 全在；随后 `page2md`
产出 `图 12/0 缺 · 外链 0`、`assets/` 12 个文件，图注是干净的 `Figure 1 … Figure 12`。

两次失败留下的两条教训（写进实现注释）：
1. **窗口不是唯一滚动面**——Wiley 在带 `overflow: auto` 的内层列里滚，只滚 `window` 时
   "已到底"立刻成立（`steps: 1`）；停止条件必须是"这一步没有任何容器移动"。
2. **content script 的文件是缓存的**——改完必须重载扩展，否则跑的仍是旧脚本（前两轮就是这样）。

## 三家真机复测（2026-12-01 晚）

| 出版社 | 文章 | `readiness.scroll` | 抓取里的正图 |
|---|---|---|---|
| Wiley | `10.1002/pen.23634` | `ok, steps: 30, loaded 16 → 46/48` | **12 / 12**（`fig-0001…0012`）✅ |
| Elsevier | `10.1016/j.cej.2023.144222` | `ok, steps: 7, loaded 18/20` | **6 / 6**（`gr1…gr6` + `ga1`）✅ |
| Springer | `10.1007/s11468-024-02246-z` | `ok, steps: 5, loaded 2/22` | **0 / 14**（`11468_2024_2246_FigN_HTML.png` 全未取到）❌ |

### 0.16.1 后的复测（2026-12-01 深夜，走 MCP 工具与已装版本）

| 检查 | 结果 |
|---|---|
| `page_read(10.1002/anie.202100006, assets=true)` | `readiness.scroll = {ok, steps: 11, moved: 7648, containers: 2, loaded 24/26, pending 0}` |
| 抓取 | 24 个图片 part，**figure part 4 个**（`anie202100006-fig-0001…0004`） |
| `page2md` | 6 个 `assets/` 文件，Markdown 里 `![Figure 1 …]` 到 `![Figure 4 …]` 全部指向本地 |

**一处更正**：0.16.1 的 CHANGELOG 曾把 12/1 的失败归因为"Edge 不自动授予升级新增的 host
permissions"。复测证明不是——扩展详情页当时列的还是**旧的 26 家站点清单**，说明浏览器跑的是
上一版构建（重载没落到实际加载的那份上）。权限从未被拒；重载到 0.16.1 后一次即通。
`content_script_missing` 这条诊断仍然保留，因为它让"构建没生效"读起来像"页面没有监听者"，
而不是"文章没有图"。

## 限制：Springer 的懒加载图没有被滚动唤醒
同一篇 Springer，滚动脚本回报成功（`steps: 5`，随后"没有容器再移动"），但 22 张图里只有 2 张完成下载，
14 张 `loading="lazy"`、`src` 在 **`media.springernature.com`（跨域 CDN）** 的正图一张都没进来。

之后又试了三轮（2026-12-01 深夜，每轮 1–2 额度）：

| 尝试 | 结果 |
|---|---|
| 容器滚动 + 内层列识别 | `steps 4, moved 3356, loaded 2/22, pending 12` |
| 内核侧"未就绪再试一次"（等 content script 注入） | 注入因此稳定命中（`ok: true`），但要的是图不是动作 |
| 逐图 `scrollIntoView` | `loaded 5/22, pending 9`，抓取仍 849 KB、0 张正图 |
| 抓取前再等 2.5 s | 不变：那 9 张**不是慢，是卡住**（11 s 后仍未 complete） |

结论：Springer 的 `<picture><source …><img loading="lazy">` 在自动读取的会话里请求会挂起，
`scrollIntoView` 只能唤醒其中一部分；要追下去得抓 packet/CDP 看这 9 个请求卡在哪一层，
成本高于收益。**口径不变**：Springer 需读者手动滚一次（或走 `snapshot` 抓当前标签页）。

**当前口径**：`assets=true` 对 Wiley / Elsevier 有效；Springer 仍需读者在浏览器里手动滚一次
（`snapshot` 抓当前标签页那条路本来就不限域名，ADR 0018）。`page2md` 会照旧告警
"N 张图片仍是外链：页面没加载它"，不会把缺图说成"页面没有图"。



## 被否决的替代

见上文 A/C/D。补充一条：把 `loading="lazy"` 改成 `eager` 属于修改页面，ADR 0026 已明文禁止。
