# ADR-0035 本地文献库：磁盘是真相、索引是派生、检索默认先查本地

状态: proposed
日期: 2026-12-03

## 背景

每次抓取已经在 `pages/<slug>/` 留下 `page.mhtml` + `assets/` + `md/page.md`（`<slug>` 由
`_page_slug_for` 生成：DOI 的 `/` → `_`，即用户要求的规则，已实现）。但这些文件目前**只能靠人翻**：
agent 不知道本地有什么，用户检索时也不会先看本地，长期积累的价值发挥不出来。

需求：① 一个 DOI 一个文件夹，集中存放抓取结果与处理结果；② 检索抓取前先查本地；
③ 同一 DOI 再次抓取不能互相覆盖丢失。

## 备选（主决策：索引用什么）

### 备选 A：不建索引，每次直接扫 `pages/` 目录
- 优点：零维护，永不漂移。
- 被否理由：64 篇时 ~30 ms 可接受，但每篇要读 `md/page.md` 头部或 `meta.json` 才能比对标题/年份；
  上到数百篇、每次检索都扫一遍是纯浪费，且无法做全文/模糊匹配排序。

### 备选 B：只用 `library.sqlite3` 索引，以索引为真相
- 优点：查询快，支持 FTS/LIKE 排序与统计。
- 被否理由：用户手删文件夹、换机拷贝、`pages/` 挪位置之后索引就是谎话；本项目已有教训（cache 与磁盘
  不一致会产生"幽灵命中"）。

### 备选 C：磁盘为真相 + sqlite 为派生索引，命中时校验、可全量重建（选中）
- 优点：查询快且永不撒谎；`wensu library reindex` 一条命令就能从磁盘恢复；拷贝/迁移无痛。
- 代价：写入路径必须"先落盘再更新索引"，索引落后最多一条记录；命中项要 `Path.exists()` 校验。

## 备选（子决策：同一 DOI 重复抓取）

- **A. 覆盖**：简单，但旧的处理结果（不同图/不同版本 md）直接消失。
- **B. 每次抓取独立 run 目录**：最完整，但 MHTML 单篇可达 3 MB，重复抓取会迅速膨胀。
- **C. 覆盖原始、归档处理结果（选中）**：`page.mhtml` 只留最新；旧 `md/` 移到 `history/<ts>/md/`，
  `settings.library.keep_history` 可关（关掉即退化为 A）。

## 决策

1. `pages/<slug>/` 为唯一目录规约：`<slug>` = DOI 小写、`/`→`_`、非法字符→`_`（现有 `_page_slug_for`）；
   无 DOI 的页面沿用 title+hash 规则（旧行为不变）。
2. 新增 `library.sqlite3`（派生）：`doi, title, authors, year, channel, captured_at, path, md_bytes, figures`；
   写路径 = 落盘成功 → upsert；读路径 = 查询 → 逐条 `exists()` 校验 → 缺失项剔除并在 `warnings` 里报。
3. `search` 工具与 `wensu search` 默认 **local_first**：先查本地，命中即返回
   `{source: "local", path, md_path}`；未命中或显式 `force_network` 才走网络（额度只对网络计数）。
4. 归档按子决策 C，`keep_history` 默认 `true`。

## 后果

- 需要新增：`library/`（catalog + reindex + local search）、`wensu library ls|reindex|prune`、
  `search` 工具一个新参数 `force_network`（默认 `false`）与结果里的 `source` 字段。
- 索引重建是幂等操作，可随时跑；GUI 文件页显示的体积/条数直接来自索引 + 磁盘校验结果。
- 风险：本地优先会让人"以为联网查过了"。因此结果里必须显式标 `source: "local"`、给出 `captured_at`，
  并在 GUI 与 CLI 上提供 `--refresh` 重抓入口。
- 与既有红线一致：本地命中不产生任何网络动作，天然满足"遇风控即停"与额度上限。
