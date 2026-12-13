"""Command line entry point.

Exposes the same service the MCP server does, for on-demand use: no daemon, no
startup hook, one process per command.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .core import config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wensu",
        description="Read-only scholarly metadata retrieval (microkernel + channels).",
    )
    parser.add_argument("--version", action="version", version=f"wensu {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)

    search = sub.add_parser("search", help="run one search and print the records")
    search.add_argument("query", help="keywords, or a Web of Science expression")
    search.add_argument("--channel", default="cnki")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--page", type=int, default=1)
    search.add_argument("--sort", choices=["relevance", "date", "citation"], default="relevance")
    search.add_argument(
        "--site-sort",
        choices=["relevance", "date", "citation"],
        default=None,
        help="ask the site to re-sort (costs quota); same as --sort",
    )
    search.add_argument("--year-from", type=int, default=None)
    search.add_argument("--year-to", type=int, default=None)
    search.add_argument("--abstract", action="store_true", help="include abstracts")
    search.add_argument("--sort-by", choices=["none", "citations", "year"], default="none")
    search.add_argument(
        "--local-sort",
        choices=["none", "citations", "year"],
        default=None,
        help="re-order the fetched page (free); same as --sort-by",
    )
    search.add_argument(
        "--count-only",
        action="store_true",
        help="drop records and return only the count plus what explains it",
    )
    search.add_argument(
        "--field",
        action="append",
        dest="fields",
        metavar="NAME",
        default=None,
        help="keep only this record field; repeatable. `url` is always kept",
    )
    search.add_argument("--min-citations", type=int, default=None)
    search.add_argument("--sources-only", action="append", metavar="JOURNAL", default=None)
    search.add_argument("--min-impact-factor", type=float, default=None)
    search.add_argument(
        "--exclude-ut",
        action="append",
        dest="exclude_ut",
        metavar="UT",
        default=None,
        help=(
            "leave this UT out of the query (repeatable). Web of Science only. "
            "Grow the list across calls instead of asking for a deeper page: each "
            "call is then an independent request rather than one long-held result set"
        ),
    )
    search.add_argument("--format", choices=["json", "ris", "endnote"], default="json")

    detail = sub.add_parser("detail", help="print one record by its detail URL")
    detail.add_argument("url")
    detail.add_argument("--channel", default=None, help="inferred from the URL when omitted")
    detail.add_argument("--abstract", action="store_true", help="include the abstract")
    detail.add_argument(
        "--field",
        action="append",
        dest="fields",
        metavar="NAME",
        default=None,
        help="keep only this field; repeatable. `url` is always kept",
    )

    status_cmd = sub.add_parser("status", help="show session, quota and cooldown state")
    status_cmd.add_argument(
        "--brief",
        action="store_true",
        help="only what a health check needs (about 45 tokens instead of 500)",
    )

    reset = sub.add_parser("reset", help="clear the risk cooldown after manual verification")
    reset.add_argument("--confirm", action="store_true", help="required to actually clear")

    # The three versions live in three places; asking "which build am I running" by hand
    # means reading a profile's node_modules and the browser's manifest (see core/doctor.py).
    doctor = sub.add_parser(
        "doctor", help="check that the CLI, the DSH bundle and the extension agree"
    )
    doctor.add_argument(
        "--dsh-home",
        default=None,
        help="DSH home holding profiles/ (default: $DSH_HOME, else ~/.dsh)",
    )

    jcr = sub.add_parser(
        "jcr",
        help="build and inspect the local journal-metrics database",
        description=(
            "Impact factors are not shipped with wensu: the table belongs to Clarivate. "
            "Point this at your own JCR workbook and it is turned into a small local "
            "database; re-run it after each yearly release to replace the contents."
        ),
    )
    jcr_sub = jcr.add_subparsers(dest="jcr_command", required=True)
    jcr_import = jcr_sub.add_parser("import", help="build the database from a JCR workbook")
    jcr_import.add_argument("workbook", help="path to the JCR .xlsx file")
    jcr_sub.add_parser("status", help="show what the database currently holds")

    assets = sub.add_parser("assets", help="copy bundled browser assets to a directory")
    assets.add_argument("--target", required=True, help="destination directory")
    assets.add_argument(
        "--force",
        action="store_true",
        help="replace asset directories even when they already match this build",
    )

    setup = sub.add_parser("setup", help="copy browser assets and register the native host")
    setup.add_argument(
        "--target", default=None, help="where to copy the assets (default: <home>/browser)"
    )
    setup.add_argument(
        "--force",
        action="store_true",
        help="replace both the asset copies and the installed skills",
    )
    setup.add_argument(
        "--force-assets",
        action="store_true",
        help="replace the asset copies even when they already match this build",
    )
    setup.add_argument(
        "--force-skills",
        action="store_true",
        help="replace skill directories that already exist (this deletes local edits)",
    )
    setup.add_argument(
        "--reset-browser",
        action="store_true",
        help="also replace the recorded browser profile (this drops an adopted one)",
    )
    setup.add_argument("--python", default=None, help="interpreter the native host should run")
    setup.add_argument("--no-host", action="store_true", help="only copy the assets")
    setup.add_argument(
        "--browser",
        choices=["edge", "chrome", "none"],
        default="edge",
        help="also create the dedicated profile wensu will start (default: edge; 'none' skips)",
    )
    setup.add_argument(
        "--executable", default=None, help="browser executable, if not auto-detected"
    )
    setup.add_argument(
        "--skills-dir",
        default=None,
        help="also install the bundled skills here (e.g. D:\\DSH\\.dsh\\skills)",
    )
    setup.add_argument("--extension-id", default=None, help="extension id, recorded for status")

    export_cmd = sub.add_parser("export", help="render records from a JSON file")
    export_cmd.add_argument("records", help="path to a JSON file holding an array of records")
    export_cmd.add_argument(
        "--format", choices=["ris", "endnote", "markdown", "csv"], default="ris"
    )
    export_cmd.add_argument("--out", default=None, help="write here instead of stdout")
    export_cmd.add_argument(
        "--abstract",
        action="store_true",
        help="keep abstracts (off by default: an AB field roughly quadruples an RIS entry)",
    )

    browser_cmd = sub.add_parser(
        "browser", help="start the dedicated browser profile that has the extension"
    )
    browser_sub = browser_cmd.add_subparsers(dest="browser_command", required=True)
    browser_sub.add_parser("start", help="launch the recorded profile")
    browser_sub.add_parser("show", help="print the recorded profile and whether it exists")
    adopt = browser_sub.add_parser(
        "adopt", help="record an existing profile instead of creating one"
    )
    adopt.add_argument("path", help="the existing --user-data-dir, e.g. E:\\LiteratureEdgeProfile")
    adopt.add_argument("--browser", choices=["edge", "chrome"], default="edge")
    adopt.add_argument("--executable", default=None, help="browser executable if not auto-detected")
    adopt.add_argument("--extension-id", default=None)

    # `page_read` answers with `mhtml_path` and a hint to turn it into Markdown; that hint
    # named a file only this checkout has, so the converter ships with the package and this
    # subcommand is how a `pip install wensu` user reaches it (2026-11-24).
    page2md_cmd = sub.add_parser(
        "page2md", help="turn a saved article page (mhtml/html) into Markdown"
    )
    page2md_cmd.add_argument(
        "--in", dest="source", required=True, help="saved .html/.mhtml file, or a directory"
    )
    page2md_cmd.add_argument("--out", dest="out", required=True, help="where page.md goes")
    page2md_cmd.add_argument(
        "--mode", choices=("full", "core"), default="full", help="core also writes page.core.md"
    )
    page2md_cmd.add_argument("--query", default="", help="export only paragraphs matching this")
    page2md_cmd.add_argument("--slice", dest="window", default="", help="paragraph range, 12:30")

    # One fixed local address for settings, the local library and cleanup, so the GUI
    # does not depend on any agent client's UI (docs/architecture/gui-web.md).
    ui_cmd = sub.add_parser("ui", help="serve the local settings and library page")
    ui_cmd.add_argument("--port", type=int, default=None, help="listen port (default 19872)")
    ui_cmd.add_argument("--no-open", action="store_true", help="do not open the browser")

    clean_cmd = sub.add_parser(
        "clean",
        help="delete the retrieval history (the local copies a search left behind)",
        description=(
            "Fetches are stored per day under state/inbox/ so they can be filtered locally at no "
            "cost. Nothing expires and nothing is deleted automatically (§12.2): this command is "
            "the human decision. It never touches the library or the unclaimed captures."
        ),
    )
    clean_sub = clean_cmd.add_subparsers(dest="clean_command", required=True)
    inbox_clean = clean_sub.add_parser("inbox", help="clear stored retrieval results")
    inbox_clean.add_argument(
        "--before", default="", metavar="YYYY-MM-DD", help="only delete days strictly before this"
    )
    inbox_clean.add_argument("--all", action="store_true", help="delete every stored fetch")
    inbox_clean.add_argument(
        "--confirm", action="store_true", help="required: this deletes files irreversibly"
    )

    library_cmd = sub.add_parser(
        "library",
        help="create, inspect, back up and migrate the local paper library",
        description=(
            "A library is one directory: papers/<DOI>/ holds the captured page (page.mhtml, "
            "assets/) and its derived md/, .db/library.db holds the index, wiki/ holds the pages "
            "the calling AI writes. Paths inside the library are relative, so the whole "
            "directory can be copied elsewhere and re-pointed with one setting (ADR 0043)."
        ),
    )
    library_sub = library_cmd.add_subparsers(dest="library_command", required=True)
    _library_parsers: dict[str, argparse.ArgumentParser] = {}
    for _name, _help in (
        ("init", "create the index and papers/ + wiki/"),
        ("status", "show the library root and verify every row still resolves"),
        ("list", "print the papers the index holds"),
        ("pending", "list (or clear) captures that are waiting to be claimed"),
        ("claim", "move unclaimed captures into the library (bib metadata first)"),
        ("import", "bring captures from the retired pages/ layout into the unclaimed area"),
    ):
        _library_parsers[_name] = library_sub.add_parser(_name, help=_help)
        _library_parsers[_name].add_argument(
            "--root", default=None, help="library root (default: libraryRoot)"
        )
    _library_parsers["list"].add_argument("--limit", type=int, default=50)
    _library_parsers["pending"].add_argument(
        "--clear", action="store_true", help="delete every unclaimed capture (asks nothing twice)"
    )
    _library_parsers["claim"].add_argument("dois", nargs="+", help="DOIs to claim")
    _library_parsers["import"].add_argument("source", help="the old pages/ directory")
    _library_parsers["import"].add_argument(
        "--move", action="store_true", help="delete each source folder after a successful import"
    )
    _library_parsers["import"].add_argument(
        "--no-md", action="store_true", help="skip Markdown conversion (import the source only)"
    )
    _migrate = library_sub.add_parser(
        "migrate", help="copy the library to a new root, then verify it"
    )
    _migrate.add_argument("--root", default=None, help="current library root")
    _migrate.add_argument("--to", required=True, help="new root; must be absent or empty")
    _backup = library_sub.add_parser("backup", help="write a VACUUM INTO snapshot of the index")
    _backup.add_argument("--root", default=None, help="library root")
    _backup.add_argument("--out", required=True, help="destination file")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # A zh-CN Windows console defaults to GBK, so `wensu search ... > out.json`
    # wrote GBK bytes into a file every consumer reads as UTF-8. Fix the stream,
    # not just the strings: ensure_ascii=False is what makes this matter.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        with contextlib.suppress(OSError, ValueError):
            reconfigure(encoding="utf-8")

    args = build_parser().parse_args(argv)

    if args.command is None:
        build_parser().print_help()
        return 0

    if args.command == "page2md":
        from .page2md import main as page2md_main

        forwarded = ["--in", args.source, "--out", args.out, "--mode", args.mode]
        if args.query:
            forwarded += ["--query", args.query]
        if args.window:
            forwarded += ["--slice", args.window]
        return page2md_main(forwarded)

    if args.command == "jcr":
        from .core.jcr import JcrDatabase

        database = JcrDatabase()
        if args.jcr_command == "import":
            from pathlib import Path as _Path

            workbook = _Path(args.workbook).expanduser()
            if not workbook.is_file():
                print(f"no such workbook: {workbook}", file=sys.stderr)
                return 2
            try:
                built = database.build(workbook)
            except (ValueError, KeyError, OSError) as error:
                print(f"could not read the workbook: {error}", file=sys.stderr)
                return 1
            print(
                f"built {database.path}\n"
                f"  JCR rows  : {built.jcr_rows}\n"
                f"  CAS rows  : {built.cas_rows}\n"
                f"  edition   : {built.edition}"
            )
            return 0

        current = database.status()
        if current is None:
            print(f"no journal database at {database.path}", file=sys.stderr)
            print("build it with: wensu jcr import <JCR workbook.xlsx>", file=sys.stderr)
            return 1
        print(
            f"path      : {database.path}\n"
            f"JCR rows  : {current.jcr_rows}\n"
            f"CAS rows  : {current.cas_rows}\n"
            f"edition   : {current.edition}\n"
            f"imported  : {current.imported_at}\n"
            f"source    : {current.source_file}"
        )
        return 0

    if args.command == "clean":
        from .core import inbox

        if not args.confirm:
            print("refusing to delete without --confirm (this is irreversible)", file=sys.stderr)
            print(
                "see what is there first: wensu library pending / the GUI's 检索历史",
                file=sys.stderr,
            )
            return 1
        if not args.all and not args.before:
            print("say what to delete: --all or --before YYYY-MM-DD", file=sys.stderr)
            return 2
        try:
            report = inbox.clear(before="" if args.all else args.before, confirm=True)
        except inbox.InboxError as error:
            print(f"clean refused: {error}", file=sys.stderr)
            return 1
        print(f"removed {report['removed']} fetch(es), freed {report['bytes'] / 1_048_576:.1f} MB")
        return 0

    if args.command == "library":
        from . import settings as settings_module
        from .core import librarydb, pending

        configured = args.root or settings_module.load().settings.library_root
        root = Path(configured).expanduser() if configured else config.app_home() / "library"

        if args.library_command == "init":
            print(f"library : {root}\nindex   : {librarydb.init(root)}")
            return 0

        if args.library_command == "migrate":
            target = Path(args.to).expanduser()
            try:
                report = librarydb.migrate(root, target)
            except librarydb.LibraryError as error:
                print(f"migration refused: {error}", file=sys.stderr)
                return 1
            settings_module.save({"libraryRoot": str(target)})
            print(
                f"papers   : {report['papers']}\n"
                f"new root : {report['target']}\n"
                f"snapshot : {report['snapshot']}\n"
                f"libraryRoot now points at the new root; the old one is kept at {root}"
            )
            return 0

        if args.library_command == "backup":
            try:
                print(str(librarydb.backup(root, Path(args.out).expanduser())))
            except librarydb.LibraryError as error:
                print(f"backup failed: {error}", file=sys.stderr)
                return 1
            return 0

        if args.library_command == "pending":
            base = config.app_home()
            if args.clear:
                try:
                    removed = pending.clear(base, confirm=True)
                except pending.PendingError as error:
                    print(f"clear refused: {error}", file=sys.stderr)
                    return 1
                print(f"removed {removed['removed']} item(s), {removed['bytes']} bytes")
                return 0
            items = pending.items(base)
            print(f"root  : {pending.root(base)}\nwaiting: {len(items)}")
            for item in items:
                title = item["page_title"] or "(no page title)"
                mark = "md" if item["has_md"] else "--"
                print(f"  [{mark}] {item['doi'] or '(no doi)'}  {title}  {item['captured_at']}")
            if items:
                print(
                    "\nclaim with: wensu library claim <doi>…  "
                    "(missing bib metadata is listed, not guessed)"
                )
            return 0

        if args.library_command == "claim":
            from .bootstrap import build_service

            result = build_service().library_claim(args.dois)
            for entry in result["claimed"]:
                print(f"claimed  {entry['doi']}  ->  {entry['rel_dir']}  [{entry['status']}]")
            for doi in result["missing_metadata"]:
                print(f'no bib   {doi}  — fetch it first: wensu search "DO=(\\"{doi}\\")"')
            for entry in result["skipped"]:
                print(f"skipped  {entry['doi']}  ({entry['reason']})")
            print(f"unclaimed remaining: {result['unclaimed_remaining']}")
            return 0

        if args.library_command == "import":
            from .bootstrap import build_service
            from .core import pending as pending_module

            try:
                report = build_service().library_import(
                    Path(args.source).expanduser(), move=args.move
                )
            except pending_module.PendingError as error:
                print(f"import refused: {error}", file=sys.stderr)
                return 1
            for entry in report["imported"]:
                mark = "md" if entry["md"] else "--"
                print(f"  [{mark}] {entry['doi'] or '(no doi)'}  {entry['slug']}")
            for entry in report["skipped"]:
                print(f"  skipped  {entry['name']}  ({entry['reason']})")
            print(
                f"imported {len(report['imported'])}  md built {report['md_built']}"
                f"  md failed {report['md_failed']}  unclaimed total {report['pending_total']}"
            )
            print(
                'these are unclaimed: give them bib metadata (wensu search "DO=(…)")'
                " then wensu library claim <doi>"
            )
            return 0

        if not librarydb.db_path(root).is_file():
            print(f"no library at {root}", file=sys.stderr)
            print("create it with: wensu library init", file=sys.stderr)
            return 1

        with librarydb.open_db(root) as connection:
            if args.library_command == "status":
                report = librarydb.check(connection, root)
                print(
                    f"root     : {report['root']}\n"
                    f"papers   : {report['papers']}\n"
                    f"missing  : {len(report['missing'])}"
                )
                for doi in report["missing"][:10]:
                    print(f"  - {doi}")
                return 0 if not report["missing"] else 1
            for paper in librarydb.list_papers(connection, limit=args.limit):
                year = paper["year"] or "----"
                journal = paper["journal"] or "-"
                title = paper["title"] or "(no bib metadata)"
                print(f"{year}  {journal:<24}  {paper['doi']}  {title}  [{paper['status']}]")
            return 0

    if args.command == "reset":
        if not args.confirm:
            print("refusing to clear the cooldown without --confirm", file=sys.stderr)
            return 2
        from .core.audit import AuditLog
        from .core.risk import RiskGuard

        RiskGuard().clear()
        # Lifting a safety cooldown is exactly the kind of action that needs a
        # trail: without a line here there is no way to tell who cleared it, when,
        # or in response to what.
        AuditLog().write("risk_cleared", cooldown_cleared=True)
        print("risk cooldown cleared", file=sys.stderr)
        return 0

    if args.command == "assets":
        from .assets import copy_assets

        try:
            copied = copy_assets(Path(args.target), force=args.force)
        except (OSError, FileExistsError, FileNotFoundError) as error:
            print(f"cannot copy assets: {error}", file=sys.stderr)
            return 1
        for path in copied:
            print(path)
        return 0

    config.ensure_home()

    if args.command == "setup":
        from .browser_setup import setup_browser

        # No `FileExistsError` fallback here any more: assets that differ are now
        # refreshed and identical ones are skipped, so "did nothing" and "exited 0"
        # can no longer describe the same run (that pair is how a copy three versions
        # behind survived an upgrade).
        code = setup_browser(
            Path(args.target) if args.target else None,
            force=args.force,
            force_assets=args.force_assets,
            force_skills=args.force_skills,
            python=args.python,
            register_host=not args.no_host,
            skills_dir=Path(args.skills_dir) if args.skills_dir else None,
        )
        # pandoc only sharpens formula conversion; without it the builtin converter runs.
        # Say so, with the install command, at the one moment the user is already setting
        # things up — and never download a third-party binary on their behalf.
        if code == 0:
            from .core.doctor import PANDOC_HINT, pandoc_version

            if pandoc_version() is None:
                print(PANDOC_HINT)
        # The browser profile is what every later session depends on: without it the
        # tool has no idea which window the extension lives in, and a caller is left
        # guessing — which is how one ended up killing the user's browser.
        if code == 0 and args.browser != "none":
            from .core import browser as browser_cfg

            # Never overwrite a recorded profile. A user who ran `browser adopt`
            # chose that directory on purpose; replacing it with a fresh
            # `profiles/<name>` silently moves the tool away from the window they
            # were using.
            #
            # `--force` used to bypass this, which made the documented upgrade
            # command (`setup --force`) quietly swap a research profile for a blank
            # one. Refreshing copied assets and replacing the browser configuration
            # are different intentions and now have different flags.
            existing = browser_cfg.load()
            if existing is not None and not args.reset_browser:
                print(f"browser profile: {existing.profile_dir} (already recorded, kept)")
                print("  use --reset-browser to replace it, or `wensu browser adopt <path>`")
                return code
            try:
                made = browser_cfg.create(
                    args.browser,
                    executable=args.executable,
                    extension_id=args.extension_id,
                )
            except FileNotFoundError as error:
                print(f"wensu: {error}", file=sys.stderr)
                return 1
            print(f"browser profile: {made.profile_dir}")
            print(f"recorded in    : {browser_cfg.config_path()}")
            print(
                "next           : wensu browser start  "
                "(then load the unpacked extension once if the toolbar icon is missing)"
            )
        # Setup is the command people run right after upgrading, so this is where the page
        # gets discovered — otherwise it only exists for whoever read the changelog.
        print()
        print("settings page : wensu ui  ->  http://127.0.0.1:19872/")
        print("                (versions, local library, reading, tool switches, cleanup)")
        return code

    if args.command == "export":
        from dataclasses import replace as dataclass_replace

        from .bootstrap import build_service
        from .core.export import record_from_payload

        try:
            payload = json.loads(Path(args.records).read_text(encoding="utf-8"))
            if isinstance(payload, dict) and "records" in payload:
                payload = payload["records"]
            typed = [record_from_payload(item) for item in payload]
            if not args.abstract:
                typed = [dataclass_replace(r, abstract=None) for r in typed]
            text = build_service().export(typed, fmt=args.format)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"wensu: {error}", file=sys.stderr)
            return 2
        if args.out:
            target = Path(args.out).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            # Replacing an existing file is allowed, but not silent: a fixed filename
            # across several runs used to lose the previous batch while the response
            # said only `written: true`.
            replaced = target.exists()
            # newline="": no CRLF translation, so the size matches the text.
            with target.open("w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            print(
                json.dumps(
                    {
                        "written": True,
                        "overwritten": replaced,
                        "path": str(target.resolve()),
                        "format": args.format,
                        "records": len(typed),
                        "bytes": target.stat().st_size,
                        "include_abstract": args.abstract,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(text)
        return 0

    if args.command == "browser":
        from .core import browser as browser_cfg

        if args.browser_command == "adopt":
            try:
                adopted = browser_cfg.adopt(
                    args.path,
                    browser=args.browser,
                    executable=args.executable,
                    extension_id=args.extension_id,
                )
            except (FileNotFoundError, ValueError) as error:
                print(f"wensu: {error}", file=sys.stderr)
                return 2
            print(f"adopted : {adopted.profile_dir}")
            print(f"recorded: {browser_cfg.config_path()}")
            print("next    : wensu browser start")
            return 0

        recorded = browser_cfg.load()
        if recorded is None:
            print(
                "wensu: no browser profile recorded yet; run `wensu setup --browser edge`",
                file=sys.stderr,
            )
            return 2

        if args.browser_command == "show":
            print(json.dumps(recorded.to_dict(), ensure_ascii=False, indent=2))
            print(f"profile exists : {Path(recorded.profile_dir).is_dir()}")
            print(f"extension found: {Path(recorded.extension_dir).is_dir()}")
            return 0

        try:
            process = browser_cfg.start(recorded)
        except RuntimeError as error:
            # A browser that died on launch is not a success, and saying "started"
            # would send the caller looking for a bridge that cannot appear.
            print(f"wensu: {error}", file=sys.stderr)
            return 1
        print(f"{recorded.browser} (pid {process.pid}) with profile {recorded.profile_dir}")
        if process.poll() == 0:
            # Exited cleanly right away: another instance already owns the profile and
            # took the request. That is the normal result of calling `browser start`
            # on a window that is already open, so saying "started" would be a lie and
            # saying "it could not use the profile" was worse.
            print("  already running, so this instance handed over and exited")
            print("  check with: wensu status --brief")
        else:
            print("  started; check with `wensu status --brief`")
        print("if the toolbar icon is missing, load the unpacked extension once:")
        print(f"  chrome://extensions -> Load unpacked -> {recorded.extension_dir}")
        return 0

    if args.command in {"search", "detail"}:
        from .bootstrap import build_service
        from .core.contracts import SearchQuery
        from .core.errors import RiskBlocked, ScholarSearchError
        from .core.service import normalise_doi

        service = build_service()
        try:
            # Both branches validate the projection before touching the browser. This
            # used to live inside the search branch only, so `detail --field titel`
            # fetched the record first and then rejected the field — paying for a
            # request whose result it discarded.
            from .server import _check_fields

            _check_fields(args.fields)

            if args.command == "detail":
                # Same inference, same projection and same quota reporting as the MCP
                # tool. This block used to hold its own copy and got the abstract
                # switch backwards.
                from .server import _detail_payload

                identifier = args.url.strip()
                before_q = service.status(brief=True).get("quota_remaining")
                # `doi:…`, `https://doi.org/…` and `https://dx.doi.org/…` all name the
                # same paper; only the bare form used to be recognised. Both entry
                # points share one normaliser so they cannot drift.
                bare_doi = normalise_doi(identifier)
                if bare_doi is not None:
                    # A DOI is short and stable; a CNKI detail URL is hundreds of
                    # characters of encrypted signature and easy to truncate.
                    by_doi = service.detail_by_doi(bare_doi, channel=args.channel)
                    raw = by_doi.to_dict()
                else:
                    resolved = args.channel or service.channel_for_url(identifier)
                    if resolved is None:
                        print(
                            f"wensu: no channel claims the host of {identifier!r}",
                            file=sys.stderr,
                        )
                        return 2
                    raw = service.detail(identifier, channel=resolved).to_dict()
                after_q = service.status(brief=True).get("quota_remaining")
                print(
                    json.dumps(
                        _detail_payload(
                            raw,
                            include_abstract=getattr(args, "abstract", False),
                            fields=getattr(args, "fields", None),
                            quota_charged=(
                                max(0, before_q - after_q)
                                if isinstance(before_q, int) and isinstance(after_q, int)
                                else 0
                            ),
                            quota_remaining=after_q if isinstance(after_q, int) else None,
                        ),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            query = SearchQuery(
                text=args.query,
                channel=args.channel,
                sort=args.site_sort or args.sort,
                page=args.page,
                year_from=args.year_from,
                year_to=args.year_to,
                limit=args.limit,
                include_abstract=args.abstract,
                sort_by=args.local_sort or args.sort_by,
                min_citations=args.min_citations,
                sources_only=tuple(args.sources_only or ()),
                min_impact_factor=args.min_impact_factor,
                exclude_ut=tuple(args.exclude_ut or ()),
            )
            before_quota = service.status(brief=True).get("quota_remaining")
            page = service.search(query)
            after_quota = service.status(brief=True).get("quota_remaining")
            spent = (
                max(0, before_quota - after_quota)
                if isinstance(before_quota, int) and isinstance(after_quota, int)
                else None
            )
            after = after_quota if isinstance(after_quota, int) else None
        except RiskBlocked as error:
            print(json.dumps(error.to_payload(), ensure_ascii=False), file=sys.stderr)
            return 3
        except ScholarSearchError as error:
            print(f"wensu: {error}", file=sys.stderr)
            return 1
        except ValueError as error:
            # SearchQuery raises plain ValueError for out-of-range arguments such
            # as --limit 100 or --page 9. Those are user mistakes, not bugs, and
            # deserve a one-line message rather than a traceback.
            print(f"wensu: {error}", file=sys.stderr)
            return 2

        if args.format == "json":
            # Built by the same function the MCP tool uses. Writing this payload twice
            # has now cost five fields — `dropped_year`, `filters`, `quota_charged`,
            # `quota_remaining`, `count_only` — because each fix went to whichever
            # surface the test happened to exercise.
            from .server import _page_payload

            print(
                json.dumps(
                    _page_payload(
                        page,
                        query,
                        args.fields,
                        quota_charged=spent,
                        quota_remaining=after,
                        count_only=getattr(args, "count_only", False),
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(service.export(page.records, fmt=args.format))
        return 0

    if args.command == "doctor":
        from pathlib import Path as _Path

        from . import __version__ as cli_version
        from .bootstrap import build_service
        from .core.doctor import (
            MISMATCH,
            PANDOC_HINT,
            bridge_state,
            find_bundle,
            pandoc_version,
            verdict,
        )

        status = build_service().status(brief=True)
        found = find_bundle([_Path(args.dsh_home)] if args.dsh_home else None)
        extension = status.get("extension_version")
        pandoc = pandoc_version()
        report = {
            "cli": cli_version,
            "extension": extension,
            "extension_mismatch": status.get("extension_version_mismatch"),
            "bundle": found["version"],
            "bundle_profile": found["profile"],
            "bundle_path": found["path"],
            "pandoc": pandoc,
            "bridge_host": bridge_state(),
            "bridge_ready": status.get("bridge_ready"),
            "quota_remaining": status.get("quota_remaining"),
            "cooldown_until": status.get("cooldown_until"),
            "notes": [] if pandoc else [PANDOC_HINT],
        }
        report["verdict"] = verdict(
            cli=str(cli_version),
            extension=extension if isinstance(extension, str) else None,
            bundle=found["version"],
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["verdict"] == MISMATCH else 0

    if args.command == "status":
        from .bootstrap import build_service

        service = build_service()
        print(
            json.dumps(
                service.status(brief=getattr(args, "brief", False)),
                ensure_ascii=False,
                indent=2,
            )
        )
        # The page is the one place a person can see all of this; nobody discovers a
        # local web UI on their own, so say it on the command people run first.
        print(
            "\nwensu ui 可打开本地设置页：http://127.0.0.1:19872/ "
            "（版本、本地库、阅读、工具开关、清理都在那里）",
            file=sys.stderr,
        )
        return 0

    if args.command == "ui":
        from .ui.server import serve_ui

        return serve_ui(args.port, open_browser=not args.no_open)

    if args.command == "serve":
        from .bootstrap import build_service
        from .transports import http as http_transport
        from .transports import stdio as stdio_transport

        service = build_service()
        if args.transport == "http":
            http_transport.serve(service, host=args.host, port=args.port)
        else:
            stdio_transport.serve(service)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
