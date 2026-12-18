from unittest.mock import MagicMock

import pytest
from scrapy import Request
from scrapy.exceptions import IgnoreRequest
from scrapy.http import HtmlResponse
from scrapy.utils.test import get_crawler

from qazvinbooks.middlewares import (
    BackoffRetryMiddleware,
    ScopeGuardMiddleware,
    SingleProxyMiddleware,
)


def test_scope_guard_blocks_holdings_files_and_other_hosts():
    guard = ScopeGuardMiddleware(MagicMock())
    for url in ("https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_RQ=GetVolList&_mfn=1",
                "https://lib.qazvin.iau.ir/DigitalLibrary/x",
                "https://lib.qazvin.iau.ir/files/a.pdf",
                "https://example.com/"):
        with pytest.raises(IgnoreRequest):
            guard.process_request(Request(url))
    assert guard.process_request(Request("https://lib.qazvin.iau.ir/portal/tabid/39/Default.aspx")) is None
    assert guard.process_request(Request("https://lib.qazvin.iau.ir/robots.txt")) is None


def test_single_proxy_from_setting(monkeypatch):
    middleware = SingleProxyMiddleware("http://user:pass@10.0.0.1:3128")
    request = Request("https://lib.qazvin.iau.ir/")
    middleware.process_request(request)
    assert request.meta["proxy"] == "http://user:pass@10.0.0.1:3128"
    assert SingleProxyMiddleware(None).proxy_url is None
    with pytest.raises(ValueError):
        SingleProxyMiddleware("socks5://10.0.0.1:1080")


def _backoff():
    crawler = get_crawler(settings_dict={"BACKOFF_MAX_RETRIES": 2, "BACKOFF_BASE_DELAY": 5, "BACKOFF_MAX_DELAY": 60})
    crawler.engine = MagicMock()
    crawler.stats = MagicMock()
    middleware = BackoffRetryMiddleware(crawler)
    middleware._pause = MagicMock()
    return middleware


def test_backoff_delays_are_exponential_and_capped():
    m = _backoff()
    assert [m.delay_for(i, None) for i in range(5)] == [5, 10, 20, 40, 60]
    assert m.delay_for(0, "120") == 60 and m.delay_for(0, "7") == 7


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retries_429_and_5xx_then_gives_up(status):
    m = _backoff()
    request = Request("https://lib.qazvin.iau.ir/x")
    response = HtmlResponse(request.url, status=status, request=request)
    first = m.process_response(request, response)
    assert isinstance(first, Request) and first.meta["backoff_retry"] == 1 and first.dont_filter
    second = m.process_response(first, HtmlResponse(request.url, status=status, request=first))
    third = m.process_response(second, HtmlResponse(request.url, status=status, request=second))
    assert isinstance(third, HtmlResponse)  # gave up after BACKOFF_MAX_RETRIES
    assert m._pause.call_count == 2


def test_403_and_200_pass_through():
    m = _backoff()
    request = Request("https://lib.qazvin.iau.ir/x")
    for status in (200, 403, 404):
        response = HtmlResponse(request.url, status=status, request=request)
        assert m.process_response(request, response) is response
