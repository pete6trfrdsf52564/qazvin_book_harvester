import json
import sqlite3
from pathlib import Path

import pytest

from qazvinbooks.storage import BookStore, StoreLockedError, crawl_lock


def _book(**extra):
    base = {
        "source_key": "simorgh:ghazvinuni:1:100",
        "source_mfn": "100",
        "query_key": "query-1",
        "query_text": "پایتون",
        "full_record_url": "https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_RQ=FullRec&RecId=1",
        "title": "آموزش پايتون مقدماتي",
        "primary_author": "علی نمونه",
        "publisher": "نشر نمونه",
        "publication_year": "۱۴۰۲",
        "result_fields": {"subject": "برنامه نویسی"},
        "raw_card_html": "<tr>card</tr>",
    }
    base.update(extra)
    return base


def test_upsert_and_fts_search(tmp_path: Path):
    store = BookStore(tmp_path / "books.sqlite3")
    try:
        book_id, status = store.upsert_book(_book())
        assert book_id > 0 and status == "new"
        results = store.search("پایتون")  # Persian ی finds Arabic ي in the source
        assert len(results) == 1 and results[0]["source_key"] == "simorgh:ghazvinuni:1:100"
        assert store.has_pending_full_records("query-1") is True
        assert store.has_pending_full_records("query-2") is False

        _, status = store.upsert_book(_book(full_record_fetched=True,
                                            full_record_fields={"isbn": "978-0-306-40615-7", "edition": "ویرایش دوم",
                                                                "physical_description": "۳۲۰ ص."},
                                            full_record_text="کتاب آموزش برنامه نویسی پایتون"))
        assert status == "updated"
        assert store.stats()["books"] == 1
        assert store.stats()["full_records"] == 1
        assert store.has_pending_full_records("query-1") is False
        row = store.connection.execute("SELECT * FROM books").fetchone()
        assert row["isbn_normalized"] == "9780306406157" and row["isbn_valid"] == 1
        assert row["page_count"] == 320 and row["edition"] == "ویرایش دوم"
        assert row["title"] == "آموزش پایتون مقدماتی"  # display-normalized
        assert row["stable_id"] and len(row["stable_id"]) == 24
        assert row["extracted_at"] and row["first_query_text"] == "پایتون"
        assert store.search("ویرایش")
    finally:
        store.close()


