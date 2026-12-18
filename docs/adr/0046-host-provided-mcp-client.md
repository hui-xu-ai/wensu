# ADR-0046 由 DSH 运行时提供 MCP 客户端，bundle 只声明兼容范围

状态: accepted
日期: 2026-12-18
相关: 取代 [ADR-0017](0017-bundle-exact-pin.md) 的精确钉政策；完成 [ADR-0036](0036-compat-layering-and-minimal-upgrade.md) 的依赖形态 spike

## 背景

0.20.5 的 `engines.dsh` 与私有 `@deepseek-ai/dsh-mcp-client` 都是精确 `0.3.0-rc.3`。DSH 仅从 rc.3 升到 rc.4，bundle 的配置与工具契约没变，却再次被 `incompatible-version` 拒绝。原因是 ADR-0017 当时认定“宿主不提供 mcp-client”，所以把一份固定 peer 的客户端随 bundle 安装；DSH 每次变化都要跟着重发 wensu。

2026-12-18 实际检查 0.3.0-rc.3、rc.4（npm 与安装的 runtime）：DSH 自带同版 `@deepseek-ai/dsh-mcp-client` 并在 runtime sharedPackages 中提供；rc.4 与 rc.3 的客户端编译代码哈希一致。官方 `dsh-doc/references/mcp-bundle.md` 的模板不声明依赖；`dsh-app-boot/README.zh.md` 说明 bundle 若声明 `dependencies` 会绑定自有副本，不声明才由运行时解析。官方还提供按 `package@version × runtime` 的风险豁免，但它是逐版本接受且不继承，不是修复。

## 备选

### 备选 A：维持私有副本精确钉，每个 DSH rc 发一版 wensu
- 优点：旧契约已验证；每次升级只需改两处版本加文档。
- 被否理由：每次上游小版本都牵扯四件发行物升版、测试、发版与装机，且主机内置的兼容客户端明明可直接复用。

### 备选 B：仍带私有客户端，只把 `engines.dsh` 放宽
- 优点：改动表面最小。
- 被否理由：无效且说谎。DSH 准入可能通过，激活仍会按私有客户端的精确 DSH peers 拒绝整行；admission 与 runtime resolution 是两层。

### 备选 C：用 profile 的 `compatibility.json` 版本豁免
- 优点：不动包，无需发布。
- 被否理由：豁免是明确的崩溃/数据丢失风险接受，不是兼容证明；绑定精确插件版本和 DSH 版本，升级即失效，用户仍需逐一操作。

### 备选 D（选中）：配置型 bundle，宿主提供客户端，声明真实兼容范围
- 优点：与官方 MCP bundle 模板一致；仅宿主兼容性变化才需要 wensu 发版，wensu 版本不再跟 DSH rc 走。
- 代价/边界：需要 DSH 0.3 运行时带 `dsh-mcp-client`；这条承诺限于已验证的 0.3 线。0.4 或真实契约变化仍需验证/发布；本机有私有旧副本时，**profile 目录副本优先于内置**，切换必须清掉旧依赖并核实加载来源。

## 决策

采用 D。`packages/dsh-wensu/package.json` 不声明 `@deepseek-ai/dsh-mcp-client` 或任何 `@deepseek-ai/dsh*` 核心依赖；`engines.dsh` 为 `^0.3.0-rc.4`（SemVer caret + 预发布参与，`>=0.3.0-rc.4 <0.4.0` 的 0.3 线；rc.4 为验证基线）。补丁仍插入 `mcp-scholar-search`，配置不变；wensu 的 Python/扩展/host 仍独立同号发行。`scripts/check-bundle-compat.py` 用同一 semver 语义评估范围，并把“有没有私有声明”列为硬失败；测试盯住 bundle 形态，不再要求 engine 等于私有依赖。精确历史与逐 rc 事故解释留在旧文档供追溯。

## 后果

- rc.4 及以上 0.3.x 小版本不再只为 DSH 版本号发 wensu；遇到声明不兼容的真实契约变化才适配。自检器通过的只是准入资格，最终仍以实机 rc.4 的 `plugin_manager` 行激活、宿主工具表与只读调用为验收。
- `check-bundle-compat.py` 是 wensu 约定子集（精确 / `^` / `~` / 比较符 / `*` / `||`），不是完整 npm range 解析库；不要用它评价任意第三方 package.json。
- 升级须重装 bundle（不只是重启）。旧 0.20.5 声明私有依赖，pnpm 将其固定在 profile；新 bundle 不声明私有副本，旧副本在过渡期可能仍优先被 profile 找到，验证必须确认运行客户端来自 rc.4 宿主，必要时先移除旧 bundle 再重装，避免把“旧副本碰巧仍可启动”当作新契约通过。
