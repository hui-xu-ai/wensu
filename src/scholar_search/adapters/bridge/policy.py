"""Validation for messages crossing the native bridge.

The host is the second line of defence: even if the extension is compromised,
it can only ask for the ten verbs with the closed parameter schema. Domain
authority comes from the selected channel manifest, but the host always keeps a
trusted default and a request may only narrow that scope, never replace it.

`snapshot` is the exception to the domain rule, and only because it makes no
request: it saves the page the user already has open (ADR 0018).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlparse

from ...core.lease import validate_context
from ...core.params import validate_params
from ...core.publishers import publisher_domains

VERBS: frozenset[str] = frozenset(
    {
        "goto",
        "wait_for",
        "type",
        "click",
        "select",
        "read_html",
        "read_text",
        "scroll",
        "sleep",
        "snapshot",
        # The host keeps its own copy of the vocabulary on purpose, so a new verb has to be added
        # here as well — this one was approved in ADR 0027 and forgotten here, and the kérnel's
        # gate let it through to a host that refused it (P5 retest 2026-11-26, F34-01).
        "await_gate_clear",
        # ADR 0032: the page scrolls itself so lazily loaded figures are requested before the
        # capture. No request of its own, no DOM edit.
        "scroll_pass",
    }
)

MAX_FRAME_BYTES = 2 * 1024 * 1024

# Trusted default scope used when no channel manifest is supplied. The host
# keeps its own copy on purpose: a compromised extension cannot widen it, so a
# new channel has to be added here as well as in its manifest.
#
# The curated publishers (ADR 0019) are trusted the same way, and so is `doi.org`:
# a DOI has to be resolved before its publisher is known, and the resolver only
# redirects to a site that is on the list.
TRUSTED_DOMAINS: tuple[str, ...] = (
    "kns.cnki.net",
    "www.cnki.net",
    "webofscience.clarivate.cn",
    "www.webofscience.com",
    "doi.org",
    *publisher_domains(),
)


def _host_allowed(host: str, domains: Iterable[str]) -> bool:
    host = host.casefold()
    for domain in domains:
        domain = domain.casefold()
        if host == domain or host.endswith("." + domain):
            return True
    return False


def narrow_domains(requested: Iterable[str] | None, trusted: Iterable[str]) -> tuple[str, ...]:
    """Keep only requested domains that fall inside the trusted scope."""

    trusted_list = tuple(trusted)
    if not requested:
        return trusted_list
    narrowed = tuple(
        item
        for item in requested
        if any(
            item.casefold() == trusted.casefold()
            or item.casefold().endswith("." + trusted.casefold())
            for trusted in trusted_list
        )
    )
    # Fail closed. Returning the full trusted list when nothing survived would
    # hand the caller a wider scope than it asked for, which is the opposite of
    # what this function is for. An empty result means "no domain is allowed",
    # and the caller rejects every request.
    return narrowed


def validate_request(message: dict[str, Any], domains: Iterable[str] | None = None) -> str | None:
    """Return an error code, or None when the request is acceptable."""

    action = message.get("action")
    if not isinstance(action, str) or action not in VERBS:
        return "policy.verb"

    # The identity block is a closed schema (plan §三). Checked here so a malformed envelope is
    # refused *before* the frame reaches the extension.
    error = validate_context(message.get("context"))
    if error is not None:
        return error

    params = message.get("params", {})
    error = validate_params(action, params)
    if error is not None:
        return error

    if action == "goto":
        if params.get("reload") is True:
            # No URL travels with a reload; the extension checks the live one
            # against the same allowlist immediately before reloading.
            return None
        allowed = tuple(domains) if domains is not None else TRUSTED_DOMAINS
        parsed = urlparse(str(params["url"]))
        if parsed.scheme != "https":
            return "policy.url_scheme"
        if not parsed.hostname or not _host_allowed(parsed.hostname, allowed):
            return "policy.domain"
    return None
