# GUI 实现路线（定案版）

> 依据：V1/V6/V7 三项实测 + `cordis-plugin-development` 的官方规则 +
> `references/practices.md` 的 UI 约束。这是"怎么落地"，架构理由见 `gui-shell.md` / ADR 0033–0036。

## 1. 定案（不再改，改动需新 ADR）

| # | 定案 | 依据 |
|---|---|---|
| 1 | 数据通道 = **同源路由** `/_wensu/*`（`ctx.webServer.register`，返回 disposer） | V1 实测 200 |
| 2 | 参数存储 = 行内 **`Config`**（schemastery）+ 写入走 **`ctx.get('configEditor').edit(entry, …)`** | V6/V7 实测；值落进用户 profile 补丁层，跨升级存活 |
| 3 | 界面 = **一页** React 组件，注册到 `settings.plugins.tab`；**默认不注册侧栏按钮** | 用户反馈：常驻按钮打扰；V6 证明重启后配置生效 |
| 4 | 侧栏入口 = 可选（`Config.sidebarEntry`，默认 `false`）；开了以后点击打开**我们自己的 overlay**（`shell.overlay`），不依赖宿主设置面板导航 | 客户端没有"跳到设置某页"的公开 API |
| 5 | 样式 = 只用 `--dsw-alias-*` 主题 token；**不用 iframe**（官方明确禁止）、**不 require 任何 Harness 客户端包**；列表样式照 Plugin Manager 页抄 | `practices.md` §UI |

## 2. 文件与职责（4 个文件，全部在 `packages/dsh-wensu/`）

| 文件 | 职责 | 约行数 |
|---|---|---|
| `package.json` | `main: ./index.js`、`exports` 增 `"."`/`"./client"`、`dsh.client{platform:'web', inject:[ui-settings]}`、`dependencies` 增 `@deepseek-ai/schemastery` | +12 |
| `index.js` | 宿主半边：`Config` 五个字段；四条路由；`wensu` 进程调用；删除前的清单计算 | ~180 |
| `client.js` | 浏览器半边：`ADAPTER` 表；设置页（四个分区）；overlay 面板；只 `require('react')` | ~320 |
| `cordis.patch.yml` | 两行：`mcp-scholar-search`（已有）+ `dsh-wensu`（宿主半边，本次新增） | +4 |

**路由契约**（全部 JSON、`no-store`；错误用 4xx/5xx + `{ok:false, reason}`）

| 方法 路径 | 返回/入参 |
|---|---|
| `GET /_wensu/health` | `{ok, cli, bundle, tools:{enabled,total}, bridge:{ready,extension}}` |
| `GET /_wensu/settings` | 当前 `Config` 值 + `warnings` |
| `PUT /_wensu/settings` | `{patch}` → 走 `configEditor.edit` → `{ok, restarting:true}`（调用方 500 ms 后重取 health） |
| `GET /_wensu/library` | `[{slug, doi, title, year, channel, capturedAt, bytes, figures, hasMd}]`（v1 用 `node:fs` 只读扫描，<50 行；后续可换成 `wensu library ls --json` 单点替换） |
| `POST /_wensu/clean` | `{slugs:[], confirm:"DELETE"}` → 调用 `wensu library prune`；缺 `confirm` 或含 `cache/`/`state/` 一律 400；结果逐条返回 |

## 3. 分五步做，每步可验收

| 步 | 内容 | 验收 |
|---|---|---|
| S1 | 把 spike 改造成正式骨架：`package.json` + `index.js`（health + settings 两路由）+ `client.js`（一页只显示 health） | 侧栏无按钮；设置→插件→文溯 显示真实 health；`/_wensu/health` 200 |
| S2 | 参数页：五个字段的控件 + `PUT /_wensu/settings` | 改"抓图方式"→ 保存 → 页面回读为 `mhtml`；`cordis.patch.yml` 出现该行 config；重启 DSH 后仍是 `mhtml` |
| S3 | 库页：`GET /_wensu/library` + 表格（DOI/标题/年份/占用/图数）+ 搜索排序 | 表格条数 = `pages/` 子目录数；点行复制 DOI；"打开文件夹"能打开资源管理器 |
| S4 | 清理：勾选 → 确认弹层（列绝对路径，要求输入 `DELETE`）→ `POST /_wensu/clean` | 造 `pages/zz-test` 假目录走完流程被删且 `audit/` 有记录；取消则仍在 |
| S5 | 可选侧栏入口 + 文档与发版（CHANGELOG / README / market index / 0.18.0） | `Config.sidebarEntry=true` 后侧栏出现按钮、点击开 overlay；`release-check.py` 11 门全绿 |

## 4. 剩余待探（各 ≤10 分钟，落到对应步里做）

- **V8**：`ctx.subprocess.spawn` 的 spec 形状（`{command,args,cwd,env,stdio}` 待确认）；不通就用 `node:child_process.execFile` 并在注释里写明理由。S4 前解决。
- **V9**：`shell.overlay` 的注册参数与关闭方式（`id/order/label`；点遮罩是否自动关）。S5 前解决。
- **V10**：`settings.plugins.tab` 组件拿到的 props（是否有 `section` 上下文可用来做"返回"）。S1 观察。

## 5. 回滚与清理（现在就要记）

- spike 是 `link:` 安装的临时包：`plugin_manager remove_bundle @local/wensu-spike`；
- 它在 `cordis.patch.yml` 里留了一行 `- id: wensu-spike`（含 `config.figures`）——拆除时**手工删这一行**（先备份
  `cordis.patch.yml.bak-<时间戳>`），不要在插件代码里改用户的补丁文件（官方明令禁止）；
- 正式 bundle 上线后，spike 目录 `D:\Python\DeepSeek\DateWork\.tmp\spike-dsh-wensu` 一并删除。
