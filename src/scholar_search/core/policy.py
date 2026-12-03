"""Policy enforcement: verb/domain allowlists, rate limiting, daily quota.

Every limit here is a floor or ceiling from :mod:`scholar_search.core.config`.
Channels may tighten behaviour, never loosen it.

The quota file is the single source of truth. A network slot is *reserved*
inside one atomic critical section (interval check + increment + persist), so
two processes cannot both spend the last remaining request.
"""

from __future__ import annotations

import json
import math
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .config import HARD, HardLimits, app_home
from .contracts import VERBS, Action, ChannelManifest, Plan
from .errors import PolicyError
from .locking import interprocess_lock
from .params import validate_params

NETWORK_VERBS: frozenset[str] = frozenset({"goto", "click", "select", "type"})
# `snapshot` is a read: it touches the tab the user already has open and asks the
# site for nothing, so it belongs here rather than with the network verbs.
READ_VERBS: frozenset[str] = frozenset(
    {
        "wait_for",
        "read_html",
        "read_text",
        "scroll",
        "sleep",
        "snapshot",
        # Watches the tab's title until a person clears the gate (ADR 0027). No request is
        # issued, so it costs nothing; the plan still stops if the title never clears.
        "await_gate_clear",
    }
)


@dataclass(slots=True)
class QuotaState:
    day: str
    used: int = 0
    last: float | None = None


def _default_jitter() -> float:
    """Human-like spacing above the hard floor; never below it."""

    delay = random.uniform(0, 1_200)
    if random.random() < 0.1:
        delay += random.uniform(2_000, 4_000)
    return delay


