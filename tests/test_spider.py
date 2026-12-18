"""Spider behaviour with mocked HTTP responses. No request reaches the catalog."""

import base64
import json
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import pytest
from scrapy import Request
from scrapy.http import HtmlResponse, TextResponse
from scrapy.spidermiddlewares.httperror import HttpError
from scrapy.utils.test import get_crawler
from twisted.python.failure import Failure

from qazvinbooks.middlewares import is_forbidden_url
from qazvinbooks.spiders.simorgh import DO_SEARCH, SimorghBooksSpider
from qazvinbooks.storage import BookStore, card_hash

from .conftest import FIXTURES, RESULT_URL


def make_spider(tmp_path: Path, **kwargs) -> SimorghBooksSpider:
    crawler = get_crawler(SimorghBooksSpider)
    crawler.engine = MagicMock()
    kwargs.setdefault("query", "پایتون")
    kwargs.setdefault("database_path", str(tmp_path / "db.sqlite3"))
    spider = SimorghBooksSpider.from_crawler(crawler, **kwargs)
    return spider


def start_query(spider: SimorghBooksSpider) -> str:
    key = spider._query_key(spider.queries[0])
    spider.query_state[key] = {"query_text": spider.queries[0], "pages_read": 0, "page_index": 0,
                               "records_seen": 0, "result_count": None, "seen_page_ranges": set(),
                               "seen_source_keys": set()}
    return key


def results_response(html: str, key: str, **meta) -> HtmlResponse:
    base = {"query_key": key, "query_text": "پایتون", "page_size_attempted": False, "page_count": 0,
            "result_url": RESULT_URL}
    base.update(meta)
    request = Request(RESULT_URL, meta=base)
    return HtmlResponse(RESULT_URL, body=html.encode("utf-8"), encoding="utf-8", request=request)


def split(outputs):
    items = [o for o in outputs if isinstance(o, dict)]
    requests = [o for o in outputs if isinstance(o, Request)]
    return items, requests


def test_uidx_response_starts_search_with_books_only_payload(tmp_path):
    spider = make_spider(tmp_path)
    xml = (FIXTURES / "uidx_sample.xml").read_bytes()
    body = json.dumps({"Content": base64.b64encode(xml).decode()}).encode()
    request = Request("https://lib.qazvin.iau.ir/x", meta={"search_page": "https://lib.qazvin.iau.ir/portal/tabid/39/Default.aspx"})
    response = TextResponse("https://lib.qazvin.iau.ir/x", body=body, encoding="utf-8", request=request,
                            headers={"Content-Type": "application/json"})
    items, requests = split(list(spider.parse_uidx(response)))
    assert items[0]["_kind"] == "query_started" and items[0]["params"]["categories"] == "1"
    assert requests[0].url == DO_SEARCH and requests[0].method == "POST"
    inner = json.loads(base64.b64decode(json.loads(requests[0].body)["Content"]))
    values = {p["searchTermId"]: p["value"] for p in inner["Params"]}
    assert values["SearchInputItem1"] == "پایتون" and values["DatabaseCategoriesRegion"] == "1"


def test_do_search_response_leads_to_result_page(tmp_path):
    spider = make_spider(tmp_path)
    key = start_query(spider)
    encoded = base64.b64encode(b"https%3a%2f%2flib.qazvin.iau.ir%2fportal%2ftabid%2f41%2fDefault.aspx%3f_QISID%3d9").decode()
    request = Request(DO_SEARCH, meta={"query_key": key, "query_text": "پایتون"})
    response = TextResponse(DO_SEARCH, body=json.dumps({"Content": encoded}).encode(), encoding="utf-8", request=request)
    _, requests = split(list(spider.parse_search_response(response)))
    assert requests[0].url.endswith("_QISID=9")


