"""SQLite catalog store with idempotent upserts and an offline FTS5 index."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .normalize import fts_query, normalize_text


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class BookStore:
    def __init__(self, database_path: str | Path) -> None:
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.initialize()

    def initialize(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS books (
                id INTEGER PRIMARY KEY,
                source_key TEXT NOT NULL UNIQUE,
                source_rec_id TEXT,
                source_mfn TEXT,
                source_rnum TEXT,
                title TEXT NOT NULL,
                material_type TEXT,
                primary_author TEXT,
                publisher TEXT,
                publication_year TEXT,
                subject TEXT,
                isbn TEXT,
                issn TEXT,
                language TEXT,
                call_number TEXT,
                record_url TEXT,
                full_record_url TEXT,
                result_fields_json TEXT NOT NULL DEFAULT '{}',
                full_record_fields_json TEXT NOT NULL DEFAULT '{}',
                raw_card_html TEXT,
                raw_full_html TEXT,
                full_record_text TEXT,
                full_record_fetched INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS search_queries (
                id INTEGER PRIMARY KEY,
                query_key TEXT NOT NULL UNIQUE,
                query_text TEXT NOT NULL,
                field_code TEXT NOT NULL,
                status TEXT NOT NULL,
                result_count INTEGER,
                pages_read INTEGER NOT NULL DEFAULT 0,
                started_at TEXT,
                finished_at TEXT,
                last_error TEXT
            );

            CREATE TABLE IF NOT EXISTS query_books (
                query_key TEXT NOT NULL,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                PRIMARY KEY(query_key, book_id)
            );
            CREATE INDEX IF NOT EXISTS idx_query_books_book_id ON query_books(book_id);

            CREATE TABLE IF NOT EXISTS crawl_runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                spider_name TEXT NOT NULL,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS book_fields (
                id INTEGER PRIMARY KEY,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                scope TEXT NOT NULL,
                field_name TEXT NOT NULL,
                field_value TEXT NOT NULL,
                ordinal INTEGER NOT NULL DEFAULT 0,
                UNIQUE(book_id, scope, field_name, field_value)
            );
            CREATE INDEX IF NOT EXISTS idx_book_fields_name ON book_fields(field_name);
            CREATE INDEX IF NOT EXISTS idx_books_rec_id ON books(source_rec_id);
            CREATE INDEX IF NOT EXISTS idx_books_mfn ON books(source_mfn);

            CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
                title, creators, subject, publisher, description, metadata_text,
                tokenize='unicode61 remove_diacritics 2'
            );
            """
        )
        self.connection.commit()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _field_values(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return [str(value).strip()] if str(value).strip() else []

    def upsert_book(self, record: dict[str, Any]) -> int:
        now = utc_now()
        source_key = str(record.get("source_key") or "").strip()
        title = str(record.get("title") or "").strip()
        if not source_key or not title:
            raise ValueError("book record must include source_key and title")

        existing = self.connection.execute(
            "SELECT * FROM books WHERE source_key = ?", (source_key,)
        ).fetchone()

        field_names = [
            "source_rec_id", "source_mfn", "source_rnum", "material_type", "primary_author",
            "publisher", "publication_year", "subject", "isbn", "issn", "language",
            "call_number", "record_url", "full_record_url", "raw_card_html", "raw_full_html",
            "full_record_text",
        ]
        values: dict[str, Any] = {name: record.get(name) for name in field_names}
        values["title"] = title
        values["result_fields_json"] = self._json(record.get("result_fields"))
        values["full_record_fields_json"] = self._json(record.get("full_record_fields"))
        values["full_record_fetched"] = int(bool(record.get("full_record_fetched")))

        if existing:
            # Empty values from a later search must not erase richer data already collected.
            for name in field_names:
                if values[name] in (None, ""):
                    values[name] = existing[name]
            if not record.get("result_fields"):
                values["result_fields_json"] = existing["result_fields_json"]
            if not record.get("full_record_fields"):
                values["full_record_fields_json"] = existing["full_record_fields_json"]
            if not record.get("full_record_fetched"):
                values["full_record_fetched"] = existing["full_record_fetched"]
            first_seen = existing["first_seen_at"]
            book_id = int(existing["id"])
        else:
            first_seen = now
            book_id = -1

        columns = [
            "source_rec_id", "source_mfn", "source_rnum", "title", "material_type",
            "primary_author", "publisher", "publication_year", "subject", "isbn", "issn",
            "language", "call_number", "record_url", "full_record_url", "result_fields_json",
            "full_record_fields_json", "raw_card_html", "raw_full_html", "full_record_text",
            "full_record_fetched", "first_seen_at", "last_seen_at", "updated_at",
        ]
        row_values = [
            values.get(col) if col not in {"first_seen_at", "last_seen_at", "updated_at"} else None
            for col in columns
        ]
        if existing:
            self.connection.execute(
                "UPDATE books SET " + ",".join(f"{col}=?" for col in columns[:-3]) +
                ", last_seen_at=?, updated_at=? WHERE id=?",
                row_values[:-3] + [now, now, book_id],
            )
        else:
            self.connection.execute(
                "INSERT INTO books(source_key," + ",".join(columns) + ") VALUES (" +
                ",".join("?" for _ in range(len(columns) + 1)) + ")",
                [source_key] + [
                    first_seen if col == "first_seen_at" else now if col in {"last_seen_at", "updated_at"} else values.get(col)
                    for col in columns
                ],
            )
            book_id = int(
                self.connection.execute("SELECT id FROM books WHERE source_key=?", (source_key,)).fetchone()[0]
            )

        query_key = str(record.get("query_key") or "").strip()
        if query_key:
            self.connection.execute(
                "INSERT OR IGNORE INTO query_books(query_key,book_id) VALUES(?,?)",
                (query_key, book_id),
            )

        self.connection.execute("DELETE FROM book_fields WHERE book_id=?", (book_id,))
        for scope, field_json in (
            ("result", values.get("result_fields_json")),
            ("full_record", values.get("full_record_fields_json")),
        ):
            try:
                fields = json.loads(field_json or "{}")
            except json.JSONDecodeError:
                fields = {}
            for key, raw_values in fields.items():
                for ordinal, value in enumerate(self._field_values(raw_values)):
                    self.connection.execute(
                        "INSERT OR IGNORE INTO book_fields(book_id,scope,field_name,field_value,ordinal) VALUES(?,?,?,?,?)",
                        (book_id, scope, str(key), value, ordinal),
                    )

        full_fields = json.loads(values.get("full_record_fields_json") or "{}")
        result_fields = json.loads(values.get("result_fields_json") or "{}")
        description = " ".join(self._field_values(full_fields.get("abstract")))
        if not description:
            description = " ".join(self._field_values(full_fields.get("description")))
        creators = " ".join(
            [str(values.get("primary_author") or "")]
            + self._field_values(full_fields.get("primary_author"))
            + self._field_values(full_fields.get("authors"))
        )
        metadata_text = " ".join(
            [str(v) for v in result_fields.values()]
            + [str(v) for v in full_fields.values()]
            + [str(values.get(k) or "") for k in ("isbn", "issn", "call_number", "language", "publication_year")]
        )
        self.connection.execute("DELETE FROM books_fts WHERE rowid=?", (book_id,))
        self.connection.execute(
            "INSERT INTO books_fts(rowid,title,creators,subject,publisher,description,metadata_text) VALUES(?,?,?,?,?,?,?)",
            (
                book_id,
                normalize_text(title),
                normalize_text(creators),
                normalize_text(" ".join(self._field_values(values.get("subject")) + self._field_values(full_fields.get("subject")))),
                normalize_text(str(values.get("publisher") or "")),
                normalize_text(description + " " + str(values.get("full_record_text") or "")),
                normalize_text(metadata_text),
            ),
        )
        self.connection.commit()
        return book_id

    def search(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        expression = fts_query(query)
        if not expression:
            return []
        rows = self.connection.execute(
            "SELECT b.*, bm25(books_fts) AS score FROM books_fts "
            "JOIN books b ON b.id=books_fts.rowid "
            "WHERE books_fts MATCH ? ORDER BY score LIMIT ?",
            (expression, max(1, min(limit, 500))),
        ).fetchall()
        return [dict(row) for row in rows]

    def stats(self) -> dict[str, int]:
        return {
            "books": int(self.connection.execute("SELECT COUNT(*) FROM books").fetchone()[0]),
            "full_records": int(self.connection.execute("SELECT COUNT(*) FROM books WHERE full_record_fetched=1").fetchone()[0]),
            "queries": int(self.connection.execute("SELECT COUNT(*) FROM search_queries").fetchone()[0]),
            "successful_queries": int(self.connection.execute("SELECT COUNT(*) FROM search_queries WHERE status='completed'").fetchone()[0]),
        }

    def has_pending_full_records(self, query_key: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM query_books qb JOIN books b ON b.id=qb.book_id "
            "WHERE qb.query_key=? AND b.full_record_url IS NOT NULL "
            "AND b.full_record_fetched=0 LIMIT 1",
            (query_key,),
        ).fetchone()
        return row is not None

    def close(self) -> None:
        self.connection.close()
