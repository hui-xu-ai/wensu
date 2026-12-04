# ADR-0034 GUI 的发现性：常驻入口 + 一次性引导，而不是只藏在设置里

状态: proposed
日期: 2026-12-03

## 背景

按 ADR 0033，设置页注册在 `settings.plugins.tab`——那是"知道去哪找才找得到"的位置：用户要先去
设置 → 插件 → 找到 wensu，才会发现工具开关、文件库、清理入口。用户明确指出：**藏起来 = 没人知道
有这个功能**。同时 DSH 的 slot 目录（`Slots.listSubTree` 实测）里可用位置有限，且
`workspace.toast` 的 key 是宿主固定表（`archivedNotOpenable` 等），**插件无法新增 toast 类型**，
所以"首次提示"不能用系统的 toast。

## 备选

### 备选 A：只注册设置页（现状设想）
- 优点：开发量最小，不占用侧栏空间。
- 被否理由：正是这次要解决的问题；新用户完全不会发现。

### 备选 B：设置页 + 侧栏底部常驻按钮 + 一次性引导条（选中）
- 优点：侧栏按钮（`sidebar.footer.action`，就在"设置"旁边）让功能**一眼可见**，且不打断工作流；
  引导条解释"这里能干什么"后可从设置里永久关掉。
- 代价：侧栏多一个图标；需要一条引导状态位（存 `settings.ui.onboarded`）。

### 备选 C：只加全局快捷键 / 命令面板入口
- 优点：零视觉占用。
- 被否理由：快捷键本身就是"知道才用"；对不知道功能的用户没有任何提示作用。

### 备选 D：只靠 agent 在回答里提示"设置 → 插件 → wensu"
- 优点：零开发，一句话文案。
- 被否理由：依赖 agent 记得说；用户第一次装完不看回答就错过了。保留为**补充**手段（写进技能文案）。

## 决策

采用 **B**，并按成本从低到高叠加 D 作为补充：

1. **`sidebar.footer.action`**：常驻「文溯」按钮（图标 + label），点开即设置页；与"设置"并排。
2. **`settings.plugins.tab`**：完整设置页（工具开关 / 抓图方式 / 库路径 / 文件列表 / 清理）——单一实现，
   两个入口复用同一个 React 组件。
3. **一次性引导**：`conversation.composer.dock` 细条（"文溯：本地库 N 篇，可在设置里开关工具"），
   点"知道了"写 `settings.ui.onboarded = true` 后不再出现。**不用 `workspace.toast`**（宿主固定 key 表）。
4. **零成本补充**：`scholar-search` 技能首段与 `wensu doctor` 输出都写明 GUI 入口；`wensu ui` 启动时打印
   可直接点开的 URL（带一次性 token）。

## 后果

- 新增状态位 `ui.onboarded` 与 `state/ui.json`（pid/port/token）；`wensu ui` 未运行时，按钮点开显示
   "服务未启动，点此启动"（调用 `wensu ui --spawn` 的一次性按钮，失败给命令让用户自己跑）。
- 侧栏按钮成为"产品面"的一部分：文案与图标进入发版检查（README/市场页要同步）。
- 风险：`sidebar.footer.action` / `settings.plugins.tab` 属于 DSH 宿主 slot，升版可能改名 ⇒
  纳入 `check-bundle-compat.py` 的 slot 依赖检查（与 ADR 0033 的 `dsh.client.inject` 检查合为一项）。
