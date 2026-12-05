# 故障台账

只记真实发生的故障：现象 → 根因 → 修复 → 是否可借鉴避免。新故障追加在顶部。

## 2026-11-18 DSH 升到 0.2.2-rc.3 后，bundle 被明确拒绝（这次不再静默）

- **现象**：DSH 升级后插件列表里 `@hui-xu-ai/dsh-wensu@0.12.56` 仍显示 `enabled: true`、
  `installed: true`，但带 `error.code: incompatible-version`、`rows: []`，宿主工具列表里
  没有任何 `mcp__wensu__*`；`wensu status` 一切正常（`bridge_ready: true`）。
- **判据**（这次一眼能看出，不用猜）：`plugin_manager list_bundles` 返回
  `runtimeVersion: 0.2.2-rc.3` 与 `requirements.engines.dsh: 0.2.2-rc.2` 并列。
- **根因**：精确 peer 的必然结果——bundle 钉的 `dsh-mcp-client@0.2.2-rc.2` 要求十个核心包
  都恰好是 rc.2，而运行时是 rc.3；`engines.dsh` 也是精确值，于是 DSH 在激活前就拒绝整行。
- **修复**：0.12.57 把依赖与 `engines.dsh` 一起改为 `0.2.2-rc.3`；新增
  `scripts/check-bundle-compat.py`（读本机 asar 里的 DSH 版本，对比 bundle 的引擎声明）与
  `tests/unit/test_bundle_pin_matches.py`（断言依赖 == `engines.dsh` 且必须是精确版本）。
- **教训**：**精确 peer 意味着「DSH 每个版本都要有一个 bundle 发行」**，这是流程成本不是缺陷；
  把它写成可执行的检查（脚本 + 断言），比写在 README 里让人记住更可靠。
  另：`engines` 一旦写成范围就会让闸门说谎（ADR 0017），本次没有再犯。

## 2026-11-11 装了第三方"WoS BibTeX 助手"扩展时，导出弹窗里四个选择器全部超时

- **现象**：导出链走到"记录内容"下拉就 `wait_for ... bridge.timeout`；连
  `#exportButton`（`read_text` 明明读得到"导出"两个字）也判为不可见。
- **根因**：那个扩展也在同一页面上操作导出弹窗（自动填范围、切记录内容），
  不断重渲染。我们的可见性判断要求 `getBoundingClientRect` 有面积且与视口相交，
  重渲染期间拿到的是**已脱离文档**的节点。
- **修复**：关掉该扩展后四个选择器 46ms / 0ms 全部通过。不是代码改动。
- **教训**：**"元素存在但不可见"要先用 `read_text` 确认选择器本身是否命中**——
  命中就说明问题在可见性判据或页面在动，而不是选择器写错。这条区分省掉了一轮改选择器。

## 2026-11-11 导出四次都成功落盘，内核却一致报"没有文件"

- **现象**：`the export click produced no file`，而下载目录里躺着 4 个 170 KB 的
  `savedrecs (N).bib`，内容完整可解析。
- **根因**：连续四个缺陷，每一个都足以单独造成这个现象——① `chrome.downloads.onCreated`
  监听器在点击**返回之后**才挂，事件早已触发；② `downloads.search` 一次空结果被当成
  "文件没了"（实际是还没入库），第一次轮询就放弃；③ 导出是 **`blob:` URL**，创建时
  `filename` 为空，被"文件名必须是 `.bib`"这条规则排除；④ 换了按标签页判定之后，
  `onCreated` 在整轮里**一次都没触发**。
- **修复**：监听器改到点击前挂；空结果继续轮询到截止；改按标签页归属判定；
  最终**不再依赖事件**，改为轮询 `chrome.downloads.search`。
- **教训**：前三次都在推断"它为什么没触发"，实际它**每次都触发了、每次都被我自己的
  过滤规则挡掉**。转折点是让扩展把**被拒绝的下载连同原因一起回报**
  （`[saw not-a-bib:blob:…]`）——一次就定位。**失败分支要回报"我看到了什么、为什么拒绝"**，
  只回报"没找到"会让排查退化成猜谜。

## 2026-11-11 内核 socket 读超时与动作超时同长，成功的动作用超时报错

