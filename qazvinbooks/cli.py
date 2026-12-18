"""Command-line interface for crawling and querying the offline catalog."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings

from .normalize import normalize_text
from .report import build_report, render_markdown, write_report
from .spiders.simorgh import FIELD_CODES, SimorghBooksSpider
from .storage import BookStore, StoreLockedError, crawl_lock

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BLOCKED = 3
EXIT_LOCKED = 4
EXIT_DB_CORRUPT = 5


def _read_queries(args: argparse.Namespace) -> list[str]:
    queries: list[str] = []
    for query in args.query or []:
        if query.strip():
            queries.append(query.strip())
    # --terms "a, b; c" or a newline-separated value (used by the GitHub workflow input).
    if getattr(args, "terms", None):
        for part in args.terms.replace("،", ",").replace(";", ",").replace("\n", ",").split(","):
            if part.strip() and not part.strip().startswith("#"):
                queries.append(part.strip())
    if args.terms_file:
        path = Path(args.terms_file)
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            text = line.strip()
            if text and not text.startswith("#"):
                queries.append(text)
    unique: list[str] = []
    seen: set[str] = set()
    for query in queries:
        key = normalize_text(query).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(query)
    return unique


def _last_run_status(db_path: Path) -> tuple[str | None, str | None]:
    try:
        store = BookStore(db_path)
        try:
            row = store.connection.execute(
                "SELECT status, stats_json FROM crawl_runs ORDER BY started_at DESC LIMIT 1").fetchone()
        finally:
            store.close()
    except Exception:
        return None, None
    if not row:
        return None, None
    stats = json.loads(row["stats_json"] or "{}")
    return row["status"], stats.get("blocked_reason")


def cmd_crawl(args: argparse.Namespace) -> int:
    queries = _read_queries(args)
    if not queries:
        print("At least one --query, --terms or --terms-file entry is required.", file=sys.stderr)
        return EXIT_USAGE

    db_path = Path(args.database)
    os.environ.setdefault("SCRAPY_SETTINGS_MODULE", "qazvinbooks.settings")
    settings = get_project_settings()
    settings.set("DATABASE_PATH", str(db_path.resolve()), priority="cmdline")
    settings.set("DOWNLOAD_DELAY", args.delay, priority="cmdline")
    settings.set("CONCURRENT_REQUESTS", args.concurrency, priority="cmdline")
    settings.set("CONCURRENT_REQUESTS_PER_DOMAIN", args.concurrency, priority="cmdline")
    settings.set("AUTOTHROTTLE_TARGET_CONCURRENCY", max(0.1, min(args.concurrency / 2, 1.0)), priority="cmdline")
    settings.set("ROBOTSTXT_OBEY", not args.ignore_robots, priority="cmdline")
    if args.max_runtime_minutes:
        settings.set("CLOSESPIDER_TIMEOUT", int(args.max_runtime_minutes * 60), priority="cmdline")
    if args.log_file:
        Path(args.log_file).parent.mkdir(parents=True, exist_ok=True)
        settings.set("LOG_FILE", args.log_file, priority="cmdline")
        settings.set("LOG_FILE_APPEND", True, priority="cmdline")
    proxy = os.environ.get("QB_PROXY_URL", "").strip()
    if proxy:
        settings.set("QB_PROXY_URL", proxy, priority="cmdline")

    try:
        with crawl_lock(db_path):
            # Refuse to crawl on top of a damaged database (e.g. a broken restored artifact).
            store = BookStore(db_path)
            check = store.integrity_check()
            store.close()
            if check != "ok":
                print(f"Database integrity check failed: {check}", file=sys.stderr)
                return EXIT_DB_CORRUPT
            process = CrawlerProcess(settings)
            process.crawl(
                SimorghBooksSpider,
                queries=json.dumps(queries, ensure_ascii=False),
                field=args.field,
                server_id=args.server_id,
                language=args.language,
                date_from=args.date_from,
                date_to=args.date_to,
                page_size=args.page_size,
                max_pages=args.max_pages,
                max_results=args.max_results,
                fetch_full_records=not args.skip_full_records,
                force=args.force,
                refresh_full_records=args.refresh_full_records,
                database_path=str(db_path.resolve()),
            )
            process.start(stop_after_crawl=True)
    except StoreLockedError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_LOCKED

    print(f"\nDatabase: {db_path.resolve()}")
    try:
        store = BookStore(db_path)
        print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
        store.close()
    except Exception as exc:
        print(f"Could not read database statistics: {exc}", file=sys.stderr)
    status, blocked = _last_run_status(db_path)
    if status == "blocked":
        print(f"BLOCKED: {blocked}", file=sys.stderr)
        return EXIT_BLOCKED
    return EXIT_OK


def cmd_retry_failed(args: argparse.Namespace) -> int:
    """Re-run searches with open failures or missing full records.

    Simorgh full-record links are tied to the search session, so a failed record can only
    be fetched again by repeating its search. Already complete, unchanged records are not
    downloaded again.
    """
    store = BookStore(args.database)
    try:
        rows = store.queries_needing_retry()
    finally:
        store.close()
    by_params: dict[str, list[str]] = {}
    for row in rows:
        params = json.loads(row["params_json"] or "{}")
        signature = json.dumps({k: params.get(k) for k in ("field", "server", "language", "date_from", "date_to")},
                               sort_keys=True)
        by_params.setdefault(signature, []).append(row["query_text"])
    if not by_params:
        print("Nothing to retry.")
        return EXIT_OK
    code = EXIT_OK
    code_by_field = {v: k for k, v in FIELD_CODES.items()}
    for signature, queries in by_params.items():
        params = json.loads(signature)
        crawl_args = argparse.Namespace(**{**vars(args)})
        crawl_args.query = queries
        crawl_args.terms = None
        crawl_args.terms_file = None
        crawl_args.field = code_by_field.get(params.get("field") or "14", "all")
        crawl_args.server_id = params.get("server") or "ghazvinuni"
        crawl_args.language = params.get("language") or "0"
        crawl_args.date_from = params.get("date_from") or ""
        crawl_args.date_to = params.get("date_to") or ""
        crawl_args.force = True
        crawl_args.refresh_full_records = False
        crawl_args.skip_full_records = False
        print(f"Retrying {len(queries)} search(es): {', '.join(queries)}")
        # Scrapy's reactor cannot restart in one process, so only one group runs per call.
        code = cmd_crawl(crawl_args)
        break
    return code


def cmd_report(args: argparse.Namespace) -> int:
    report = build_report(args.database, exports=args.export or [])
    write_report(report, args.json, args.markdown)
    if args.print:
        print(render_markdown(report))
    else:
        print(f"Report written to {args.json} and {args.markdown}")
    return EXIT_OK


def cmd_export_app_db(args: argparse.Namespace) -> int:
    store = BookStore(args.database)
    try:
        count = store.export_app_db(args.output)
    finally:
        store.close()
    print(f"Exported {count} records to {Path(args.output).resolve()}")
    return EXIT_OK


def cmd_check_db(args: argparse.Namespace) -> int:
    path = Path(args.database)
    if not path.exists():
        print(f"No database at {path}")
        return EXIT_OK if args.allow_missing else EXIT_DB_CORRUPT
    try:
        store = BookStore(path)
        result = store.integrity_check()
        stats = store.stats()
        store.close()
    except Exception as exc:
        print(f"Database could not be opened: {exc}", file=sys.stderr)
        return EXIT_DB_CORRUPT
    print(json.dumps({"integrity": result, **stats}, ensure_ascii=False, indent=2))
    return EXIT_OK if result == "ok" else EXIT_DB_CORRUPT


def _connect_store(database: str) -> BookStore:
    return BookStore(database)


def cmd_stats(args: argparse.Namespace) -> int:
    store = _connect_store(args.database)
    try:
        print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
        recent = store.connection.execute(
            "SELECT query_text,status,result_count,pages_read,finished_at FROM search_queries ORDER BY id DESC LIMIT 15"
        ).fetchall()
        if recent:
            print("\nRecent searches:")
            for row in recent:
                print(
                    f"- {row['query_text']} | {row['status']} | results={row['result_count']} | pages={row['pages_read']}"
                )
    finally:
        store.close()
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    store = _connect_store(args.database)
    try:
        results = store.search(args.text, args.limit)
        if not results:
            print("No local results.")
            return 0
        for index, row in enumerate(results, 1):
            print(f"{index}. {row['title']}")
            for key, label in (
                ("primary_author", "پدیدآور"),
                ("publisher", "ناشر"),
                ("publication_year", "سال"),
                ("subject", "موضوع"),
                ("isbn", "ISBN"),
            ):
                value = row.get(key)
                if value:
                    print(f"   {label}: {value}")
            print(f"   Source record: {row.get('source_rec_id') or row.get('source_mfn') or row['source_key']}")
    finally:
        store.close()
    return 0


def cmd_export_jsonl(args: argparse.Namespace) -> int:
    store = _connect_store(args.database)
    try:
        count = store.export_jsonl(args.output)
    finally:
        store.close()
    print(f"Exported {count} records to {Path(args.output).resolve()}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qazvin-books",
        description="Harvest bibliographic metadata from the Qazvin Simorgh catalog and build an offline SQLite/FTS5 database.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    crawl = sub.add_parser("crawl", help="Search the catalog and harvest book metadata")
    crawl.add_argument("--query", action="append", help="Search term; may be repeated")
    crawl.add_argument("--terms-file", help="UTF-8 text file with one search term per line")
    crawl.add_argument("--terms", help="Comma- or newline-separated search terms (workflow input)")
    crawl.add_argument("--field", choices=sorted(FIELD_CODES), default="all")
    crawl.add_argument("--server-id", default="ghazvinuni")
    crawl.add_argument("--language", choices=["0", "3", "2", "4"], default="0", help="0=all, 3=Persian, 2=Latin, 4=Arabic")
    crawl.add_argument("--date-from", default="")
    crawl.add_argument("--date-to", default="")
    crawl.add_argument("--page-size", type=int, choices=[10, 20, 50, 100], default=100)
    crawl.add_argument("--max-pages", type=int, default=0, help="0 means all result pages")
    crawl.add_argument("--max-results", type=int, default=0, help="0 means all matching records")
    crawl.add_argument("--skip-full-records", action="store_true", help="Store result-card metadata only")
    crawl.add_argument("--force", action="store_true", help="Re-run searches already marked complete")
    crawl.add_argument("--refresh-full-records", action="store_true",
                       help="Download full records again even when the card is unchanged")
    crawl.add_argument("--max-runtime-minutes", type=float, default=0,
                       help="Stop gracefully after this many minutes (0 = no limit)")
    crawl.add_argument("--log-file", default="", help="Write the crawl log to this file")
    crawl.add_argument("--database", default="data/qazvin_books.sqlite3")
    crawl.add_argument("--delay", type=float, default=2.0)
    crawl.add_argument("--concurrency", type=int, choices=[1, 2], default=1)
    crawl.add_argument("--ignore-robots", action="store_true", help="Not recommended; only use with explicit authorization")
    crawl.set_defaults(func=cmd_crawl)

    retry = sub.add_parser("retry-failed", help="Repeat searches that have failed or incomplete records")
    retry.add_argument("--database", default="data/qazvin_books.sqlite3")
    retry.add_argument("--page-size", type=int, choices=[10, 20, 50, 100], default=100)
    retry.add_argument("--max-pages", type=int, default=0)
    retry.add_argument("--max-results", type=int, default=0)
    retry.add_argument("--delay", type=float, default=2.0)
    retry.add_argument("--concurrency", type=int, choices=[1, 2], default=1)
    retry.add_argument("--ignore-robots", action="store_true")
    retry.add_argument("--max-runtime-minutes", type=float, default=0)
    retry.add_argument("--log-file", default="")
    retry.set_defaults(func=cmd_retry_failed)

    report = sub.add_parser("report", help="Write the execution report as JSON and Markdown")
    report.add_argument("--database", default="data/qazvin_books.sqlite3")
    report.add_argument("--json", default="reports/report.json")
    report.add_argument("--markdown", default="reports/report.md")
    report.add_argument("--export", action="append", help="Export file whose size is reported; may be repeated")
    report.add_argument("--print", action="store_true", help="Also print the Markdown report")
    report.set_defaults(func=cmd_report)

    app_db = sub.add_parser("export-app-db", help="Write a slim SQLite + FTS5 file for an offline Android app")
    app_db.add_argument("--database", default="data/qazvin_books.sqlite3")
    app_db.add_argument("--output", default="exports/qazvin_books_app.sqlite3")
    app_db.set_defaults(func=cmd_export_app_db)

    check = sub.add_parser("check-db", help="Run SQLite integrity_check and print statistics")
    check.add_argument("--database", default="data/qazvin_books.sqlite3")
    check.add_argument("--allow-missing", action="store_true", help="Exit 0 when the file does not exist")
    check.set_defaults(func=cmd_check_db)

    stats = sub.add_parser("stats", help="Show local database and crawl status")
    stats.add_argument("--database", default="data/qazvin_books.sqlite3")
    stats.set_defaults(func=cmd_stats)

    search = sub.add_parser("search", help="Search the offline FTS5 index")
    search.add_argument("text")
    search.add_argument("--limit", type=int, default=30)
    search.add_argument("--database", default="data/qazvin_books.sqlite3")
    search.set_defaults(func=cmd_search)

    export = sub.add_parser("export-jsonl", help="Export metadata for an offline/mobile app")
    export.add_argument("--output", default="exports/books.jsonl")
    export.add_argument("--database", default="data/qazvin_books.sqlite3")
    export.set_defaults(func=cmd_export_jsonl)
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        code = args.func(args)
    except KeyboardInterrupt:
        print("Interrupted. Saved records remain in SQLite; rerun the same crawl to continue.", file=sys.stderr)
        code = 130
    raise SystemExit(code)
