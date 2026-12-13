"""User-facing settings: one file, one schema, fail-soft values.

The GUI, the CLI and the MCP server all read this file, so it lives next to the other
runtime state (`state/settings.json`) rather than inside any client. Two rules keep it
trustworthy:

* **Unknown keys survive.** A newer build may have written a key this one does not know;
  rewriting the file must not delete it.
* **A bad value falls back to the default and says so.** A settings file edited by hand is
  the expected failure mode, and a UI that silently shows a coerced value is worse than
  one that shows the default plus a warning.

`mcp.tools` is the one setting with a real effect: `server.py` registers only those tools
so an unused tool costs no prefix tokens.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .core.config import app_home

SETTINGS_VERSION = 1
ENV_SETTINGS = "SCHOLAR_SEARCH_SETTINGS"

# Must match the decorators in `server.py`; `tests/unit/test_settings.py` compares this
# against `schemas/tools.json` so the two cannot drift.
# 0.19.4 removed `search` / `detail` / `detail_many`; a settings file written by an older
# build still names them, and silently dropping those names would switch every tool off.
TOOL_RENAMES: dict[str, tuple[str, ...]] = {
    "search": ("wos_fetch", "cnki_fetch"),
    "detail": ("cnki_detail",),
    "detail_many": ("cnki_detail",),
}


def _migrated(names: list[str]) -> list[str]:
    """Old tool names → the tools that replaced them, preserving order and removing repeats."""

    out: list[str] = []
    for name in names:
        for mapped in TOOL_RENAMES.get(name, (name,)):
            if mapped not in out:
                out.append(mapped)
    return out


MCP_TOOL_NAMES: tuple[str, ...] = (
    "wos_fetch",
    "cnki_fetch",
    "cnki_detail",
    "records_select",
    "export",
    "page_read",
    "warm_up",
    "navigation_status",
    "snapshot",
    "library",
    "status",
)

# The set the wizard and the docs recommend: the five an agent actually needs.
RECOMMENDED_TOOLS: tuple[str, ...] = (
    "wos_fetch",
    "cnki_fetch",
    "cnki_detail",
    "records_select",
    "page_read",
    "library",
)

FIGURE_MODES: tuple[str, ...] = ("cdp", "mhtml", "off")
MIN_SETTLE_MS = 300
MAX_SETTLE_MS = 3000


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated settings. Every field is already inside its allowed range."""

    mcp_tools: tuple[str, ...] = RECOMMENDED_TOOLS
    figures: str = "cdp"
    cdp_attach: bool = True
    settle_ms: int = 800
    library_root: str = ""
    keep_history: bool = True
    # Search behaviour the tool surface deliberately does not expose (ADR 0037): the
    # caller states the task, the settings decide whether to read the site through an
    # export file or by paging, and how much of it to read per call.
    wos_mode: str = "export"
    fetch_per_batch: int = 500
    capture_pages: int = 4

    def as_dict(self) -> dict[str, Any]:
        return {
            "mcpTools": list(self.mcp_tools),
            "figures": self.figures,
            "cdpAttach": self.cdp_attach,
            "settleMs": self.settle_ms,
            "libraryRoot": self.library_root,
            "keepHistory": self.keep_history,
            "wosMode": self.wos_mode,
            "fetchPerBatch": self.fetch_per_batch,
            "capturePages": self.capture_pages,
        }


DEFAULT = Settings()


def settings_path(home: Path | None = None) -> Path:
    override = os.environ.get(ENV_SETTINGS)
    if override:
        return Path(override).expanduser()
    return (home or app_home()) / "state" / "settings.json"


def _as_bool(value: Any, default: bool, name: str, warnings: list[str]) -> bool:
    if isinstance(value, bool):
        return value
    if value is not None:
        warnings.append(f"{name} 不是布尔值，已回落到 {default}")
    return default


