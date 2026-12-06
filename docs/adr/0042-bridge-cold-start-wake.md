# ADR-0042 桥接冷启动唤醒：alarm 心跳 + 预动作宽限握手

状态: accepted
日期: 2026-12-06

## 背景

2026-12-06 全量验收（0.19.15，§8 回归红线）：扩展长时间空闲（≥3 小时）后，首个动作连续失败——
先 `ACTION_CONTENT_NOT_READY`（content script 通道中断，收 1 额度），重试 `ACTION_BRIDGE_TIMEOUT`
（`bridge.timeout`，红线规定 ADR 0041 之后不得出现，收 3 额度）；`snapshot` 路径同日
`ACTION_BRIDGE_ERROR: TIMED OUT`。按产品自带 remediation 人工点扩展图标后，全部后续调用一次成功。

机理（同轮取证）：

- `BridgeAdapter.probe()` 探的是 **host 的 TCP 端口**（host 进程长活），所以扩展 worker 死了
  `bridge_ready` 仍是 true；真正的存活信号是 `bridge_last_seen`＝host.log 尾行时间戳
  （`bootstrap._last_host_activity`），只在扩展真的发过消息后才前进。
- MV3 worker 的回收由浏览器策略决定（空闲即回收；打开的 native 端口可延长存活，但终会被回收——
  本轮实测 11:20 后管道保持约 3.5 小时才在首个动作中途断掉）。且 **host 在"extension channel
  closed"时退出**（`native-host/main.py:351`）——所以长闲后的真实链条是：worker 被回收 →
  管道关闭 → host 退出；下一次 worker 被拉起时 `connectNative` 再拉起**新的 host**
  （`bridge.json` 换端口/PID，本轮 doctor 实测 16908/14141 → 10956/2812）。
  服务端无法单向唤醒死 worker。本轮扩展（`background-0.19.15.js`）没有任何周期性心跳。
- 后果：每次长闲后的首个任务都要"两次失败 + 人工点击"，并白白消耗额度（本轮 4）。

## 备选

### 备选 A（甲）：扩展侧常驻心跳保活
- 做法：扩展 `chrome.alarms` 周期心跳到 host，承诺"链路常在"。
- 优点：实现最简，一条心跳即可。
- 被否理由：单独依赖它等于把红线押在"worker 常活"的概率上——MV3 的 alarm 仍可能被节流或延后，
  ADR 0041 的教训正是不要把正确性押在 worker 存活上。

### 备选 B（乙，选中）：alarm 心跳 + 预动作宽限握手
- 做法：①扩展注册约 1 分钟周期的 `chrome.alarms` 心跳——alarm 触发会拉起 worker，worker 重连
  native-messaging 后向 host 发一条轻量 ping（进程间消息，非站点动作、零额度、不新增动词），
  host 照常记日志 ⇒ `bridge_last_seen` 以分钟级刷新；②内核在**每个动作计划**执行前检查
  `bridge_last_seen`：仅当浏览器 profile 在运行且 last_seen 过期（阈值约 3–5 分钟）时，进入
  ≤70 秒宽限窗等下一拍心跳再执行；窗内未醒才落既有 remediation（人工步语义已实测可用）。
- 优点：把"冷启动两次失败 + 人工"变成"一次握手多等 ≤1 分钟"；不依赖 worker 常活，只依赖
  "alarm 会把 worker 拉起来一次"这一 MV3 明确承诺；浏览器未运行时仍走既有 fast-fail，不白等。
- 代价：扩展、host、内核三方同改；`host.log` 心跳行每分钟 +1；宽限窗最多引入 ~70 秒首调延迟。

### 备选 C（丙）：维持现状 + 文档化人工步
- 优点：零代码。
- 被否理由：remediation 虽语义正确，但红线要求 `bridge.timeout` 不得出现；"人点一下"是可接受的
  兜底，不是设计目标。

## 决策

采用**备选 B**（用户 2026-12-06 拍板："乙：预动作唤醒握手"）。心跳与握手都骑在既有通道上，
**不新增动作动词**（动词集封闭，AGENTS 硬规则/ADR 0023）；宽限检查每计划一次而非每动作一次。

## 后果

- 扩展、host、内核三方同改 ⇒ 四线版本联动 0.19.16（ADR 0013：`pyproject.toml`、
  `src/scholar_search/__init__.py`、`extension/manifest.json`、`packages/dsh-wensu/package.json`、
  `NOTICE` 五处版本号 + worker 文件改名）；安装后必须在 `edge://extensions` 重载（HANDOFF 已知坑）。
- 额度零新增：心跳为进程间 ping，不触发站点动作；宽限窗内不重试、不换 IP（风控红线不变）。
- `host.log` 增长有限：`_last_host_activity` 只读尾部 4KB，读取侧无风险。
- 验收口径：扩展闲置 ≥30 分钟后首个 `wos_fetch` 小查询不再出现
  `ACTION_CONTENT_NOT_READY`/`bridge.timeout`（一次性真机验证，预算 ~13 额度）。
