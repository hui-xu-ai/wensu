# ADR-0033 wensu 设置页：客户端插件做壳，工具裁剪放在 wensu 自己这一侧

状态: proposed
日期: 2026-12-03

## 背景

10 个 MCP 工具常驻前缀 ≈ 5,476 tokens，其中 5 个（`status`/`export`/`navigation_status`/`snapshot`/
`warm_up`，合计 1,154 t）服务于"人点一下"的场景；`@deepseek-ai/dsh-mcp-client@0.2.2-rc.5` 的 Config
schema 里**没有** per-tool 过滤字段（已从 `app.asar` 抽源码确认），DSH 侧不给开关能力。
同时 `%LOCALAPPDATA%\scholar-search` 已有 64 篇 `pages/`、`exports/`、16.5 MB `cache.sqlite3`，
用户没有可视化入口去看和清。

DSH 侧已确认可用的扩展点（`Slots.listSubTree` 实测）：`settings.section`、`settings.plugins.tab`、
`sidebar.footer.action`、`conversation.composer.dock`、`shell.overlay`；bundle 通过 `dsh.client`
声明浏览器侧产物（官方模板 `cordis-plugin-development/templates/decoration/`）。Markdown 与图片预览
由客户端自带（右侧栏），bundle 只需给出文件引用。

## 备选

### 决策一 · GUI 落点与宿主通道

**备选 A：bundle 增加 client half（`settings.plugins.tab`）+ wensu 本地 HTTP（`wensu ui`）——选中**
- 优点：UI 复用 DSH 现有外观、设置页与文件预览，零渲染器；读写文件与白名单留在 Python 进程里，
  权限边界与现有 CLI 一致；client half 只管画界面。
- 代价：多一个只在桌面端运行的本机服务；需要 CORS + 一次性 token 的防护。

**备选 B：wensu 自带独立 Web UI，用系统浏览器打开**
- 优点：与 DSH 版本解耦，CLI 用户也能用。
- 被否理由：等于再写一套前端与 Markdown 渲染，"复用客户端默认预览"的目标作废；两套 UI 要同步维护。

**备选 C：不做插件，只靠 CLI + agent 的 fs/`present` 工具**
- 优点：零开发，今天就能用。
- 被否理由：没有"可视化设置"，工具开关也无处可点；用户明确要求界面。保留为降级路径。

**备选 D：client half 经 DSH API 网关新增 REST 路由读写宿主文件**
- 优点：纯 DSH 内闭环，不需要第二个进程。
- 被否理由：要维护 typert/api 契约并扩大宿主暴露面；越权风险与"最小介入"冲突，收益仅是少一个进程。

### 决策二 · 工具裁剪机制

**备选 A：`wensu serve` 读白名单（`mcp-tools.json`），只注册选中的工具——选中**
- 优点：改动全在 Python 侧，DSH 不需要新能力；白名单可被 GUI、CLI、手写文件三种方式修改。
- 代价：改完要重启 bundle（`plugin_manager` 停/启，实测数秒）才重新握手。

**备选 B：拆成多个 mcp-client 行，每行一个 server、各自 env 控制工具集**
- 优点：可按行启停，粒度细。
- 被否理由：多个 `wensu serve` 进程争同一份额度/浏览器锁（ADR 0029 的机器级锁），成本与故障面都变大。

**备选 C：DSH 侧插件在工具注册后做遮蔽**
- 优点：不碰 wensu 进程。
- 被否理由：rc.5 没有过滤钩子（源码已确认），只能依赖未公开语义；一旦 DSH 升版就再坏一次。

## 决策

- 决策一选 **A**：bundle 增加 `dsh.client` 半边，注册到 `settings.plugins.tab`（一个「wensu」设置页）；
  数据面由 `wensu ui` 提供（仅 127.0.0.1、带 boot token、只暴露 `tools/files/status/clean` 四组端点）。
- 决策二选 **A**：`wensu serve` 在握手时读 `state/settings.json` 的 `mcp.tools`（设置单一来源，见
  ADR 0034/0035 与 `docs/architecture/wensu-architecture.md`），只注册白名单内的工具；设置缺失即
  "全部注册"（向后兼容 0.17.11 行为）。
- 附带（同批做，收益最大）：**工具描述瘦身**——把 `search` 的长段使用说明搬进 `scholar-search` 技能，
  schema 只留参数与一句摘要，预计把 2,192 t 降到 ~900 t。

## 后果

- 默认配置（用户 2026-12-03 裁定）：保留 `search`/`detail`/`detail_many`/`page_read`/`page2md`，
  关闭 `status`/`export`/`navigation_status`/`snapshot`/`warm_up`（GUI 里可一键恢复）。
  常驻 schema 预计 5,476 t → **≈2.5k t**（含描述瘦身）。
- 关闭的工具仍可通过 CLI 使用（`wensu status`/`export`/…），能力不消失，只是不进 agent 的前缀。
- 清理是唯一破坏性动作：必须走"清单 → 确认 → 删除"，并把操作写进既有 `audit/`。
- 风险：client half 是新形态（首个自研 UI），US 升版时 `dsh.client.inject` 依赖可能漂移 ⇒ 纳入
  `check-bundle-compat.py` 的检查项。
