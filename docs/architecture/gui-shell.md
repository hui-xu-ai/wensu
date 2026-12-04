# GUI 外壳架构（打开、显示、数据通道）

> 本文件只讲**壳**：怎么被打开、怎么保证显示、数据从哪来。界面里放什么见下一阶段
> `docs/architecture/gui-content.md`（UI 内容设计）。决策背景见 ADR 0033/0034/0036。

## 1. 不变量（先定死，后面都围绕它）

1. **两次点击必到**：侧栏按钮 → 页面；或 设置 → 插件 → wensu → 页面。任何深度更深的入口都算设计失败。
2. **壳坏不影响能力**：GUI 不可用时，MCP 工具与 CLI 必须照常工作（ADR 0036 的三层分离）。
3. **零常驻 token**：GUI 不新增任何 MCP 工具，也不改变已有工具 schema（否则又回到"为界面付前缀租金"）。
4. **不写渲染器**：Markdown/图片预览一律交给客户端既有能力。
5. **数据只有一条通道**：GUI 不直接读磁盘，也不自带 HTTP 服务；一切经宿主侧路由转给 `wensu` CLI。

## 2. 数据通道：同源路由（选定）

| 备选 | 机制 | 结论 |
|---|---|---|
| **A. 同源 HTTP 路由（选中）** | host half 用 `ctx.webServer.register({path:'/_wensu/...'})` 注册只读路由；client half 用 `fetch('/_wensu/...')` 同源取数 | 零额外进程、零 token、零 CORS；路由生命周期随插件卸载 |
| B. `@Remote` 服务方法 | host 侧 `@Remote` 方法 → client `ctx.remote.*` | 需要 typert 生成管线（`ctx.remote` 由构建产物提供），手写 JS bundle 能否白拿**未验证**；列为 V2 |
| C. 独立 `wensu ui` 服务 + token | 127.0.0.1:端口 + `state/ui.json` | 多一个进程与一套鉴权；只有"非 DSH 客户端"才需要，降级方案 |
| D. 走会话命令 `ctx.remote.commands.execute` | 命令 → 文本回传 | 结构化数据要塞进命令字符串，脆弱 |

选 **A**：宿主只做三件事——转发请求、启动 CLI、把超时与错误原样变成 HTTP 状态码。
业务逻辑仍在 Python（`wensu config|library|status|prune --json`），因此**换壳不动逻辑**。

### 已实测的接线（2026-12-04，DSH 0.2.2-rc.5，spike bundle `@local/wensu-spike`）

```js
// host half（packages/dsh-wensu/index.js）
export const inject = ['webServer']
export function apply(ctx) {
  ctx.effect(() => ctx.webServer.register({
    kind: 'exact', path: '/_wensu/health',
    handler(req, res) { res.writeHead(200, { 'content-type': 'application/json' }); res.end('{"ok":true}') },
  }))                                  // 返回 disposer，插件卸载即撤路由
}
```

- 路由形状 = `{ kind: 'exact' | 'prefix', path, handler(req, res) }`（Node 原生 `http` 处理器）；
  重复 `(kind, path)` 会 throw，正好当"只允许一份实例"的保护。
- **浏览器同源可达**：`GET http://127.0.0.1:10788/_wensu/health` → `200 {"ok":true,…}`（实测），
  **无需端口、无需 token、无 CORS**。
- 配置持久化**不要**改 profile 的 `cordis.patch.yml`：用 `ctx.get('configEditor').edit(entry, change)`
  （官方文档明确要求；本行的 entry 是 `ctx.fiber.entry`，别的行（例如 mcp 行）可通过 `entries()` 找到）。
  因此"改工具白名单"可以完全自动：编辑 mcp 行的 `env` → 该行重启 → `wensu serve` 重新握手。
- 调 Python 用 `ctx.subprocess.spawn(...)`（服务已存在），不要用 `node:child_process`。

```
侧栏按钮 / 设置页 (React, client half)
        │ fetch('/_wensu/settings' | '/_wensu/library' | '/_wensu/status' | POST '/_wensu/clean')
        ▼
host half (index.js)  ── spawn ──►  wensu CLI --json（200~800 ms）
        │                              │
        └── 结果缓存 5 s（库列表）/ 错误直传 └── 读磁盘 / 改设置 / 删目录(带 confirm)
```