- **现象**：`click failed: bridge.error: timed out`，而宿主那边的动作其实已经完成。
- **根因**：宿主允许自己用满动作的 `timeout_ms`（15 s）再写回复；内核 socket 也在
  15 s 放弃——**两个截止时间完全相等，输的永远是回复**。
- **修复**：客户端读超时改为 `timeout_ms + 2 s`（`BRIDGE_REPLY_MARGIN_S`）。
- **教训**：**客户端必须比服务端多等**。凡是"我给对方 N 秒、我也等 N 秒"的结构，
  都会在边界上随机丢掉成功的回复。

## 2026-11-11 DSH 升到 0.2.2-rc.2 后，wensu 的 MCP 工具静默消失

- **现象**：更新 DSH 后宿主工具列表里没有任何 `mcp__wensu__*`；而 `wensu status`
  正常（`bridge_ready: true`），直接对 `wensu serve --transport stdio` 做握手也正常。
- **根因**：bundle 钉的是 `@deepseek-ai/dsh-mcp-client@0.2.2-rc.1`，该插件对十个核心包
  声明的 peer 是**精确版本**；DSH 升到 rc.2 后十条 peer 全部不满足，DSH 把整行拒掉。
  而 `engines.dsh` 写的是 `>=0.2.2-rc.1 <0.3.0`，rc.2 **满足**它，所以版本闸门无事可做。
- **修复**：依赖与 `engines.dsh` 都锁定为同一个精确版本（[ADR 0017](adr/0017-bundle-exact-pin.md)）。
- **教训**：**`engines` 写范围而依赖只认单一版本 = 让闸门说谎**。声明兼容性时，范围必须
  是依赖真能接受的集合，否则"装得上"会取代"能工作"成为唯一信号。

## 2026-11-11 `wensu reset --confirm` 对已运行的 MCP 服务无效

- **现象**：风控拦截后的提示让用户跑 `wensu reset --confirm`；跑完 CLI 显示
  `cooldown_until: null`，但**运行中的服务**仍报同一时间戳，锁定 24 小时。
- **根因**：`RiskGuard` 把截止时间同时存在内存（第二把锁）与磁盘，`cooldown_until()`
  取**较大者**。另一个进程删掉文件，删不掉内存。
- **修复**：`clear()` 改为写入 `{"cleared_at": …}`（不再删文件），读取时若标记晚于内存值的
  记录时刻就丢弃内存值；早于某次 `trip` 的清除不会撤销后来的封禁。
- **教训**：内存锁是**故意的**（删文件不该解开运行中的进程），所以不能削弱它，而要让
  **清除这件事可见**。凡是"给用户的补救命令"，都要验证它对**已在运行的进程**是否生效——
  否则提示本身就是故障的一部分。

## 2026-11-08 改了动词参数白名单，host 仍用旧版，出现「内核放行、扩展拒绝」

- **现象**：给 `scroll` 加相对偏移 `by` 后跑 `wensu search`，先报
  `invalid parameters for scroll: policy.params`（内核 `validate_plan` 拒绝，因为
  `ALLOWED_KEYS` 还没加），修好后又报 `scroll failed: policy.params`（执行阶段）。
- **根因**：参数校验在**两处各有一份**——内核 `core/params.py`（`validate_plan`）与 native host 的
  `adapters/bridge/policy.py`（`validate_request`，host 进程启动时加载的包副本）。host 是
  **浏览器启动的独立进程**，更新 site-packages 不会让已在运行的 host 换代码。
- **修复**：重载扩展——旧 host 退出、新 host 用当前包启动。
- **教训**：一次改动可能触及**三个代码载体**：内核包、浏览器扩展、native host 进程。前两个
  更新即生效，第三个必须重启。以后动 `ALLOWED_KEYS`、`VERBS`、域名白名单这类双端校验的东西，
  改完要显式说明「host 需要重启」，否则会得到内核与扩展各说各话的分裂状态。

## 2026-11-08 双端各持一份校验，只改一边必撞另一边（两次重演）

- **现象一**：给 `scroll` 加相对偏移 `by`，内核 `validate_plan` 放行，执行阶段 host 报
  `scroll failed: policy.params`。
- **现象二**：给 `goto` 加 `reload`，内核放行，host 报 `KeyError: 'url'`——host 的
  `validate_request` 对 `goto` 直接取 `params["url"]`。
