# 原型事实地图 — SCI-Figure-Extractor V2.0（capture.js）

源：`F:\Users\xuhui\Documents\Edge\SCI-Figure-Extractor\capture.js`，只读核对。实测 **1980 行 / 41 KB**（任务书写的 1311 行与实测不符，行号以 1980 行版为准）。

## 1. attach 时机
- **导航前**：`initializeCapture()`(1823) 在脚本末尾直接调用(1980)；attach 成功后只提示用户"手动刷新页面"(1888)，图片流量是用户刷新后才产生的。
- tabId 链路：popup.js:13-31 `chrome.tabs.query({active:true,currentWindow:true})` → `capture.html?tabId=` → capture.js:21-24 `new URLSearchParams(location.search)` + `Number()`。
- attach 前 `getTargets()` 查占用(1846-1858)，`chrome.debugger.attach(target, "1.3")`(1862-1865)；失败仅 `setStatus("启动失败")`+`setNotice(error.message)`(1897-1904)，无 console、无落盘。

## 2. Network.enable 与监听事件
- `Network.enable`(1869-1880)，参数 `maxTotalBufferSize:128MB`、`maxResourceBufferSize:25MB`（与 state 上限同值）。
- 四类事件：`requestWillBeSent`(557 记 requestId→url，兼容重定向)、`responseReceived`(568)、`loadingFinished`(643)、`loadingFailed`(673)；统一前置门 `source.tabId !== tabId`(548) 与 `!state.capturing`(552)。
- responseReceived 筛选：`p.type==="Image" || mimeType.startsWith("image/")`(575-577)、http(s)(583)、**status 200-299**（注释"304 不保证有独立响应体"，589-594）、content-length>25MB 直接进 failures(605-617)。

## 3. 响应体获取
- 唯一调用点 `Network.getResponseBody`(719-727)，由 `loadingFinished` 回调里 `captureResponseBody()`(653) 发起，**不 await**（job 塞进 `state.bodyJobs`，658-666）。
- `base64Encoded` 处理(513-531)：true→`base64ToBytes`(500-511)；false 且 svg/text→`TextEncoder`；否则 `throw "浏览器没有以 Base64 返回二进制图片…"`(528-530)。
- 无单次超时、无重试；等待靠 `waitForPending()` 10s 死线(1093-1105) 后 `Promise.allSettled`(1107)；所有异常统一 catch 进 `state.failures`(778-790)。

## 4. 元数据收集与对齐
- `Runtime.evaluate`(1044-1056)：`"(" + collectFigureMetadata.toString() + ")()"`，`returnByValue:true, awaitPromise:true`；`exceptionDetails` 即 throw(1058-1064)。
- 字段(983-1003)：url/width/height/label/caption/alt/host，外层 `{title,pageUrl,totalImages,items}`(1021-1031)；候选仅 `document.images` 且 `img.complete && naturalWidth>0`(910-916)，url 取 `currentSrc || src`(918)。
- 对齐=**按 URL 不按序号**：`findCapture(item.url)`(1227) → normalizeUrl 去 hash(120-129)；pathname 仅在唯一命中时才忽略 query，多版本不猜(173-193)。

## 5. 图片类型处理
- SVG 与 GIF 都**不转换，一律排除**：`EXCLUDE_SVG = true; EXCLUDE_GIF = true`(37-38)，筛选发生在捕获结束后的第二阶段(1223-1254)。
- `isSvgResource`(203-253)：mime、`.svg` 后缀、前 2048 字节解码后 `/<svg\b/i`(237-247) 三路；`isGifResource`(261-315)：mime、url+requestUrl 后缀、`GIF87a/GIF89a` 魔数(297-312)。
- 无 SVG→PNG 转换、无动图处理；导出保持原始字节："文件未经过 Canvas 重编码。"(1806)，ZIP 为 STORE 模式不重压缩(1576)。

## 6. 上限 / 去重 / 信标
- 上限：单张 25MB(26)、总计 128MB(27)、张数 300(28)、最小体积 20KB(42)、最小 180×120(44-46)。
- 去重：`capturesByUrl` 归一化 URL 命中即 return(707-713)；DOM 侧同 url 只留面积最大者(1005-1018)；下载侧同名加 `_2`(1776-1780)。
- **全库没有 analytics/consent 域名黑名单**（grep 零命中）；"信标过滤"实为结构过滤：仅 DOM 认定的 figure + 尺寸/体积阈值 + 文件名 `pdf-icon`/`cover` 正则(362-367)。

## 7. detach
- 成功路径：匹配完 `await detachDebugger()`(1275)；`detachDebugger`(1117-1152) 先 `Network.disable` 再 `detach`，两者各自 try/catch 吞错，置 `manualDetach` 后摘两个监听。
- 异常路径：catch 里 `if (state.attached) await detachDebugger()`(1359-1361)；**finally 只复位状态、不 detach**(1363-1370)；面板关闭 `pagehide` 兜底 fire-and-forget detach(1964-1973)。
- attach 失败分支只摘监听(1906-1916)；用户开 DevTools 造成的被动断开由 `onDebuggerDetach`(1159-1180) 仅报文案。

## 8. 头注释取舍 + 缓存/懒加载线索
- 头注释(4-17)声明不执行：fetch / XMLHttpRequest / Fetch.enable / Network.setCacheDisabled / setBypassServiceWorker / 远程 URL 下载；"仅读取浏览器已经完成的图片响应。"(16)。
- 代价外化给用户：必须"手动刷新页面"+"向下滚动"(1888-1890)；代码里无 scroll / IntersectionObserver，懒加载未触发的图被 910-916 直接跳过。
- 缓存只记不用：`fromDiskCache` 采集(633/762) 但从不参与筛选；304 被显式丢弃(589)，注释理由见 588。

## 结论（机制层，3 行）
1. 可借：attach→Network.enable 的"导航前挂上、等真实流量"骨架(1823-1880) + 只在 `loadingFinished` 取 body(643-666)，不与渲染抢时序。
2. 可借：responseReceived 三重门（type/mime + 2xx + content-length 预筛，568-617）与严格 base64 解码、拒绝猜测编码(513-531)；DOM 提供语义、URL 归一化做对齐(1227/173-193)。
3. 必改：body 抓取无超时/重试、10s 死线一刀切(1093-1110)、finally 不 detach(1363)，失败只进内存(778-790)；SVG/GIF 一律丢弃(37-38) 且懒加载/缓存图无补采路径(910-916, 589-594)。
