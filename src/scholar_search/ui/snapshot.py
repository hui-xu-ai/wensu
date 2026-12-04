"""Serve a saved MHTML capture as a normal HTML page.

Clicking a file and hoping Windows opens it does not always work (the service process may
have no desktop session), and a browser will not render a `multipart/related` file it is
handed over HTTP. So the capture is unpacked here: the HTML part is served as `text/html`
and every `cid:` or remote image reference is inlined as a data URI, which the browser can
always display.
"""

from __future__ import annotations

import base64
import email
import re
from email import policy
from pathlib import Path

_SRC = re.compile(r'(?P<attr>\b(?:src|href)\s*=\s*")(?P<url>[^"]+)(?P<close>")', re.IGNORECASE)
_CSS_URL = re.compile(r"url\((?P<q>['\"]?)(?P<url>[^)'\"]+)(?P=q)\)", re.IGNORECASE)


def _parts(source: Path) -> tuple[str, dict[str, tuple[bytes, str]]]:
    """Return the page HTML and a lookup of its embedded resources."""

    message = email.message_from_bytes(source.read_bytes(), policy=policy.default)
    html = ""
    resources: dict[str, tuple[bytes, str]] = {}
    for part in message.walk():
        kind = part.get_content_type()
        location = (part.get("Content-Location") or "").strip()
        content_id = (part.get("Content-ID") or "").strip().strip("<>")
        if kind == "text/html" and not html:
            # The capture usually carries no charset on the HTML part (measured
            # 2026-12-04: `get_content_charset()` is None), so `get_content()` decodes it as
            # latin-1 and every non-ASCII character becomes mojibake on the page. The bytes
            # are UTF-8, so prefer that and fall back to what the part declares.
            raw_html = part.get_payload(decode=True)
            if isinstance(raw_html, bytes):
                for encoding in ("utf-8", part.get_content_charset() or "", "latin-1"):
                    if not encoding:
                        continue
                    try:
                        html = raw_html.decode(encoding)
                        break
                    except UnicodeDecodeError:
                        continue
            else:
                html = part.get_content()
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        entry = (payload, kind)
        if location:
            resources[location] = entry
        if content_id:
            resources[f"cid:{content_id}"] = entry
    return html, resources


def _data_uri(payload: bytes, kind: str) -> str:
    return f"data:{kind};base64,{base64.b64encode(payload).decode('ascii')}"


def render(source: Path) -> str:
    """The capture's HTML with every resource inlined. Empty string when unusable."""

    html, resources = _parts(source)
    if not html:
        return ""

    def swap(match: re.Match[str]) -> str:
        url = match.group("url")
        if url.startswith("data:"):
            return match.group(0)
        entry = resources.get(url) or resources.get(url.split("#", 1)[0])
        if entry is None:
            return match.group(0)
        payload, kind = entry
        if not kind.startswith(("image/", "font/", "application/font")):
            return match.group(0)
        return f"{match.group('attr')}{_data_uri(payload, kind)}{match.group('close')}"

    html = _SRC.sub(swap, html)

    def swap_css(match: re.Match[str]) -> str:
        url = match.group("url")
        entry = resources.get(url)
        if entry is None:
            return match.group(0)
        payload, kind = entry
        return f"url({_data_uri(payload, kind)})"

    return _CSS_URL.sub(swap_css, html)