def test_do_search_rejects_foreign_host(tmp_path):
    spider = make_spider(tmp_path)
    key = start_query(spider)
    encoded = base64.b64encode(b"https://evil.example/x").decode()
    request = Request(DO_SEARCH, meta={"query_key": key, "query_text": "پایتون"})
    response = TextResponse(DO_SEARCH, body=json.dumps({"Content": encoded}).encode(), encoding="utf-8", request=request)
    items, requests = split(list(spider.parse_search_response(response)))
    assert not requests and items[0]["status"] == "failed"


def test_result_page_yields_records_page_marker_and_full_record_requests(tmp_path, results_html):
    spider = make_spider(tmp_path)
    key = start_query(spider)
    items, requests = split(list(spider.parse_results_page(results_response(results_html, key))))
    books = [i for i in items if i.get("source_key")]
    pages = [i for i in items if i.get("_kind") == "page"]
    assert len(books) == 10 and len(pages) == 1 and pages[0]["page_index"] == 1
    assert books[0]["source_key"] == "simorgh:ghazvinuni:1:38531"
    full = [r for r in requests if "_RQ=FullRec" in r.url]
    assert len(full) == 10
    # First page asks once for 100 rows per page through the ASP.NET row-count control.
    postbacks = [r for r in requests if r.method == "POST"]
    form = parse_qs(postbacks[0].body.decode())
    assert len(postbacks) == 1 and form["dnn$ctr398$ViewSimorghSearchResult$Drp_RowCount"] == ["100"]


def test_pagination_posts_next_page_button(tmp_path, results_html):
    spider = make_spider(tmp_path)
    key = start_query(spider)
    items, requests = split(list(spider.parse_results_page(results_response(results_html, key, page_size_attempted=True))))
    nxt = [r for r in requests if r.method == "POST"]
    assert len(nxt) == 1
    form = parse_qs(nxt[0].body.decode())
    assert form["dnn$ctr398$ViewSimorghSearchResult$ImgBtn_NextPage.x"] == ["1"]
    assert form["dnn$ctr398$ViewSimorghSearchResult$hf_QIS_Id"] == ["43461"]  # hidden state carried over
    assert nxt[0].url.startswith("https://lib.qazvin.iau.ir/")


def test_repeated_page_range_stops_loop(tmp_path, results_html):
    spider = make_spider(tmp_path)
    key = start_query(spider)
    list(spider.parse_results_page(results_response(results_html, key, page_size_attempted=True)))
    items, requests = split(list(spider.parse_results_page(results_response(results_html, key, page_size_attempted=True))))
    finished = [i for i in items if i.get("_kind") == "query_finished"]
    assert finished and finished[0]["status"] == "partial" and "loop" in finished[0]["error"]
    assert not requests


def test_max_pages_limit(tmp_path, results_html):
    spider = make_spider(tmp_path, max_pages="1")
    key = start_query(spider)
    items, requests = split(list(spider.parse_results_page(results_response(results_html, key, page_size_attempted=True))))
    assert not [r for r in requests if r.method == "POST"]
    assert [i for i in items if i.get("_kind") == "query_finished"][0]["error"] == "max_pages limit reached"


def test_unchanged_complete_records_are_not_downloaded_again(tmp_path, results_html):
    from qazvinbooks.parsing import parse_result_page

    spider = make_spider(tmp_path)
    key = start_query(spider)
    records, _ = parse_result_page(results_html, RESULT_URL)
    spider.known_full = {r["source_key"]: card_hash(r) for r in records[:7]}
    spider.known_full[records[7]["source_key"]] = "changed-card"
    _, requests = split(list(spider.parse_results_page(results_response(results_html, key))))
    assert len([r for r in requests if "_RQ=FullRec" in r.url]) == 3
    assert spider.full_records_skipped == 7


def test_never_requests_holdings_or_files(tmp_path, results_html):
    assert "_RQ=GetVolList" in results_html  # the links exist on the page...
    spider = make_spider(tmp_path)
    key = start_query(spider)
    _, requests = split(list(spider.parse_results_page(results_response(results_html, key))))
    assert requests and not any("GetVolList" in r.url for r in requests)  # ...but are never followed
    assert is_forbidden_url("https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_RQ=GetVolList&_mfn=1")
    assert is_forbidden_url("https://lib.qazvin.iau.ir/files/book.pdf")
    assert not is_forbidden_url("https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_RQ=FullRec&RecId=1")
    source = (Path(__file__).parents[1] / "qazvinbooks").rglob("*.py")
    for path in source:
        text = path.read_text(encoding="utf-8")
        assert "Request(record[\"vol" not in text