def test_change_detection_and_no_data_loss(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book(_book(full_record_fetched=True, full_record_fields={"isbn": "978-0-306-40615-7"}))
        # A later card-only sighting (no full fields, no publisher) must not erase anything.
        _, status = store.upsert_book({"source_key": "simorgh:ghazvinuni:1:100", "title": "آموزش پايتون مقدماتي",
                                       "query_key": "query-2", "result_fields": {"subject": "برنامه نویسی"}})
        assert status == "unchanged"
        row = store.connection.execute("SELECT publisher, full_record_fetched, isbn FROM books").fetchone()
        assert row["publisher"] == "نشر نمونه" and row["full_record_fetched"] == 1 and row["isbn"]
        _, status = store.upsert_book(_book(publisher="نشر جدید"))
        assert status == "updated"
        assert store.connection.execute("SELECT COUNT(*) FROM book_changes").fetchone()[0] == 1
        # Both searches are linked to the single book.
        assert store.connection.execute("SELECT COUNT(*) FROM query_books").fetchone()[0] == 2
    finally:
        store.close()


def test_incomplete_records_are_kept_and_flagged(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book({"source_key": "simorgh:g:1:5", "title": "کتاب بی‌مشخصات", "isbn": "123"})
        row = store.connection.execute("SELECT * FROM books").fetchone()
        flags = json.loads(row["quality_flags_json"])
        missing = json.loads(row["missing_fields_json"])
        assert "invalid_isbn" in flags and "missing_fields" in flags
        assert set(missing) >= {"primary_author", "publisher", "publication_year"}
        assert row["is_complete"] == 0
        assert store.stats()["incomplete_records"] == 1
    finally:
        store.close()


def test_duplicate_detection(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book(_book(source_key="simorgh:g:1:1", isbn="978-0-306-40615-7"))
        store.upsert_book(_book(source_key="simorgh:g:1:2", isbn="0306406152"))  # same edition, ISBN-10
        store.upsert_book(_book(source_key="simorgh:g:1:3", title="کتابی دیگر", isbn=None, primary_author="دیگری"))
        groups = store.duplicate_groups()
        isbn_groups = [g for g in groups if g["basis"] == "isbn"]
        assert len(isbn_groups) == 1 and isbn_groups[0]["count"] == 2
        assert any(g["basis"] == "fingerprint" for g in groups)  # same title+author+year
        assert store.stats()["books"] == 3  # duplicates are reported, never merged away
    finally:
        store.close()


def test_relational_authors_and_subjects(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book(_book(full_record_fields={"authors": ["علی نمونه", "زهرا مثال"],
                                                    "subject": "پایتون ؛ برنامه نویسی"}))
        authors = [r[0] for r in store.connection.execute(
            "SELECT a.name FROM book_authors ba JOIN authors a ON a.id=ba.author_id ORDER BY ba.ordinal")]
        subjects = [r[0] for r in store.connection.execute("SELECT name FROM subjects ORDER BY id")]
        assert authors == ["علی نمونه", "زهرا مثال"]
        assert "پایتون" in subjects and "برنامه نویسی" in subjects
    finally:
        store.close()


def test_transaction_rolls_back_on_error(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.upsert_book(_book())
                raise RuntimeError("simulated crash")
        assert store.stats()["books"] == 0
        with store.transaction():
            store.upsert_book(_book(source_key="simorgh:g:1:1"))
            with pytest.raises(ValueError):
                store.upsert_book({"source_key": "", "title": ""})  # inner savepoint only
        assert store.stats()["books"] == 1
    finally:
        store.close()


def test_raw_responses_preserved(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book(_book(raw_full_html="<html>v1</html>", full_record_fetched=True))
        store.upsert_book(_book(raw_full_html="<html>v1</html>", full_record_fetched=True))
        store.upsert_book(_book(raw_full_html="<html>v2</html>", full_record_fetched=True))
        kinds = [r[0] for r in store.connection.execute("SELECT kind FROM raw_responses ORDER BY id")]
        assert kinds.count("full") == 2 and kinds.count("card") == 1
    finally:
        store.close()


def test_jsonl_export(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book(_book(full_record_fields={"authors": ["علی نمونه"]}))
        out = tmp_path / "exports" / "books.jsonl"
        assert store.export_jsonl(out) == 1
        line = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
        assert line["title"] == "آموزش پایتون مقدماتی"
        assert line["authors"] == ["علی نمونه"]
        assert line["provenance"]["source"].startswith("lib.qazvin.iau.ir")
        assert "raw_card_html" not in line and "raw_full_html" not in line
        assert not (tmp_path / "exports" / "books.jsonl.tmp").exists()
    finally:
        store.close()


def test_app_database_export_has_fts(tmp_path: Path):
    store = BookStore(tmp_path / "b.sqlite3")
    try:
        store.upsert_book(_book())
        app = tmp_path / "app.sqlite3"
        assert store.export_app_db(app) == 1
    finally:
        store.close()
    con = sqlite3.connect(app)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"books", "authors", "subjects", "books_fts", "android_metadata"} <= tables
        assert "raw_responses" not in tables and "crawl_pages" not in tables
        hit = con.execute("SELECT b.title FROM books_fts JOIN books b ON b.id=books_fts.rowid "
                          "WHERE books_fts MATCH ?", ('"پایتون"*',)).fetchall()
        assert len(hit) == 1
    finally:
        con.close()


def test_migration_from_first_version(tmp_path: Path):
    path = tmp_path / "old.sqlite3"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE books (id INTEGER PRIMARY KEY, source_key TEXT NOT NULL UNIQUE, source_rec_id TEXT,
            source_mfn TEXT, source_rnum TEXT, title TEXT NOT NULL, material_type TEXT, primary_author TEXT,
            publisher TEXT, publication_year TEXT, subject TEXT, isbn TEXT, issn TEXT, language TEXT,
            call_number TEXT, record_url TEXT, full_record_url TEXT, result_fields_json TEXT NOT NULL DEFAULT '{}',
            full_record_fields_json TEXT NOT NULL DEFAULT '{}', raw_card_html TEXT, raw_full_html TEXT,
            full_record_text TEXT, full_record_fetched INTEGER NOT NULL DEFAULT 0, first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE search_queries (id INTEGER PRIMARY KEY, query_key TEXT NOT NULL UNIQUE, query_text TEXT NOT NULL,
            field_code TEXT NOT NULL, status TEXT NOT NULL, result_count INTEGER, pages_read INTEGER NOT NULL DEFAULT 0,
            started_at TEXT, finished_at TEXT, last_error TEXT);
        CREATE TABLE crawl_runs (run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
            status TEXT NOT NULL, spider_name TEXT NOT NULL, notes TEXT);
        INSERT INTO books(source_key,title,raw_card_html,first_seen_at,last_seen_at,updated_at)
            VALUES('recid:29','کتاب قدیمی','<tr/>','2026-01-01','2026-01-01','2026-01-01');
    """)
    con.commit()
    con.close()
    store = BookStore(path)
    try:
        row = store.connection.execute("SELECT * FROM books").fetchone()
        assert row["stable_id"] and row["raw_card_html"] is None
        assert "legacy_unstable_key" in row["quality_flags_json"]
        assert store.connection.execute("SELECT COUNT(*) FROM raw_responses").fetchone()[0] == 1
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 2
        assert store.integrity_check() == "ok"
    finally:
        store.close()


def test_crawl_lock_is_exclusive(tmp_path: Path):
    db = tmp_path / "b.sqlite3"
    with crawl_lock(db):
        with pytest.raises(StoreLockedError):
            with crawl_lock(db):
                pass
    with crawl_lock(db):  # released again
        pass
