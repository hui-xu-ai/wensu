# 方案 A：零权限修好「页面里的 figure 没进 Markdown」（无 CDP、无新权限）

状态：**执行中**（用户 2026-12-01 裁决：先做 A，CDP 暂缓）。日期 2026-12-01。
上游证据：`plan.md` 的「S0 探测结果」一节（本机 89 份已抓 MHTML 抽样 6 份）。

## 要修的两个真实缺陷（都不是 CDP 问题）

1. **没有 `<figure>` 的站点出不了图块**：MDPI 用 `div.html-fig-wrap` + `div.html-caption`，
   `_figure_markdown` 只认 `//figure`，于是 `page.md` 里一张都没有（实测 `图 0/0`）。
2. **包里有图但匹配不上**：MHTML 的 `Content-Location` 与 `<img src>` 只有 16/24 精确相等；
   MDPI 的 4 张 figure 全落在「同一文件名主干、不同路径/后缀」这一类（`-g001-550.jpg` vs `.webp`）。

## 改动面（只碰 `page2md.py` 与一个新测试）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `src/scholar_search/page2md.py` | `_figure_markdown` 增加「图注驱动」的容器识别；`_localise_images` 增加唯一主干回退；summary 增加「外链 N」 | 上述两个缺陷 + 如实报告 |
| `tests/unit/test_page2md_figures.py`（新） | 夹具 HTML + 假 parts 字典 | 行为变更必补测试 |

## 步骤

| # | 动作 | verify |
|---|---|---|
| A1 | `_figure_markdown`：非 `<figure>` 容器（img 向上 ≤3 层内有 `Figure/Fig./图 N` 图注）且按主干去重 | `pytest tests/unit/test_page2md_figures.py -q` |
| A2 | `_localise_images`：精确匹配失败后，用「唯一主干」回退 | 同上 |
| A3 | summary 增加「外链 N」，`warnings` 增一条「N 张图片仍是外链（页面未加载或未进抓取）」 | 同上 + `pytest tests/unit/test_page2md.py -q` |
| A4 | 回归：本机 5 个样本 before/after | `work/scratch/probe-figures-match.py` + 重跑 page2md 的输出对比 |

**回滚点**：每步之后 `git checkout -- src/scholar_search/page2md.py`。

## 结果（2026-12-01，离线，零额度）

| 样本 | 改前 | 改后 | 说明 |
|---|---|---|---|
| MDPI `s26041303` | 图 0/0，外链 2 | **图 4/0，外链 1** | 4 张图带图注落本地：`![Figure 1. …](assets/…webp)` |
| Elsevier `cej.2023.144222` | 图 7/0 | 图 7/0 | 本来就全本地，未回退 |
| ACS `jacs.6c13448` | 图 34/0（22 列表 + 12 正文，重复） | 图 23/0（11 重复已合并） | 去重按图注编号 |
| Wiley `pen.23634` | 图 0/0，外链 24 | 图 0/0，外链 24 + **告警** | 页面懒加载没下载，如实说，不装作"没有图" |
| Springer `s11468-024-02246-z` | 图 0/0，外链 8 | 同上 | 同上 |

三处改动（都在 `page2md.py`）：
1. 图注驱动的容器识别（`_captioned_figures`），不再只认 `<figure>`；
2. `_localise_images` 增加「唯一主干」与「尺寸变体」两级回退（`…-g001.png` ⇄ `…-g001-550`）；
3. 回包与告警新增 `images_remote`，并把与图注重复的 `![image](…)` 合并掉。

测试：`tests/unit/test_page2md_figures.py` 通过；全量 `tests/unit` 通过；`ruff check` / `ruff format --check` 干净。
**未做**：真机新抓一次（T2）——本轮全部离线，用的是本机已有的 89 份抓取样本。

## A2（2026-12-01，用户提示：文件名与图号有对应关系）

实测六份样本的「文件名里的图号 vs 图注编号」：

