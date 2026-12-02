"""证明"首页只是被碰一下"：跑 page_read 的计划，把每一步的 verb / url / data 打出来。

`open: "new"` 这一跳由扩展返回 `data.transient = true`，而旧扩展不会返回该字段，
所以它同时也是"浏览器真的在跑新扩展代码"的证据。
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from scholar_search.bootstrap import build_service
    from scholar_search.core.publishers import publisher_for_doi
    from scholar_search.core.service import _page_spec

    doi = sys.argv[1] if len(sys.argv) > 1 else "10.1016/j.cej.2023.145123"
    service = build_service()
    publisher = publisher_for_doi(doi)
    assert publisher is not None
    spec = _page_spec(publisher)

    original_run = service._run

    def traced(plan, channel_spec):  # noqa: ANN001, ANN202
        outcomes = original_run(plan, channel_spec)
        for outcome in outcomes:
            print(
                f"  {outcome.action.verb:8} ok={outcome.ok} {outcome.duration_ms:5d}ms url={outcome.url}\n"
                f"           params={json.dumps(outcome.action.params, ensure_ascii=False)}\n"
                f"           data={json.dumps(dict(outcome.data), ensure_ascii=False)}"
            )
        return outcomes

    service._run = traced  # type: ignore[method-assign]
    result = service.read_page(doi=doi)
    print("verdict:", result["status"], result.get("reason", ""), "headings:", result.get("headings"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
