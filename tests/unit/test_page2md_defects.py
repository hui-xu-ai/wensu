"""Three conversion defects, one fixture (2026-12-06 acceptance D3b/D3a/D1).

The fixture is fully synthetic (AGENTS.md: fixtures must be sanitised): a Debye-style
paragraph whose display formula is followed by inline formulas, a table whose header
carries a leading `rowspan="2"`, and a numbered References section.

- D3b: a display formula closed with a single `$` left an odd number of `$` in the
  Markdown, so every formula after it mispaired and swallowed prose (real MDPI capture,
  md line 93: `$$\\lambda_{D}=…}$, where$`).
- D3a: a continuation row is short because its leading columns are occupied by a
  rowspan, not because the row lacks them — right-padding put every value in the
  wrong column.
- D1: the References backmatter was dropped at the first backmatter heading; it now
  lands in `references.csv` so an agent opens it only when a citation is needed.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from scholar_search import page2md

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "page2md-defects.mhtml"


@pytest.fixture(autouse=True)
def _no_pandoc(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认走自研转换器，保证测试与本机是否装 pandoc 无关。"""

    monkeypatch.setattr(page2md, "_prime_pandoc", lambda doc, limit=500: 0)
    monkeypatch.setattr(page2md, "_MATH_PANDOC", {})


def _convert(target: Path) -> tuple[str, dict[str, object]]:
    meta = page2md.convert(FIXTURE, target)
    page = (target / "page.md").read_text(encoding="utf-8")
    return page, meta


def test_a_display_formula_closes_with_double_dollars(tmp_path: Path) -> None:
    """D3b: `$$…$` mispaired every formula after it; `$$…$$` must stay balanced."""

    page, _meta = _convert(tmp_path / "out")

    assert page.count("$") % 2 == 0, page[page.find("screening") : page.find("screening") + 300]
    assert "$ where$" not in page, page[:400]
    assert "$, where$" not in page, page[:400]
    # The display formula is actually closed, not just balanced overall.
    assert re.search(r"\$\$.+\$\$", page), page[:400]


def test_a_rowspan_continuation_row_keeps_its_columns(tmp_path: Path) -> None:
    """D3a: the 4-value row belongs in columns 3–6, after the two occupied columns."""

    page, _meta = _convert(tmp_path / "out")

    lines = page.split("\n")
    header = next(line for line in lines if "MXene wt%" in line)
    assert lines[lines.index(header) + 2] == (
        "|   |   | 0.07 | 3.1 ± 0.1 | 71 ± 7 | 36.2 ± 5.2 |"
    ), page[page.find("MXene") : page.find("MXene") + 400]


def test_references_land_in_a_csv_instead_of_the_body(tmp_path: Path) -> None:
    """D1: the truncated bibliography is a greppable CSV; the body keeps none of it."""

    page, meta = _convert(tmp_path / "out")

    assert "## References" not in page, page[-400:]
    csv_path = tmp_path / "out" / "references.csv"
    assert csv_path.is_file()
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["n"] for row in rows] == ["1", "2", "3"], rows
    assert rows[0]["text"].startswith("Synthetic author one"), rows[0]
    assert meta["references"] == 3, meta.get("references")
    assert meta["references_csv"] == str(csv_path), meta.get("references_csv")


def test_the_service_answer_names_the_references_csv(tmp_path: Path) -> None:
    """The tool response carries where the bibliography went and how big it is."""

    from scholar_search.bootstrap import build_service

    result = build_service().page2md(mhtml_path=str(FIXTURE), out_dir=str(tmp_path / "md"))

    assert result["status"] == "ok", result
    assert result["references"] == 3, result
    assert Path(str(result["references_csv"])).is_file(), result
    assert str(result["references_csv"]).endswith("references.csv"), result


def test_an_odd_dollar_count_is_warned_about(tmp_path: Path) -> None:
    """The odd-`$` tripwire: `math_failed: 0` stayed honest while the Markdown broke."""

    source = tmp_path / "page.html"
    source.write_text(
        "<html><body><section id='s1'><h2>1. Costs</h2>"
        "<p>A single literal dollar sign $ stays as prose, never a formula pair.</p>"
        "</section></body></html>",
        encoding="utf-8",
    )
    meta = page2md.convert(source, tmp_path / "out")

    assert any("unbalanced" in str(warning) for warning in meta["warnings"]), meta["warnings"]


def test_input_changed_warning_lands_in_a_warnings_key_that_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """遗留 #15: 想报告"输入在转换期间被替换"，旧代码却在 `meta["warnings"]` 首次赋值前
    append——报告的触发条件本身先抛 KeyError。append 必须发生在赋值之后。"""

    counter = {"n": 0}

    class Alternating:
        def __init__(self, tag: int) -> None:
            self._tag = tag

        def hexdigest(self) -> str:
            return f"fake-{self._tag}"

    def flipping(_: bytes) -> Alternating:
        counter["n"] += 1
        return Alternating(counter["n"])

    monkeypatch.setattr(page2md.hashlib, "sha256", flipping)
    meta = page2md.convert(FIXTURE, tmp_path / "out")

    assert any("输入文件被替换" in str(warning) for warning in meta["warnings"]), meta["warnings"]
