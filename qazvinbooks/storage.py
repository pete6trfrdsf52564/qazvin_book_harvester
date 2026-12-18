"""SQLite catalog store: relational schema, crawl state, FTS5 index and exports.

Design notes
------------
* Every write goes through :meth:`BookStore.transaction` (``BEGIN IMMEDIATE``), so a crash
  or a cancelled workflow leaves either the old or the new state, never a half-written one.
* WAL journal mode lets the spider read crawl state while the pipeline writes.
* Records are never silently discarded: incomplete ones are stored with quality flags.
* Raw source responses are kept in ``raw_responses`` (deduplicated by hash) for future
  parser improvements. The slim app export leaves them out.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .normalize import fts_query, normalize_text
from .quality import assess, content_hash, duplicate_fingerprint, enrich, stable_id

SCHEMA_VERSION = 2


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(text: str | None) -> str | None:
    if not text:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def card_hash(record: dict[str, Any]) -> str:
    """Hash of what the result card shows. If it changes, the full record is re-fetched."""
    payload = {"title": record.get("title"), "fields": record.get("result_fields") or {},
               "call_number": record.get("call_number"), "material_type": record.get("material_type")}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY,
    stable_id TEXT,
    source_key TEXT NOT NULL UNIQUE,
    source_server TEXT,
    source_db_id TEXT,
    source_rec_id TEXT,
    source_mfn TEXT,
    source_rnum TEXT,
    title TEXT NOT NULL,
    title_normalized TEXT,
    subtitle TEXT,
    material_type TEXT,
    primary_author TEXT,
    publisher TEXT,
    publication_place TEXT,
    publication_year TEXT,
    year_int INTEGER,
    edition TEXT,
    subject TEXT,
    isbn TEXT,
    isbn_normalized TEXT,
    isbn_valid INTEGER NOT NULL DEFAULT 0,
    issn TEXT,
    language TEXT,
    description TEXT,
    abstract TEXT,
    physical_description TEXT,
    page_count INTEGER,
    call_number TEXT,
    record_url TEXT,
    full_record_url TEXT,
    result_fields_json TEXT NOT NULL DEFAULT '{}',
    full_record_fields_json TEXT NOT NULL DEFAULT '{}',
    raw_card_html TEXT,
    raw_full_html TEXT,
    full_record_text TEXT,
    full_record_fetched INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    card_hash TEXT,
    dup_fingerprint TEXT,
    quality_flags_json TEXT NOT NULL DEFAULT '[]',
    missing_fields_json TEXT NOT NULL DEFAULT '[]',
    is_complete INTEGER NOT NULL DEFAULT 0,
    first_query_text TEXT,
    extracted_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_run_id TEXT
);

CREATE TABLE IF NOT EXISTS authors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_normalized TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS book_authors (
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES authors(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(book_id, author_id)
);
CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_normalized TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS book_subjects (
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(book_id, subject_id)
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

CREATE TABLE IF NOT EXISTS raw_responses (
    id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    url TEXT,
    body_sha256 TEXT NOT NULL,
    body TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(book_id, kind, body_sha256)
);

CREATE TABLE IF NOT EXISTS book_changes (
    id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    run_id TEXT,
    old_hash TEXT,
    new_hash TEXT,
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_queries (
    id INTEGER PRIMARY KEY,
    query_key TEXT NOT NULL UNIQUE,
    query_text TEXT NOT NULL,
    field_code TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    result_count INTEGER,
    pages_read INTEGER NOT NULL DEFAULT 0,
    last_page_index INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    finished_at TEXT,
    last_error TEXT,
    last_run_id TEXT
);

CREATE TABLE IF NOT EXISTS query_books (
    query_key TEXT NOT NULL,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    PRIMARY KEY(query_key, book_id)
);

CREATE TABLE IF NOT EXISTS crawl_pages (
    query_key TEXT NOT NULL,
    page_index INTEGER NOT NULL,
    start_index INTEGER,
    end_index INTEGER,
    records INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    run_id TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(query_key, page_index)
);

CREATE TABLE IF NOT EXISTS failed_records (
    id INTEGER PRIMARY KEY,
    source_key TEXT,
    query_key TEXT,
    kind TEXT NOT NULL,
    url TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 1,
    first_failed_at TEXT NOT NULL,
    last_failed_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE(source_key, kind)
);

CREATE TABLE IF NOT EXISTS crawl_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    spider_name TEXT NOT NULL,
    notes TEXT,
    finish_reason TEXT,
    environment_json TEXT NOT NULL DEFAULT '{}',
    stats_json TEXT NOT NULL DEFAULT '{}'
);

CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
    title, creators, subject, publisher, description, metadata_text,
    tokenize='unicode61 remove_diacritics 2'
);
"""

_INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_books_stable_id ON books(stable_id);
CREATE INDEX IF NOT EXISTS idx_books_title_norm ON books(title_normalized);
CREATE INDEX IF NOT EXISTS idx_books_isbn_norm ON books(isbn_normalized);
CREATE INDEX IF NOT EXISTS idx_books_dup ON books(dup_fingerprint);
CREATE INDEX IF NOT EXISTS idx_books_rec_id ON books(source_rec_id);
CREATE INDEX IF NOT EXISTS idx_books_mfn ON books(source_mfn);
CREATE INDEX IF NOT EXISTS idx_books_year ON books(year_int);
CREATE INDEX IF NOT EXISTS idx_query_books_book_id ON query_books(book_id);
CREATE INDEX IF NOT EXISTS idx_book_fields_name ON book_fields(field_name);
CREATE INDEX IF NOT EXISTS idx_book_authors_author ON book_authors(author_id);
CREATE INDEX IF NOT EXISTS idx_book_subjects_subject ON book_subjects(subject_id);
CREATE INDEX IF NOT EXISTS idx_failed_open ON failed_records(resolved_at);
"""

# Columns added after the first release; applied with ALTER TABLE on older databases.
_V2_COLUMNS = {
    "books": {
        "stable_id": "TEXT", "source_server": "TEXT", "source_db_id": "TEXT",
        "title_normalized": "TEXT", "subtitle": "TEXT", "publication_place": "TEXT",
        "year_int": "INTEGER", "edition": "TEXT", "isbn_normalized": "TEXT",
        "isbn_valid": "INTEGER NOT NULL DEFAULT 0", "description": "TEXT", "abstract": "TEXT",
        "physical_description": "TEXT", "page_count": "INTEGER", "content_hash": "TEXT",
        "card_hash": "TEXT", "dup_fingerprint": "TEXT",
        "quality_flags_json": "TEXT NOT NULL DEFAULT '[]'",
        "missing_fields_json": "TEXT NOT NULL DEFAULT '[]'",
        "is_complete": "INTEGER NOT NULL DEFAULT 0", "first_query_text": "TEXT",
        "extracted_at": "TEXT", "last_run_id": "TEXT",
    },
    "search_queries": {
        "params_json": "TEXT NOT NULL DEFAULT '{}'", "last_page_index": "INTEGER",
        "attempts": "INTEGER NOT NULL DEFAULT 0", "last_run_id": "TEXT",
    },
    "crawl_runs": {
        "finish_reason": "TEXT", "environment_json": "TEXT NOT NULL DEFAULT '{}'",
        "stats_json": "TEXT NOT NULL DEFAULT '{}'",
    },
}

_BOOK_COLUMNS = [
    "stable_id", "source_server", "source_db_id", "source_rec_id", "source_mfn", "source_rnum",
    "title", "title_normalized", "subtitle", "material_type", "primary_author", "publisher",
    "publication_place", "publication_year", "year_int", "edition", "subject", "isbn",
    "isbn_normalized", "isbn_valid", "issn", "language", "description", "abstract",
    "physical_description", "page_count", "call_number", "record_url", "full_record_url",
    "result_fields_json", "full_record_fields_json", "full_record_text", "full_record_fetched",
    "content_hash", "card_hash", "dup_fingerprint", "quality_flags_json", "missing_fields_json",
    "is_complete", "first_query_text", "extracted_at", "last_run_id",
]

# Columns whose empty value in a later, poorer response must not erase stored data.
_KEEP_IF_EMPTY = {
    "source_server", "source_db_id", "source_rec_id", "source_mfn", "source_rnum", "subtitle",
    "material_type", "primary_author", "publisher", "publication_place", "publication_year",
    "edition", "subject", "isbn", "issn", "language", "description", "abstract",
    "physical_description", "page_count", "call_number", "record_url", "full_record_url",
    "full_record_text", "first_query_text",
}


class StoreLockedError(RuntimeError):
    """Another process holds the crawl lock for this database."""


class BookStore:
    def __init__(self, database_path: str | Path, readonly: bool = False) -> None:
        self.path = Path(database_path)
        self.readonly = readonly
        if readonly:
            uri = f"file:{self.path.resolve()}?mode=ro"
            self.connection = sqlite3.connect(uri, uri=True, timeout=60, isolation_level=None)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path, timeout=60, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self._depth = 0
        if not readonly:
            self.connection.execute("PRAGMA journal_mode=WAL")
            self.connection.execute("PRAGMA synchronous=NORMAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=60000")
        if not readonly:
            self.initialize()

    # ------------------------------------------------------------------ schema
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` transaction; nested calls become SAVEPOINTs.

        An exception rolls back only the innermost block, so one bad record never
        corrupts or discards the rest of a batch.
        """
        depth = self._depth
        if depth == 0:
            self.connection.execute("BEGIN IMMEDIATE")
        else:
            self.connection.execute(f"SAVEPOINT sp_{depth}")
        self._depth += 1
        try:
            yield self.connection
        except BaseException:
            self._depth -= 1
            try:
                if depth == 0:
                    self.connection.execute("ROLLBACK")
                else:
                    self.connection.execute(f"ROLLBACK TO sp_{depth}")
                    self.connection.execute(f"RELEASE sp_{depth}")
            except sqlite3.ProgrammingError:
                pass  # connection already closed (process shutting down); SQLite rolls back itself
            raise
        else:
            self._depth -= 1
            if depth == 0:
                self.connection.execute("COMMIT")
            else:
                self.connection.execute(f"RELEASE sp_{depth}")

    def _columns(self, table: str) -> set[str]:
        return {row[1] for row in self.connection.execute(f"PRAGMA table_info({table})")}

    def initialize(self) -> None:
        # executescript() commits implicitly, so DDL runs outside the explicit transaction.
        # Every statement is idempotent (IF NOT EXISTS), so re-running it is safe.
        self.connection.executescript(_SCHEMA)
        with self.transaction():
            for table, columns in _V2_COLUMNS.items():
                present = self._columns(table)
                for name, decl in columns.items():
                    if name not in present:
                        self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.connection.executescript(_INDEXES)
        with self.transaction():
            version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            if version < SCHEMA_VERSION:
                self._migrate_from_v1()
                self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.connection.execute(
                "INSERT INTO meta(key,value) VALUES('schema_version',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )

    def _migrate_from_v1(self) -> None:
        """Fill v2 columns for rows written by the first version and move raw HTML out."""
        rows = self.connection.execute(
            "SELECT id, source_key, raw_card_html, raw_full_html, record_url, full_record_url, last_seen_at "
            "FROM books WHERE stable_id IS NULL"
        ).fetchall()
        for row in rows:
            self.connection.execute("UPDATE books SET stable_id=? WHERE id=?", (stable_id(row["source_key"]), row["id"]))
            for kind, body, url in (("card", row["raw_card_html"], row["record_url"]),
                                    ("full", row["raw_full_html"], row["full_record_url"])):
                if body:
                    self.connection.execute(
                        "INSERT OR IGNORE INTO raw_responses(book_id,kind,url,body_sha256,body,fetched_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (row["id"], kind, url, _sha(body), body, row["last_seen_at"]),
                    )
            if row["source_key"].startswith("recid:"):
                # v1 keyed books by RecId, which is a per-search number. Flag for review.
                self.connection.execute(
                    "UPDATE books SET quality_flags_json=? WHERE id=?",
                    (json.dumps(["legacy_unstable_key"]), row["id"]),
                )
        self.connection.execute("UPDATE books SET raw_card_html=NULL, raw_full_html=NULL")

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _json(value: Any, empty: str = "{}") -> str:
        if value in (None, "", [], {}):
            return empty
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _field_values(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return [str(value).strip()] if str(value).strip() else []

    def _upsert_name(self, table: str, name: str) -> int:
        normalized = normalize_text(name)
        self.connection.execute(
            f"INSERT INTO {table}(name,name_normalized) VALUES(?,?) ON CONFLICT(name_normalized) DO NOTHING",
            (name, normalized),
        )
        return int(self.connection.execute(f"SELECT id FROM {table} WHERE name_normalized=?", (normalized,)).fetchone()[0])

    # ------------------------------------------------------------------ books
    def upsert_book(self, record: dict[str, Any], run_id: str | None = None) -> tuple[int, str]:
        """Insert or update one record. Returns ``(book_id, status)``.

        ``status`` is ``new``, ``updated`` (bibliographic content changed) or ``unchanged``.
        """
        now = utc_now()
        record = enrich(dict(record))
        source_key = str(record.get("source_key") or "").strip()
        title = str(record.get("title") or "").strip()
        if not source_key or not title:
            raise ValueError("book record must include source_key and title")

        with self.transaction():
            existing = self.connection.execute("SELECT * FROM books WHERE source_key=?", (source_key,)).fetchone()

            # Merge: never let a poorer response erase richer stored data.
            if existing is not None:
                old_full = json.loads(existing["full_record_fields_json"] or "{}")
                old_card = json.loads(existing["result_fields_json"] or "{}")
                if not record.get("full_record_fields") and old_full:
                    record["full_record_fields"] = old_full
                if not record.get("result_fields") and old_card:
                    record["result_fields"] = old_card
                if not record.get("full_record_fetched") and existing["full_record_fetched"]:
                    record["full_record_fetched"] = True
                for column in _KEEP_IF_EMPTY:
                    if record.get(column) in (None, "") and existing[column] not in (None, ""):
                        record[column] = existing[column]
                record = enrich(record)

            quality = assess(record)
            new_hash = content_hash(record)
            values: dict[str, Any] = {name: record.get(name) for name in _BOOK_COLUMNS}
            values.update(
                stable_id=stable_id(source_key),
                title=title,
                title_normalized=normalize_text(title),
                year_int=quality["year_int"],
                isbn_normalized=quality["isbn_normalized"],
                isbn_valid=int(quality["isbn_valid"]),
                result_fields_json=self._json(record.get("result_fields")),
                full_record_fields_json=self._json(record.get("full_record_fields")),
                full_record_fetched=int(bool(record.get("full_record_fetched"))),
                content_hash=new_hash,
                card_hash=card_hash(record),
                dup_fingerprint=duplicate_fingerprint(record),
                quality_flags_json=json.dumps(quality["flags"], ensure_ascii=False),
                missing_fields_json=json.dumps(quality["missing_fields"], ensure_ascii=False),
                is_complete=int(bool(quality["is_complete"])),
                first_query_text=(existing["first_query_text"] if existing is not None and existing["first_query_text"]
                                  else record.get("query_text")),
                last_run_id=run_id,
            )

            if existing is None:
                status = "new"
                values["extracted_at"] = now
                cols = ["source_key"] + _BOOK_COLUMNS + ["first_seen_at", "last_seen_at", "updated_at"]
                self.connection.execute(
                    f"INSERT INTO books({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
                    [source_key] + [values[c] for c in _BOOK_COLUMNS] + [now, now, now],
                )
                book_id = int(self.connection.execute("SELECT id FROM books WHERE source_key=?", (source_key,)).fetchone()[0])
            else:
                book_id = int(existing["id"])
                if existing["content_hash"] == new_hash:
                    status = "unchanged"
                    values["extracted_at"] = existing["extracted_at"] or now
                else:
                    status = "updated"
                    values["extracted_at"] = now
                    self.connection.execute(
                        "INSERT INTO book_changes(book_id,run_id,old_hash,new_hash,changed_at) VALUES(?,?,?,?,?)",
                        (book_id, run_id, existing["content_hash"], new_hash, now),
                    )
                updated_at = now if status == "updated" else existing["updated_at"]
                self.connection.execute(
                    f"UPDATE books SET {','.join(f'{c}=?' for c in _BOOK_COLUMNS)}, last_seen_at=?, updated_at=? WHERE id=?",
                    [values[c] for c in _BOOK_COLUMNS] + [now, updated_at, book_id],
                )

            query_key = str(record.get("query_key") or "").strip()
            if query_key:
                self.connection.execute(
                    "INSERT OR IGNORE INTO query_books(query_key,book_id) VALUES(?,?)", (query_key, book_id)
                )

            for kind, body, url in (("card", record.get("raw_card_html"), record.get("record_url")),
                                    ("full", record.get("raw_full_html"), record.get("full_record_url"))):
                if body:
                    self.connection.execute(
                        "INSERT OR IGNORE INTO raw_responses(book_id,kind,url,body_sha256,body,fetched_at) VALUES(?,?,?,?,?,?)",
                        (book_id, kind, url, _sha(body), body, now),
                    )
            if record.get("full_record_fetched"):
                self.connection.execute(
                    "UPDATE failed_records SET resolved_at=? WHERE source_key=? AND kind='full_record' AND resolved_at IS NULL",
                    (now, source_key),
                )

            if status != "unchanged":
                self._write_children(book_id, record, values)
        return book_id, status

    def _write_children(self, book_id: int, record: dict[str, Any], values: dict[str, Any]) -> None:
        self.connection.execute("DELETE FROM book_authors WHERE book_id=?", (book_id,))
        for ordinal, name in enumerate(record.get("authors") or []):
            author_id = self._upsert_name("authors", name)
            self.connection.execute(
                "INSERT OR IGNORE INTO book_authors(book_id,author_id,ordinal) VALUES(?,?,?)", (book_id, author_id, ordinal)
            )
        self.connection.execute("DELETE FROM book_subjects WHERE book_id=?", (book_id,))
        for ordinal, name in enumerate(record.get("subjects") or []):
            subject_id = self._upsert_name("subjects", name)
            self.connection.execute(
                "INSERT OR IGNORE INTO book_subjects(book_id,subject_id,ordinal) VALUES(?,?,?)", (book_id, subject_id, ordinal)
            )

        self.connection.execute("DELETE FROM book_fields WHERE book_id=?", (book_id,))
        rows = []
        for scope, fields in (("result", record.get("result_fields") or {}), ("full_record", record.get("full_record_fields") or {})):
            for key, raw_values in fields.items():
                for ordinal, value in enumerate(self._field_values(raw_values)):
                    rows.append((book_id, scope, str(key), value, ordinal))
        self.connection.executemany(
            "INSERT OR IGNORE INTO book_fields(book_id,scope,field_name,field_value,ordinal) VALUES(?,?,?,?,?)", rows
        )

        full_fields = record.get("full_record_fields") or {}
        result_fields = record.get("result_fields") or {}
        description = " ".join(filter(None, [record.get("abstract"), record.get("description")]))
        metadata_text = " ".join(
            [str(v) for v in result_fields.values()] + [str(v) for v in full_fields.values()]
            + [str(values.get(k) or "") for k in ("isbn", "isbn_normalized", "issn", "call_number", "language",
                                                  "publication_year", "edition", "subtitle")]
        )
        self.connection.execute("DELETE FROM books_fts WHERE rowid=?", (book_id,))
        self.connection.execute(
            "INSERT INTO books_fts(rowid,title,creators,subject,publisher,description,metadata_text) VALUES(?,?,?,?,?,?,?)",
            (
                book_id,
                normalize_text(" ".join(filter(None, [values.get("title"), record.get("subtitle")]))),
                normalize_text(" ".join(record.get("authors") or [])),
                normalize_text(" ".join(record.get("subjects") or [])),
                normalize_text(record.get("publisher") or ""),
                normalize_text(description + " " + str(record.get("full_record_text") or "")[:20000]),
                normalize_text(metadata_text),
            ),
        )

    # ------------------------------------------------------------------ crawl state
    def start_run(self, run_id: str, spider_name: str, environment: dict[str, Any] | None = None) -> None:
        with self.transaction():
            self.connection.execute(
                "INSERT OR REPLACE INTO crawl_runs(run_id,started_at,status,spider_name,notes,environment_json) VALUES(?,?,?,?,?,?)",
                (run_id, utc_now(), "running", spider_name, "metadata-only; no holdings or files",
                 json.dumps(environment or {}, ensure_ascii=False)),
            )

    def finish_run(self, run_id: str, status: str, reason: str, stats: dict[str, Any]) -> None:
        with self.transaction():
            self.connection.execute(
                "UPDATE crawl_runs SET finished_at=?,status=?,finish_reason=?,stats_json=? WHERE run_id=?",
                (utc_now(), status, reason, json.dumps(stats, ensure_ascii=False, default=str), run_id),
            )

    def mark_query_started(self, query_key: str, query_text: str, field_code: str, params: dict[str, Any], run_id: str) -> None:
        with self.transaction():
            self.connection.execute(
                "INSERT INTO search_queries(query_key,query_text,field_code,params_json,status,started_at,attempts,last_run_id) "
                "VALUES(?,?,?,?,?,?,1,?) ON CONFLICT(query_key) DO UPDATE SET query_text=excluded.query_text, "
                "field_code=excluded.field_code, params_json=excluded.params_json, status='running', "
                "started_at=excluded.started_at, finished_at=NULL, last_error=NULL, attempts=search_queries.attempts+1, "
                "last_run_id=excluded.last_run_id",
                (query_key, query_text, field_code, json.dumps(params, ensure_ascii=False, sort_keys=True), "running", utc_now(), run_id),
            )

    def mark_query_finished(self, query_key: str, status: str, result_count: int | None, pages_read: int,
                            error: str | None = None) -> None:
        with self.transaction():
            self.connection.execute(
                "UPDATE search_queries SET status=?,result_count=COALESCE(?,result_count),pages_read=MAX(pages_read,?),"
                "finished_at=?,last_error=? WHERE query_key=?",
                (status, result_count, pages_read, utc_now(), error, query_key),
            )

    def record_page(self, query_key: str, page_index: int, start: int | None, end: int | None, records: int, run_id: str) -> None:
        with self.transaction():
            self.connection.execute(
                "INSERT INTO crawl_pages(query_key,page_index,start_index,end_index,records,status,run_id,fetched_at) "
                "VALUES(?,?,?,?,?,'done',?,?) ON CONFLICT(query_key,page_index) DO UPDATE SET start_index=excluded.start_index,"
                "end_index=excluded.end_index,records=excluded.records,status='done',run_id=excluded.run_id,fetched_at=excluded.fetched_at",
                (query_key, page_index, start, end, records, run_id, utc_now()),
            )
            self.connection.execute(
                "UPDATE search_queries SET last_page_index=MAX(COALESCE(last_page_index,0),?), pages_read=MAX(pages_read,?) WHERE query_key=?",
                (page_index, page_index, query_key),
            )

    def record_failure(self, kind: str, source_key: str | None, query_key: str | None, url: str | None, error: str) -> None:
        now = utc_now()
        key = source_key or f"url:{url}"
        with self.transaction():
            self.connection.execute(
                "INSERT INTO failed_records(source_key,query_key,kind,url,error,attempts,first_failed_at,last_failed_at) "
                "VALUES(?,?,?,?,?,1,?,?) ON CONFLICT(source_key,kind) DO UPDATE SET error=excluded.error,url=excluded.url,"
                "query_key=COALESCE(excluded.query_key,failed_records.query_key),attempts=failed_records.attempts+1,"
                "last_failed_at=excluded.last_failed_at,resolved_at=NULL",
                (key, query_key, kind, url, error[:2000], now, now),
            )

    def query_row(self, query_key: str) -> sqlite3.Row | None:
        return self.connection.execute("SELECT * FROM search_queries WHERE query_key=?", (query_key,)).fetchone()

    def completed_pages(self, query_key: str) -> set[int]:
        return {int(r[0]) for r in self.connection.execute(
            "SELECT page_index FROM crawl_pages WHERE query_key=? AND status='done'", (query_key,))}

    def has_pending_full_records(self, query_key: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM query_books qb JOIN books b ON b.id=qb.book_id "
            "WHERE qb.query_key=? AND b.full_record_url IS NOT NULL AND b.full_record_fetched=0 LIMIT 1",
            (query_key,),
        ).fetchone()
        return row is not None

    def has_open_failures(self, query_key: str) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM failed_records WHERE query_key=? AND resolved_at IS NULL LIMIT 1", (query_key,)
        ).fetchone() is not None

    def fetched_card_hashes(self) -> dict[str, str]:
        """source_key -> card hash for records whose full record is already stored."""
        return {r[0]: r[1] for r in self.connection.execute(
            "SELECT source_key, card_hash FROM books WHERE full_record_fetched=1 AND card_hash IS NOT NULL")}

    def queries_needing_retry(self) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT DISTINCT q.* FROM search_queries q WHERE q.status IN ('failed','partial','running') "
            "OR EXISTS (SELECT 1 FROM failed_records f WHERE f.query_key=q.query_key AND f.resolved_at IS NULL) "
            "OR EXISTS (SELECT 1 FROM query_books qb JOIN books b ON b.id=qb.book_id WHERE qb.query_key=q.query_key "
            "AND b.full_record_url IS NOT NULL AND b.full_record_fetched=0) ORDER BY q.id"
        ).fetchall()

    # ------------------------------------------------------------------ reading
    def search(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        expression = fts_query(query)
        if not expression:
            return []
        rows = self.connection.execute(
            "SELECT b.*, bm25(books_fts, 10.0, 5.0, 3.0, 2.0, 1.0, 1.0) AS score FROM books_fts "
            "JOIN books b ON b.id=books_fts.rowid WHERE books_fts MATCH ? ORDER BY score LIMIT ?",
            (expression, max(1, min(limit, 500))),
        ).fetchall()
        return [dict(row) for row in rows]

    def duplicate_groups(self) -> list[dict[str, Any]]:
        """Groups of different source records that look like the same edition."""
        groups: list[dict[str, Any]] = []
        for basis, column, extra in (("isbn", "isbn_normalized", "AND isbn_valid=1"), ("fingerprint", "dup_fingerprint", "")):
            for row in self.connection.execute(
                f"SELECT {column} AS k, GROUP_CONCAT(source_key, ' ') AS keys, COUNT(*) AS n FROM books "
                f"WHERE {column} IS NOT NULL {extra} GROUP BY {column} HAVING COUNT(*)>1"
            ):
                groups.append({"basis": basis, "key": row["k"], "count": row["n"], "source_keys": row["keys"].split(" ")})
        return groups

    def stats(self) -> dict[str, int]:
        one = lambda sql: int(self.connection.execute(sql).fetchone()[0])  # noqa: E731
        return {
            "books": one("SELECT COUNT(*) FROM books"),
            "full_records": one("SELECT COUNT(*) FROM books WHERE full_record_fetched=1"),
            "incomplete_records": one("SELECT COUNT(*) FROM books WHERE is_complete=0"),
            "invalid_isbn_records": one("SELECT COUNT(*) FROM books WHERE quality_flags_json LIKE '%invalid_isbn%'"),
            "authors": one("SELECT COUNT(*) FROM authors"),
            "subjects": one("SELECT COUNT(*) FROM subjects"),
            "queries": one("SELECT COUNT(*) FROM search_queries"),
            "successful_queries": one("SELECT COUNT(*) FROM search_queries WHERE status='completed'"),
            "pages": one("SELECT COUNT(*) FROM crawl_pages"),
            "open_failures": one("SELECT COUNT(*) FROM failed_records WHERE resolved_at IS NULL"),
            "duplicate_groups": len(self.duplicate_groups()),
        }

    def integrity_check(self) -> str:
        return str(self.connection.execute("PRAGMA integrity_check").fetchone()[0])

    def checkpoint(self) -> None:
        """Fold the WAL into the main file so the database is a single portable file."""
        self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # ------------------------------------------------------------------ exports
    def _book_dicts(self) -> Iterator[dict[str, Any]]:
        authors: dict[int, list[str]] = {}
        for r in self.connection.execute(
            "SELECT ba.book_id, a.name FROM book_authors ba JOIN authors a ON a.id=ba.author_id ORDER BY ba.book_id, ba.ordinal"
        ):
            authors.setdefault(r[0], []).append(r[1])
        subjects: dict[int, list[str]] = {}
        for r in self.connection.execute(
            "SELECT bs.book_id, s.name FROM book_subjects bs JOIN subjects s ON s.id=bs.subject_id ORDER BY bs.book_id, bs.ordinal"
        ):
            subjects.setdefault(r[0], []).append(r[1])
        for row in self.connection.execute("SELECT * FROM books ORDER BY id"):
            item = dict(row)
            for field in ("result_fields_json", "full_record_fields_json", "quality_flags_json", "missing_fields_json"):
                try:
                    item[field.removesuffix("_json")] = json.loads(item.pop(field) or "null")
                except json.JSONDecodeError:
                    item[field.removesuffix("_json")] = None
            for raw in ("raw_card_html", "raw_full_html", "full_record_text"):
                item.pop(raw, None)
            item["authors"] = authors.get(row["id"], [])
            item["subjects"] = subjects.get(row["id"], [])
            item["provenance"] = {
                "source": "lib.qazvin.iau.ir (Nosa Simorgh)",
                "server": item.get("source_server"),
                "db_id": item.get("source_db_id"),
                "mfn": item.get("source_mfn"),
                "record_url": item.get("record_url"),
                "first_query": item.get("first_query_text"),
                "extracted_at": item.get("extracted_at"),
            }
            yield item

    def export_jsonl(self, output: str | Path) -> int:
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_suffix(output.suffix + ".tmp")
        count = 0
        with tmp.open("w", encoding="utf-8") as handle:
            for item in self._book_dicts():
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
                count += 1
        os.replace(tmp, output)
        return count

    def export_app_db(self, output: str | Path) -> int:
        """Write a slim, read-only friendly SQLite file for an offline Android app.

        It has books, authors, subjects and the FTS5 index, without raw HTML or crawl state.
        Android's bundled SQLite supports FTS5 on API 24+ when built with it; the README
        explains the options.
        """
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_suffix(output.suffix + ".tmp")
        if tmp.exists():
            tmp.unlink()
        self.checkpoint()
        target = sqlite3.connect(tmp)
        try:
            target.executescript(
                """
                PRAGMA journal_mode=DELETE;
                CREATE TABLE android_metadata (locale TEXT);
                INSERT INTO android_metadata VALUES ('fa_IR');
                CREATE TABLE books (
                    id INTEGER PRIMARY KEY, stable_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
                    title_normalized TEXT, subtitle TEXT, material_type TEXT, primary_author TEXT,
                    publisher TEXT, publication_place TEXT, publication_year TEXT, year_int INTEGER,
                    edition TEXT, subject TEXT, isbn TEXT, isbn_normalized TEXT, issn TEXT,
                    language TEXT, description TEXT, abstract TEXT, physical_description TEXT,
                    page_count INTEGER, call_number TEXT, record_url TEXT, source_mfn TEXT,
                    is_complete INTEGER NOT NULL DEFAULT 0, extracted_at TEXT
                );
                CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_normalized TEXT NOT NULL UNIQUE);
                CREATE TABLE book_authors (book_id INTEGER NOT NULL, author_id INTEGER NOT NULL, ordinal INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(book_id, author_id));
                CREATE TABLE subjects (id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_normalized TEXT NOT NULL UNIQUE);
                CREATE TABLE book_subjects (book_id INTEGER NOT NULL, subject_id INTEGER NOT NULL, ordinal INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(book_id, subject_id));
                CREATE VIRTUAL TABLE books_fts USING fts5(title, creators, subject, publisher, description, metadata_text, tokenize='unicode61 remove_diacritics 2');
                """
            )
            cols = ["id", "stable_id", "title", "title_normalized", "subtitle", "material_type", "primary_author",
                    "publisher", "publication_place", "publication_year", "year_int", "edition", "subject", "isbn",
                    "isbn_normalized", "issn", "language", "description", "abstract", "physical_description",
                    "page_count", "call_number", "record_url", "source_mfn", "is_complete", "extracted_at"]
            rows = self.connection.execute(f"SELECT {','.join(cols)} FROM books ORDER BY id").fetchall()
            target.executemany(f"INSERT INTO books({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
                               [tuple(r) for r in rows])
            for table, cols2 in (("authors", "id,name,name_normalized"), ("subjects", "id,name,name_normalized"),
                                 ("book_authors", "book_id,author_id,ordinal"), ("book_subjects", "book_id,subject_id,ordinal")):
                data = self.connection.execute(f"SELECT {cols2} FROM {table}").fetchall()
                target.executemany(f"INSERT INTO {table}({cols2}) VALUES({','.join('?' for _ in cols2.split(','))})",
                                   [tuple(r) for r in data])
            fts = self.connection.execute(
                "SELECT rowid,title,creators,subject,publisher,description,metadata_text FROM books_fts").fetchall()
            target.executemany("INSERT INTO books_fts(rowid,title,creators,subject,publisher,description,metadata_text) "
                               "VALUES(?,?,?,?,?,?,?)", [tuple(r) for r in fts])
            target.executescript(
                """
                CREATE INDEX idx_books_title_norm ON books(title_normalized);
                CREATE INDEX idx_books_isbn_norm ON books(isbn_normalized);
                CREATE INDEX idx_books_year ON books(year_int);
                CREATE INDEX idx_book_authors_author ON book_authors(author_id);
                CREATE INDEX idx_book_subjects_subject ON book_subjects(subject_id);
                INSERT INTO books_fts(books_fts) VALUES('optimize');
                """
            )
            target.commit()
            target.execute("VACUUM")
        finally:
            target.close()
        os.replace(tmp, output)
        return len(rows)

    def close(self) -> None:
        if not self.readonly:
            try:
                self.checkpoint()
            except sqlite3.Error:
                pass
        self.connection.close()


@contextmanager
def crawl_lock(database_path: str | Path) -> Iterator[None]:
    """Exclusive process lock so two crawls never write the same database at once."""
    lock_path = Path(str(database_path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "w")
    try:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:  # Windows: msvcrt fallback
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise StoreLockedError(f"Database is locked by another crawl: {lock_path}") from exc
        except OSError as exc:
            raise StoreLockedError(f"Database is locked by another crawl: {lock_path}") from exc
        handle.write(str(os.getpid()))
        handle.flush()
        yield
    finally:
        handle.close()
        try:
            lock_path.unlink()
        except OSError:
            pass