- **根因**：动词参数的校验在**两层各有一份**：`core/params.py`（内核）与
  `adapters/bridge/policy.py`（host）。`goto` 的域名白名单同样两层各一份
  （`core/policy.py` 与 `adapters/bridge/policy.py`）。改一边，另一边就拒。
- **修复**：两处成对修改；另加一个部署前的干跑脚本，把 build 出来的计划**依次喂给两层校验**，
  全通过才部署。
- **教训**：凡是双端各持一份的规则（参数白名单、域名白名单、动词集合），改一处必须同步另一处，
  并在部署前用一次干跑同时验证。否则「内核通过、host 拒绝」会反复出现，而每次都要用户重载扩展
  才能发现——代价极高。

## 2026-11-08 重载扩展后旧页面的 content script 失联，所有动作 `content_not_ready`

- **现象**：重载扩展后，已打开的标签页上所有动作（连 `sleep` 都算）返回 `content_not_ready`。
- **根因**：MV3 扩展重载会切断已注入 content script 与扩展的连接，而浏览器**不会**给已打开的
  页面重新注入。
- **修复**：重载扩展后必须刷新页面。自动化流程不受影响（计划里的 `goto` 会导航并重新注入），
  手工探测时特别容易踩到。
- **教训**：改扩展后的验收是「重载扩展 + 刷新页面」两件事，缺一不可。这一轮因为漏了第二件，
  多次把「环境坏了」误判成「功能不支持」。

## 2026-11-08 WoS 捕获脚本匹配错端点，`wait_for` 超时被误判成"没注入"

- **现象**：WoS 检索的每个动作都成功（`goto` 1823ms、`wait_for` 2ms、`type` 5ms、`click` 323ms），
  只有末尾的 `wait_for #wensu-wos-capture[data-ready='1']` 等满 6 秒超时，报 `no page payload`。
- **根因**：`capture.js` 只匹配 `/api/wosnx/core/runQueryGetRecordsStream`（用户手动点排序时看到的端点），
  而点「检索」按钮发的是 `/api/wosnx/core/runQuerySearch`。两个端点都返回完整记录，只是名字不同。
- **排查关键**：给 capture.js 加两个可读证据——`html[data-wensu-capture="loaded"]`（证明脚本在页面世界
  真的跑起来了）和 `html[data-wensu-seen]`（页面实际请求过的 path，query string 已剥离、不含 SID）。
  一次探测就把"没注入"与"端点不匹配"这两种可能分开，省掉了反复改代码重试。
- **修复**：匹配前缀放宽到 `/api/wosnx/core/runQuery`；解析器一行没改就吃下了 `runQuerySearch`
  （实测 20 条 / 243 KB / 含摘要）。
- **教训**：① 不要用 DevTools 的 Size 列估算字段覆盖度——那是 gzip 后大小，38.6 KB 解压后 243 KB，
  我据此推断过"装不下摘要"，错了两次；② 注入到页面世界的脚本必须自带"我跑起来了"的证据，
  否则失败只能靠猜；③ 站点可能有多个等价端点，按前缀匹配而不是全名。

## 2026-11-08 `pip install --upgrade` 卸载成功、换 exe 失败，包被删空

- **现象**：升级 0.4.2 → 0.5.0 时 pip 报
  `ERROR: Could not install packages due to an OSError: [WinError 32] 另一个程序正在使用此文件:
  'd:\python\python314\scripts\wensu.exe'`。随后 `import scholar_search` 直接 `ModuleNotFoundError`，
  site-packages 里连 `scholar_search` 和 `wensu-*.dist-info` 都没了。
- **根因**：MCP 服务进程（`wensu.exe serve --transport stdio`，PID 19628）正在运行，Windows 不允许
  删除正在执行的可执行文件。pip 的顺序是「先卸载旧版本、再装新版本」，卸载成功了，装载脚本阶段
  失败，回滚也没有把包文件放回来——`pip install --upgrade` **不是事务性的**。
- **影响面**：磁盘上的包消失。运行中的 MCP 进程因为模块已在内存里而暂时工作，但**任何新启动的
  host 都会崩**：扩展一旦重载就会断桥，症状会看起来像「扩展坏了」。
