# 架构审计：超时与防御性限制的分布（2026-12-05）

对象：wensu 微内核（`src/scholar_search`）+ 原生宿主（`native-host`）+ 扩展（`extension`）。
方法：全仓扫描所有超时/预算/上限常量，按"谁定义、谁校验、谁执行"归类。共 226 处命中，下表是其中
**决定性**的部分。

## 一、架构分层（一次动作要穿过 6 层）

```
渠道插件 (channels/*/v*/plan_*.py)      ← 声明 Action(verb, params, timeout_ms)
   ↓  plan: list[Action]
内核校验 (core/params.py, core/policy.py) ← 参数合法性 + 单动作上限 + 计划总预算 + 配额/冷却/租约
   ↓  frame {action, params, timeout_ms}
桥接客户端 (adapters/bridge/__init__.py)  ← socket 到宿主；读回复的 socket 期限
   ↓  newline-delimited JSON
原生宿主 (native-host/main.py)            ← 再校验一次 timeout_ms；转发给 host.request()
   ↓  native messaging
扩展 background (MV3 service worker)      ← 解析动作、等下载、重连、把回复写回
   ↓  chrome.scripting / sendMessage
扩展 content script (content/actions.js)  ← 真正在页面里执行，自带 deadline 与 clamp
```

**每一层都独立地重新定义了"能等多久"**，没有一层引用上一层的权威值。

## 二、决定性常量（按层）

| 层 | 位置 | 常量 | 值 | 作用 |
|---|---|---|---|---|
| 内核 | `core/params.py:11` | `MAX_TIMEOUT_MS` | 15 000 | 参数校验：普通动作上限 |
| 内核 | `core/params.py:15` | `MAX_DOWNLOAD_TIMEOUT_MS` | 120 000（本次改） | 参数校验：`expect_download` 的 `params.timeout_ms` |
| 内核 | `core/config.py:83/87/89` | `max_action_ms` / `max_gate_wait_ms` / `max_download_ms` | 15 000 / 30 000 / 120 000（本次改） | 策略层 ceiling |
| 内核 | `core/config.py:107` | `max_plan_seconds` | 600 | 计划静态求和兜底（ADR 0038） |
| 内核 | `core/config.py:32/33` | `READINESS_BUDGET_MS` / `SNAPSHOT_TIMEOUT_MS` | 30 000 / 55 000 | 就绪与快照 |
| 内核 | `core/config.py:73..79` | `max_interval_ms` / `max_pages_per_call` / `max_pages_per_session` / `max_actions_per_plan` | 6 000 / 3 / 8 / 40 | 风控与计划规模 |
| 内核 | `core/contracts.py:116..127` | `MAX_PAGE` / `MAX_LIMIT` / `MAX_EXCLUDE_UT` / `MAX_RECORDS` | 4 / 50 / 500 / 500 | 单次读取规模 |
| 桥接 | `adapters/bridge/__init__.py:37` | `PING_TIMEOUT_S` | 0.6 s | 握手/探活 |
| 桥接 | `adapters/bridge/__init__.py:51` | `timeout_s` 默认 | 15.0 s | socket 默认期限 |
| 桥接 | `adapters/bridge/__init__.py:370` | `settimeout(max(self._timeout, timeout_ms/1000 + BRIDGE_REPLY_MARGIN_S))` | 跟随请求 | 读回复期限（唯一跟请求走的） |
| 桥接 | `adapters/bridge/policy.py:41` | `MAX_FRAME_BYTES` | 2 MiB | 帧上限 |
| 宿主 | `native-host/main.py:91` | `MAX_LINE_BYTES` | 1 MB | 单帧上限 |
| 宿主 | `native-host/main.py:168` | 请求校验 | ≤120 000（本次改） | 再校验一次 |
| 宿主 | `adapters/bridge/host.py:232/267` | `timeout_s=15.0` 默认，`deadline = clock()+timeout_s` | 跟随请求 | 等扩展回复 |
| 扩展 | `background-0.19.9.js:51` | `downloadBudget = min(max(declared−3000,3000), 120000)` | 117 000 | 等下载 |
| 扩展 | `background-0.19.9.js:713/719` | `Math.min(reconnectDelayMs*2, 2_000)`（本次改自 60 000） | 2 s | 端口断开后的重连退避 |
| 扩展 | `background-0.19.9.js:947` | `QUIET_WINDOW_MS` | 90 000 | 抓取静默窗 |
| 扩展 | `background-0.19.9.js:1065` | observe 预算 | 8 000 默认 | 观察页面稳定 |
| 扩展 | `background-0.19.9.js:1135..1138` | `GATE_*` | 1.5 s / 250 ms / 13 s | 验证页探测 |
| **扩展 content** | **`content/actions.js:324`** | **`budget = Math.min(params.timeout_ms \|\| 10_000, 15_000)`** | **15 000 硬钳位** | **页面内实际执行的期限** |
| 扩展 content | `content/actions.js:80/210` | `deadline = Date.now()+timeoutMs` | 跟随参数 | 等待与点击的循环 |
| 扩展 content | `capture.js:50/51/158` | `MAX_CHARS` / `IDLE_MS` / `MAX_READY_WAITS` | 8 MiB / 2 s / 3 | 抓取上限 |
| 渠道 | `webofscience/v2026_11/plan_export.py:41` | `EXPORT_TIMEOUT_MS` | 120 000（本次改） | 导出预算 |
| 渠道 | `webofscience/.../plan_search.py:48..90` | `WAIT_TIMEOUT_MS` 14 000、`RESULT_TIMEOUT_MS` 15 000、`CAPTURE_WAIT_MS` 13 000 等 | 见代码 | 页面等待的自定值 |
| 渠道 | `cnki/v2026_10/plan_search.py:32..61` | `PAGE_TURN_MS` 1 800、`WAIT_TIMEOUT_MS` 10 000、`SUBMIT_CLICK_TIMEOUT_MS` 5 000 等 | 见代码 | 同上 |

