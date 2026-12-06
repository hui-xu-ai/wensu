"""ADR 0042: the kernel's pre-plan bridge wake gate.

The gate is a pure function over an injected watch (clock, log reader, profile
probe), so each branch is tested without a browser, a host log, or real time.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scholar_search.adapters.fixture import FixtureAdapter
from scholar_search.core.audit import AuditLog
from scholar_search.core.cache import Cache
from scholar_search.core.contracts import SearchQuery
from scholar_search.core.errors import BridgeError
from scholar_search.core.planner import Planner
from scholar_search.core.policy import PolicyEngine
from scholar_search.core.risk import RiskGuard
from scholar_search.core.service import BridgeWatch, ScholarService, _await_bridge_handshake
from support import FakeChannel, StubRegistry, make_manifest

# A stamp four hours old: every branch that reads it agrees this is stale.
STALE = "2026-12-06 08:00:00"


def _remediation(last_seen: str | None) -> dict[str, object]:
    """The shape `bootstrap._bridge_remediation` produces for a running profile."""

    return {
        "diagnosis": "a browser is using the profile, but the extension is not connected",
        "next_action": "reload_extension",
        "command": None,
        "last_seen": last_seen,
        "human_step_required": True,
    }


class Wall:
    """A fake wall clock: time moves only when the gate sleeps."""

    def __init__(self, start: datetime) -> None:
        self.moment = start
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self.moment

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.moment += timedelta(seconds=seconds)


def _watch(stamps: list[str | None], *, running: bool | None = True, wall: Wall) -> BridgeWatch:
    """A watch whose `last_seen` yields `stamps[0]`, then keeps returning the last one."""

    reads = list(stamps)

    def last_seen() -> str | None:
        if len(reads) > 1:
            return reads.pop(0)
        return reads[0] if reads else None

    return BridgeWatch(
        last_seen=last_seen,
        profile_running=lambda: running,
        remediation=_remediation,
        now=wall.now,
        sleep=wall.sleep,
    )


def test_fresh_stamp_passes_without_waiting() -> None:
    """Fresh (≤ 4 min): straight through, not one sleep."""

    wall = Wall(datetime(2026, 12, 6, 12, 0, 0))
    watch = _watch(["2026-12-06 11:59:30"], wall=wall)

    assert _await_bridge_handshake(watch) is None
    assert wall.slept == []


def test_stale_stamp_with_profile_down_does_not_wait() -> None:
    """Profile not running: no window — the existing fast-fail answers, un delayed."""

    wall = Wall(datetime(2026, 12, 6, 12, 0, 0))
    watch = _watch([STALE], running=False, wall=wall)

    assert _await_bridge_handshake(watch) is None
    assert wall.slept == []


def test_heartbeat_inside_window_releases_the_plan() -> None:
    """Stale, profile running: poll until a heartbeat lands, then proceed."""

    wall = Wall(datetime(2026, 12, 6, 12, 0, 0))
    watch = _watch([STALE, "2026-12-06 12:00:07"], wall=wall)

    assert _await_bridge_handshake(watch) is None
    assert wall.slept, "the gate must have polled inside the window"
    assert wall.moment <= datetime(2026, 12, 6, 12, 0, 0) + timedelta(seconds=70)


def test_window_expiry_refuses_with_remediation() -> None:
    """Stale, profile running, no heartbeat: refuse, with the click-the-icon payload."""

    wall = Wall(datetime(2026, 12, 6, 12, 0, 0))
    watch = _watch([STALE], wall=wall)

    refusal = _await_bridge_handshake(watch)
    assert refusal is not None
    assert refusal["human_step_required"] is True
    assert refusal["next_action"] == "reload_extension"
    assert refusal["last_seen"] == STALE
    assert refusal["waited_s"] == 70.0
    assert wall.slept and sum(wall.slept) <= 70.0


def test_never_logged_stamp_is_stale_for_a_running_profile() -> None:
    """No host.log at all: a running browser gets the same window, not a free pass."""

    wall = Wall(datetime(2026, 12, 6, 12, 0, 0))
    watch = _watch([None], wall=wall)

    refusal = _await_bridge_handshake(watch)
    assert refusal is not None
    assert refusal["waited_s"] == 70.0


def _service(
    tmp_path: Path, watch: BridgeWatch, scripts: list[list[dict[str, Any]]]
) -> ScholarService:
    policy = PolicyEngine(state_path=tmp_path / "quota.json")
    risk = RiskGuard(state_path=tmp_path / "cooldown.json")
    audit = AuditLog(path=tmp_path / "audit.jsonl")

    def factory() -> FixtureAdapter:
        return FixtureAdapter(scripts.pop(0))

    return ScholarService(
        registry=StubRegistry(FakeChannel(manifest=make_manifest())),  # type: ignore[arg-type]
        adapter_factory=factory,
        planner_factory=lambda adapter: Planner(adapter, policy, risk, audit),
        policy=policy,
        cache=Cache(path=tmp_path / "cache.sqlite3"),
        bridge_probe=lambda: True,
        bridge_watch=watch,
    )


def test_transaction_refuses_before_the_plan_runs(tmp_path: Path) -> None:
    """The gate sits in the transaction, before the host is pinned or any action is sent."""

    wall = Wall(datetime(2026, 12, 6, 12, 0, 0))
    watch = _watch([STALE], wall=wall)
    scripts: list[list[dict[str, Any]]] = []
    service = _service(tmp_path, watch, scripts)

    with pytest.raises(BridgeError) as raised:
        service.search(SearchQuery(text="x", channel="fake"))

    diagnostics = getattr(raised.value, "diagnostics", None)
    assert isinstance(diagnostics, dict)
    assert diagnostics["human_step_required"] is True
    assert diagnostics["waited_s"] == 70.0
    assert scripts == [], "refusal must happen before the adapter is ever asked for a plan"
