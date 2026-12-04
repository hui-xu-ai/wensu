"""The MHTML snapshot route: a capture must become a normal, self-contained page."""

from __future__ import annotations

from pathlib import Path

from scholar_search.ui import snapshot

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452")


def _mhtml(tmp_path: Path) -> Path:
    body = (
        'Content-Type: multipart/related; boundary="BOUND"\n'
        "MIME-Version: 1.0\n\n"
        "--BOUND\n"
        "Content-Type: text/html; charset=utf-8\n"
        "Content-Location: https://example.org/a\n\n"
        '<html><body><img src="cid:pic"><img src="https://cdn.example.org/x.png"></body></html>\n'
        "--BOUND\n"
        "Content-Type: image/png\n"
        "Content-ID: <pic>\n"
        "Content-Transfer-Encoding: base64\n\n"
        "iVBORw0KGgo=\n"
        "--BOUND\n"
        "Content-Type: image/png\n"
        "Content-Location: https://cdn.example.org/x.png\n"
        "Content-Transfer-Encoding: base64\n\n"
        "iVBORw0KGgo=\n"
        "--BOUND--\n"
    )
    path = tmp_path / "page.mhtml"
    path.write_bytes(body.encode("utf-8"))
    return path


def test_every_reference_becomes_a_data_uri(tmp_path: Path) -> None:
    page = snapshot.render(_mhtml(tmp_path))

    assert "<img" in page
    assert "cid:" not in page
    assert "https://cdn.example.org/x.png" not in page
    assert page.count("data:image/png;base64,") == 2


def test_missing_capture_returns_nothing(tmp_path: Path) -> None:
    path = tmp_path / "page.mhtml"
    path.write_text("not a multipart document", encoding="utf-8")

    assert snapshot.render(path) == ""