- **修复**：绕开 `wensu.exe`，把 wheel 直接解压进 site-packages——
  `Expand-Archive <whl> → Copy-Item x\scholar_search <site-packages>\`，并复制
  `wensu-0.5.0.dist-info`。之后 `pip show wensu` 为 0.5.0，`import`、CLI、`native-host\main.py`
  的导入全部恢复正常。
- **教训**：升级正在运行的 pip 包，要么先停掉占用 `Scripts\<name>.exe` 的进程，要么干脆不解包、
  直接覆盖包目录。不要假设失败会回滚。

## 2026-10-21 代理换证导致 `content_not_ready`，被误判为 MCP 故障

- **现象**：新装环境第一次 `search`，`goto` 成功（约 1.9 s），紧随的 `sleep` 报
  `content_not_ready`。浏览器窗口标题是「隐私错误」。
- **根因**：本机开着 Clash Verge（系统代理 `127.0.0.1:7897`，未开 TUN），`kns.cnki.net`
  被 TLS 中间人换证，Edge 报 `NET::ERR_CERT_COMMON_NAME_INVALID`。错误页上没有内容脚本，
  所以第一个 DOM 动作必然失败。
- **误判点**：`Invoke-WebRequest https://kns.cnki.net/kns8s/search` 返回 200——PowerShell
  不走 WinINET 注册表代理。命令行能通 ≠ 浏览器能通，这一点最容易得出"是 MCP 坏了"的错误结论。
- **修复**：把 `*.cnki.net;cnki.net` 加进 `ProxyOverride` 并用 `InternetSetOption(39/37)`
  广播；持久做法是在 Clash 规则里配 `DOMAIN-SUFFIX,cnki.net → DIRECT`。
- **验证**：同一窗口重新加载知网检索页，`search` 9.7 s 返回 `total=595`。
- **可借鉴**：是。判断"站点是否可用"必须用**浏览器**的证据（窗口标题、错误码），不能用命令行。

## 2026-10-21 年度过滤“触发认证”实为误判

- **现象**：点击 `#btnFilterYear` 后页面出现“手机号认证”，结果表消失，检索返回空页（`total: null`），被当作账号验证门并置 24h 冷却。
- **复核**：用户确认浏览器无弹窗、机构仍登录。保存的页面其实是正常检索页（标题“检索-中国知网”，检索框仍在），所谓认证文案来自页面**常驻的登录面板**（`ecp_loginArea`、`Ecp_top_login_realName` 等，多数默认 `display:none`）。
- **根因**：认证检测用了“正文文本包含关键词”这种宽泛规则，和之前验证码误判是同一类错误。
- **修复**：
  - 改为检测登录弹窗是否**可见**（`#Ecp_top_login_realName` / `#Ecp_top_login_oversea` 的 `display` 与 `getBoundingClientRect().height`）。
  - 年度过滤仍然保持下线：它确实会让结果表消失，行为不可靠，但不构成风控事件。
  - 清除冷却，单次只读检索复验：IPMC 595 条正常。
- **教训**：风控信号必须是“结构性可见证据”，不能是文本包含。

## 2026-10-21 卷期页解析为空

- **现象**：印刷版文章详情 `volume/issue/pages` 全为 null，只有年份。
- **根因**：这些字段不在 `li.top-space` 元数据行里，而在 `.top-first` 的引文行：
  `力学学报 . 2022 ,54 (01) : 184-195 查看该刊数据库收录来源`。
- **修复**：新增 `_TOP_LINE` 正则解析引文行；`source` 取 ` . ` 前段；`li.top-space` 作为兜底。
- **验证**：fixture 回放 + MCP 真机（2022, 54(01), 184-195）。
- **备注**：该页还叠了一条“检测到您的IP已超出使用范围”的横幅，但正文与元数据仍可读；这不是风控页，不触发熔断。

## 2026-10-20 旧链接跳“安全验证”页，检测器漏判

- **现象**：用几天前保存的详情 URL 导航，页面标题变成“安全验证”，解析报 `detail page has no title`；服务层没有返回 `blocked`。
- **根因**：风控只看 URL 和验证码控件，验证页的 URL 不含 `/verify`，标题才是唯一可靠信号。
- **修复**：内容脚本在 `read_html` 时回传 `document.title`；风控命中“安全验证/验证中心”即 `verify_redirect`。
- **可借鉴**：是。参考项目都判断页面状态而不只看 URL。

