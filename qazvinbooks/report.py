"""Execution report (JSON + Markdown) built from the database and the last crawl run."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .storage import BookStore, utc_now


def _size(path: Path | None) -> int | None:
    if path is None or not path.exists():
        return None
    total = path.stat().st_size
    for suffix in ("-wal", "-shm"):
        extra = Path(str(path) + suffix)
        if extra.exists():
            total += extra.stat().st_size
    return total


def build_report(database: str | Path, exports: list[str | Path] | None = None, run_id: str | None = None) -> dict[str, Any]:
    database = Path(database)
    store = BookStore(database)
    try:
        if run_id:
            run = store.connection.execute("SELECT * FROM crawl_runs WHERE run_id=?", (run_id,)).fetchone()
        else:
            run = store.connection.execute("SELECT * FROM crawl_runs ORDER BY started_at DESC LIMIT 1").fetchone()
        run_stats: dict[str, Any] = json.loads(run["stats_json"]) if run and run["stats_json"] else {}
        db_stats = store.stats()
        queries = [dict(r) for r in store.connection.execute(
            "SELECT query_text, status, result_count, pages_read, last_page_index, last_error FROM search_queries ORDER BY id")]
        if run:
            run_queries = {r[0] for r in store.connection.execute(
                "SELECT query_text FROM search_queries WHERE last_run_id=? AND status='completed'", (run["run_id"],))}
        else:
            run_queries = set()
        failures_by_kind = {r[0]: r[1] for r in store.connection.execute(
            "SELECT kind, COUNT(*) FROM failed_records WHERE resolved_at IS NULL GROUP BY kind")}
        missing = {}
        for row in store.connection.execute("SELECT missing_fields_json FROM books WHERE missing_fields_json!='[]'"):
            for name in json.loads(row[0]):
                missing[name] = missing.get(name, 0) + 1
        duplicates = store.duplicate_groups()
    finally:
        store.close()

    export_sizes = {str(p): _size(Path(p)) for p in (exports or [])}
    discovered = int(run_stats.get("records_discovered", 0))
    report: dict[str, Any] = {
        "generated_at": utc_now(),
        "run": {
            "run_id": run["run_id"] if run else None,
            "status": run["status"] if run else None,
            "finish_reason": run["finish_reason"] if run else None,
            "started_at": run["started_at"] if run else None,
            "finished_at": run["finished_at"] if run else None,
            "blocked_reason": run_stats.get("blocked_reason"),
        },
        "this_run": {
            "total_records_discovered": discovered,
            "new_records": int(run_stats.get("records_new", 0)),
            "updated_records": int(run_stats.get("records_updated", 0)),
            "unchanged_records": int(run_stats.get("records_unchanged", 0)),
            "records_seen_again": int(run_stats.get("records_seen_again", 0)),
            "failed_records": sum(int(v) for k, v in run_stats.items() if k.startswith("failed_")),
            "incomplete_records": int(run_stats.get("incomplete_records_this_run", 0)),
            "full_records_skipped_unchanged": int(run_stats.get("full_records_skipped", 0)),
            "search_terms_completed": sorted(run_queries),
            "pages_processed": int(run_stats.get("pages_processed", 0)),
            "http_requests": int(run_stats.get("requests", 0)),
            "http_403": int(run_stats.get("http_403", 0)),
            "http_429": int(run_stats.get("http_429", 0)),
            "out_of_scope_requests_blocked": int(run_stats.get("scope_guard_blocked", 0)),
            "execution_duration_seconds": run_stats.get("duration_seconds"),
        },
        "database": {
            **db_stats,
            "duplicate_records": sum(g["count"] - 1 for g in duplicates),
            "missing_field_counts": missing,
            "open_failures_by_kind": failures_by_kind,
            "path": str(database),
            "size_bytes": _size(database),
        },
        "exports": export_sizes,
        "queries": queries,
    }
    return report


def _human(n: int | None) -> str:
    if n is None:
        return "—"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return str(n)


def render_markdown(report: dict[str, Any]) -> str:
    r, t, d = report["run"], report["this_run"], report["database"]
    lines = [
        "# گزارش اجرای خزشگر کتابخانه قزوین",
        "",
        f"- زمان تولید گزارش (UTC): `{report['generated_at']}`",
        f"- وضعیت اجرا: **{r['status'] or '—'}** (`{r['finish_reason'] or '—'}`)",
    ]
    if r.get("blocked_reason"):
        lines.append(f"- ⚠️ مسدود شد: {r['blocked_reason']}")
    lines += [
        "",
        "## این اجرا",
        "",
        "| شاخص | مقدار |",
        "|---|---|",
        f"| کل رکوردهای کشف‌شده | {t['total_records_discovered']} |",
        f"| رکوردهای جدید | {t['new_records']} |",
        f"| رکوردهای به‌روزشده (تغییر محتوا) | {t['updated_records']} |",
        f"| رکوردهای بدون تغییر | {t['unchanged_records']} |",
        f"| رکوردهای تکراری در همین اجرا | {t['records_seen_again']} |",
        f"| رکوردهای ناموفق | {t['failed_records']} |",
        f"| رکوردهای ناقص | {t['incomplete_records']} |",
        f"| فرم کامل دانلودنشده چون تغییری نداشت | {t['full_records_skipped_unchanged']} |",
        f"| عبارت‌های جستجوی تکمیل‌شده | {len(t['search_terms_completed'])} |",
        f"| صفحه‌های پردازش‌شده | {t['pages_processed']} |",
        f"| درخواست‌های HTTP | {t['http_requests']} |",
        f"| پاسخ 403 / 429 | {t['http_403']} / {t['http_429']} |",
        f"| مدت اجرا (ثانیه) | {t['execution_duration_seconds'] if t['execution_duration_seconds'] is not None else '—'} |",
        "",
        "## پایگاه داده",
        "",
        "| شاخص | مقدار |",
        "|---|---|",
        f"| کل کتاب‌ها | {d['books']} |",
        f"| دارای فرم کامل | {d['full_records']} |",
        f"| ناقص | {d['incomplete_records']} |",
        f"| ISBN نامعتبر | {d['invalid_isbn_records']} |",
        f"| گروه‌های تکراری احتمالی | {d['duplicate_groups']} |",
        f"| خطاهای باز | {d['open_failures']} |",
        f"| حجم پایگاه داده | {_human(d['size_bytes'])} |",
    ]
    for path, size in report["exports"].items():
        lines.append(f"| حجم `{Path(path).name}` | {_human(size)} |")
    if t["search_terms_completed"]:
        lines += ["", "## عبارت‌های تکمیل‌شده در این اجرا", ""]
        lines += [f"- {q}" for q in t["search_terms_completed"]]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], json_path: str | Path, md_path: str | Path) -> None:
    json_path, md_path = Path(json_path), Path(md_path)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