class PolicyEngine:
    """Validates plans and meters their execution."""

    def __init__(
        self,
        limits: HardLimits = HARD,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] | None = None,
        state_path: Path | None = None,
    ) -> None:
        self._limits = limits
        self._clock = clock
        self._sleep = sleeper
        self._jitter = jitter or _default_jitter
        self._state_path = state_path or (app_home() / "state" / "quota.json")
        self._lock_path = self._state_path.with_suffix(".lock")
        self._fallback = QuotaState(day=self._today())
        self._degraded = False
        self._state_error: str | None = None

    # -- quota ---------------------------------------------------------

    def _today(self) -> str:
        return date.today().isoformat()

    @property
    def state_path(self) -> Path:
        return self._state_path

    @property
    def state_dir(self) -> Path:
        return self._state_path.parent

    def _read(self) -> QuotaState:
        try:
            # `utf-8-sig` strips a leading BOM. The file is written without one, but
            # an editor, a PowerShell `Set-Content -Encoding utf8` on 5.1, or a hand
            # edit will add it, and plain utf-8 then leaves \ufeff in the text so
            # json.loads fails on a file that looks perfectly fine. Reading leniently
            # is better than telling the user their quota state is corrupt.
            text = self._state_path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            self._state_error = None
            return QuotaState(day=self._today())
        except OSError:
            self._state_error = "unreadable"
            return self._fallback

        try:
            raw = json.loads(text)
            used = raw["used"]
            day = str(raw["day"])
            last = float(raw["last"]) if raw.get("last") is not None else None
            # A state file is untrusted input. `int(-20)` was accepted, so `status` reported
            # more quota than the limit and the next call ran on a negative count (audit
            # 2026-11-26, F11). Only a whole, non-negative count and a real date are readable;
            # everything else is "corrupt", never "fresh quota".
            if isinstance(used, bool) or not isinstance(used, int) or used < 0:
                raise ValueError(f"unusable used count: {used!r}")
            if last is not None and (not math.isfinite(last) or last > time.time() + 300.0):
                raise ValueError(f"unusable timestamp: {last!r}")
            date.fromisoformat(day)
            state = QuotaState(day=day, used=used, last=last)
        except (ValueError, KeyError, TypeError):
            # An existing but broken file must not be read as "zero used".
            self._state_error = "corrupt"
            return self._fallback
        self._state_error = None
        if state.day != self._today():
            return QuotaState(day=self._today())
        return state

    def _ledger_path(self, day: str) -> Path:
        """One file per day, so the trail is bounded by the daily cap rather than by time."""

        return self._state_path.with_name(f"quota-ledger-{day}.jsonl")

    def _note(
        self, state: QuotaState, *, op: str, amount: int, channel: str = "", verb: str = ""
    ) -> None:
        """Append one line for this debit. Best effort — the counter is the authority.

        The acceptance run of 2026-11-25 could not reconcile the day's total against the
        `quota_charged` values it had collected, and nothing on disk named the call that made the
        difference: the state file holds one number per day, and the audit trail records actions,
        several of which belong to one call. This is that missing trail.

        It carries the channel, the verb and the amounts — never the query, the URL or anything
        read from a page, which is the same line the privacy rules draw for the audit log.
        """

        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "day": state.day,
            "op": op,
            "amount": amount,
            "used": state.used,
            "channel": channel,
            "verb": verb,
        }
        try:
            path = self._ledger_path(state.day)
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            # A ledger that cannot be written must never stop a charge: the file is a
            # convenience for reconciliation, and refusing traffic over it would take the tool
            # down for a cosmetic reason.
            pass

    def _write(self, state: QuotaState) -> bool:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps({"day": state.day, "used": state.used, "last": state.last}),
                encoding="utf-8",
            )
        except OSError:
            # Unknown counters are unsafe: stop after the reservation that
            # could not be persisted, instead of trusting the stale file.
            self._degraded = True
            self._fallback = state
            return False
        self._fallback = state
        return True

    @property
    def used_today(self) -> int:
        if self._degraded:
            return self._fallback.used
        return self._read().used

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def state_error(self) -> str | None:
        """Why the quota file could not be used, or None when it is fine."""

        self._read()
        return self._state_error

    @property
    def remaining_today(self) -> int | None:
        """How many requests are left, or None when that cannot be known.

        Returning None rather than the full limit is the point: `search` refuses to
        run while the state is unreadable, so reporting 300 here made `status` and
        `search` contradict each other — one said "full quota", the other said
        "corrupt".
        """

        if self._degraded:
            return max(0, self._limits.daily_request_limit - self._fallback.used)
        state = self._read()
        if self._state_error is not None:
            return None
        return max(0, self._limits.daily_request_limit - state.used)

    # -- validation ----------------------------------------------------

    def validate_plan(self, plan: Plan, manifest: ChannelManifest) -> None:
        actions = plan.actions
        if not actions:
            raise PolicyError("plan is empty", rule="plan.empty")
        if len(actions) > self._limits.max_actions_per_plan:
            raise PolicyError(
                f"plan has {len(actions)} actions, limit is {self._limits.max_actions_per_plan}",
                rule="plan.size",
            )

        total_ms = sum(action.timeout_ms for action in actions)
        if total_ms > self._limits.max_plan_seconds * 1000:
            raise PolicyError(
                f"plan budget {total_ms}ms exceeds {self._limits.max_plan_seconds}s",
                rule="plan.duration",
            )

        for action in actions:
            self._validate_action(action, manifest)

    def _validate_action(self, action: Action, manifest: ChannelManifest) -> None:
        if action.verb not in VERBS:
            raise PolicyError(f"unknown verb {action.verb!r}", rule="verb.unknown")
        if action.verb not in manifest.verbs:
            raise PolicyError(
                f"channel {manifest.channel!r} does not allow {action.verb!r}",
                rule="verb.not_allowed",
            )
        ceiling = (
            HARD.max_download_ms
            if action.verb == "click" and action.params.get("expect_download")
            else HARD.max_gate_wait_ms
            if action.verb == "await_gate_clear"
            else HARD.max_action_ms
        )
        if action.timeout_ms < 0 or action.timeout_ms > ceiling:
            raise PolicyError(
                f"timeout {action.timeout_ms}ms is outside 0..{ceiling}",
                rule="action.timeout",
            )

        error = validate_params(action.verb, action.params)
        if error is not None:
            raise PolicyError(f"invalid parameters for {action.verb}: {error}", rule=error)

        if action.verb == "goto":
            if action.params.get("reload") is True:
                # A reload re-navigates to wherever the tab already sits, so the
                # kernel has no URL to check. The host validates the live URL
                # against the same allowlist before it reloads.
                return
            self.check_url(str(action.params["url"]), manifest.domains)

    def check_url(self, url: str, domains: Iterable[str]) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise PolicyError("only https URLs are allowed", rule="url.scheme")
        host = (parsed.hostname or "").casefold()
        allowed = {d.casefold() for d in domains}
        if not any(host == d or host.endswith("." + d) for d in allowed):
            raise PolicyError(f"host {host!r} is not allowed", rule="url.domain")

    # -- metering ------------------------------------------------------

    def refund(self, count: int = 1) -> bool:
        """Give back reservations for actions that never reached the site.

        A reservation is taken before the action runs, because that is the only way
        to refuse an action that would exceed the limit. When the action then fails
        without sending anything — the bridge died between the probe and the call —
        the reservation was for a request that never happened, and the caller should
        not pay for it.

        Deliberately narrow: the caller decides when nothing reached the site. A
        request that timed out mid-flight is *not* refunded, because the site may
        well have seen it. Refunding those would make the counter lie in the other
        direction, which is worse — the limit exists to protect the site, not to
        flatter the caller's budget.
        """

        with interprocess_lock(self._lock_path, timeout_s=30.0):
            if self._degraded:
                return False
            state = self._read()
            if self._state_error is not None:
                return False
            new_used = max(0, state.used - max(0, count))
            if new_used == state.used:
                return True
            refunded = self._write(replace(state, used=new_used))
            if refunded:
                self._note(replace(state, used=new_used), op="refund", amount=-max(0, count))
            return refunded

    def wait_turn(
        self, *, interval_ms: int | None = None, channel: str = "", verb: str = ""
    ) -> float:
        """Reserve one network slot, sleeping for the interval if needed.

        `interval_ms` overrides the configured floor for this one slot, and never below
        `HARD.ui_interval_ms`. It exists for in-page UI work (ADR 0023): a click that only
        opens a dialog on a page already loaded still costs a quota unit — the accounting is
        untouched — but it does not need a network-sized pause. The floor stays in force for
        everything that submits a query or opens a page.

        `channel` and `verb` are recorded in the day's ledger so a total can be reconciled to the
        calls that made it; they never reach the site and never change what is charged.
        """

        base = max(
            HARD.ui_interval_ms,
            interval_ms if interval_ms is not None else self._limits.min_interval_ms,
        )
        required = base + self._jitter()
        slept = 0.0
        with interprocess_lock(self._lock_path, timeout_s=30.0):
            if self._degraded:
                raise PolicyError(
                    "quota state is not writable; refusing new network actions",
                    rule="quota.persistence",
                )
            state = self._read()
            if self._state_error is not None:
                raise PolicyError(
                    f"quota state is {self._state_error} at {self._state_path}; "
                    "delete the file to start a fresh day count, or repair it to "
                    '{"day": "YYYY-MM-DD", "used": N, "last": null}',
                    rule="quota.state",
                )
            if state.used >= self._limits.daily_request_limit:
                raise PolicyError("daily quota exhausted", rule="quota.daily")

            now = self._clock()
            if state.last is not None:
                elapsed_ms = (now - state.last) * 1000
                # ``last`` is a monotonic timestamp, and a monotonic clock
                # restarts from zero when the machine reboots. A negative
                # elapsed time therefore means "the clock restarted", not "we
                # are early"; treating it as early makes the first request after
                # a reboot sleep for the length of the previous uptime (observed:
                # ~5 hours, while holding the plan lock).
                if elapsed_ms < 0:
                    elapsed_ms = required
                remaining_ms = required - elapsed_ms
                if remaining_ms > 0:
                    slept = remaining_ms / 1000
                    self._sleep(slept)
                    now = self._clock()
            state.used += 1
            state.last = now
            # A failed write marks the engine degraded; the planner refuses to
            # send the reserved action (see Planner below).
            if self._write(state):
                self._note(state, op="charge", amount=1, channel=channel, verb=verb)
        return slept

    def note_request(self) -> None:
        """Compatibility shim: the slot is already reserved by ``wait_turn``."""

    def reserve(self) -> float:
        """Alias for ``wait_turn`` used by the planner."""

        return self.wait_turn()
