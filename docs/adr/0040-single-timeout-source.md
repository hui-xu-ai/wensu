# ADR 0040 — 超时只有两个常量、一处校验；完成判定交给下载状态

- 状态：已接受（2026-12-05），取代 ADR 0039 的"新增 `await_download` 动词"思路
- 影响：`core/params.py`、`core/policy.py`、`core/config.py`、`adapters/bridge/*`、`native-host/main.py`、`extension/background*.js`、`plan_export.py`

## 背景

一个"动作最多等多久"，在链路上被定义了 **六到七次**，每处各有默认值与余量：

| # | 位置 | 值 |
|---|---|---|
| 1 | `params.py MAX_TIMEOUT_MS` | 15 s |
| 2 | `params.py MAX_DOWNLOAD_TIMEOUT_MS` | 60 s（已改 120 s） |
| 3 | `config.py max_action_ms / max_gate_wait_ms / max_download_ms / max_plan_seconds` | 15 s / 120 s / 60→120 s / 600 s |
| 4 | `plan_export.EXPORT_TIMEOUT_MS` | 55 → 120 s |
| 5 | `native-host/main.py` 请求校验 | 60 → 120 s |
| 6 | `extension downloadBudget` | `min(max(declared−3000, 3000), 55 s→120 s)` |
| 7 | `adapters/bridge/host.py` 请求期限 | 跟随传入 `timeout_s` |

后果：2026-12-05 排查"500 条导出失败"时，先改到 15→120 s，仍在 60 s 超时；再改宿主到 120 s，
**仍卡在 60 s**——因为还有一处没被找到。每次失败都新增一层保险，最终没有任何一层是"权威"。

同时，**完成判定被写成"超时"**：文件其实已经在下载目录里（实测 `savedrecs (4).bib` 2 121 KB，
解析出 500 条），内核却因等待窗口到点而报 `ACTION_EXPORT_MISSING` / `bridge.timeout`。

## 决定

1. **只有两个常量**：`max_action_ms = 15 000`、`max_download_ms = 120 000`（官方上限约两分钟）。
   其余各层一律引用它们，不得再写自己的数字。
2. **只有一处校验**：`policy.py`。`params.py` 中重复的 ceiling 判断删除（同一条规则不写两遍）。
3. **扩展不封顶**：`downloadBudget` 直接用请求里的 `timeout_ms`，去掉自定的 `min(..., 120 000)` 与 `−3000`。
4. **宿主与桥接只转发**：宿主校验"≤ 常量"，把请求值原样传给 `host.request`；桥接读回复的期限等于
   请求值 **加上一个统一的、有名字的余量**（`BRIDGE_REPLY_MARGIN_S`），不再有第二处封顶。
5. **完成判定用下载状态**：`chrome.downloads` 的 `state === "complete"` / `"interrupted"`，文件名匹配
   `.bib`；超时只作为"兜底到点仍未结束"的最后一句话，不再参与"是否成功"的判断。
6. **定位方法固化**：任何"等待类"故障先在四个边界打时间戳（内核发出 / 宿主收到 / 宿主转出 /
   扩展回报），差值指向哪个边界就改哪一层——不再凭注释或单次观察推断。

## 后果

- 改超时只需改一处（`config.py` 的两个常量），不会再出现"改到 120 s 却在 60 s 失败"；
- 500 条导出以"文件是否 complete"为准，慢下载不再被误判；
- 动作词汇表**不新增动词**，`await_download` 方案作废；
- 分层计时日志建议常驻在 debug 开关下（默认关闭），供下次同类问题直接取证。

## 被否方案

- **继续逐层调数字**：本次已证明会漏层，且每层默认值不同，改动不可推理；
- **新增 `await_download` 动词**（ADR 0039 原案）：扩展本来就实现了"点击→等下载→回报路径"，
  问题只是期限来源重复，不需要动协议与词汇表。