| 出版社 | 文件名样式 | 一致率 | 备注 |
|---|---|---|---|
| Wiley | `pen23634-fig-0007-m` | **10/10** | |
| Springer | `11468_2024_2246_fig5_html` | **6/6** | |
| MDPI | `sensors-26-01303-g001-550` | **4/4** | 图注只在隐藏弹层里，文件名救回了对应关系 |
| Elsevier | `1-s2.0-…-gr3`（`ga1` = 图文摘要） | **6/6** | `<figure>` 里没有图注文本 |
| ACS | `m_ja6c13448_0011`（Scheme 1） | 8/10 | 编号是图版序号不是图号，**不猜** |

据此加了三处（都只在 `page2md.py`）：
1. `_file_figure_number`：只认 `g001` / `gr3` / `fig-0007` / `fig5` / `t001` 这些**可验证**的样式；`ga1` 判为图文摘要，不是 Figure 1；ACS 那种纯序号一律返回 0（不猜）。
2. 图注缺失时用文件名编号兜底（`Figure 2`），并把 `## Figures` 按图号排序。
3. 外链告警**报出图号**：Wiley 现在写「图 1、2、…、12 仍是外链」，Springer 写「图 1–7 仍是外链」——
   原来的「24 张图片仍是外链」无法据以行动。

规则一句话：**图注永远是权威，文件名只在没有图注时兜底**；两者都有却不一致时听图注。

## C 阶段（结论）：Wiley / Springer 缺的是「没滚过」，不是抓法

你的原型能拿到 Wiley 全部图，是因为那次页面**被滚过**了；我们的自动读取从不滚动。证据：

1. `10.1002_pen.23634` 的 12 张图全部 `loading="lazy"`（全页 27 张 lazy），抓取里 `cms/asset` 的图片 part **0 个**；
2. 同一批 89 份抓取里，**3 份 Wiley 系页面确实带着图**：`anie202100006-fig-0004-m.jpg`（4/22）、
   `adma74981-fig-0001-m.png`（1/13）、`pnas…fig06.jpeg`（6/14）——**滚到了就会进包**；
3. 全库统计：51 份页面声明了图，共 457 张，**进包 317 张（69%）**；19 份一张没进，缺的几乎全是 `loading=lazy`；
4. CDP 只能读**已经下载过**的字节——没被请求的图，`chrome.debugger` 一样拿不到。

所以缺口是**滚动**，比 `debugger` 便宜得多：
- **C1（零成本先验证）**：打开一篇 Wiley，手动滚到底，再调 `snapshot` 抓那个标签页（不计额度），
  看 figure part 是否出现。出现即证明「滚动 → 进包」在本机成立。
- **C2（真正的实现）**：给 ADR 0019 的 25 家出版社域名加一个**只负责逐屏滚一遍**的 content script
  （0.14.14 的 `content/readiness.js` 就是这个），滚完由现有 `pageCapture` 带图。
  权限面：`content_scripts` + `host_permissions`，**不含 `debugger`**；仍是一次扩张，需 ADR。

### C2 结果（2026-12-01，已实现并真机验证）

ADR 0032 + `content/scroll.js`（扫所有 `overflow:auto/scroll` 容器、停止条件＝"没动过"）+ `scroll_pass` 动词。
同一篇 Wiley：`readiness.scroll = {ok, steps: 30, loaded 16→46/48}`，抓取 **figure part 1 → 12**，
`page2md` 之后 `图 12/0 缺 · 外链 0`、`assets/` 12 个文件，图注 `Figure 1 … Figure 12` 干净可用。
细节与两次失败教训见 ADR 0032 的「验证」一节。




## 不做

- 不加 `debugger`、不改扩展、不改动作词汇、不加请求。
- 不为「页面根本没加载的图」（Wiley/Springer 的 `loading=lazy`）造任何补抓逻辑——那是 B 阶段的事。
