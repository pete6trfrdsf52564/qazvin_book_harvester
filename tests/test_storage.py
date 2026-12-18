from pathlib import Path

from qazvinbooks.storage import BookStore


def test_upsert_and_fts_search(tmp_path: Path):
    store = BookStore(tmp_path / "books.sqlite3")
    try:
        row_id = store.upsert_book(
            {
                "source_key": "recid:1",
                "source_rec_id": "1",
                "query_key": "query-1",
                "full_record_url": "https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_RQ=FullRec&RecId=1",
                "title": "آموزش پایتون مقدماتی",
                "primary_author": "علی نمونه",
                "publisher": "نشر نمونه",
                "publication_year": "۱۴۰۲",
                "result_fields": {"subject": "برنامه نویسی"},
            }
        )
        assert row_id > 0
        results = store.search("پایتون")
        assert len(results) == 1
        assert results[0]["source_key"] == "recid:1"

        # Pending full-record detection is scoped to the search that found the record.
        assert store.has_pending_full_records("query-1") is True
        assert store.has_pending_full_records("query-2") is False

        # Repeated crawls update the existing row instead of creating duplicates.
        store.upsert_book(
            {
                "source_key": "recid:1",
                "query_key": "query-1",
                "title": "آموزش پایتون مقدماتی",
                "full_record_fetched": True,
                "full_record_fields": {"isbn": "978-600-00"},
                "full_record_text": "کتاب آموزش برنامه نویسی پایتون",
            }
        )
        assert store.stats()["books"] == 1
        assert store.stats()["full_records"] == 1
        assert store.has_pending_full_records("query-1") is False
        assert store.search("برنامه نویسی")
    finally:
        store.close()
