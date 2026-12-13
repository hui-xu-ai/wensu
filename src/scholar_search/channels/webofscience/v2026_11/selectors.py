"""CSS anchors for the Web of Science (Clarivate China mirror) 2026.11 layout.

Captured from the live advanced-search and result pages on 2026-11-08. WoS is an
Angular app that ships ``data-ta`` attributes for its own automation, so those
are preferred over generated Material class names.

Rule of thumb for this file: never anchor on an id that contains a counter
(``cdk-overlay-9``, ``mat-menu-panel-54``) or on ``_ngcontent-*`` hashes — they
change per render.
"""

from __future__ import annotations

# The global site, Core Collection. Both hosts run the same application behind the same
# API — a capture from `www.webofscience.com` shows
# `/api/wosnx/core/runQueryGetRecordsStream?SID=…` returning 102 KB, exactly what the
# mirror returns — so `parse_records` reads either one.
#
# This was `webofscience.clarivate.cn`, the China mirror. A mirror is not a convenience:
# it is a separate origin with its own cookies, and it only resolves for a session
# granted access there. Off an institutional IP the navigation is handed to
# `access.clarivate.com` and the run stops on a login redirect. The global site is the
# entry a personal login can reach, so it is the default; the mirror is still allowed by
# the manifest and works by pointing this constant at it.
#
# `woscc` is Core Collection and stays. `/wos/alldb/` is All Databases: its records come
# from BIOSIS, MEDLINE, Derwent and others, where `ut` is `MEDLINE:…` rather than `WOS:…`,
# and the detail URL, the `exclude_ut` list and the JCR lookup all assume a Core
# Collection identifier. That is a different product, not a different spelling.
ADVANCED_SEARCH = "https://www.webofscience.com/wos/woscc/advanced-search"

# The editor keeps whatever the previous search left in it; ``type`` always
# clears before writing (extension/content/actions.js), so runs cannot leak
# into each other even without an explicit reset.
QUERY_INPUT = "textarea#advancedSearchInputArea"
SUBMIT = "button[data-ta='run-search']"

# Sort menu. Opening the menu is the only way to change order: the order is not
# expressible in a search expression, so this costs two clicks.
SORT_OPEN = "button[data-ta='selectSortOption']"
SORT = {
    "date": "#date-descending",
    "citation": "#times-cited-descending",
}

NEXT_PAGE = "button[data-ta='next-page-button']"
PAGE_BOX = "input#snNextPageTop"

# Present only once the result list has rendered. The plan waits for it before reloading,
# because reloading an unrendered form throws the query away.
#
# `present`, not `visible`: the pager sits at the foot of the page, so on any page taller
# than the viewport it is never "visible" in the sense the extension checks, and a
# 6-hit search (one page, pager disabled) timed out waiting for it (2026-12-06).
#
# The pager alone was still wrong, in the opposite direction: a search that returns **one**
# record renders no pager at all, so a DOI lookup (`DO=("…")`) timed out on a page that was
# showing its result (2026-12-13, twice, 3 units each). `app-record` is the record element
# itself — 63 of them in a captured 50-hit page (`work/scratch/wos-export-dialog.html`) — so
# it exists whenever there is anything to list, one hit included. A CSS selector list is an
# any-of here: `document.querySelector` returns the first match.
#
# The zero-hit and refused-expression answers are deliberately **not** in this list: they are
# read afterwards by `_site_diagnosis` from `ALERT`, and letting the alert satisfy this wait
# would turn "the site refused your expression" into "no results".
RESULT_READY = f"{NEXT_PAGE}, app-record"

# The alert the site answers a submitted expression with when there is no result list to
# show. Both answers share this one container: a refusal of the expression
# (「检索错误: 布尔运算符的使用无效」) and the zero-hit notice. Markup captured live:
# ``<div role="alert" class="search-error error-code light-red-bg">``.
#
# Reading *this element* rather than the page is what keeps the advanced-search help panel
# out of the answer: it names the boolean operators too, and on 2026-11-25 it was quoted as
# if the site had refused a legal expression. If the site renames the container the probe
# reports "no alert" and the caller keeps its plain timeout message — it can never invent a
# refusal.
ALERT = "[role='alert'].search-error"

# The capture node written by the MAIN-world content script
# (extension/content/capture.js). It is deliberately rendered — one transparent
# pixel anchored at the viewport origin — because ``wait_for`` matches on
# visibility, not on presence.
CAPTURE = "#wensu-wos-capture"
CAPTURE_READY = "#wensu-wos-capture[data-ready='1']"

# Path fragment of the streaming endpoint that carries the 50 records. The real
# URLs also carry a session id in the query string; it is never stored.
CAPTURE_STREAM = "/api/wosnx/core/runQueryGetRecordsStream"

DETAIL_PREFIX = "https://www.webofscience.com/wos/woscc/full-record/"

# -- BibTeX export -----------------------------------------------------------
#
# Discovered on the live results page rather than guessed. The chain is four clicks, and
# every step had to be observed because the menu and the dialog are Angular Material
# components that do not exist in the document until the previous step has happened:
# `mat-menu` is empty until `#export-trigger-btn` is clicked, and the export dialog only
# appears once a format has been chosen.
#
#   #export-trigger-btn                 the toolbar button labelled 导出
#   #exportToBibtexButton               "BibTeX" in that menu (siblings: RIS, Excel, 纯文本)
#   <combobox>                          "记录内容" — defaults to the *least* complete option
#   #option-fullRecord[role=option]     "完整记录", i.e. no cited references
#   #exportButton                       the dialog's confirm, which downloads the file
#
# The default record content is 作者、标题、来源出版物, which carries no DOI and no abstract.
# Choosing 完整记录 is therefore not a preference, it is what makes the file usable.
EXPORT_TRIGGER = "#export-trigger-btn"
EXPORT_BIBTEX = "#exportToBibtexButton"
EXPORT_DIALOG = "app-export-out-details form"
EXPORT_CONTENT_COMBO = f"{EXPORT_DIALOG} wos-select button[role='combobox']"
EXPORT_CONTENT_MENU = "#global-select[role='dialog']"
EXPORT_CONTENT_FULL = "#option-fullRecord[role='option']"
# Record range. The dialog opens on "页面上的所有记录" (`fromWholePage`); the range radio
# reveals two number inputs that stay `disabled` until it is picked. Observed live
# 2026-11-22 (work/scratch/wos-export-dialog.html): labels "记录:" / "至", inputs
# `name="markFrom"` (min=1) and `name="markTo"`, aria-label "输入开始记录范围".
EXPORT_RANGE_RADIO = "#radio3-input"
EXPORT_RANGE_FROM = f"{EXPORT_DIALOG} input[name='markFrom']"
EXPORT_RANGE_TO = f"{EXPORT_DIALOG} input[name='markTo']"
EXPORT_CONFIRM = "#exportButton"
