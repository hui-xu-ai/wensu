"""Compose the service graph for a running server."""

from __future__ import annotations

import json
from pathlib import Path

from . import __version__
from .adapters.bridge import BridgeAdapter
from .adapters.bridge.host import PROTOCOL_VERSION
from .core.audit import AuditLog
from .core.cache import Cache
from .core.config import (
    adopt_legacy_state,
    app_home,
    browser_state_dir,
    browser_state_paths,
    host_runtime_dir,
)
from .core.contracts import BrowserAdapter
from .core.errors import LockUnavailable, ScholarSearchError
from .core.lease import LeaseStore
from .core.locking import interprocess_lock
from .core.planner import Planner
from .core.policy import PolicyEngine
from .core.registry import ChannelRegistry
from .core.risk import RiskGuard
from .core.service import BridgeWatch, ScholarService

# What one action costs, in quota units. One unit = one action whose verb is in
# `NETWORK_VERBS` (see `core/planner.py`), so these numbers are plan properties, not
# opinions — `tests/unit/test_action_cost_matches_plans.py` derives each one from the
# plan and fails when they disagree. They did disagree: this table quoted 4 for a Web
# of Science search while the BibTeX export path billed 8.
ACTION_COST: dict[str, object] = {
    "search": {"cnki": 3, "webofscience": 8},
    "site_sort": {"cnki": 5, "webofscience": 10},
    # Web of Science pages only on the capture path: the export path reads one range per
    # call and refuses `page`, so quoting a number there would price something it rejects
    # (ADR 0037). The two paths therefore get two entries.
    "page_turn": {"cnki": 4, "webofscience": None},
    "page_turn_capture": {"webofscience": 6},
    "local_sort": 0,
    # Saving the tab the user already has open sends the site nothing (ADR 0018).
    "snapshot": 0,
    # page_read: one navigation (`goto` costs a unit, the capture itself is free). A build that
    # opens the publisher's home page first costs two; the answer's `quota_charged` is measured.
    "page_read": 1,
    "detail_cached": 0,
    "detail_live": {"cnki": 1},
}


def _last_host_activity() -> str | None:
    """The timestamp of the last line in host.log, or None.

    Tells "the browser was never running" apart from "it is running but the
    extension dropped". The two need different instructions, and the fixed
    remediation text gave the same one for both.
    """

    log = host_runtime_dir() / "logs" / "host.log"
    try:
        # Read the tail, not the whole file: this log grows for as long as the tool
        # is installed, and one line is all that is needed.
        with log.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 4096))
            tail = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if len(line) >= 19 and line[4] == "-" and line[13] == ":":
            return line[:19]
    return None


def _bridge_remediation(last_seen: str | None) -> dict[str, object]:
    """What to do, as data rather than prose.

    The previous version returned a sentence, and the sentence was the same for two
    different situations. That was the bug: a caller that is told "click the
    extension icon" when no browser is running has been sent to do something
    impossible, and it has no way to notice.

    The diagnosis now comes from whether the profile is actually in use, and the
    answer names a command.
    """

    from .core import browser as browser_cfg

    recorded = browser_cfg.load()
    if recorded is None:
        return {
            "diagnosis": "no browser profile recorded",
            "next_action": "setup",
            "command": "wensu setup --browser edge",
            "human_step_required": True,
        }

    running = browser_cfg.profile_is_running(recorded)
    if running is None:
        # Cannot tell whether the profile is in use — the lock exists but could not be
        # probed. Guessing here is what produced the wrong advice twice: "click the
        # icon" when no window existed, and "start the browser" when one did. Say the
        # answer is unknown and give the command that is safe either way.
        return {
            "diagnosis": "cannot tell whether the wensu profile browser is running",
            "next_action": "browser_start",
            "command": "wensu browser start",
            "profile_dir": recorded.profile_dir,
            "human_step_required": False,
            "note": "`browser start` is safe when a window is already open: it hands "
            "the request over and reports that, rather than failing.",
        }
    if running is False:
        return {
            "diagnosis": "the wensu profile browser is not running",
            "next_action": "browser_start",
            "command": "wensu browser start",
            "profile_dir": recorded.profile_dir,
            "human_step_required": False,
        }
    return {
        "diagnosis": "a browser is using the profile, but the extension is not connected",
        "next_action": "reload_extension",
        "command": None,
        "profile_dir": recorded.profile_dir,
        "last_seen": last_seen,
        "human_step_required": True,
    }


