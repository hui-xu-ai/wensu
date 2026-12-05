# ADR 0041 — 新增只读动词 `await_artifact`：把"等文件"从点击里拿出来

- 状态：已接受（2026-12-05）
- 影响：动作词汇表（9 → 10）、`core/config.py`、`core/params.py`、`core/policy.py`、扩展 background、
  `channels/webofscience/v2026_11/plan_export.py`、`native-host/main.py`

## 背景

导出 BibTeX 时站点在服务端生成文件，500 条实测 30–60 秒才落地（官方上限约两分钟）。而导出的
"确认点击"承担了两件事：点按钮 + 等文件。前者毫秒级，后者分钟级，塞进同一个动作意味着这个动作
必须长驻，而它在链路上要穿过 6 层，每层都有自己的期限（审计见
`docs/analysis/2026-12-05-timeout-audit.md`）。结果是：文件其实已经下载到用户目录，内核却因为
某一层到点而报 `bridge.error: timed out` / `ACTION_EXPORT_MISSING`。

## 决定

1. **新增第 10 个动词 `await_artifact`**，只读：不发起网络请求、不进 `NETWORK_VERBS`、不消耗配额。
2. **单一常量** `HARD.max_download_wait_ms = 180_000`（3 分钟）：
   - 它是这个动作的唯一上限，也是唯一需要"长"的例外；
   - 其余动作仍是 `max_action_ms = 15_000`；
   - `max_download_ms` 与 `MAX_DOWNLOAD_TIMEOUT_MS` 删除，`expect_download` 语义删除（点击不再等文件）。
3. **失败由动作自身判定**，外层只做兜底：
   - `complete`：`chrome.downloads` 出现新的 `.bib` 且 `state === "complete"` → 返回绝对路径与字节数；
   - `interrupted`：`state === "interrupted"` → 返回 `chrome.downloads.error`；
   - `rejected`：点击后 20 秒内没有新下载，但导出对话框/toast 有错误文案 → 返回页面原文；
   - `timeout`：到 3 分钟仍未结束 → 兜底，不是主要判据。
4. **时间戳由内核给**：内核在发出导出点击时记录 `click_sent_ms`，作为 `since_ms` 传给 `await_artifact`，
   不依赖扩展保存跨调用状态（service worker 可能被回收）。
5. **扩展侧等待靠自己保活**：循环内每 15 秒 `chrome.runtime.getPlatformInfo()`，并依赖
   `chrome.downloads.onChanged` 唤醒。

## 后果

- 导出尾部变成"点击（秒回）+ 等下载（≤3 分钟）"两步，任何一层的 15 秒限制都不再影响下载；
- 下载目录不需要配置：`chrome.downloads` 直接给绝对路径，用户改过下载位置也无影响；
- 动作词汇表扩张一次，需同步 host、扩展与 `AGENTS.md` 的词表；
- `expect_download`、`downloadBudget`、content script 的下载钳位全部删除，减少一处重复封顶。

## 被否方案

- **继续调大各层超时**（已试）：六层各自封顶，最保守的那层决定结果，且没有任何一层是权威；
- **同步点击内置 3 分钟等待**：单动作硬上限 15 秒，且会长期占住浏览器事务锁。
