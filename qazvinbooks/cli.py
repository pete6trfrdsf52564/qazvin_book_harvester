"""Command-line interface for crawling and querying the offline catalog."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings

from .normalize import normalize_text
from .spiders.simorgh import FIELD_CODES, SimorghBooksSpider
from .storage import BookStore


def _read_queries(args: argparse.Namespace) -> list[str]:
    queries: list[str] = []
    for query in args.query or []:
        if query.strip():
            queries.append(query.strip())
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


def cmd_crawl(args: argparse.Namespace) -> int:
    queries = _read_queries(args)
    if not queries:
        print("At least one --query or --terms-file entry is required.", file=sys.stderr)
        return 2

    db_path = Path(args.database)
    os.environ.setdefault("SCRAPY_SETTINGS_MODULE", "qazvinbooks.settings")
    settings = get_project_settings()
    settings.set("DATABASE_PATH", str(db_path.resolve()), priority="cmdline")
    settings.set("DOWNLOAD_DELAY", args.delay, priority="cmdline")
    settings.set("CONCURRENT_REQUESTS", args.concurrency, priority="cmdline")
    settings.set("CONCURRENT_REQUESTS_PER_DOMAIN", args.concurrency, priority="cmdline")
    settings.set("AUTOTHROTTLE_TARGET_CONCURRENCY", max(0.1, min(args.concurrency / 2, 1.0)), priority="cmdline")
    settings.set("ROBOTSTXT_OBEY", not args.ignore_robots, priority="cmdline")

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
        database_path=str(db_path.resolve()),
    )
    process.start(stop_after_crawl=True)
    print(f"\nDatabase: {db_path.resolve()}")
    try:
        store = BookStore(db_path)
        print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
        store.close()
    except Exception as exc:
        print(f"Could not read database statistics: {exc}", file=sys.stderr)
    return 0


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
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        rows = store.connection.execute("SELECT * FROM books ORDER BY id").fetchall()
        with output.open("w", encoding="utf-8") as handle:
            for row in rows:
                item: dict[str, Any] = dict(row)
                for field in ("result_fields_json", "full_record_fields_json"):
                    try:
                        item[field.removesuffix("_json")] = json.loads(item.pop(field) or "{}")
                    except json.JSONDecodeError:
                        item[field.removesuffix("_json")] = {}
                # Raw HTML is retained in SQLite but omitted from portable app exports by default.
                item.pop("raw_card_html", None)
                item.pop("raw_full_html", None)
                item.pop("full_record_text", None)
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"Exported {len(rows)} records to {output.resolve()}")
    finally:
        store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qazvin-books",
        description="Harvest bibliographic metadata from the Qazvin Simorgh catalog and build an offline SQLite/FTS5 database.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    crawl = sub.add_parser("crawl", help="Search the catalog and harvest book metadata")
    crawl.add_argument("--query", action="append", help="Search term; may be repeated")
    crawl.add_argument("--terms-file", help="UTF-8 text file with one search term per line")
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
    crawl.add_argument("--database", default="data/qazvin_books.sqlite3")
    crawl.add_argument("--delay", type=float, default=2.0)
    crawl.add_argument("--concurrency", type=int, choices=[1, 2], default=1)
    crawl.add_argument("--ignore-robots", action="store_true", help="Not recommended; only use with explicit authorization")
    crawl.set_defaults(func=cmd_crawl)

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


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        code = args.func(args)
    except KeyboardInterrupt:
        print("Interrupted. Saved records remain in SQLite; rerun the same crawl to continue.", file=sys.stderr)
        code = 130
    raise SystemExit(code)
