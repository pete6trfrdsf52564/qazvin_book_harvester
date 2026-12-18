"""Interrupted crawls: committed progress survives, unfinished work is redone, nothing duplicates."""

from unittest.mock import MagicMock

from scrapy.utils.test import get_crawler

from qazvinbooks.pipelines import SQLiteBookPipeline
from qazvinbooks.spiders.simorgh import SimorghBooksSpider
from qazvinbooks.storage import BookStore


def _pipeline(db, batch=3):
    crawler = get_crawler(SimorghBooksSpider, {"DATABASE_PATH": str(db), "SQLITE_BATCH_SIZE": batch})
    crawler.engine = MagicMock()
    spider = SimorghBooksSpider.from_crawler(crawler, query="پایتون", database_path=str(db))
    crawler.spider = spider
    pipeline = SQLiteBookPipeline.from_crawler(crawler)
    pipeline.spider_opened(spider)
    return pipeline, spider


def _book(i, key):
    return {"source_key": f"simorgh:ghazvinuni:1:{i}", "title": f"کتاب {i}", "query_key": key,
            "full_record_url": f"https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_RQ=FullRec&RecId={i}"}


def test_interrupted_crawl_resumes_without_duplicates(tmp_path):
    db = tmp_path / "db.sqlite3"
    pipeline, spider = _pipeline(db)
    key = spider._query_key("پایتون")
    pipeline.process_item({"_kind": "query_started", "query_key": key, "query_text": "پایتون", "field_code": "14"}, spider)
    for i in range(1, 4):  # one full batch of 3 -> committed
        pipeline.process_item(_book(i, key), spider)
    pipeline.process_item({"_kind": "page", "query_key": key, "page_index": 1, "start": 0, "end": 3, "records": 3}, spider)
    pipeline.process_item(_book(4, key), spider)  # uncommitted when the "crash" happens
    # Simulate a killed process: the open transaction is lost.
    pipeline.store.connection.close()
    pipeline.store = None

    store = BookStore(db)
    assert store.integrity_check() == "ok"
    assert store.stats()["books"] == 3
    assert store.completed_pages(key) == {1}
    assert store.query_row(key)["status"] == "running"  # not marked complete
    store.close()
    assert spider._query_completed(key) is False  # so the next run repeats this search

    # Second run re-reads everything; existing rows are updated in place, not duplicated.
    pipeline2, spider2 = _pipeline(db)
    pipeline2.process_item({"_kind": "query_started", "query_key": key, "query_text": "پایتون", "field_code": "14"}, spider2)
    for i in range(1, 6):
        item = _book(i, key)
        item["full_record_fetched"] = True
        item["full_record_fields"] = {"publisher": "ناشر"}
        pipeline2.process_item(item, spider2)
    pipeline2.process_item({"_kind": "query_finished", "query_key": key, "status": "completed", "result_count": 5,
                            "pages_read": 1}, spider2)
    pipeline2.spider_closed(spider2, "finished")

    store = BookStore(db)
    try:
        assert store.stats()["books"] == 5
        assert store.query_row(key)["status"] == "completed"
        run = store.connection.execute("SELECT * FROM crawl_runs WHERE run_id=?", (spider2.run_id,)).fetchone()
        assert run["status"] == "completed"
        import json
        stats = json.loads(run["stats_json"])
        assert stats["records_new"] == 2 and stats["records_updated"] == 3
    finally:
        store.close()
    assert spider2._query_completed(key) is True  # third run would skip it


def test_failures_are_recorded_and_resolved(tmp_path):
    db = tmp_path / "db.sqlite3"
    pipeline, spider = _pipeline(db, batch=1)
    key = spider._query_key("پایتون")
    pipeline.process_item({"_kind": "query_started", "query_key": key, "query_text": "پایتون", "field_code": "14"}, spider)
    pipeline.process_item(_book(1, key), spider)
    pipeline.process_item({"_kind": "failure", "failure_kind": "full_record", "source_key": "simorgh:ghazvinuni:1:1",
                           "query_key": key, "url": "u", "error": "timeout"}, spider)
    pipeline.process_item({"_kind": "query_finished", "query_key": key, "status": "completed", "pages_read": 1}, spider)
    assert spider._query_completed(key) is False  # open failure -> retry needed
    retry = [r["query_text"] for r in pipeline.store.queries_needing_retry()]
    assert retry == ["پایتون"]
    item = _book(1, key)
    item["full_record_fetched"] = True
    pipeline.process_item(item, spider)
    pipeline.spider_closed(spider, "finished")
    assert spider._query_completed(key) is True


def test_blocked_run_is_recorded(tmp_path):
    db = tmp_path / "db.sqlite3"
    pipeline, spider = _pipeline(db)
    spider.blocked_reason = "HTTP 403"
    pipeline.spider_closed(spider, "blocked_http_403")
    store = BookStore(db)
    try:
        assert store.connection.execute("SELECT status FROM crawl_runs").fetchone()[0] == "blocked"
    finally:
        store.close()
