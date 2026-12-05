# 方案：为"文件下载"单独设计内核动作（下载监控），重写导出尾部

日期：2026-12-05 · 状态：待实施

## 0. 回滚基线

把"导出尾部"相关文件恢复到 **`v0.19.7`**（今晚改导出之前），其余本轮成果**全部保留**：

```powershell
git show v0.19.7:extension/content/actions.js        > extension/content/actions.js
git show v0.19.7:extension/background-0.19.7.js      > extension/background-0.19.9.js   # 只回滚内容，文件名跟随当前版本
git show v0.19.7:src/scholar_search/channels/webofscience/v2026_11/plan_export.py > 同名文件
git show v0.19.7:src/scholar_search/core/config.py   > 同名文件   # max_download_ms 回到 60_000，稍后由新常量取代
git show v0.19.7:src/scholar_search/core/params.py   > 同名文件
git show v0.19.7:native-host/main.py                 > 同名文件
```

**保留不动的本轮成果**：检索缓存删除、站点排序路径、ADR 0038（`max_plan_seconds = 600`）、
ADR 0040（超时收敛原则）、`plan_search.WAIT_TIMEOUT_MS = 14_000`（慢加载修复）、GUI 与技能文案。

回滚后必须验证：`pytest tests/unit tests/contract` 全绿、`ruff`/`mypy --strict` 通过、
`python scripts/release-check.py` 全绿——确认回到"能检索、100 条能导出、500 条会卡"的已知状态。

## 1. 新动作接口

**动词**：`await_artifact`（需要 ADR 0041 并同步 host 与扩展，符合 AGENTS.md 的"动作词汇封闭"）

**只读**：不发起任何网络请求，不进 `NETWORK_VERBS`，**0 配额**。

```python
Action(
    "await_artifact",
    {
        "since_ms": 1765000000000,   # 内核发出导出点击的时刻（毫秒，内核时钟）
        "match": r"\.bib$",          # 文件名正则，只认本次导出的文件
        "timeout_ms": 180_000,       # 保底 3 分钟；此外不做任何限制
    },
    timeout_ms=180_000,
)
```

**返回**：

```python
{
  "state": "complete" | "interrupted" | "rejected" | "timeout",
  "filename": r"F:\...\savedrecs (5).bib",   # 绝对路径，来自 chrome.downloads
  "bytes": 2172000,
  "reason": "SERVER_FAILED" | "本次检索无结果" | None,
  "elapsed_ms": 42000,
}
```

**失败由动作自己判定，不看外层时钟**：

| 判据 | 来源 | 结果 |
|---|---|---|
| 出现 `state == "complete"` 的新 `.bib` | `chrome.downloads` | `complete` |
| 出现 `state == "interrupted"` | `chrome.downloads.error` | `interrupted` + 原因 |
| 点击后 20 秒内没有新下载，且页面/对话框有错误文案 | content script 读取 `app-export-out-details`、toast、`refine-term` 区域 | `rejected` + 页面文案 |
| 到 180 秒仍未 complete/interrupted | 动作自身 deadline | `timeout`（兜底，不是主要判据） |

## 2. 内核改动（单一常量、单一校验）

| 位置 | 改动 |
|---|---|
| `core/config.py` | 新增 `max_download_wait_ms: int = 180_000`；删除 `max_download_ms` |
| `core/params.py` | 校验 `await_artifact`：`since_ms` int、`match` 短字符串、`timeout_ms` ∈ (0, `max_download_wait_ms`]；删除 `MAX_DOWNLOAD_TIMEOUT_MS` 与 `expect_download` 相关分支 |
| `core/policy.py` | 动作上限按动词取：`await_artifact` → `max_download_wait_ms`，其余 → `max_action_ms`（15 s）；计划总和仍受 `max_plan_seconds` 约束 |
| `core/planner.py`（或执行处） | 接受 `await_artifact` 为只读动作，不进配额计数 |
| `bridge` / `native-host` | 不新增逻辑，只把请求侧上限从写死的数字改为随动作声明（当前宿主 `<= 120_000` 改为 `<= 180_000` 并注释来源常量） |

## 3. 扩展改动

`background-0.19.9.js` 新增消息处理 `await_artifact`（页面侧不参与）：

