"""Downloader middlewares: scope guard, optional single proxy, polite backoff."""

from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import urlparse

from scrapy import signals
from scrapy.exceptions import IgnoreRequest

logger = logging.getLogger(__name__)

# Requests that must never leave the crawler. The project harvests bibliographic metadata
# only; holdings, circulation, digital objects and files are out of scope.
FORBIDDEN_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"_RQ=GetVolList",           # holdings / copies / availability
        r"_RQ=(?!FullRec\b)[A-Za-z]*(Vol|Circ|Loan|Holding|Reserve|DigLib|Download|File)",
        r"/DigitalLibrary/",
        r"/(Download|GetFile|FileHandler|ShowFile)",
        r"\.(pdf|epub|djvu|zip|rar|mp3|mp4|jpg|jpeg|png|gif|tif|tiff)(\?|$)",
    )
]
ALLOWED_HOSTS = {"lib.qazvin.iau.ir"}


def is_forbidden_url(url: str) -> bool:
    if urlparse(url).path.endswith("/robots.txt"):
        return False
    return any(p.search(url) for p in FORBIDDEN_PATTERNS)


class ScopeGuardMiddleware:
    """Drop any request outside the metadata-only scope or the catalog host."""

    def __init__(self, stats: Any) -> None:
        self.stats = stats

    @classmethod
    def from_crawler(cls, crawler: Any) -> "ScopeGuardMiddleware":
        return cls(crawler.stats)

    def process_request(self, request: Any, spider: Any = None) -> None:
        host = urlparse(request.url).hostname or ""
        if host not in ALLOWED_HOSTS:
            self.stats.inc_value("scope_guard/blocked_host")
            raise IgnoreRequest(f"Host outside catalog scope: {host}")
        if is_forbidden_url(request.url):
            self.stats.inc_value("scope_guard/blocked_url")
            logger.error("Blocked out-of-scope request (holdings/files are never fetched): %s", request.url)
            raise IgnoreRequest("Out-of-scope URL")
        return None


class SingleProxyMiddleware:
    """Route every request through one HTTP(S) proxy, taken from ``QB_PROXY_URL``.

    There is no rotation. The value usually comes from a GitHub Actions secret and is
    never logged, because it may contain credentials.
    """

    def __init__(self, proxy_url: str | None) -> None:
        self.proxy_url = proxy_url or None
        if self.proxy_url:
            scheme = urlparse(self.proxy_url).scheme.lower()
            if scheme not in {"http", "https"}:
                raise ValueError("QB_PROXY_URL must be an http:// or https:// proxy (SOCKS is not supported by Scrapy)")
            logger.info("Using one configured proxy (value hidden)")

    @classmethod
    def from_crawler(cls, crawler: Any) -> "SingleProxyMiddleware":
        return cls(crawler.settings.get("QB_PROXY_URL") or os.environ.get("QB_PROXY_URL"))

    def process_request(self, request: Any, spider: Any = None) -> None:
        if self.proxy_url and "proxy" not in request.meta:
            request.meta["proxy"] = self.proxy_url
        return None


class BackoffRetryMiddleware:
    """Retry 429 and 5xx responses with exponential backoff.

    While waiting, the whole engine is paused, so no other request reaches the server.
    ``Retry-After`` is honored when the server sends it. HTTP 403 is not retried: it means
    access is denied, and the spider reports it as a blocked run.
    """

    RETRY_CODES = {429, 500, 502, 503, 504, 522, 524}

    def __init__(self, crawler: Any) -> None:
        self.crawler = crawler
        settings = crawler.settings
        self.max_retries = settings.getint("BACKOFF_MAX_RETRIES", 6)
        self.base_delay = settings.getfloat("BACKOFF_BASE_DELAY", 5.0)
        self.max_delay = settings.getfloat("BACKOFF_MAX_DELAY", 300.0)
        self._paused = False

    @classmethod
    def from_crawler(cls, crawler: Any) -> "BackoffRetryMiddleware":
        middleware = cls(crawler)
        crawler.signals.connect(middleware._spider_closed, signal=signals.spider_closed)
        return middleware

    def delay_for(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(self.max_delay, max(1.0, float(retry_after)))
            except ValueError:
                pass
        return min(self.max_delay, self.base_delay * (2 ** attempt))

    def process_response(self, request: Any, response: Any, spider: Any = None) -> Any:
        if response.status not in self.RETRY_CODES or request.meta.get("dont_retry"):
            return response
        attempt = int(request.meta.get("backoff_retry", 0))
        stats = self.crawler.stats
        if attempt >= self.max_retries:
            stats.inc_value("backoff/gave_up")
            logger.error("Giving up after %d retries (HTTP %s): %s", attempt, response.status, request.url)
            return response
        delay = self.delay_for(attempt, response.headers.get(b"Retry-After", b"").decode("latin-1") or None)
        stats.inc_value(f"backoff/http_{response.status}")
        logger.warning("HTTP %s, pausing %.0fs before retry %d/%d", response.status, delay, attempt + 1, self.max_retries)
        self._pause(delay)
        retry = request.replace(dont_filter=True)
        retry.meta["backoff_retry"] = attempt + 1
        retry.priority = request.priority + 1
        return retry

    def _pause(self, delay: float) -> None:
        engine = getattr(self.crawler, "engine", None)
        if engine is None or self._paused:
            return
        from twisted.internet import reactor

        self._paused = True
        engine.pause()

        def resume() -> None:
            self._paused = False
            if getattr(self.crawler, "engine", None) is not None:
                self.crawler.engine.unpause()

        reactor.callLater(delay, resume)  # type: ignore[attr-defined]

    def _spider_closed(self, spider: Any = None, reason: str | None = None) -> None:
        self._paused = False
