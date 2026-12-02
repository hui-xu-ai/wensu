"""Where do the formulas that never reach the Markdown live?

`meta.json` reports `math_total: 6` and `math_failed: 6` for a Wiley article while `page.md`
contains no `[math]` marker at all, so those nodes are in blocks the extractor drops. This
prints each formula's ancestors so the dropped container can be named instead of guessed.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


def main(path: str) -> int:
    from lxml import html as LH

    import scholar_search.page2md as p2m

    raw, kind = p2m._read_html(Path(path))
    doc = LH.fromstring(raw)
    maths = doc.xpath("//math")
    print(f"{kind}: {len(maths)} 个 <math>")
    for index, node in enumerate(maths[:12], 1):
        chain = []
        parent = node.getparent()
        for _ in range(4):
            if parent is None:
                break
            ident = parent.get("class") or parent.get("id") or ""
            chain.append(f"{parent.tag}{('.' + ident.split()[0]) if ident else ''}")
            parent = parent.getparent()
        own = (node.text_content() if hasattr(node, "text_content") else "")[:40].replace("\n", " ")
        print(f"  {index}: {' < '.join(chain)}   text={own!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
