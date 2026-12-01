# ADR 0032 · 抓图改用 CDP 读网络层（在 0.15.0 的基础上重做）

- 状态：已接受（2026-12-01），取代 ADR 0026 的"撤回"，但不推翻它的实测
- 相关：ADR 0026（首次尝试与撤回）、ADR 0018（MHTML 抓页）、ADR 0019（出版社页面白名单）
- 基准：`v0.15.0`（两天前发布的版本），不是 0.16.x

## 背景

0.16.0 / 0.16.1 曾把抓图做成"滚动催图 + `chrome.pageCapture` 抓 MHTML"：不用 `debugger` 权限，
靠 content script 逐屏推进并逐图 `scrollIntoView`。同机实测（`work/reports/2026-12-01-figures-audit.md`）：

| 站点 | 结果 |
|---|---|
| Elsevier `10.1016/j.cej.2023.144222` | 7/7 ✅ |
| Wiley `10.1002/anie.202100006` | 4/4 ✅ |
| **Springer `10.1007/s11468-024-02246-z`** | **0/7**（`loaded 6 / pending 8`，MHTML 只有 Fig. 1） |

根因不在"识别"，在**读取位置**：`pageCapture` 只带走渲染进程已解码的资源；用户实测可用的
SCI Figure Extractor v2.0 读的是 **CDP 网络层响应体**（`Network.getResponseBody`），
请求发生过就有 body，与渲染是否完成无关。

## 决策

抓图回到 CDP，且**只做读取，不做任何新增请求**：

1. `goto` 带 `assets: true` 时，在**导航之前** `debugger.attach` + `Network.enable`
   （`maxTotalBufferSize` 16 MB / `maxResourceBufferSize` 4 MB）。attach 晚于导航就等于什么都没抓到。
2. 只记录 `Network.responseReceived` 中 `type=Image`、`image/*`、2xx、非 `urn:` 的请求（`requestId → url`）。
3. 抓取时对每个 `requestId` 调 `Network.getResponseBody`，**严格 base64 解码**（`base64Encoded` 为真才解，
   否则按文本编码，不猜）；单张 <4 KB 视为信标丢弃。
4. 上限沿用 ADR 0026：**12 张 / 单张 1.2 MB / 合计 8 MB**。
5. 图字节按 token 分片回传，复用页面字节那条 192 KiB 通道——**不新增传输**，也不碰 2 MB 帧上限。
6. `finally` 必 `detach`，另有 120 s 看门狗；"正在调试此浏览器"的提示不得跨过一次读取。
7. **默认关闭**：只有 `page_read(assets=true)` 才走这条路。
8. 内核把字节落到 `pages/<DOI>/assets/figure-NN.<ext>` + `index.json`（含 sha256、原始 URL、MIME），
   `page2md` 按完整 URL 优先、文件名主干兜底把 Markdown 指向本地文件。

## 备选与否决

- **滚动 + MHTML（0.16.x）**：权限更小，但在懒加载/跨域 CDN 的站点上系统性失败（Springer 0/7）。
  保留在私库 `D:\Python\DeepSeek\Private\wensu-scroll-fallback\` 作开发记忆，不再进公开仓库。
- **只用手动 `snapshot`**：不解决"图没进渲染进程"的根本问题。
- **CDP + `Network.setCacheDisabled`**：会改变页面的加载行为（等于替用户改了网络条件），不做。

## 后果与已知风险

- 扩展新增 `debugger` 权限：安装/更新时需用户确认一次，抓图期间浏览器显示调试提示（对站点不可见）。
- **缓存命中**可能只发 `requestReceived` 而不发完整的响应事件；这类图会表现为"没抓到"，
  因此答案必须给出 `figures.saved` 与 `figures.skipped`，`page2md` 继续对残留外链告警——
  **不得把"没抓到"写成"页面没有图"**。
- 遮挡窗口（Chromium 不绘制后台渲染进程）可能让部分图根本不发请求：这是 ADR 0026 记录的
  真实限制，仍未消除；答案里的 `saved/skipped` 是它唯一的可见证据。
