"""S0-3 probe: how much figure metadata the captured MHTML already carries.

Offline, zero quota. For every sample: count <figure> / <figcaption> / <img>, how many
of those images sit inside a <figure>, and how many image parts the MHTML itself holds
(ADR 0026 measured 0 for cross-origin CDN images). Writes a markdown report.

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\probe-figures-metadata.py
"""

from __future__ import annotations

import email
import json
import re
from email import policy
from pathlib import Path
from urllib.parse import unquote, urlsplit

import lxml.html

HOME = Path.home() / "AppData" / "Local" / "scholar-search"
TEST = Path(r"D:\Python\DeepSeek\DateWork\wensu-test-home")
REPORT = Path(r"D:\Python\DeepSeek\DateWork\scholar-search\work\reports\2026-12-01-figures-spikes.md")

SAMPLES: list[tuple[str, str, Path]] = [
    ("MDPI", "10.3390/s26041303", HOME / "pages/10.3390_s26041303/page.mhtml"),
    ("Elsevier", "10.1016/j.cej.2023.144222", HOME / "pages/10.1016_j.cej.2023.144222/page.mhtml"),
    ("Elsevier", "10.1016/j.sna.2024.116038", HOME / "pages/10.1016_j.sna.2024.116038/page.mhtml"),
    ("ACS", "10.1021/jacs.6c13448", HOME / "pages/10.1021_jacs.6c13448/page.mhtml"),
    ("Wiley", "10.1002/pen.23634", HOME / "pages/10.1002_pen.23634/page.mhtml"),
    ("Springer", "10.1007/s11468-024-02246-z", HOME / "pages/10.1007_s11468-024-02246-z/page.mhtml"),
    ("Nature", "Array-programming-with-NumPy", TEST / "pages/Array-programming-with-NumPy-Nature/page.mhtml"),
]


def html_of(path: Path) -> tuple[str, int]:
    """The HTML part, and how many image parts the container itself holds."""

    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    markup = ""
    images = 0
    for part in message.walk():
        maintype = part.get_content_maintype()
        if maintype == "image":
            images += 1
            continue
        if part.get_content_type() == "text/html" and not markup:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                markup = payload.decode(part.get_content_charset() or "utf-8", "replace")
    return markup, images


def first_url(element: lxml.html.HtmlElement) -> str:
    """The URL a browser would fetch for this <img>: src, else the first srcset entry."""

    src = (element.get("src") or "").strip()
    if src:
        return src
    srcset = (element.get("srcset") or "").strip()
    if srcset:
        return srcset.split(",")[0].strip().split(" ")[0]
    for key in ("data-src", "data-original", "data-lazy-src"):
        value = (element.get(key) or "").strip()
        if value:
            return value
    return ""


def stem_of(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return name.rsplit(".", 1)[0] if "." in name else name


def suffix_of(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    match = re.search(r"\.([A-Za-z0-9]{2,5})$", name)
    return match.group(1).lower() if match else ""


def measure(markup: str) -> dict[str, object]:
    doc = lxml.html.fromstring(markup or "<html></html>")
    figures = doc.xpath("//figure")
    captions = doc.xpath("//figcaption")
    images = doc.xpath("//img")
    inside = doc.xpath("//figure//img")
    figure_stems = [stem_of(first_url(image)) for image in inside if first_url(image)]
    lazy = [image for image in images if image.get("loading") == "lazy" or image.get("data-src")]
    return {
        "figures": len(figures),
        "figures_with_img": len({id(f.getparent()) for f in inside}),
        "figcaptions": len(captions),
        "imgs": len(images),
        "imgs_in_figure": len(inside),
        "imgs_lazy": len(lazy),
        "stems": len({stem for stem in figure_stems if stem}),
        "suffixes": sorted({suffix_of(first_url(image)) for image in inside if first_url(image)}),
        "sample_urls": [first_url(image) for image in inside[:3]],
    }


def main() -> int:
    rows: list[dict[str, object]] = []
    for publisher, identifier, path in SAMPLES:
        if not path.is_file():
            rows.append({"publisher": publisher, "id": identifier, "missing": str(path)})
            continue
        markup, image_parts = html_of(path)
        row = measure(markup)
        row.update(
            {
                "publisher": publisher,
                "id": identifier,
                "mhtml_kb": round(path.stat().st_size / 1024),
                "image_parts": image_parts,
            }
        )
        rows.append(row)

    lines = [
        "## S0-3：MHTML 里的 figure 元数据覆盖（离线，零额度）",
        "",
        "| 出版社 | 样本 | figure | 含 img 的 figure | figcaption | img | figure 内 img | 懒加载 img | MHTML 内图片 part | 后缀 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        if row.get("missing"):
            lines.append(f"| {row['publisher']} | {row['id']} | 缺文件：{row['missing']} | | | | | | | |")
            continue
        cells = dict(row, suffixes=",".join(row["suffixes"]) or "-")  # type: ignore[arg-type]
        lines.append(
            "| {publisher} | {id} | {figures} | {figures_with_img} | {figcaptions} | {imgs} | "
            "{imgs_in_figure} | {imgs_lazy} | {image_parts} | {suffixes} |".format(**cells)  # type: ignore[arg-type]
        )
    lines += ["", "前三个 figure 内 `<img src>`："]
    for row in rows:
        if row.get("sample_urls"):
            lines.append(f"- {row['publisher']}：`{row['sample_urls'][0]}`")

    present = [row for row in rows if not row.get("missing")]
    with_figures = [row for row in present if int(row["imgs_in_figure"] or 0) > 0]  # type: ignore[arg-type]
    lines += [
        "",
        f"**结论**：{len(present)} 个样本中 {len(with_figures)} 个有 `<figure>` 内的图片；"
        f"MHTML 自带图片 part 合计 {sum(int(row['image_parts'] or 0) for row in present)} 个"
        "（与 ADR 0026 的实测一致：跨域 CDN 图不进包）。",
        "",
    ]

    # The repo tree is not writable for child processes on this machine (HANDOFF); the
    # report is printed and the agent writes it with its own editor.
    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text("\n".join(lines), encoding="utf-8", newline="\n")
        Path(REPORT.with_suffix(".json")).write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"(written: {REPORT})")
    except OSError as error:
        print(f"(report not written: {error})")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
