"""抓取批次与本地筛选（ADR 0037 第一批）。

抓取只负责"把网页结果尽量拿全"，筛选只负责"在已抓回的记录里挑"——两件事分开，本地筛选
可以反复执行而不花额度。批次落盘成 `state/batches/<id>.json`，带 `meta` 说明这批是怎么来的
（渠道、模式、站点命中数、影响因子来源、摘要条数），避免以后又把"本地排过的 50 条"当成
"整体排序结果"。
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import app_home

SCHEMA_VERSION = 1
BATCH_DIR = Path("state") / "batches"


def _dir(home: Path | None = None) -> Path:
    return (home or app_home()) / BATCH_DIR


def save(
    records: list[dict[str, Any]], meta: dict[str, Any], home: Path | None = None
) -> dict[str, Any]:
    """把一批记录落盘，返回 `{batch, path, records, meta}` 摘要。"""

    directory = _dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    batch = f"b_{datetime.now(timezone.utc):%Y%m%d%H%M%S}_{secrets.token_hex(3)}"
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "batch": batch,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "meta": meta,
        "records": records,
    }
    path = directory / f"{batch}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {"batch": batch, "path": str(path), "count": len(records)}


def latest(home: Path | None = None) -> Path | None:
    directory = _dir(home)
    if not directory.is_dir():
        return None
    candidates = sorted(directory.glob("b_*.json"))
    return candidates[-1] if candidates else None


# How many batches the inventory reports. `wensu ui` is a settings page, not an archive
# browser; the newest ones are the ones `records_select(batch="latest")` can even reach
# meaningfully, and parsing every file would put 20+ MB of records through the page load.
INVENTORY_LIMIT = 50


def inventory(home: Path | None = None) -> list[dict[str, Any]]:
    """Every stored batch as a one-line summary, newest first (acceptance gap G3b).

    The local library listed `pages/<slug>/` only, so a batch that a caller had paid quota
    for was invisible in the UI even though `records_select` reads it (2026-12-06). A batch
    whose file cannot be parsed is still listed, with its error — "it vanished" is worse
    than "it is broken".
    """

    directory = _dir(home)
    if not directory.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in sorted(directory.glob("b_*.json"), reverse=True)[:INVENTORY_LIMIT]:
        entry: dict[str, Any] = {"batch": path.stem, "path": str(path)}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            entry["error"] = f"{error.__class__.__name__}: {error}"
            found.append(entry)
            continue
        if not isinstance(payload, dict):
            entry["error"] = "payload is not an object"
            found.append(entry)
            continue
        meta = payload.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        records = payload.get("records")
        entry.update(
            {
                "batch": str(payload.get("batch") or path.stem),
                "created_at": payload.get("created_at"),
                "channel": meta.get("channel"),
                "mode": meta.get("mode"),
                "query": meta.get("query"),
                "records": len(records) if isinstance(records, list) else None,
                "total": meta.get("total"),
                "bytes": path.stat().st_size,
            }
        )
        found.append(entry)
    return found


def load(batch: str | None = None, home: Path | None = None) -> tuple[str, dict[str, Any]]:
    """按 id 或 `latest` 读出批次；找不到时抛出带路径的错误，而不是返回空列表。"""

    directory = _dir(home)
    if batch in (None, "", "latest"):
        path = latest(home)
        if path is None:
            raise FileNotFoundError(f"还没有抓取批次：{directory}")
    else:
        path = directory / f"{batch}.json"
        if not path.is_file():
            raise FileNotFoundError(f"找不到批次 {batch}：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(
            f"批次 {path.name} 的 schemaVersion={data.get('schemaVersion')}"
            f"，本版本只认 {SCHEMA_VERSION}"
        )
    return str(data.get("batch") or path.stem), data


def select(
    records: list[dict[str, Any]],
    *,
    year_from: int | None = None,
    year_to: int | None = None,
    min_impact_factor: float | None = None,
    min_citations: int | None = None,
    journal: str | None = None,
    sort: str = "none",
    limit: int = 20,
    fields: list[str] | None = None,
    include_abstract: bool = False,
    channel: str | None = None,
) -> dict[str, Any]:
    """在批次内筛选、排序、截断；缺字段的记录被排除并计数，不静默丢弃。

    适用性是渠道属性而非数据属性：cnki 记录永远没有影响因子字段，对它用
    min_impact_factor 属"不适用"——报 `filter_not_applicable` 且不排除任何记录；
    webofscience 批里全 null 的影响因子仍是"缺数据"，skipped 排除语义不变
    （2026-12-06 验收 R6）。
    """

    skipped: dict[str, int] = {}
    not_applicable: list[str] = []
    impact_filter = min_impact_factor
    if impact_filter is not None and channel == "cnki":
        not_applicable.append("min_impact_factor")
        impact_filter = None

    def keep(record: dict[str, Any]) -> bool:
        if year_from is not None or year_to is not None:
            year = record.get("year")
            if year is None:
                skipped["year"] = skipped.get("year", 0) + 1
                return False
            if year_from is not None and int(year) < year_from:
                return False
            if year_to is not None and int(year) > year_to:
                return False
        if impact_filter is not None:
            value = record.get("impact_factor")
            if value is None:
                skipped["impact_factor"] = skipped.get("impact_factor", 0) + 1
                return False
            if float(value) < impact_filter:
                return False
        if min_citations is not None:
            value = record.get("citations")
            if value is None:
                skipped["citations"] = skipped.get("citations", 0) + 1
                return False
            if int(value) < min_citations:
                return False
        if journal is not None:
            value = str(record.get("source") or "")
            if not value:
                skipped["source"] = skipped.get("source", 0) + 1
                return False
            if journal.casefold() not in value.casefold():
                return False
        return True

    matched = [record for record in records if keep(record)]
    if sort == "citations":
        matched.sort(key=lambda item: int(item.get("citations") or -1), reverse=True)
    elif sort == "year":
        matched.sort(key=lambda item: int(item.get("year") or 0), reverse=True)
    elif sort == "impact":
        matched.sort(key=lambda item: float(item.get("impact_factor") or -1.0), reverse=True)

    kept = matched[: max(1, limit)]
    if not include_abstract:
        kept = [{key: value for key, value in item.items() if key != "abstract"} for item in kept]
    if fields:
        wanted = set(fields) | {"url"}
        kept = [{key: value for key, value in item.items() if key in wanted} for item in kept]
    return {
        "matched": len(matched),
        "returned": len(kept),
        "records": kept,
        "skipped_missing_field": skipped,
        "filter_not_applicable": not_applicable,
        "sorted_within": {"records": len(records)},
    }
