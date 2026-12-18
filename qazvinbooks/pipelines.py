"""Persistence pipeline: batched SQLite transactions plus per-run statistics."""

from __future__ import annotations

import logging
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

from scrapy import signals

from .storage import BookStore

logger = logging.getLogger(__name__)


class SQLiteBookPipeline:
    """Writes items in batches. Each batch is one ``BEGIN IMMEDIATE`` transaction.

    If the process is killed mid-batch, SQLite rolls the open batch back and the database
    stays consistent; the next run simply re-reads those records.
    """

    def __init__(self, database_path: str, batch_size: int = 50) -> None:
        self.database_path = database_path
        self.batch_size = max(1, batch_size)
        self.store: BookStore | None = None
        self.counts: Counter[str] = Counter()
        self._tx: Any = None
        self._pending = 0
        self._last_commit = time.monotonic()
        self._seen_this_run: set[str] = set()
        self._incomplete_keys: set[str] = set()
        self.started = time.monotonic()

    @classmethod
    def from_crawler(cls, crawler: Any) -> "SQLiteBookPipeline":
        pipeline = cls(
            crawler.settings.get("DATABASE_PATH", "data/qazvin_books.sqlite3"),
            crawler.settings.getint("SQLITE_BATCH_SIZE", 50),
        )
        pipeline.crawler = crawler
        crawler.signals.connect(pipeline.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(pipeline.spider_closed, signal=signals.spider_closed)
        return pipeline

    # --------------------------------------------------------------- batching
    def _begin(self) -> None:
        if self._tx is None and self.store is not None:
            self._tx = self.store.transaction()
            self._tx.__enter__()

    def _commit(self) -> None:
        if self._tx is not None:
            tx, self._tx = self._tx, None
            tx.__exit__(None, None, None)
        self._pending = 0
        self._last_commit = time.monotonic()

    def _maybe_commit(self) -> None:
        self._pending += 1
        if self._pending >= self.batch_size or time.monotonic() - self._last_commit > 10:
            self._commit()

    # --------------------------------------------------------------- signals
    def spider_opened(self, spider: Any = None) -> None:
        spider = spider or self.crawler.spider
        self.store = BookStore(Path(self.database_path))
        environment = {
            "github_run_id": os.environ.get("GITHUB_RUN_ID"),
            "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "github_workflow": os.environ.get("GITHUB_WORKFLOW"),
            "runner": os.environ.get("RUNNER_NAME"),
            "proxy_configured": bool(os.environ.get("QB_PROXY_URL")),
        }
        self.store.start_run(spider.run_id, spider.name, environment)

    def process_item(self, item: dict[str, Any], spider: Any = None) -> dict[str, Any]:
        if self.store is None:
            raise RuntimeError("SQLite pipeline was not initialized")
        spider = spider or self.crawler.spider
        kind = item.get("_kind", "book")
        if kind == "book":
            self._begin()
            record = {k: v for k, v in dict(item).items() if not k.startswith("_")}
            key = record["source_key"]
            try:
                _, status = self.store.upsert_book(record, run_id=spider.run_id)
            except Exception as exc:  # keep crawling; the record is listed for retry
                logger.exception("Could not store record %s", key)
                self._commit()
                self.store.record_failure("store", key, record.get("query_key"), record.get("full_record_url"), str(exc))
                self.counts["failed_store"] += 1
                return item
            if key in self._seen_this_run:
                # Same source record reached again (another search term or the full record).
                self.counts["records_seen_again"] += 1
                if status == "updated":
                    self.counts["records_enriched"] += 1
            else:
                self._seen_this_run.add(key)
                self.counts["records_discovered"] += 1
                self.counts[f"records_{status}"] += 1
            if record.get("full_record_url") and not record.get("full_record_fetched"):
                self._incomplete_keys.add(key)
            else:
                self._incomplete_keys.discard(key)
            self._maybe_commit()
        else:
            # State changes are committed at once so a crash never loses crawl progress.
            self._commit()
            if kind == "query_started":
                self.store.mark_query_started(item["query_key"], item["query_text"], item["field_code"],
                                              item.get("params", {}), spider.run_id)
            elif kind == "query_finished":
                self.store.mark_query_finished(item["query_key"], item.get("status", "completed"),
                                               item.get("result_count"), item.get("pages_read", 0), item.get("error"))
                self.counts[f"queries_{item.get('status', 'completed')}"] += 1
            elif kind == "page":
                self.store.record_page(item["query_key"], item["page_index"], item.get("start"), item.get("end"),
                                       item.get("records", 0), spider.run_id)
                self.counts["pages_processed"] += 1
            elif kind == "failure":
                self.store.record_failure(item["failure_kind"], item.get("source_key"), item.get("query_key"),
                                          item.get("url"), item.get("error", ""))
                self.counts[f"failed_{item['failure_kind']}"] += 1
        return item

    def spider_closed(self, spider: Any = None, reason: str = "finished") -> None:
        if self.store is None:
            return
        spider = spider or self.crawler.spider
        try:
            self._commit()
        except Exception:  # pragma: no cover - logged, then the run is marked failed
            logger.exception("Final commit failed")
            reason = "commit_failed"
        blocked = getattr(spider, "blocked_reason", None)
        if blocked:
            status = "blocked"
        elif reason == "finished":
            status = "completed"
        elif reason in {"shutdown", "closespider_timeout", "cancelled"}:
            status = "interrupted"
        else:
            status = "stopped"
        crawler_stats = self.crawler.stats.get_stats() if getattr(self, "crawler", None) else {}
        stats = dict(self.counts)
        stats.update(
            incomplete_records_this_run=len(self._incomplete_keys),
            full_records_skipped=getattr(spider, "full_records_skipped", 0),
            requests=crawler_stats.get("downloader/request_count", 0),
            responses=crawler_stats.get("downloader/response_count", 0),
            http_403=crawler_stats.get("downloader/response_status_count/403", 0),
            http_429=crawler_stats.get("downloader/response_status_count/429", 0),
            scope_guard_blocked=crawler_stats.get("scope_guard/blocked_url", 0),
            duration_seconds=round(time.monotonic() - self.started, 1),
            blocked_reason=blocked,
        )
        self.store.finish_run(spider.run_id, status, reason, stats)
        self.store.close()
        self.store = None
