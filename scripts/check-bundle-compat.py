#!/usr/bin/env python
"""Does this machine's DSH accept the wensu bundle?

Since 0.20.6 the bundle is configuration only: it does not ship its own copy of
``@deepseek-ai/dsh-mcp-client``. DSH supplies that client and its matching peers
from its runtime. The bundle declares a SemVer range in ``engines.dsh``; DSH
evaluates it with prereleases included (``0.3.0-rc.4`` is a real candidate, and
the next 0.3 release does not need a new wensu release).

Sources:
  * the DSH version, from the desktop app's ``app.asar`` (or ``--asar`` / ``--dsh-version``);
  * the host-provided client declaration and ``engines.dsh`` from this repository's bundle;
  * published versions and their engines from ``docs/market/index.json``.

Exit code is 0 when this repository's bundle accepts the DSH found, 1 when it does not, and
2 when no DSH version can be read. A successful range check is only eligibility; the Host
must still mount the row and the live tools must work.

Run:  python scripts/check-bundle-compat.py
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "packages" / "dsh-wensu" / "package.json"
MARKET = ROOT / "docs" / "market" / "index.json"
CLIENT = "@deepseek-ai/dsh-mcp-client"
HOST_PROVIDED_SINCE = "0.20.6"  # first release whose DSH client comes from the runtime

ASAR_HEADER_BYTES = 16

# SemVer 2.0 identifiers: numeric prerelease parts compare numerically, alphabetic ones
# lexically, and a numeric part is always lower than an alphabetic part.
_SEMVER = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_TOKEN = re.compile(r"^(<=|>=|<|>|=|\^|~)?\s*(v?\d[0-9A-Za-z.+-]*|[xX*])$")


def _parse_version(text: str) -> tuple[int, int, int, tuple[int | str, ...]] | None:
    """Parse a full SemVer version; identifiers that do not match are not versions."""

    match = _SEMVER.match(text.strip())
    if match is None:
        return None
    major, minor, patch = (int(match.group(i)) for i in range(1, 4))
    pre_text = match.group(4)
    pre: tuple[int | str, ...] = ()
    if pre_text is not None:
        parts: list[int | str] = []
        for identifier in pre_text.split("."):
            if identifier.isdigit():
                if len(identifier) > 1 and identifier.startswith("0"):
                    return None
                parts.append(int(identifier))
            else:
                parts.append(identifier)
        pre = tuple(parts)
    return major, minor, patch, pre


def _compare(
    left: tuple[int, int, int, tuple[int | str, ...]],
    right: tuple[int, int, int, tuple[int | str, ...]],
) -> int:
    """SemVer precedence: a release sorts after all its prereleases."""

    for a, b in zip(left[:3], right[:3], strict=False):
        if a != b:
            return -1 if a < b else 1
    a_pre, b_pre = left[3], right[3]
    if not a_pre and not b_pre:
        return 0
    # A normal version has higher precedence than any prerelease of the same version.
    if not a_pre:
        return 1
    if not b_pre:
        return -1
    for a, b in zip(a_pre, b_pre, strict=False):
        if a == b:
            continue
        if isinstance(a, int) and isinstance(b, int):
            return -1 if a < b else 1
        if isinstance(a, int) != isinstance(b, int):
            return -1 if isinstance(a, int) else 1
        return -1 if str(a) < str(b) else 1
    return (len(a_pre) > len(b_pre)) - (len(a_pre) < len(b_pre))


def _comparators(
    op: str, raw: str
) -> list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]] | None:
    """Expand one comparator token to primitive comparisons.

    The supported subset is what wensu manifests and market entries need: exact
    versions, ``< <= > >= =``, ``^``, ``~``, and ``*``. ``||`` unions and whitespace
    intersections are joined in :func:`satisfies`. Other range syntax is rejected.
    """

    if raw in {"*", "x", "X"}:
        return [(">=", (0, 0, 0, ()))]
    version = _parse_version(raw)
    if version is None:
        return None
    major, minor, patch, _pre = version
    if op in {"", "="}:
        return [("=", version)]
    if op in {">", ">=", "<", "<="}:
        return [(op, version)]
    if op == "~":
        upper = (major, minor + 1, 0, (0,))
        return [(">=", version), ("<", upper)]
    if op == "^":
        if major > 0:
            upper = (major + 1, 0, 0, (0,))
        elif minor > 0:
            upper = (0, minor + 1, 0, (0,))
        elif patch > 0:
            upper = (0, 0, patch + 1, (0,))
        else:
            upper = (0, 0, 1, (0,))
        return [(">=", version), ("<", upper)]
    return None


def satisfies(version: str, range_: str) -> bool:
    """Whether ``version`` satisfies an npm-style range, with prereleases admitted.

    This is the rule DSH applies to ``engines.dsh``. It raises no exceptions for
    malformed versions/ranges: anything the parser does not understand is False.
    """

    current = _parse_version(version)
    if current is None or not isinstance(range_, str) or not range_.strip():
        return False
    for alternative in range_.split("||"):
        tokens = re.sub(r"([<>]=?|[=~^])\s+(?=[v\d])", r"\1", alternative.strip()).split()
        if not tokens:
            continue
        bound: list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]] = []
        for token in tokens:
            match = _TOKEN.match(token)
            if match is None:
                break
            expanded = _comparators(match.group(1) or "", match.group(2))
            if expanded is None:
                break
            bound.extend(expanded)
        else:
            if all(_satisfies_comparator(current, op, limit) for op, limit in bound):
                return True
    return False


def _satisfies_comparator(
    version: tuple[int, int, int, tuple[int | str, ...]],
    op: str,
    bound: tuple[int, int, int, tuple[int | str, ...]],
) -> bool:
    comparison = _compare(version, bound)
    if op == "=":
        return comparison == 0
    if op == ">=":
        return comparison >= 0
    if op == ">":
        return comparison > 0
    if op == "<=":
        return comparison <= 0
    return comparison < 0


def _released_after(version: str, threshold: str = HOST_PROVIDED_SINCE) -> bool:
    """Release tuple comparison for wensu's own market history (0.20.6 is the cutoff)."""

    left = _parse_version(version)
    right = _parse_version(threshold)
    if left is None or right is None:
        return False
    return left[:3] >= right[:3]


