"""Persistence pipeline for validated catalog records."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scrapy import signals

from .storage import BookStore, utc_now


class SQLiteBookPipeline:
    def __init__(self, database_path: str) -> None:
        self.database_path = database_path
        self.store: BookStore | None = None

    @classmethod
    def from_crawler(cls, crawler: Any) -> "SQLiteBookPipeline":
        pipeline = cls(crawler.settings.get("DATABASE_PATH", "data/qazvin_books.sqlite3"))
        crawler.signals.connect(pipeline.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(pipeline.spider_closed, signal=signals.spider_closed)
        return pipeline

    def spider_opened(self, spider: Any) -> None:
        self.store = BookStore(Path(self.database_path))
        self.store.connection.execute(
            "INSERT OR REPLACE INTO crawl_runs(run_id,started_at,status,spider_name,notes) VALUES(?,?,?,?,?)",
            (spider.run_id, utc_now(), "running", spider.name, "metadata-only; no holdings or files"),
        )
        self.store.connection.commit()

    def process_item(self, item: dict[str, Any], spider: Any) -> dict[str, Any]:
        if self.store is None:
            raise RuntimeError("SQLite pipeline was not initialized")
        kind = item.get("_kind", "book")
        if kind == "book":
            self.store.upsert_book(dict(item))
        elif kind == "query_started":
            self.store.connection.execute(
                "INSERT INTO search_queries(query_key,query_text,field_code,status,started_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(query_key) DO UPDATE SET query_text=excluded.query_text, field_code=excluded.field_code, "
                "status='running', started_at=excluded.started_at, finished_at=NULL, last_error=NULL",
                (item["query_key"], item["query_text"], item["field_code"], "running", utc_now()),
            )
            self.store.connection.commit()
        elif kind == "query_finished":
            self.store.connection.execute(
                "UPDATE search_queries SET status=?,result_count=?,pages_read=?,finished_at=?,last_error=? WHERE query_key=?",
                (item.get("status", "completed"), item.get("result_count"), item.get("pages_read", 0), utc_now(), item.get("error"), item["query_key"]),
            )
            self.store.connection.commit()
        return item

    def spider_closed(self, spider: Any, reason: str) -> None:
        if self.store is None:
            return
        status = "completed" if reason == "finished" else "stopped"
        self.store.connection.execute(
            "UPDATE crawl_runs SET finished_at=?,status=? WHERE run_id=?",
            (utc_now(), status, spider.run_id),
        )
        self.store.connection.commit()
        self.store.close()