def _as_int(value: Any, default: int, low: int, high: int, name: str, warnings: list[str]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        if value is not None:
            warnings.append(f"{name} 不是整数，已回落到 {default}")
        return default
    if value < low or value > high:
        clamped = max(low, min(high, value))
        warnings.append(f"{name} 超出范围 {low}–{high}，已收窄到 {clamped}")
        return clamped
    return value


def _as_choice(
    value: object, default: str, allowed: set[str], name: str, warnings: list[str]
) -> str:
    """A string setting with a closed set of values; anything else falls back and warns."""

    if value is None:
        return default
    if isinstance(value, str) and value in allowed:
        return value
    warnings.append(f"{name} 必须是 {'/'.join(sorted(allowed))} 之一，已回落到 {default}")
    return default


def _as_range(
    value: object, default: int, span: tuple[int, int], name: str, warnings: list[str]
) -> int:
    """An integer setting held inside `span`; out-of-range values are clamped, not rejected."""

    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        warnings.append(f"{name} 必须是整数，已回落到 {default}")
        return default
    low, high = span
    if value < low or value > high:
        clamped = min(max(value, low), high)
        warnings.append(f"{name} 超出 {low}–{high}，已调整为 {clamped}")
        return clamped
    return value


def parse(payload: Mapping[str, Any]) -> tuple[Settings, list[str]]:
    """Validate a raw settings mapping; never raises."""

    warnings: list[str] = []

    raw_tools = payload.get("mcpTools")
    if raw_tools is None:
        tools = DEFAULT.mcp_tools
    elif isinstance(raw_tools, list) and all(isinstance(name, str) for name in raw_tools):
        known = [name for name in raw_tools if name in MCP_TOOL_NAMES]
        unknown = [name for name in raw_tools if name not in MCP_TOOL_NAMES]
        if unknown:
            warnings.append(f"未知工具已忽略：{', '.join(sorted(unknown))}")
        tools = tuple(dict.fromkeys(known))
        if "page2md" in raw_tools and "library" not in raw_tools:
            # `page2md` 并入了 `page_read`（§12.4），`library` 是新的维护入口。老配置里两者都
            # 不在：既不能把那句 "page2md" 当成未知工具吓人，也不能什么都不做——否则升级后
            # 这个用户永远看不到文献库工具，却没有任何提示。
            tools = tuple(dict.fromkeys([*tools, "library"]))
            warnings.append("page2md 已并入 page_read，已自动启用 library 工具")
    else:
        warnings.append("mcpTools 必须是字符串数组，已回落到推荐集合")
        tools = DEFAULT.mcp_tools

    figures = payload.get("figures", DEFAULT.figures)
    if figures not in FIGURE_MODES:
        warnings.append(f"figures 只能是 {'/'.join(FIGURE_MODES)}，已回落到 {DEFAULT.figures}")
        figures = DEFAULT.figures

    library_root = payload.get("libraryRoot", DEFAULT.library_root)
    if not isinstance(library_root, str):
        warnings.append("libraryRoot 必须是字符串，已回落到默认目录")
        library_root = DEFAULT.library_root
    elif library_root and not Path(library_root).is_dir():
        warnings.append(f"libraryRoot 指向的目录不存在：{library_root}（仍会保存，抓取时会再报错）")

    return (
        Settings(
            mcp_tools=tools,
            figures=str(figures),
            cdp_attach=_as_bool(
                payload.get("cdpAttach"), DEFAULT.cdp_attach, "cdpAttach", warnings
            ),
            settle_ms=_as_int(
                payload.get("settleMs"),
                DEFAULT.settle_ms,
                MIN_SETTLE_MS,
                MAX_SETTLE_MS,
                "settleMs",
                warnings,
            ),
            library_root=library_root,
            keep_history=_as_bool(
                payload.get("keepHistory"), DEFAULT.keep_history, "keepHistory", warnings
            ),
            wos_mode=_as_choice(
                payload.get("wosMode"), DEFAULT.wos_mode, {"export", "capture"}, "wosMode", warnings
            ),
            fetch_per_batch=_as_range(
                payload.get("fetchPerBatch"),
                DEFAULT.fetch_per_batch,
                (100, 500),
                "fetchPerBatch",
                warnings,
            ),
            capture_pages=_as_range(
                payload.get("capturePages"), DEFAULT.capture_pages, (1, 4), "capturePages", warnings
            ),
        ),
        warnings,
    )


@dataclass(frozen=True, slots=True)
class Loaded:
    settings: Settings
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


def load(home: Path | None = None) -> Loaded:
    """Read the file; a missing or broken file means "defaults", not "crash"."""

    path = settings_path(home)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Loaded(settings=DEFAULT, raw={})
    except (OSError, ValueError) as error:
        return Loaded(
            settings=DEFAULT, warnings=[f"设置文件无法读取（{error}），已使用默认值"], raw={}
        )
    if not isinstance(payload, dict):
        return Loaded(settings=DEFAULT, warnings=["设置文件顶层不是对象，已使用默认值"], raw={})
    settings, warnings = parse(payload)
    return Loaded(settings=settings, warnings=warnings, raw=payload)


def save(patch: Mapping[str, Any], home: Path | None = None) -> Loaded:
    """Merge `patch` over what is on disk and write atomically.

    Unknown keys already present stay untouched: this file may belong to a newer build.
    """

    current = load(home)
    merged: dict[str, Any] = dict(current.raw)
    merged.update(patch)
    merged["schemaVersion"] = SETTINGS_VERSION
    settings, warnings = parse(merged)
    # Write what the parser accepted, not what was handed in: a file showing `settleMs:
    # 5000` while the effective value is 3000 makes the next reader re-learn the clamp.
    merged.update(settings.as_dict())
    path = settings_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return Loaded(settings=settings, warnings=warnings, raw=merged)


def enabled_tool_names(home: Path | None = None) -> frozenset[str] | None:
    """The whitelist to register, or None when the file is absent (register everything).

    `None` rather than "all names" is deliberate: an older install without the file keeps
    behaving exactly like 0.17.11, which is what makes this change backward compatible.

    The list is read **verbatim** rather than through `parse`: a name this build does not
    know simply never matches a registered tool, so a settings file written by a newer
    build must not have its entries dropped on the way to the registry.
    """

    path = settings_path(home)
    if not path.exists():
        return None
    raw = load(home).raw.get("mcpTools")
    if not isinstance(raw, list) or not all(isinstance(name, str) for name in raw):
        return None
    names = frozenset(raw)
    if "page2md" in names and "library" not in names:
        # 这是一个**旧版**写的文件：它列的 `page2md` 已经并入 `page_read`，而 `library` 那时还
        # 不存在。不补这一行的话，升级后这个用户永远看不到文献库工具，也没有任何地方会告诉他
        # （`parse()` 里的告警只在设置页读得到）。只补这一个、只在这个条件下补。
        names = names | {"library"}
    return names