def _version_from_asar(asar: Path) -> str:
    """The version in the root ``package.json`` stored inside an Electron asar."""

    with asar.open("rb") as handle:
        head = handle.read(ASAR_HEADER_BYTES)
        if len(head) < ASAR_HEADER_BYTES:
            raise ValueError(f"{asar} is too short to be an asar archive")
        # Layout: uint32 always=4, uint32 pickle size, uint32 always=?, uint32 json size.
        pickle_size = int.from_bytes(head[4:8], "little")
        json_size = int.from_bytes(head[12:16], "little")
        header = json.loads(handle.read(json_size))
        directory = header.get("files", {})
        entry = directory["package.json"]
        handle.seek(8 + pickle_size + int(entry["offset"]))
        package = json.loads(handle.read(int(entry["size"])))
    version = package.get("version")
    if not isinstance(version, str):
        raise ValueError(f"{asar}: root package.json has no version")
    return version


def _candidate_asars() -> list[Path]:
    """Where a desktop install keeps its asar, best guess first."""

    candidates: list[Path] = []
    install_dir = os.environ.get("DSH_INSTALL_DIR")
    if install_dir:
        # ...\resources\app.asar\dsh\node_modules\@deepseek-ai\dsh
        marker = os.sep + "app.asar" + os.sep
        if marker in install_dir:
            candidates.append(Path(install_dir.split(marker)[0] + os.sep + "app.asar"))
    node = os.environ.get("DSH_NODE_EXECUTABLE")
    if node:
        candidates.append(Path(node).parent / "resources" / "app.asar")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "DeepSeek Harness" / "resources" / "app.asar")
    candidates.append(Path("C:/Program Files/DeepSeek Harness/resources/app.asar"))
    return candidates


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        # The verdict line uses em dashes; a cp1252 console turns them into noise.
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    bundle = json.loads(BUNDLE.read_text(encoding="utf-8"))
    engine = bundle["engines"]["dsh"]

    arguments = sys.argv[1:]
    dsh_version: str | None = None
    source = "(--dsh-version)"
    if "--dsh-version" in arguments:
        dsh_version = arguments[arguments.index("--dsh-version") + 1]
    else:
        asars = (
            [Path(arguments[arguments.index("--asar") + 1])]
            if "--asar" in arguments
            else _candidate_asars()
        )
        for asar in asars:
            if not asar.is_file():
                continue
            try:
                dsh_version = _version_from_asar(asar)
            except (OSError, KeyError, ValueError) as error:
                print(f"check-bundle-compat: cannot read {asar}: {error}", file=sys.stderr)
                continue
            source = str(asar)
            break

    print(f"bundle in this repo : {bundle['version']}")
    fields = ("dependencies", "optionalDependencies", "peerDependencies")
    declared = any(CLIENT in bundle.get(field, {}) for field in fields)
    client_source = "declared by the bundle (WRONG)" if declared else "provided by DSH runtime"
    print(f"  {CLIENT} = {client_source}")
    print(f"  engines.dsh{' ' * 12}= {engine}")
    if dsh_version is None:
        print("\nDSH on this machine : unknown")
        print("  pass --asar <path> or --dsh-version <version>", file=sys.stderr)
        return 2

    print(f"\nDSH on this machine : {dsh_version}")
    print(f"  read from {source}")

    if not declared and satisfies(dsh_version, engine):
        print("\nverdict: OK — this DSH is within the bundle's declared range")
        code = 0
    else:
        print(f"\nverdict: MISMATCH — the bundle accepts DSH {engine}, found {dsh_version}")
        if declared:
            print("  the bundle still declares a private MCP client; the host must supply it.")
        else:
            print("  installing it anyway is refused with error.code 'incompatible-version',")
            print("  the MCP row never mounts, and no mcp__wensu__* tools appear.")
        code = 1

    try:
        market = json.loads(MARKET.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        market = {}
    # Exact historical pins fail `satisfies` on the current prerelease, but earlier loose
    # entries (``>=0.2.2-rc.1 <0.3.0``) still satisfy rc.4 in Node semver while carrying
    # a private client whose peers reject it. Only releases from the host-provided era
    # (0.20.6 onward) are candidates for this compatibility answer.
    matches = []
    for plugin in market.get("plugins", []):
        for entry in plugin.get("versions", []):
            if not _released_after(str(entry.get("version", ""))):
                continue
            published_range = entry.get("engines", {}).get("dsh", "")
            if satisfies(dsh_version, published_range):
                matches.append(entry["version"])
    answer = (
        ", ".join(matches) if matches else "none yet — a matching host-provided release is needed"
    )
    print(f"\npublished with a host-provided client for DSH {dsh_version}: {answer}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