def _bridge_profile_running() -> bool | None:
    """Whether the recorded profile's browser is up, for the kernel's wake gate (ADR 0042).

    `None` — no profile recorded, or the lock cannot be probed — must not turn
    into a wait: the grace window is only for a browser proven to be running.
    """

    from .core import browser as browser_cfg

    recorded = browser_cfg.load()
    if recorded is None:
        return None
    return browser_cfg.profile_is_running(recorded)


def _extension_version(extension_dir: Path | str) -> str | None:
    """The `version` in the manifest the browser actually loads, or None.

    The browser loads a *copy* of the extension, made by `wensu setup`; installing a
    new wheel does not touch it. So "which build is running" has two answers — the
    package's and this copy's — and until now only the package's was reported, which
    is why a copy three versions behind went unnoticed.
    """

    try:
        manifest = json.loads((Path(extension_dir) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = manifest.get("version")
    return version if isinstance(version, str) else None


def _browser_summary() -> dict[str, object] | None:
    """The recorded browser profile, if setup has run.

    Reported so "the extension is not connected" has an answer better than "find the
    right window yourself" — and so nothing is tempted to guess by inspecting
    processes.
    """

    from .core import browser as browser_cfg

    recorded = browser_cfg.load()
    if recorded is None:
        return None
    extension_version = _extension_version(recorded.extension_dir)
    return {
        "browser": recorded.browser,
        "profile_dir": recorded.profile_dir,
        "profile_exists": Path(recorded.profile_dir).is_dir(),
        "extension_dir": recorded.extension_dir,
        "extension_id": recorded.extension_id,
        # Two answers to "which version am I running": the package's `version` above,
        # and this copy's. `extension_version_mismatch: null` means the manifest could
        # not be read — say "unknown" rather than claiming the copy is current.
        "extension_version": extension_version,
        "extension_version_mismatch": (
            None if extension_version is None else extension_version != __version__
        ),
        # What is *running*, asked of the host rather than read off the disk: a worker that was
        # never reloaded keeps serving the old code while its manifest says the new version.
        "bridge_build": _bridge_build(),
        "start_with": "wensu browser start",
    }


def _bridge_build() -> dict[str, object] | None:
    """The running host/worker build, or None when no host answers.

    Deliberately best-effort: `status` is also how a person finds out that nothing is running, so
    an unreachable host must not turn the whole call into an error.
    """

    try:
        from .adapters.bridge import BridgeAdapter

        build = BridgeAdapter().info()
    except (OSError, ValueError, RuntimeError):
        return None
    return build or None


def _browser_busy(endpoint: Path, bridge_up: bool) -> bool:
    """Is a read inside the browser right now?

    A read runs its whole plan inside one call, so a caller that just got a timeout has no other
    way to know whether the previous plan finished (P5 acceptance 2026-11-26). The lock already
    knows: if it cannot be taken without waiting, something is holding the browser.
    """

    if not bridge_up:
        return False
    return lock_state() == "held"


def _last_job() -> dict[str, object] | None:
    """How the previous read ended, at the one path the service writes it to (F41-03)."""

    path = app_home() / "state" / "last-job.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _lease_summary() -> dict[str, object]:
    """What the shared lease record says, for `status` (observe only — nothing is enforced yet).

    Deliberately separate from `browser_busy`: that one answers "is the file lock taken", this one
    answers "does the record say an operation is still unaccounted for". Mixing them is how a
    caller concludes the browser is free while an old navigation may still land.
    """

    try:
        lease = LeaseStore().read()
    except (OSError, ValueError):
        # Observe mode does not block admission, and this field says what admission actually does.
        # Using it to mean "the record is unreadable, be careful" made one field carry two
        # meanings — the mistake the retest called out (F46-04).
        return {
            "state": "unknown",
            "readable": False,
            "error": "lease_state_unreadable",
            "admission_blocked": False,
        }
    unresolved = [operation.operation_id for operation in lease.unresolved()]
    return {
        "state": lease.state,
        "readable": True,
        "fence": lease.fence,
        "job_id": lease.job_id or None,
        "owner_finished": lease.owner_finished,
        "operations": len(lease.operations),
        "unresolved": unresolved,
        # Observe mode: nothing refuses admission on this yet (enforce is P2).
        "admission_blocked": False,
    }


def lock_state(lock: Path | None = None) -> str:
    """`free`, `held` or `denied` — three answers, because two of them need different reactions.

    Reporting a denied open as "held" tells a caller to wait for a lock that will never free; that
    is what `browser_busy: true` did for a whole session on a machine whose interpreter was not
    allowed to write the state directory (found while installing 0.14.56).
    """

    path = lock or browser_state_dir() / "browser.lock"
    try:
        with interprocess_lock(path, timeout_s=0.0):
            return "free"
    except LockUnavailable:
        return "denied"
    except (ScholarSearchError, OSError):
        return "held"


def browser_lock_held() -> bool:
    """Is the browser lock taken right now? The raw fact behind `browser_busy`."""

    return lock_state() == "held"


def build_service() -> ScholarService:
    registry = ChannelRegistry()
    # Quota, cooldown and the browser lock describe what this machine did to the site, so they
    # live with the browser rather than with the home that happened to issue the call: a second
    # home pointed at the same browser used to restart the day's allowance and ignore a cooldown
    # (ADR 0029). Documents, caches and the audit log stay per-home.
    quota_path, cooldown_path, _lock_path = browser_state_paths()
    legacy = app_home() / "state"
    adopt_legacy_state(legacy / "quota.json", quota_path)
    adopt_legacy_state(legacy / "cooldown.json", cooldown_path)
    policy = PolicyEngine(state_path=quota_path)
    risk = RiskGuard(state_path=cooldown_path)
    audit = AuditLog()
    cache = Cache()
    endpoint = host_runtime_dir() / "bridge.json"

    def adapter_factory() -> BridgeAdapter:
        # Let the adapter discover a live host; the legacy file can be stale
        # while several browser reconnects are in flight.
        return BridgeAdapter()

    def planner_factory(adapter: BrowserAdapter) -> Planner:
        return Planner(adapter=adapter, policy=policy, risk=risk, audit=audit)

    def status(brief: bool = False) -> dict[str, object]:
        until = risk.cooldown_until()
        # Probed once: the answer is used for both fields, and a probe opens a socket.
        bridge_up = BridgeAdapter.probe()
        last_seen = _last_host_activity()

        # `brief` exists because a health check cost about 500 tokens, more than a
        # search. The three static blocks below are constants; a caller checking
        # whether it can proceed does not need them on every poll.
        # One read of the recorded browser config, used by both shapes. Which copy of the
        # extension the browser loads — and whether it matches this build — is the field
        # that answers "is the thing I updated the thing that is running", and the caller
        # that needs it most polls `brief` (2026-11-24: a machine ran 0.13.2 while the
        # market plugin and the extension were 0.14.2, and `brief` said nothing).
        browser = _browser_summary()
        # One read each: the lock probe answers "is a plan running", the file answers "how did the
        # last one end". Both are cheap and neither issues a browser action.
        busy = _browser_busy(endpoint, bridge_up)
        last_job = _last_job()
        lease = _lease_summary()
        lock_held = browser_lock_held()

        if brief:
            return {
                "version": __version__,
                "bridge_ready": bridge_up,
                "bridge_last_seen": last_seen,
                # Enough to act on without pulling the full payload: the report
                # needed `remediation` and `start_with` and had to spend 500 tokens
                # on three static blocks to get them.
                "bridge_next_action": None if bridge_up else _bridge_remediation(last_seen),
                "quota_remaining": policy.remaining_today,
                "cooldown_until": until.isoformat() if until else None,
                "extension_version": (browser or {}).get("extension_version"),
                "extension_version_mismatch": (browser or {}).get("extension_version_mismatch"),
                # Is a read inside the browser right now? A caller that got a timeout has no
                # other way to know whether the previous plan finished (P5 acceptance 2026-11-26).
                "browser_busy": busy,
                "last_job": last_job,
                # What the shared record knows. `browser_busy` is the lock; this is the lease —
                # they can disagree, and when they do the lease is the more cautious answer.
                "browser_lock_held": lock_held,
                "browser_lock": lock_state(),
                "browser_lease": lease,
            }

        return {
            # Which build is answering, and which bridge protocol it speaks. Without
            # these, a caller cannot tell "the tool is missing" from "an old build is
            # answering" — and the two need very different fixes.
            "version": __version__,
            "bridge_protocol": PROTOCOL_VERSION,
            "channels": [spec.name for spec in registry.discover()],
            # What each channel can actually fill, per endpoint. Without this a
            # caller asks for `include_abstract` on CNKI, gets nulls from the list
            # row, and concludes CNKI has no abstracts — while its detail page holds
            # the complete one. The two endpoints are declared separately.
            "channel_capabilities": {
                spec.name: dict(spec.manifest.field_support) for spec in registry.discover()
            },
            "detail_capabilities": {
                spec.name: dict(spec.manifest.detail_field_support) for spec in registry.discover()
            },
            "cooldown_until": until.isoformat() if until else None,
            # None when the quota file cannot be read. Reporting the full limit there
            # made status contradict search, which refuses to run in the same state.
            "quota_remaining": policy.remaining_today,
            "quota_state_error": policy.state_error,
            "quota_state_path": str(policy.state_path),
            # Rough price of one search per channel, so a caller can budget without
            # discovering the cost by spending it.
            "action_cost": ACTION_COST,
            "bridge_endpoint": str(endpoint),
            "bridge_ready": bridge_up,
            # A read runs a whole plan inside one call, so "is the previous one still running" is
            # not otherwise observable. The lock answers it; `last_job` says how the previous one
            # ended (P5 acceptance 2026-11-26).
            "browser_busy": busy,
            "browser_lock_held": lock_held,
            # `free` / `held` / `denied`: the third is a permission problem, not "wait a moment".
            "browser_lock": lock_state(),
            "browser_lease": lease,
            "last_job": last_job,
            # `bridge_ready: false` on its own told a caller nothing about *why*,
            # so an agent had to go read host.log and guess — and one guessed by
            # killing the user's browser. State the diagnosis and the only allowed
            # reaction here, where the caller is already looking.
            "bridge": {
                "ready": bridge_up,
                "endpoint": str(endpoint),
                "log_path": str(host_runtime_dir() / "logs" / "host.log"),
                "last_seen": last_seen,
                "remediation": None if bridge_up else _bridge_remediation(last_seen),
            },
            # Which browser profile wensu owns, so "the extension is not connected"
            # has an actionable answer other than "figure out which window it is in".
            # None until `wensu setup --browser` has run.
            "browser_profile": browser,
        }

    return ScholarService(
        registry=registry,
        adapter_factory=adapter_factory,
        planner_factory=planner_factory,
        policy=policy,
        cache=cache,
        status_provider=status,
        risk=risk,
        # ADR 0042: the pre-plan wake gate. The readers live here (the host log's
        # tail, the profile's browser lock) and are injected so the kernel stays
        # testable; `None` would simply leave the gate off.
        bridge_watch=BridgeWatch(
            last_seen=_last_host_activity,
            profile_running=_bridge_profile_running,
            remediation=_bridge_remediation,
        ),
        # Resource split made explicit (F41-01): the quota file is machine-scoped since ADR 0029,
        # but this home's page cache, captures and last-job marker are not.
        home_dir=app_home(),
    )
