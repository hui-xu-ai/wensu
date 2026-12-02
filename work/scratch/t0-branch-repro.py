"""T0：确认「页面正常却判成机器人验证」命中的是哪条分支（零额度、可复跑、无网络）。

四个用例都只喂脚本回复给 `ScholarService`（FixtureAdapter），不碰浏览器：

  1c  标题规则的宽度：普通长标题里含 "just a moment" 是否被判墙
  1a  两次 goto（私有补丁形态）第二次标题为空时，是否回退到第一次的「请稍候…」
  1b  墙标记命中后拍**前台标签**，而前台是**另一个站点**的验证页时，final_url 写成谁
  1d  页面正常但 `captcha_visible=true`（reCAPTCHA 徽标这类）是否直接 blocked

运行：.venv\\Scripts\\python.exe work\\scratch\\t0-branch-repro.py
"""

from __future__ import annotations

import base64
import email.mime.multipart
import email.mime.text
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / "src"))
sys.path.insert(0, str(HERE / "tests" / "unit"))
sys.path.insert(0, str(HERE / "tests"))

from test_page_read import build_service  # noqa: E402  (the repo's own stub harness)

from scholar_search.core.pageprobe import challenge_in_title  # noqa: E402

DOI = "10.1021/jacs.4c07518"
ARTICLE_URL = "https://pubs.acs.org/doi/10.1021/jacs.4c07518"
HOME_URL = "https://pubs.acs.org/"
FOREIGN_URL = "https://www.science.org/doi/10.1126/scirobotics.adh4060"

ARTICLE_HTML = """<!DOCTYPE html><html><body><article><h1>A paper</h1>
<section id="s1"><h2>1. Introduction</h2><p>Body text that is long enough to count as prose.</p></section>
<section id="s2"><h2>2. Results and Discussion</h2><p>More text.</p></section>
</article></body></html>"""


def _snapshot(html: str, url: str, title: str, *, captcha: bool = False) -> dict[str, object]:
    blob = html.encode("utf-8")
    return {
        "verb": "snapshot",
        "data": {
            "token": "t1",
            "total": len(blob),
            "base64": base64.b64encode(blob).decode("ascii"),
            "url": url,
            "title": title,
            "captcha_visible": captcha,
        },
    }


def _goto(url: str, title: str, **extra: object) -> dict[str, object]:
    return {"verb": "goto", "data": {"url": url, "title": title, "ok": True, **extra}}


def _mhtml(html: str) -> str:
    part = email.mime.text.MIMEText(html, "html", "utf-8")
    outer = email.mime.multipart.MIMEMultipart("related")
    outer.attach(part)
    return outer.as_string()


def _pick(result: dict[str, object], *keys: str) -> dict[str, object]:
    return {key: result.get(key) for key in keys}


def main() -> int:
    out: dict[str, object] = {}

    # 1c —— 标题规则是子串匹配吗？
    out["1c_title_substring"] = {
        "plain_long_title": challenge_in_title(
            "Loading: Just a moment please — Journal of the American Chemical Society"
        ),
        "prefix_sample": challenge_in_title("Just a moment..."),
        "cjk_sample": challenge_in_title("请稍候…"),
    }

    # 1a —— 两次 goto，第二次（文章）标题为空（扩展 `updated.title || ""`）
    with tempfile.TemporaryDirectory() as tmp:
        service = build_service(
            Path(tmp),
            [
                [
                    _goto(HOME_URL, "请稍候…"),
                    _goto(ARTICLE_URL, ""),
                    {"verb": "sleep", "data": {"ms": 1}},
                    _snapshot(_mhtml(ARTICLE_HTML), ARTICLE_URL, "A paper"),
                ]
            ],
        )
        result = service.read_page(doi=DOI)
        out["1a_two_gotos_empty_second_title"] = _pick(
            result, "status", "reason", "signal", "title", "final_url", "quota_charged", "bytes"
        )

    # 1b —— 墙标记 + 前台标签是另一个站点的验证页
    with tempfile.TemporaryDirectory() as tmp:
        service = build_service(
            Path(tmp),
            [[_snapshot("<html>请稍候</html>", FOREIGN_URL, "请稍候…", captcha=True)]],
        )
        cache_path = service._page_cache_path()  # noqa: SLF001  (probe 专用)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        import time as _time

        cache_path.write_text(
            json.dumps(
                {f"https://doi.org/{DOI}": {"status": "blocked", "at": _time.time()}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        result = service.read_page(doi=DOI)
        out["1b_foreign_active_tab"] = _pick(
            result, "status", "reason", "signal", "final_url", "quota_charged"
        )

    # 1d —— 页面正常，但内容脚本报 captcha_visible（reCAPTCHA 徽标）
    with tempfile.TemporaryDirectory() as tmp:
        service = build_service(
            Path(tmp),
            [[_goto(ARTICLE_URL, "A perfectly normal article title", captcha_visible=True)]],
        )
        result = service.read_page(doi=DOI)
        out["1d_captcha_badge_on_normal_page"] = _pick(
            result, "status", "reason", "signal", "code", "final_url", "quota_charged"
        )

    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