```js
async function handleAwaitDownload(params) {
  const since = Number(params.since_ms) || 0;
  const re = new RegExp(params.match || "\\.bib$", "i");
  const budget = Math.min(Number(params.timeout_ms) || 180_000, 180_000);
  const deadline = Date.now() + budget;
  const startedAfter = new Date(since - 2_000).toISOString();
  while (Date.now() < deadline) {
    const items = await chrome.downloads.search({ startedAfter, limit: 25, orderBy: ["-startTime"] });
    const fresh = items.filter((it) => re.test(it.filename || ""));
    const broken = fresh.find((it) => it.state === "interrupted");
    if (broken) return { state: "interrupted", filename: broken.filename, reason: broken.error };
    const done = fresh.find((it) => it.state === "complete");
    if (done) return { state: "complete", filename: done.filename, bytes: done.fileSize };
    if (!fresh.length && Date.now() - since > 20_000) {
      const text = await askContentForDialogError();   // 已有 content script 通道
      if (text) return { state: "rejected", reason: text };
    }
    await sleep(500);
  }
  return { state: "timeout" };
}
```

同时**删除**旧机制：`downloadBudget()`、`expect_download` 分支、content script 里的
`MAX_DOWNLOAD_MS` 钳位、重连退避的特殊处理（统一为内核下发的上限）。

MV3 保活：循环里每 15 秒调一次 `chrome.runtime.getPlatformInfo()`，并靠 `chrome.downloads.onChanged`
事件本身唤醒 worker；这点写进注释，避免以后被"优化"掉。

## 4. 计划改动（`plan_export.build_after_click` 尾部）

```
[click 区间单选(wait_until=enabled)] [settle 700–1100ms]
[type markFrom] [settle] [type markTo] [settle 800–1300ms]
[click #exportButton  ← 去掉 expect_download，秒回]
[await_artifact {since_ms: <点击发出时刻>, match: r"\.bib$", timeout_ms: 180000}]
```

内核在发出 `click` 时记下 `click_sent_ms`，直接作为 `since_ms` 传给下一步（不依赖扩展跨调用的状态，
worker 被回收也不影响）。

## 5. 验证

**单测/契约（0 额度）**
1. `await_artifact` 允许 180 s，其余动词仍被 15 s 拒绝；
2. 计划里 `await_artifact` 不计入网络动作（配额不变）；
3. `expect_download` 路径已不存在（grep 断言）；
4. 500 条导出计划能通过两层校验且总和 ≤ 600 s。

**真实链路（约 11–13 额度/次）**
5. 500 条：`status ok`、`fetched 500`、`abstracts_present` 接近 500/500、批次落盘；
6. 故意用超大范围（如 1–2000）触发站点拒绝：应返回 `rejected` 并带页面文案，**不再出现 `timed out`**；
7. 导出过程中手动取消下载：应返回 `interrupted` 且 `reason` 正确。

**验收**
8. `wensu doctor` 三线一致；GUI 设置页与技能文案写明"导出最多等 3 分钟，成功以文件落地为准"。

## 6. 风险与对策

| 风险 | 对策 |
|---|---|
| MV3 worker 在长等待中被回收 | 循环内保活 + 依赖 downloads 事件；最坏情况 kernel 收到 `timeout`，用户重试一次（文件通常已在目录里） |
| 站点在服务端生成文件很慢（>3 分钟） | 3 分钟是保底；超时错误文案提示"可降低单批条数" |
| `since_ms` 与扩展时钟不同源 | 用同一台机器的 `Date.now()`（两者同进程机器），并用 `-2 s` 冗余 |
| 旧版本扩展仍在跑 | 发版时 `wensu setup --force-assets` + 校验 `extension_version` 一致 |

## 7. 交付顺序

1. 回滚（第 0 节）→ 全绿；
2. ADR 0041（新动词与 180 s 单一常量）→ 评审；
3. 内核改动（第 2 节）+ 扩展处理（第 3 节）+ 计划改动（第 4 节）；
4. 单测/契约（第 5 节 1–4）；
5. 发版 0.19.10 → 安装 → 真实链路 5–7；
6. 更新技能与 GUI 文案。
