# ADR-0044 题录只来自 bib：没有 bib 的抓取只标 `metadata_missing`

状态: accepted
日期: 2026-12-13

## 背景

现状（`docs/analysis/2026-12-10-library-bib-redesign.md` §2 取证）：题录在三条路上都拿不全。

- `wos_fetch` 走导出文件拿 `parse_bibtex` 的结果，**这批题录是完整的**（标题/作者/机构/期刊/年/
  卷期页/关键词/被引/影响因子都在），但它随后被写进 `state/batches/*.json`（55 份、35 MB），
  **题录与正文之间没有关联**——批次 `meta` 里连 bib 路径都不记；
- `page_read` 只写 `page.mhtml`，**不写任何题录**；`page2md` 只出正文；
- `library.records()` 每次全量扫 `pages/<slug>/meta.json`，而该文件 **68 个目录里 0 个存在** ⇒
  列表 63 条是「（无标题）· 无 md」，**期刊/影响因子在任何来源里都没有**。

另一条诱惑是从网页里"顺便解析"题录：`pageprobe` 已经能拿到标题，25 家出版社也都在白名单里。
但那是抓取解析器，输出是"这一页写的字"，不是"这篇文章的题录"——两者一旦混进同一列，
用户没有任何办法分辨哪条可信。§12.6 把这条边界写死，本 ADR 负责给它一个可执行的形态。

## 备选

### 备选 A：从网页解析题录（现状思路的自然延伸）
- 优点：一次抓取就能补全题录，不用额外的 bib 通道；对"用户手输 DOI 单篇直抓"最友好。
- 被否理由：① 网页只保证"作者/标题这一版这么写"，卷期页与影响因子经常在页脚外或干脆没有；
  ② 要为 25 家出版社各养一套题录解析，与正文解析器的失败面叠在一起，出问题时无法归因；
  ③ 最要命的是**无法证伪**——网页解析出的期刊名与 bib 差一个字，没人知道该信哪个。

### 备选 B：bib 优先、网页兜底（混合）
- 优点：覆盖率高，缺 bib 时也能有一条记录。
- 被否理由：兜底值一旦落库就与"绝对可信"的记录混在同一张表里，只能靠一个布尔列区分。
  用户将来问"这个影响因子准不准"时，答案取决于这条是哪个来源——**可解释性成本永久存在**，
  而收益只是"手输 DOI 时省一次 bib 导出"。

### 备选 C（选中）：题录只来自 bib，没有 bib 就标 `metadata_missing`
- 做法：题录字段（title / authors / year / journal / issn / impact_factor / jcr_quartile /
  bib_key）**只有一个写入路径**——`wos_fetch` 解析出的 bib 记录；正文路径（`page_read` /
  `page2md`）**不得写入任何题录字段**。抓取成功但库里没有对应 bib 记录时，行照写
  （`full_text=1`，因为正文确实拿到了），但 `status='metadata_missing'`，题录列留空。
- 优点：每一列都能回答"它从哪来"；影响因子这类强主张永远有出处；正文解析器坏了不影响题录。
- 代价：用户手输 DOI 抓到的篇目在列表里没有标题，直到补一次 bib；需要在 UI 上把
  `metadata_missing` 显式渲染出来，而不是显示成空白。

### 子决策：bib 记录怎么进库
- **A. 按批次文件常驻**：被否——批次是临时区（§12.2 定稿按日期分目录、人工清理），
  bib 题录若只活在那里，清一次临时区就把库的题录来源抽走了。
- **B. 随抓取即时 upsert（选中）**：`wos_fetch` 解析完就把这批题录 upsert 进 `papers` 表
  （`bib_key` / `bib_source` / `bib_imported_at` 记来源），抓取正文时按规范化 DOI 关联；
  没有匹配 bib 的抓取标 `metadata_missing`。
- **C. 独立的 `wensu bib import <file>` 通道**：被否作为**主**路径（会让 AI 多一步），
  但保留为**补救**入口——用户自己从 WoS 导出的 bib 可以手动补进库。

## 决策

采用**备选 C** 与子决策 **B**，并把边界写进实现：

