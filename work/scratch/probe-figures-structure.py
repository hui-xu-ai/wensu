"""S0-3b probe: what marks a figure on the sites where <figure> is absent or captionless.

MDPI has 0 <figure> in the captured page; Elsevier has <figure> but 0 <figcaption>.
This prints the DOM neighbourhood so a rule can be written from evidence, not guesses.

Run:  .\\.venv\\Scripts\\python.exe work\\scratch\\probe-figures-structure.py
"""

from __future__ import annotations

import email
from email import policy
from pathlib import Path

import lxml.html

HOME = Path.home() / "AppData" / "Local" / "scholar-search"
SAMPLES = {
    "MDPI": HOME / "pages/10.3390_s26041303/page.mhtml",
    "Elsevier": HOME / "pages/10.1016_j.cej.2023.144222/page.mhtml",
}


def html_of(path: Path) -> str:
    message = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def describe(element: lxml.html.HtmlElement) -> str:
    tag = element.tag if isinstance(element.tag, str) else "?"
    ident = (element.get("id") or "").strip()
    classes = " ".join((element.get("class") or "").split()[:3])
    return f"{tag}" + (f"#{ident}" if ident else "") + (f".{classes.replace(' ', '.')}" if classes else "")


def chain(element: lxml.html.HtmlElement, depth: int = 4) -> str:
    parts = []
    node = element
    for _ in range(depth):
        parent = node.getparent()
        if parent is None:
            break
        parts.append(describe(parent))
        node = parent
    return " < ".join(parts)


def text_of(element: lxml.html.HtmlElement, limit: int = 90) -> str:
    text = " ".join((element.text_content() or "").split())
    return text[:limit]


def main() -> int:
    for name, path in SAMPLES.items():
        if not path.is_file():
            print(f"{name}: missing {path}")
            continue
        doc = lxml.html.fromstring(html_of(path))
        print(f"\n===== {name} =====")
        # Base64 data: URIs and icon-sized images are noise for this question.
        images = [image for image in doc.xpath("//img") if (image.get("src") or "").strip()]
        print(f"imgs with src: {len(images)}")
        for image in images:
            src = (image.get("src") or "").strip()
            if "data:" in src:
                continue
            print(f"  {src.rsplit('/', 1)[-1][:60]:60s} | {chain(image)}")
        figures = doc.xpath("//figure")
        print(f"figures: {len(figures)}")
        for figure in figures[:3]:
            print(f"  figure chain: {chain(figure)}")
            print(f"  figure text : {text_of(figure)}")
        caption_nodes = doc.xpath("//*[contains(@class,'caption')]")
        print(f"nodes with class~=caption: {len(caption_nodes)}")
        for node in caption_nodes[:4]:
            print(f"  {describe(node)} | {text_of(node, 70)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