## 三、核心问题：**15 秒的硬钳位在最内层**

`extension/content/actions.js:324`

```js
const budget = Math.min(params.timeout_ms || 10_000, 15_000);
```

这是**真正在页面里执行动作的那一层**。无论上游把 `timeout_ms` 写成 120 000（策略、参数、宿主、
背景页全都放行），到这里都会被压回 **15 000**。等下载期间，content script 先到点、动作在页面侧结束，
背景页拿不到结果，内核最终看到的是"这一步没回"，报 `bridge.error: timed out` /
`ACTION_EXPORT_MISSING`——与我们观察到的现象完全一致（失败恒在最后一步、与批大小无关）。

因此前面六层的改动**全部无效**：它们只放行了"请求声明"，没有放行"实际执行"。

## 四、为什么会长成这样（设计层面的原因）

1. **同一概念多处定义**：`timeout_ms` 在计划、参数校验、策略、桥接、宿主、背景页、content script
   共 7 处出现，各有默认值与钳位，没有单一来源。
2. **防御优先于语义**：每层都假设"上一层可能给我一个离谱的值"，于是各自加 max/min；结果任何
   合法的大值都被最保守的那层裁掉。
3. **完成判定与等待长度混用**：导出是否成功应以 `chrome.downloads` 的 `complete`/`interrupted`
   为准，现在却由"等了多久"决定。
4. **缺少观测**：没有任何一处记录"动作在各层的耗时"，所以只能靠逐层调数字试错（本次就是这样）。

## 五、收敛方案（对应 ADR 0040）

| 目标 | 做法 |
|---|---|
| 单一来源 | 只有 `max_action_ms=15 000` 与 `max_download_ms=120 000` 两个常量；其余各层引用，不再自定 |
| 单一校验 | 只在 `policy.py` 校验；`params.py` 与宿主的重复检查改为"引用常量" |
| 去掉钳位 | `content/actions.js:324` 的 `Math.min(..., 15_000)` 改为按动作类型取上限（下载类用 `max_download_ms`） |
| 完成判定 | 导出以 `chrome.downloads` 状态判定；等待只作兜底 |
| 可观测 | 每层记录 `t_send / t_recv / elapsed`，写 `state/audit.jsonl`，供下次直接定位 |

## 六、结论

- 本次 500 条导出失败的**唯一真凶在最内层**：`content/actions.js:324` 的 15 秒钳位；
- 之前改的六层（策略/参数/宿主/桥接/扩展下载预算/重连退避）都是**必要条件但不是充分条件**，
  因此现象毫无变化；
- 修好这一处后，剩余各层的 15/120 秒差异应按收敛方案统一，避免下次再出现同样的错层排查。