## 3. 三条打开路径 + 一次引导（ADR 0034）

| 入口 | 位置 | 作用 |
|---|---|---|
| **侧栏按钮** | `sidebar.footer.action`（「设置」旁） | 常驻、一眼可见；点开设置页 |
| **设置页** | `settings.plugins.tab` | 完整功能页；两个入口复用同一组件 |
| **浏览器兜底** | `http://127.0.0.1:<DSH端口>/#wensu`（客户端路由）| 壳自检失败时，按钮变成"在浏览器打开"，不报错 |
| 一次性引导 | `conversation.composer.dock` 细条 | 首次说明"这里能开关工具 / 看本地库"，点过即写 `ui.onboarded` |

**自检与降级**（每次页面加载执行一次，成本 <10 ms）：
`GET /_wensu/health` → 200 且 `{cli: "0.18.0", ok: true}` ⇒ 正常；404 ⇒ 宿主半边未加载 ⇒ 按钮变灰并提示
"重启 DSH 生效"；5xx ⇒ 显示错误原文 + "复制 CLI 命令"按钮（用户可自己跑 `wensu config show`）。

## 4. 骨架文件（最小可跑 = 本阶段验收物）

```
packages/dsh-wensu/
├─ package.json      # + "main": "./index.js"、"exports" 增加 "." 与 "./client"、dsh.client{platform,inject}
├─ cordis.patch.yml  # + 一行：id: dsh-wensu-host, name: '@hui-xu-ai/dsh-wensu'（与 mcp 行并存）
├─ index.js          # host half：注册 /_wensu/{health,settings,library,status,clean}，内部 spawn wensu
└─ client.js         # client half：ADAPTER 表 + 侧栏按钮 + 设置页（第一阶段只显示"工具 N/M 启用"）
```

`client.js` 的 `ADAPTER` 是唯一宿主耦合点（ADR 0036）：`{settingsSlot:'settings.plugins.tab',
sidebarSlot:'sidebar.footer.action', inject:['@deepseek-ai/dsh-client-ui-settings'], api:'/_wensu'}`。

## 5. 失败模式（全部要能在界面上说人话）

| 现象 | 界面表现 | 用户可做什么 |
|---|---|---|
| `wensu` 不在 PATH | 页面顶部红条："找不到 wensu 命令" + 复制安装命令 | `pip install -U wensu` |
| CLI 超时（>3 s） | 行内"重试"按钮 | 点重试 / 稍后再看 |
| 设置文件损坏 | 显示 `warnings` 与"恢复默认" | 一键恢复（写默认值，不删原文件：备份为 `.bak`） |
| 壳未加载（slot 不存在） | 侧栏按钮不出现，设置页显示"本版本不可用" | 升级 bundle 或重启 DSH |
| 清理失败（占用） | 列出失败路径与原因，成功的照常显示 | 关掉占用程序后重试 |

## 6. 本阶段验收（壳，不含内容）

- [ ] 侧栏出现「文溯」按钮，点击 ≤1 次打开页面（`Slots.listSubTree` 可见注册）。
- [ ] 设置 → 插件 → wensu 打开同一页面（同一组件）。
- [ ] 页面显示 `GET /_wensu/health` 的真实返回（CLI 版本、MCP 工具数、开启数）。
- [ ] 拔掉 host half（把 patch 行注释掉）后：按钮消失、**MCP 工具仍可用**、页面显示"本版本不可用"。
- [ ] `pytest -q tests/unit/test_gui_contract.py`：五个端点的 JSON schema 快照（契约测试）。
- [ ] 浏览器里 `fetch('/_wensu/health')` 返回 200 且不含敏感路径之外的信息。

## 7. 待验证点（写代码前先各花 10 分钟探）

- **V1**：第三方 bundle 的 host half 能否直接 `ctx.webServer.register` 到主 HTTP 服务（rc.5 已有该服务；
  需确认未登录/无 session 时也返回 200）。
- **V2**：手写 JS bundle 能否白拿 `ctx.remote.*`（若能，路由可省一半代码）。
- **V3**：client half 里如何"在右侧栏打开某文件"——是 `deliverables.file.actions` 提供的动作，
  还是 client 侧有 open-document 服务；找不到就走 V3'：由 host 返回 md 文本、页面内 `iframe` 显示
  （仍不写渲染器，但会多一次传输）。
