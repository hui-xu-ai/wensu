"""T0 附带：对刚刚抓到的 ACS 文章页，比较「判定尺子」与「page2md 尺子」的读数（零额度）。

用法：python work\\scratch\\t0-classify-vs-md.py <page.mhtml> <out_dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / "src"))

from scholar_search import page2md  # noqa: E402
from scholar_search.core.pageprobe import classify_mhtml  # noqa: E402


def main() -> int:
    source = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    probe = classify_mhtml(source, url="https://pubs.acs.org/")
    meta = page2md.convert(source, out_dir / "md")

    md = (out_dir / "md" / "page.md").read_text(encoding="utf-8", errors="replace")
    sections = json.loads((out_dir / "md" / "index.json").read_text(encoding="utf-8"))
    entries = sections.get("sections") or []

    summary = {
        "verdict": {k: probe.get(k) for k in ("status", "reason", "prose_words", "prose_paragraphs",
                                               "headings", "body_headings", "article_tags",
                                               "sections", "paywall_hits", "blocking_hits")},
        "page2md": {
            "bytes_md": meta.get("bytes_md"),
            "engine": meta.get("engine"),
            "md_chars": len(md),
            "md_words": len(md.split()),
            "introduction_hits": md.lower().count("introduction"),
            "sections": len(entries),
            "section_files": [(e.get("file"), e.get("tokens")) for e in entries],
            "warnings": meta.get("warnings") or [],
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