## 2026-10-20 每次检索都误熔断

- **现象**：MCP `search` 一律返回 `blocked / text_marker`。
- **根因**：风控扫描整页 HTML 文本，命中腾讯验证码 SDK 预加载的隐藏 DOM（`#tcaptcha_transform_dy`，常驻屏幕外）。
- **修复**：改为内容脚本判断该元素是否可见并回传 `captcha_visible`；不再扫文本。
- **可借鉴**：是。cookjohn 明确写了这个隐藏 DOM 的坑。
- **影响**：误报触发了一次 24h 冷却（测试环境手动清除）。

## 2026-10-20 一框式 URL 不触发检索

- **现象**：`defaultresult/index?kw=...` 返回 96KB 检索外壳，`result-table-list` 为 0。
- **根因**：新版页面需要走“输入 + 点击”才发检索请求。
- **修复**：`plan_search` 改为 `goto /kns8s/search → wait_for → type → click → wait_for → read_html`。
- **可借鉴**：是。cookjohn 的流程本来就是这样。

## 2026-10-20 `limit` 不生效

- **现象**：`limit=10` 返回 20 条。
- **根因**：服务层没有截断，直接返回整页。
- **修复**：`service.search` 按 `query.limit` 切片，加回归测试。

## 2026-10-20 翻页“没反应”

- **现象**：`page=2` 返回第一页内容。
- **根因**：两层：计划里根本没实现翻页；补上后又命中了修复前的缓存。
- **修复**：`#PageNext` + 等待 + 读取；缓存键加入包版本。
- **可借鉴**：部分。缓存版本化是通用教训。

## 2026-10-20 计划预算超限

- **现象**：`page=2` 报 `plan budget 135000ms exceeds 120s`。
- **根因**：每个动作都按默认 15s 计，翻页再加 3 个动作。
- **修复**：按动作类型设超时（导航/等待 15s，输入/点击 5s），页码上限 3。

## 2026-10-20 宿主进程秒退，日志为空

- **现象**：Edge 拉起宿主后 Python 立即退出码 1，`host.log` 不生成。
- **根因**：浏览器以**低完整性级别**启动原生宿主，写不了 `AppData\Local`；异常发生在写日志之前。
- **修复**：宿主运行时（`bridge.json`、日志）改到 `%LOCALAPPDATA%\scholar-search\host`（早先记成 `%TEMP%`，2026-11-09 更正）；启动器捕获 stderr 落盘便于诊断。
- **可借鉴**：否。参考项目都不走原生消息。

## 2026-10-20 Edge 不启动 `.cmd` 宿主

- **现象**：manifest 指向批处理时报 “Native host has exited”。
- **根因**：Chrome/Edge 用 `CreateProcess` 直接启动，不经过 shell。
- **修复**：用系统自带 `csc` 编译 4KB 的 `scholar-host.exe` 做管道包装器。

## 2026-10-20 双宿主、回执发错连接

- **现象**：适配器请求超时；有时两个宿主互相覆盖端点。
- **根因**：扩展重复建连；回执统一发到全局 `port`，与请求来源连接不一致。
- **修复**：按连接回执（`onHostMessage(message, channel)`）；宿主侧取消单实例拒绝，改为“一条连接一个宿主”。
- **教训**：单实例检查会把重连挡死，形成“老宿主占端点、新宿主立刻退出”的死锁。

## 2026-12-05 — 计划预算被当成功能闸门（120 s / 200 s → 600 s）

- **现象**：Web of Science 的「翻页 + 排序」组合被渠道直接拒绝，报错文案引用的是注释里的
  P s plan budget\，而 \config.py\ 里的真实上限早已是 200 s。
- **根因**：预算是**静态最坏求和**（每个动作的 timeout 相加），却被当成"这个组合不该支持"的理由；
  同一限制同时在渠道层与策略层各写一份，改一处另一处仍在拒绝。
- **处置**：ADR 0038 把上限提到 600 s 并定位为绝对兜底，删除渠道内两处拒绝，互斥改由策略层
  单点判断；报价表补上抓取模式的翻页成本（6 个网络动作）。
- **教训**：兜底的阈值不参与功能决策；拒绝必须说明是"接口不存在"还是"风控规则"，不能用预算当理由。

