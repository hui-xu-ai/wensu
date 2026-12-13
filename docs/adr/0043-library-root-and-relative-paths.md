# ADR-0043 文献库根：一个可切换的根 + 库内只存相对路径

状态: accepted
日期: 2026-12-13

## 背景

`library.pages_root()`（`library.py:60`）现在的语义是「`pages/<slug>/` 就是库」：`settings.libraryRoot`
指向的目录**直接**装那些按 DOI 命名的文件夹，默认 `%LOCALAPPDATA%\scholar-search\pages`。而
`docs/analysis/2026-12-10-library-bib-redesign.md` §12.1 定稿的库根要同时装三样彼此独立的东西：

```
<library_root>/
├─ papers/<DOI>/          源文件 page.mhtml + assets/（不可再生）；派生 md/（可重转）
├─ .db/library.db         题录/索引库（与 papers 平行）
└─ wiki/                  LLM 维护的知识层（index / papers / concepts / topics / answers / log）
```

两处硬约束把这个问题顶出来：**① 库根可以随时换、可以整体拷到另一台机器**（用户口径 R4）；
**② `wiki/` 是 LLM 的产物、`papers/` 是抓取产物、`.db/` 是索引，三者要能各自备份、各自清理**
（§10.1：源文件不可再生、派生文件可重转、笔记可重写）。若 DB 里存绝对路径，换根就是把库里所有
路径重写一遍，任何一处漏写都会变成"文件在、索引找不到"的幽灵记录——这一点在本项目已有先例
（ADR 0035 备选 B 的被否理由：索引与磁盘不一致就产生幽灵命中）。

## 备选

### 备选 A：维持现状——`libraryRoot` 直接是论文目录，DB 存绝对路径
- 优点：零改动，`pages_root()` 与 UI 都不用动。
- 被否理由：`papers/` 之外再没有地方放 `.db/` 与 `wiki/`，等于把两样新东西塞进
  `%LOCALAPPDATA%\scholar-search\`（程序运行目录）——而运行目录按项目规矩是"可清理的临时区"，
  `state/batches/` 那 55 份 35 MB 就是前车之鉴（§12.2 定稿：临时区的东西一律可整目录删）。
  再加上绝对路径，换根/迁移必然漏改。

### 备选 B：库根 + 绝对路径（换根时批量重写 DB）
- 优点：读的时候不用拼路径，取出来就能用。
- 被否理由：换根是"拷目录 → 改一个设置"的语义，重写 DB 把一次读改设置变成一次写操作，
  失败到一半就是半新半旧的库；而且拷到另一台机器后旧绝对路径仍然出现在库里，任何"忘了跑迁移"
  的路径都会指向原机器的目录。

### 备选 C（选中）：库根 + 库内只存相对路径
- 做法：`settings.libraryRoot` = 库根；`papers.rel_dir` 只存 `papers/<slug>` 这样的相对串；
  所有读写都 `root / rel`；换根 = 改一个设置，DB 一行不改。
- 优点：迁移 = 拷目录 + 改设置，无写库；同一份库可以在两台机器上指向不同根；备份/清理能按
  `papers/`、`.db/`、`wiki/` 三个子树分别做。
- 代价：每次读都要拼一次路径；相对串必须校验（`..`、绝对路径、盘符要拒），否则库根可以被绕过。

### 子决策：迁移怎么做

- **A. 不做命令，文档写手工步骤**：被否——手工 `xcopy` 会漏 `.db/` 与 `wiki/`，且没有一致性自检。
- **B. 内置 `wensu library migrate --to <新根>`（选中）**：① 校验目标可写且非空则拒；
  ② `VACUUM INTO <新根>/.db/library.db.bak-<ts>` 先拿一份一致快照（SQLite 标准做法，
  能安全地在有连接时做一致性拷贝）；③ 复制 `papers/` + `wiki/`（保留相对结构，不跟随符号链接）；
  ④ 用新根打开 DB，逐条校验 `rel_dir` 存在（**换根自检**）；⑤ 只有自检全过才改
  `settings.libraryRoot`，旧根保留不自动删（用户决定何时清理）。
- **C. 只拷 `papers/`，索引重建**：被否——`wiki/` 与题录一起丢，重建只能恢复文件名级别的信息。

## 决策

采用**备选 C（库根 + 相对路径）**与**迁移子决策 B**：

1. `settings.libraryRoot` 语义 = 库根（`papers/`、`.db/`、`wiki/` 的父目录）。空值表示不启用库
   （只做抓取，不入库）；首次入库时由调用方显式给出根，或落到默认根
   `%LOCALAPPDATA%\scholar-search\library`。
2. **库内只写相对路径**：`papers.rel_dir = 'papers/<slug>'`，任何读路径都是 `root / rel`。
   入库前对 `rel_dir` 做白名单校验：必须是相对、无 `..`、无盘符、无前导 `/`。
3. **slug 规则沿用 ADR 0035**（DOI 小写、`/`→`_`、非法字符→`_`），不新造规则；库内目录名与
   `<slug>` 一一对应，DB 的 `slug` 列 UNIQUE。
4. **旧 `pages/` 不做迁移**（§11.6 D5 定稿）：现存抓取产物按新规则不再产生，用户已自行备份；
   新库从空开始，只收"抓到全文并转 md"的篇目（§12.6）。
5. 迁移命令 `wensu library migrate --to <新根>` 按子决策 B 执行；备份文件落在新根 `.db/` 下，
   不随库提交。

## 后果

- `library.py` 的 `pages_root()` 语义要拆分：库根（`settings.libraryRoot`）与"旧页缓存目录"
  （默认 `%LOCALAPPDATA%\scholar-search\pages`）此后是两个概念，读取侧必须显式指明用哪一个；
  GUI 的"库"页与 `wensu library ls` 一律按库根解析。
- 新增模块 `core/librarydb.py`（§4 预算：≤1,200 行、零新依赖、`sqlite3` 是标准库），
  负责建库、相对路径校验、upsert 与换根自检。
- 换根自检把"路径错"从运行期故障变成迁移期的显式失败：任一条 `rel_dir` 缺失就整体不切换根。
- `VACUUM INTO` 备份可被任意 SQLite 客户端打开（无 WAL 残留），这是迁移可回滚的前提。
- 风险：相对路径校验漏被子系统调用（例如 `wiki` 工具自身写文件）时不经过 DB，所以
  **路径限定必须在工具层再做一次**（`wiki` 的路径只允许落在 `wiki/` 子树内，§12.4）。
