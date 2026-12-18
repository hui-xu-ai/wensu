# ADR-0036 兼容性分三层：能力面可移植、外壳面薄适配、闸门带降级

状态: proposed（依赖形态 spike 于 2026-12-18 完成：宿主提供客户端可行，见 ADR-0046 的实测依据）
日期: 2026-12-03

## 背景

今天 DSH rc.3 → rc.5 的故障暴露了一个结构性错误：**把宿主版本耦合进了"能力面"**。
bundle 精确钉 `@deepseek-ai/dsh-mcp-client`，宿主升版后闸门拒绝整行 ⇒ 连与宿主无关的
`search`/`page_read` 一起消失。同类事故已发生三次（rc.2、rc.3、rc.5）。

同时消费端有两大类：
- **标准面**：MCP（stdio / streamable-http）——DSH、Claude Desktop、Codex、Cursor 都能聊；CLI 也属此类。
- **宿主面**：DSH 的 slot / `dsh.client` / `mcp-client` 行 —— 私有、随版本漂。

目标：宿主升级时，**多数情况零改动**；真坏时只改一处适配表。

## 备选

### 备选 A：维持现状（全绑 DSH，精确钉，升版就发新版）
- 优点：确定性最高；不兼容时装不上，错误明确。
- 被否理由：每升一版都要发一版 wensu（今天已经三次），且一次闸门失败会连同标准能力一起消失。

### 备选 B：只保留标准面（MCP + 本地网页），不做宿主 UI
- 优点：零宿主耦合。
- 被否理由：与 ADR 0034 冲突——用户要的就是"在客户端里看得见"。但**这条是必留的降级路径**。

### 备选 C：三面分层（选中）
- **能力面（与宿主无关）**：内核 + 渠道 + `library/` + CLI + MCP（stdio/http）+ 本地 HTTP `/v1`。
  DSH 升版时**零改动**。
- **外壳面（薄）**：`packages/dsh-wensu/client.js` 只做"渲染 + 调 `/v1`"，所有宿主耦合收敛到一个
  `ADAPTER` 常量表（4 个键：`settingsSlot`、`sidebarSlot`、`inject` 包名、`bundleRowId`）。
- **闸门（两级）**：
  - 安装闸：`engines.dsh` 用**范围**（`>=0.2.2-rc.5 <0.3.0`）+ 运行期自检；
  - 自检：启动时探测 slot 是否还在、`/v1` 是否可达。UI 不可用 ⇒ 只禁用外壳，**MCP 工具照常挂载**。
- 优点：宿主升级多数零改动；坏也只坏 UI；错误从"整行消失"变成"UI 退化"。
- 代价：需要运行期探测与降级路径、以及一次 spike 决定依赖形态（见下）。

## 决策

采用 **C**，并先做一个 spike 决定安装闸能不能放宽：

**Spike 假设**：如果 bundle **不声明** `@deepseek-ai/dsh-mcp-client` 依赖，DSH 的 loader 仍能解析到
运行时自带的 rc.5 副本（而不是 profile 内 hoisted 的旧版）。成立 ⇒ 依赖可删、`engines.dsh` 可改范围、
宿主升版基本零改动；不成立 ⇒ 保留依赖 + 精确钉，仅靠"外壳降级"减少损失。
验证：备份已安装副本的 `package.json` → 删掉 `dependencies` → `plugin_manager` 停/启 → 看 `rows` 与
`mcp__wensu__*` 是否照旧；失败立刻重装 `@hui-xu-ai/dsh-wensu@0.17.11` 回滚。

## 后果（"如何保证"的机制化答案）

1. **一张适配表**：宿主侧所有易变名字集中在一处；升级只改表，业务代码零改。
2. **四级降级**：设置页 → 侧栏按钮 → 浏览器直开 `http://127.0.0.1:<port>/?token=…` → CLI。
3. **守门**：`check-bundle-compat.py` 扩三项——`engines.dsh` 范围、依赖形态（有/无 mcp-client）、
   slot 名（对照 `Slots.listSubTree` 的快照 `packages/dsh-wensu/slots.snapshot.json`）；CI 再加
   "工具 schema token 预算"断言（超阈值即失败），防止前缀成本回涨。
4. **改动面上限**（写进发版检查）：DSH 升版时 bundle 侧最多改 3 个文件（`package.json`、`client.js`
   的适配表、slot 快照），Python 侧 0 个。`release-check` 增加"bundle 侧改动面"报告。
5. **多客户端矩阵**：
   - DSH：bundle（header 行 = MCP 工具；client half = UI）。
   - 其它 MCP 客户端（Claude Desktop / Codex / Cursor）：文档给一段 `mcpServers` JSON（`wensu serve --transport stdio`），
     无宿主 UI，但 `wensu ui` 的浏览器页与 CLI 照常可用。
   - 纯终端：CLI 全功能，`/v1` 可选。
6. **契约**：`/v1` 是唯一跨进程契约，版本号进 URL；client half 只依赖它，因此宿主换壳不动数据面。
