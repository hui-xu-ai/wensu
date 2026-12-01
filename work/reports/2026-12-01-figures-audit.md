# 图片提取可靠性审计（离线，62 份真实抓取）

日期：2026-12-01。口径：本机 `%LOCALAPPDATA%\scholar-search\pages` + `wensu-test-home\pages`，
按 MHTML 内容去重后 62 份，覆盖 8 个出版社家族。零额度、零导航。

## 结果

| 出版社 | 抓取数 | DOM 声明图 | 输出图行 | 带编号 | 落地本地 | 仍是外链 | 本地率 |
|---|---|---|---|---|---|---|---|
| Wiley | 19 | 117 | 117 | 102 | 8 | 117 | 7% |
| ACS | 15 | 192 | 106 | 96 | 99 | 7 | 93% |
| RSC | 8 | 90 | 56 | 39 | 56 | 0 | 100% |
| Elsevier | 5 | 35 | 35 | 30 | 34 | 1 | 97% |
| Nature/Springer | 4 | 33 | 17 | 17 | 1 | 16 | 6% |
| MDPI | 3 | 12 | 17 | 12 | 4 | 13 | 24% |
| PNAS | 1 | 6 | 6 | 6 | 6 | 0 | 100% |
| 未知（无 canonical） | 7 | 0 | 0 | 0 | 0 | 0 | — |
| **合计** | **62** | **485** | **354** | **302** | **208** | **154** | **59%** |

「DOM 声明」会重复计数（同一张图在正文、图集、隐藏弹层各出现一次，例如 ACS 22 个 figure
实为 11 张），所以「输出图行」小于它并不等于丢图；按图注编号去重后两者一致。

## 这一轮修掉的五处（都由审计数据驱动）

1. **没有 `<figure>` 的站点出不了图**（MDPI）：新增按图注找容器 `_captioned_figures`。
2. **URL 后缀不一致就匹配不上**（`…-g001.png` vs `…-g001-550.webp`）：精确 → 唯一主干 → 尺寸变体。
3. **公式图片被当成图**（Wiley 12 条 `urn:x-wiley:…math-0001`）：`_MATH_IMAGE_RE` + URN 前缀双重排除，
   行内 `<img>` 路径同样过滤（Wiley 那份从 24 行降到 12 行）。
4. **图注里的阅读器噪声**（“Open in figure viewer / PowerPoint / View large”）：`_VIEWER_NOISE_RE` 清掉。
5. **`<section>` 里的 figure 丢行**（Wiley 40/117、ACS 10/22 没有输出）：兜底列表不再排除 section 内的 figure，
   正文已就地插入的按主干去重（Wiley 77 → 117 行，Elsevier 33 → 35）。

另外两处为质量提升：图注缺编号时用文件名兜底（Wiley/Springer/PNAS/MDPI 全部命中），
`## Figures` 按图号排序。

## 仍然为 0 的一类：页面没加载（不是提取失败）

Wiley 117 行里只有 8 行能落地，Nature/Springer 17 行里 1 行——它们的 `<figure><img loading="lazy">`
在抓取时从未进入视口，浏览器没请求过，字节不存在。证据与出路见 `work/tasks/2026-11-27-figures/plan-A.md`
的「C 阶段」：3 份被滚过的 Wiley 抓取确实带上了图（`anie202100006-fig-0004-m.jpg` 等），说明**滚动就会进包**。

## 复现

```powershell
cd scholar-search
.\.venv\Scripts\python.exe work\scratch\audit-figures-corpus.py > $env:TEMP\audit.txt
.\.venv\Scripts\python.exe work\scratch\audit-figures-summary.py
```

产物落在 `D:\Python\DeepSeek\DateWork\.tmp\figure-audit\`（仓库外），不写 `pages/`。