1. **唯一写题录的入口是 bib**：`papers` 表的题录列只由 `wos_fetch` 的 bib 解析结果 upsert；
   `page_read` / `page2md` 的代码路径**不允许**调用写题录的函数（同一模块内的私有函数，
   只在 bib 侧可达）。
2. **没有 bib 的抓取**：写 `papers` 行时 `status='metadata_missing'`、题录列留空、
   `full_text=1`（正文是真的），并在返回值里带 `metadata: 'missing'` 让调用方知道。
   §12.6 的"题录只能来自 bib；没有 bib 的抓取只写 status"逐字落地。
3. **mhtml 不提供任何题录字段**：`page2md` 的产物（`md/`）只用于正文与笔记，不回填题录。
4. **笔记只能来自调用方 AI**：`wiki/` 的内容由 AI 按 `skills/paper-wiki/SKILL.md` 写，
   wensu **不调任何第三方模型**，也不生成摘要。
5. **范围**：只覆盖 WoS/SCI（有 bib、有可读全文）。CNKI 无 bib、无全文，**原样不动**
   （`cnki_fetch` / `cnki_detail` 不与库、题录、笔记发生关系，§10.2）。
6. 保留 **`wensu bib import <file>`** 作为补救通道（子决策 C 的"不删"部分），
   它走的是同一个 upsert 函数，因此不引入第二套题录语义。

## 修订 1（2026-12-13，用户口径）：补全是"问过才做"的动作

初稿把"手输 DOI 后发现缺题录"写成用户自己的负担，太含糊。用户明确的口径是：

- 主流程不变——bib 给 DOI 与题录，抓正文后一行就是完整的；
- DOI 来自用户输入或 AI 其他渠道时，题录**可以**事后用 WOS 按 DOI（`DO=("…")`）检索补齐；
- **但补齐不许自动发生**：花配额的动作由 AI 先问用户"这篇要不要补全题录并入文献库"，
  用户同意才检索；`page_read` 内部绝不发起网络请求。

落地形态：缺 bib 的抓取写 `status='metadata_missing'`，并在返回值里给一段可照做的
`metadata_hint`（含那条 `DO=("…")` 检索式）；补齐命中同一行后 `status` 转 `ok`。
这条路径是 `metadata_missing` 唯一的出口。

## 修订 2（2026-12-13，ADR 0045 生效后）：题录缺失不再出现在文献库里

ADR 0045 把"无 bib 的抓取"移出文献库（落未认领区），因此 `papers.status` 的取值集合随之改变，
`metadata_missing` **不再是库内状态**：

| status | 含义 | 由谁写 |
|---|---|---|
| `known` | 有 bib 题录、还没抓正文（`rel_dir` 为 NULL） | `wos_fetch` 的 bib 写入 |
| `ok` | 已抓全文并转 md（`rel_dir` 有值、`has_md=1`） | 认领 / 主流程的抓取 |
| `partial` | 抓到全文但转换不完整（`has_md=0`） | 抓取路径在转换失败时 |

"题录只来自 bib"这条不变：`known` 行由 bib 创建，`upsert_bib` 只写题录列，抓取路径
`attach_capture` 只写抓取列，两者互不收对方的键。

## 后果

- `papers.status` 的取值集合固定为 `ok | metadata_missing | partial`（`failed` 不入库，
  抓不到全文就不写行），UI 与 CLI 必须认识 `metadata_missing` 并显式提示"缺 bib 题录"。
- 题录与正文的**关联键是规范化 DOI**（小写、去 `https://doi.org/`、去尾标点）；`doi_aliases`
  负责多写法归一，关联失败即为 `metadata_missing`，不做模糊匹配（标题片段匹配按 §3.4 取消）。
- 影响因子来自 bib，因此 `impact_source` 恒为 `jcr`；若某条 bib 没有 IF，该列为空而非 0。
- 代价落到用户动作上：手输 DOI 单篇抓取后，要么补一次 bib，要么接受"无题录"的条目出现在库里。
  这是刻意的：宁可能看见缺失，也不要看见猜出来的。
- 测试口径：需要一个"先 bib 后抓取"的用例（题录齐全）与一个"只抓取无 bib"的用例
  （`status='metadata_missing'`、题录列全空），两者都不访问站点（fixture 回放）。
