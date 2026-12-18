import json

from qazvinbooks.report import build_report, render_markdown, write_report
from qazvinbooks.storage import BookStore


def test_report_json_and_markdown(tmp_path):
    db = tmp_path / "db.sqlite3"
    store = BookStore(db)
    store.start_run("run-1", "simorgh_books")
    store.mark_query_started("k1", "پایتون", "14", {}, "run-1")
    store.upsert_book({"source_key": "simorgh:g:1:1", "title": "کتاب", "query_key": "k1"}, run_id="run-1")
    store.mark_query_finished("k1", "completed", 1, 1)
    store.finish_run("run-1", "completed", "finished", {"records_discovered": 1, "records_new": 1,
                                                        "pages_processed": 1, "duration_seconds": 3.2})
    out = store.export_jsonl(tmp_path / "books.jsonl")
    store.close()
    assert out == 1
    report = build_report(db, exports=[tmp_path / "books.jsonl"])
    assert report["this_run"]["new_records"] == 1
    assert report["this_run"]["search_terms_completed"] == ["پایتون"]
    assert report["database"]["size_bytes"] > 0
    assert list(report["exports"].values())[0] > 0
    write_report(report, tmp_path / "r.json", tmp_path / "r.md")
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["run"]["status"] == "completed"
    md = render_markdown(report)
    assert "رکوردهای جدید | 1" in md and "حجم پایگاه داده" in md