def test_full_record_page_parsing(tmp_path):
    spider = make_spider(tmp_path)
    html = """<html><body><h1>پایتون برای برنامه نویسان</h1>
      <table><tr><td>شابک</td><td>978-0-306-40615-7</td></tr>
      <tr><td>ویرایش</td><td>ویرایش دوم</td></tr>
      <tr><td>مشخصات ظاهری</td><td>۳۲۰ ص.</td></tr>
      <tr><td>شناسه افزوده</td><td>زهرا مثال</td></tr></table></body></html>"""
    record = {"source_key": "simorgh:ghazvinuni:1:38531", "title": "پایتون برای برنامه نویسان",
              "full_record_url": RESULT_URL + "&_RQ=FullRec", "result_fields": {}}
    request = Request(RESULT_URL, meta={"book_record": record, "query_key": "k", "query_text": "پایتون"})
    response = HtmlResponse(RESULT_URL, body=html.encode(), encoding="utf-8", request=request)
    items = list(spider.parse_full_record_page(response))
    assert items[0]["full_record_fetched"] is True
    assert items[0]["full_record_fields"]["isbn"] == "978-0-306-40615-7"
    assert items[0]["full_record_fields"]["edition"] == "ویرایش دوم"


def test_empty_full_record_is_reported_not_dropped(tmp_path):
    spider = make_spider(tmp_path)
    record = {"source_key": "simorgh:g:1:1", "title": "x", "full_record_url": RESULT_URL}
    request = Request(RESULT_URL, meta={"book_record": record, "query_key": "k", "query_text": "q"})
    response = HtmlResponse(RESULT_URL, body=b"<html><body></body></html>", encoding="utf-8", request=request)
    items = list(spider.parse_full_record_page(response))
    assert any(i.get("_kind") == "failure" for i in items)
    assert any(i.get("source_key") == "simorgh:g:1:1" and i.get("full_record_fetched") is False for i in items)


def test_http_403_marks_run_blocked(tmp_path):
    spider = make_spider(tmp_path)
    request = Request("https://lib.qazvin.iau.ir/portal/tabid/39/Default.aspx")
    response = HtmlResponse(request.url, status=403, body=b"Forbidden", request=request)
    failure = Failure(HttpError(response))
    failure.request = request
    spider.home_failed(failure)
    assert spider.blocked_reason and "403" in spider.blocked_reason
    spider.crawler.engine.close_spider.assert_called_once()


def test_query_key_depends_on_filters(tmp_path):
    a = make_spider(tmp_path, language="0")
    b = make_spider(tmp_path, language="3")
    assert a._query_key("پایتون") != b._query_key("پایتون")
    assert a._query_key("پايتون") == a._query_key("پایتون")  # Arabic/Persian variants are one search


def test_completed_query_is_skipped_unless_pending_work(tmp_path):
    db = tmp_path / "db.sqlite3"
    spider = make_spider(tmp_path, database_path=str(db))
    key = spider._query_key("پایتون")
    store = BookStore(db)
    store.mark_query_started(key, "پایتون", "14", {}, "run-1")
    store.mark_query_finished(key, "completed", 1, 1)
    assert spider._query_completed(key) is True
    store.upsert_book({"source_key": "simorgh:g:1:1", "title": "x", "query_key": key,
                       "full_record_url": RESULT_URL + "&_RQ=FullRec"})
    assert spider._query_completed(key) is False  # a full record is still missing
    store.close()


@pytest.mark.parametrize("bad", ["", "   "])
def test_requires_a_query(tmp_path, bad):
    with pytest.raises(ValueError):
        make_spider(tmp_path, query=bad)
