"""Dedicated spider for the Nosa Simorgh search interface at lib.qazvin.iau.ir.

Scope is intentionally limited to bibliographic metadata. The spider never requests
GetVolList, holding/availability endpoints, cover images, attached documents, or book files.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from typing import Any, AsyncIterator, Iterable
from urllib.parse import urljoin
from uuid import uuid4

import scrapy
from scrapy import FormRequest, Request
from scrapy.spidermiddlewares.httperror import HttpError

from ..models import BookRecord
from ..normalize import normalize_text
from ..parsing import parse_full_record, parse_result_page
from ..protocol import (
    FIELD_CODES,
    SEARCH_IDS,
    build_do_search_body,
    decode_result_url,
    extract_module_id,
    inspect_uidx,
)
from ..storage import card_hash

logger = logging.getLogger(__name__)

BASE = "https://lib.qazvin.iau.ir"
PORTAL = f"{BASE}/portal"
SEARCH_PAGE = f"{PORTAL}/tabid/39/Default.aspx"
API_BASE = f"{PORTAL}/DesktopModules/simorghsearch/api"
GET_TABS = f"{API_BASE}/UIDX/GetSimorghSearchTabs"
GET_UIDX = f"{API_BASE}/UIDX/GetUIDX"
DO_SEARCH = f"{API_BASE}/SimorghBase/DoSearch"


class SimorghBooksSpider(scrapy.Spider):
    name = "simorgh_books"
    allowed_domains = ["lib.qazvin.iau.ir"]

    def __init__(
        self,
        queries: str | list[str] | None = None,
        query: str | None = None,
        field: str = "all",
        server_id: str = "ghazvinuni",
        language: str = "0",
        date_from: str = "",
        date_to: str = "",
        page_size: str | int = "100",
        max_pages: str | int = "0",
        max_results: str | int = "0",
        fetch_full_records: str | bool = "true",
        force: str | bool = "false",
        refresh_full_records: str | bool = "false",
        database_path: str = "data/qazvin_books.sqlite3",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        if isinstance(queries, str):
            try:
                parsed_queries = json.loads(queries)
                if not isinstance(parsed_queries, list):
                    raise ValueError("queries JSON must be a list")
                self.queries = [str(q).strip() for q in parsed_queries if str(q).strip()]
            except json.JSONDecodeError:
                self.queries = [queries.strip()] if queries.strip() else []
        elif isinstance(queries, list):
            self.queries = [str(q).strip() for q in queries if str(q).strip()]
        else:
            self.queries = [query.strip()] if query and query.strip() else []

        if not self.queries:
            raise ValueError("At least one non-empty search query is required; blank catalog scans are not assumed to work.")
        if field not in FIELD_CODES:
            raise ValueError(f"Unknown field {field!r}; choose one of {', '.join(FIELD_CODES)}")

        self.field_name = field
        self.field_code = FIELD_CODES[field]
        self.server_id = server_id
        self.language = str(language)
        self.date_from = str(date_from)
        self.date_to = str(date_to)
        self.page_size = max(10, min(int(page_size), 100))
        self.max_pages = max(0, int(max_pages))
        self.max_results = max(0, int(max_results))
        self.fetch_full_records = str(fetch_full_records).lower() not in {"false", "0", "no"}
        self.force = str(force).lower() in {"true", "1", "yes"}
        self.refresh_full_records = str(refresh_full_records).lower() in {"true", "1", "yes"}
        self.blocked_reason: str | None = None
        self.full_records_skipped = 0
        self.known_full: dict[str, str] = {}
        self.database_path = database_path
        self.run_id = str(uuid4())
        self.query_state: dict[str, dict[str, Any]] = {}
        self.uidx_field_ids: set[str] = set()
        self.valid_database_category_ids: set[str] = set()
        self.valid_server_ids: set[str] = set()
        self.module_id = 477

    def _load_known_full_records(self) -> None:
        """Records whose full form is stored; unchanged ones are not downloaded again."""
        if self.refresh_full_records:
            return
        try:
            connection = sqlite3.connect(self.database_path, timeout=10)
            try:
                self.known_full = {
                    row[0]: row[1]
                    for row in connection.execute(
                        "SELECT source_key, card_hash FROM books WHERE full_record_fetched=1 AND card_hash IS NOT NULL"
                    )
                }
            finally:
                connection.close()
        except sqlite3.Error:
            self.known_full = {}
        self.logger.info("Known complete records in database: %d", len(self.known_full))

    async def start(self) -> AsyncIterator[Any]:  # Scrapy >= 2.13
        for request in self.start_requests():
            yield request

    def start_requests(self) -> Iterable[Request]:
        self._load_known_full_records()
        yield Request(SEARCH_PAGE, callback=self.parse_search_home, errback=self.home_failed)

    def _check_blocked(self, failure: Any) -> bool:
        """HTTP 403 means the catalog refuses this client (often: non-Iranian IP)."""
        if failure.check(HttpError) and failure.value.response.status == 403:
            if not self.blocked_reason:
                self.blocked_reason = (
                    "HTTP 403 from lib.qazvin.iau.ir: the catalog refused this runner's IP address. "
                    "Use a self-hosted runner in Iran or configure QB_PROXY_URL."
                )
                self.logger.error(self.blocked_reason)
                self.crawler.engine.close_spider(self, "blocked_http_403")
            return True
        return False

    def home_failed(self, failure: Any) -> None:
        if self._check_blocked(failure):
            return
        self.logger.error("Could not open the catalog search page: %s", failure.value)

    def parse_search_home(self, response: scrapy.http.Response) -> Iterable[Request]:
        self.module_id = extract_module_id(response.text, fallback=self.module_id)
        headers = self._api_headers(response.url)
        yield Request(
            GET_TABS,
            method="POST",
            headers=headers,
            body=json.dumps({"Mode": 0, "PortalID": 0, "ModuleID": self.module_id}).encode("utf-8"),
            callback=self.parse_tabs,
            errback=self.api_failed,
            meta={"search_page": response.url},
        )

    def parse_tabs(self, response: scrapy.http.Response) -> Iterable[Request]:
        try:
            tabs = response.json()
            visible = [tab for tab in tabs.get("tabs", []) if tab.get("visible") and not tab.get("disabled")]
            if not any(tab.get("tabName") == "AdvancSrch_td" for tab in visible):
                raise ValueError("Advanced search tab was not reported as visible by the source")
        except Exception as exc:
            self.logger.error("Search-tab discovery failed: %s", exc)
            return

        body = {
            "InnerPageTabId": "AdvancSrch_td",
            "MasterItemKindList": "AdvancSrch_td",
            "MasterItemDetailValueList": "-1",
            "EditingMode": False,
            "PortalID": 0,
            "ModuleID": self.module_id,
        }
        yield Request(
            GET_UIDX,
            method="POST",
            headers=self._api_headers(response.meta["search_page"]),
            body=json.dumps(body).encode("utf-8"),
            callback=self.parse_uidx,
            errback=self.api_failed,
            meta={"search_page": response.meta["search_page"]},
        )

    def parse_uidx(self, response: scrapy.http.Response) -> Iterable[Request]:
        try:
            data = response.json()
            encoded = data.get("Content", "")
            self.uidx_field_ids, self.valid_database_category_ids, self.valid_server_ids = inspect_uidx(encoded)
            required = {SEARCH_IDS["query"], SEARCH_IDS["field"], SEARCH_IDS["servers"], SEARCH_IDS["categories"]}
            if not required.issubset(self.uidx_field_ids):
                raise ValueError(f"Unexpected UIDX form schema; missing {sorted(required - self.uidx_field_ids)}")
            if self.server_id not in self.valid_server_ids:
                self.logger.warning("Server id %r was not found in current UIDX metadata", self.server_id)
            if "1" not in self.valid_database_category_ids:
                raise ValueError("The source's UIDX metadata does not expose category id '1' (Books)")
        except Exception as exc:
            self.logger.error("Could not inspect the Simorgh search schema: %s", exc)
            return

        for query_text in self.queries:
            query_key = self._query_key(query_text)
            if not self.force and self._query_completed(query_key):
                self.logger.info("Skipping previously completed query: %s", query_text)
                continue
            self.query_state[query_key] = {
                "query_text": query_text,
                "pages_read": 0,
                "page_index": 0,
                "records_seen": 0,
                "result_count": None,
                "seen_page_ranges": set(),
                "seen_source_keys": set(),
            }
            yield {
                "_kind": "query_started",
                "query_key": query_key,
                "query_text": query_text,
                "field_code": self.field_code,
                "params": self._query_params(query_text),
            }
            yield self._do_search_request(query_text, query_key, response.meta["search_page"])

    def _api_headers(self, referer: str) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": referer,
        }

    def _do_search_request(self, query_text: str, query_key: str, referer: str) -> Request:
        body = build_do_search_body(
            query_text=query_text,
            field_code=self.field_code,
            server_id=self.server_id,
            language=self.language,
            date_from=self.date_from,
            date_to=self.date_to,
            module_id=self.module_id,
        )
        return Request(
            DO_SEARCH,
            method="POST",
            headers=self._api_headers(referer),
            body=body,
            callback=self.parse_search_response,
            errback=self.search_failed,
            meta={"query_key": query_key, "query_text": query_text, "search_referer": referer},
        )

    def parse_search_response(self, response: scrapy.http.Response) -> Iterable[Request]:
        query_key = response.meta["query_key"]
        try:
            data = response.json()
            result_url = decode_result_url(data)
        except Exception as exc:
            self.logger.error("DoSearch failed for %r: %s", response.meta["query_text"], exc)
            yield self._query_finished_item(query_key, "failed", error=str(exc))
            return

        yield Request(
            result_url,
            callback=self.parse_results_page,
            errback=self.results_failed,
            meta={
                "query_key": query_key,
                "query_text": response.meta["query_text"],
                "page_size_attempted": False,
                "page_count": 0,
                "result_url": result_url,
            },
        )

    def parse_results_page(self, response: scrapy.http.Response) -> Iterable[Any]:
        query_key = response.meta["query_key"]
        state = self.query_state.get(query_key)
        if state is None:
            self.logger.error("Missing in-memory query state for %s", query_key)
            return

        records, paging = parse_result_page(response.text, response.url)
        if not records and not paging and not self._has_form(response):
            self.logger.error("Unrecognized result page for %r: %s", state["query_text"], response.url)
            yield self._failure_item("result_page", None, query_key, response.url, "no result cards or paging fields")
            yield self._query_finished_item(query_key, "failed", error="unrecognized result page")
            return
        page_start = int(paging.get("start", 0) or 0)
        page_end = int(paging.get("end", page_start + len(records)) or page_start + len(records))
        page_marker = f"{page_start}:{page_end}"
        repeated_page = page_marker in state["seen_page_ranges"]
        if repeated_page and not response.meta.get("page_size_refresh"):
            self.logger.warning("Repeated pagination range %s for query %s; stopping to avoid a loop", page_marker, state["query_text"])
            yield self._query_finished_item(query_key, "partial", error="pagination loop detected")
            return
        if not repeated_page:
            state["seen_page_ranges"].add(page_marker)
            if not response.meta.get("page_size_refresh"):
                state["pages_read"] += 1
            state["page_index"] += 1
            yield {
                "_kind": "page",
                "query_key": query_key,
                "page_index": state["page_index"],
                "start": page_start,
                "end": page_end,
                "records": len(records),
            }
        new_count = sum(1 for record in records if record.get("source_key") not in state["seen_source_keys"])
        state["seen_source_keys"].update(record.get("source_key") for record in records if record.get("source_key"))
        state["records_seen"] += new_count
        if isinstance(paging.get("total"), int):
            state["result_count"] = int(paging["total"])

        for record in records:
            record.update(
                {
                    "query_text": state["query_text"],
                    "query_key": query_key,
                    "source_page_url": response.url,
                    "full_record_fetched": False,
                }
            )
            record["page_index"] = state["page_index"]
            try:
                validated = BookRecord.model_validate(record).model_dump()
            except Exception as exc:
                # Not silently discarded: the failure is stored for review and retry.
                self.logger.warning("Invalid catalog card: %s", exc)
                yield self._failure_item("invalid_card", record.get("source_key"), query_key,
                                         record.get("record_url") or response.url, str(exc))
                continue
            yield validated
            if self.fetch_full_records and record.get("full_record_url"):
                known = self.known_full.get(record["source_key"])
                if known is not None and known == card_hash(record):
                    # Full record already stored and the card has not changed: skip download.
                    self.full_records_skipped += 1
                    continue
                # Intentionally follow only _RQ=FullRec, never the adjacent GetVolList link.
                if "_RQ=FullRec" in record["full_record_url"]:
                    yield Request(
                        record["full_record_url"],
                        callback=self.parse_full_record_page,
                        errback=self.full_record_failed,
                        meta={
                            "book_record": record,
                            "query_key": query_key,
                            "query_text": state["query_text"],
                        },
                        priority=5,
                    )

        if self.max_results and state["records_seen"] >= self.max_results:
            yield self._query_finished_item(query_key, "partial", error="max_results limit reached")
            return

        total = int(paging.get("total", state.get("result_count") or 0) or 0)
        per_page = int(paging.get("per_page", len(records)) or len(records))

        # The UI supports 10/20/50/100 rows. Increase once to 100 to reduce round trips.
        if (
            not response.meta.get("page_size_attempted")
            and total > per_page
            and per_page < self.page_size
            and self._has_form(response)
        ):
            next_request = self._postback_page_size(response, query_key, state["query_text"])
            if next_request is not None:
                yield next_request
                return

        if self.max_pages and state["pages_read"] >= self.max_pages:
            yield self._query_finished_item(query_key, "partial", error="max_pages limit reached")
            return

        is_end = int(paging.get("is_end", 0) or 0)
        has_more = (page_end < total) if total else (len(records) >= per_page and per_page > 0)
        if has_more and not is_end:
            next_request = self._postback_next_page(response, query_key, state["query_text"])
            if next_request is not None:
                yield next_request
                return

        has_total = isinstance(paging.get("total"), int)
        status = "completed" if has_total and (total == 0 or len(records) > 0 and (not has_more or is_end)) else "partial"
        yield self._query_finished_item(query_key, status)

    def _has_form(self, response: scrapy.http.Response) -> bool:
        return bool(response.css("form#Form"))

    @staticmethod
    def _form_fields(response: scrapy.http.Response) -> list[tuple[str, str]]:
        form = response.css("form#Form")
        if not form:
            form = response.css("form")
        fields: list[tuple[str, str]] = []
        for node in form.xpath(".//input[@name]"):
            name = node.attrib.get("name", "")
            input_type = node.attrib.get("type", "text").lower()
            if not name or input_type in {"submit", "image", "button", "reset", "file"}:
                continue
            if input_type in {"checkbox", "radio"} and "checked" not in node.attrib:
                continue
            fields.append((name, node.attrib.get("value", "")))
        for node in form.xpath(".//select[@name]"):
            name = node.attrib.get("name", "")
            # .getall() returns strings; indexing the SelectorList returned a Selector object,
            # which made every pagination POST fail with TypeError.
            selected = node.xpath("./option[@selected]/@value").getall()
            if not selected:
                selected = node.xpath("./option[1]/@value").getall()
            if name and selected:
                fields.append((name, selected[0]))
        for node in form.xpath(".//textarea[@name]"):
            name = node.attrib.get("name", "")
            if name:
                fields.append((name, "".join(node.xpath(".//text()").getall())))
        return fields

    @staticmethod
    def _replace_form_value(fields: list[tuple[str, str]], name: str, value: str) -> list[tuple[str, str]]:
        output: list[tuple[str, str]] = []
        replaced = False
        for key, current in fields:
            if key == name:
                if not replaced:
                    output.append((key, value))
                    replaced = True
            else:
                output.append((key, current))
        if not replaced:
            output.append((name, value))
        return output

    def _postback_page_size(self, response: scrapy.http.Response, query_key: str, query_text: str) -> Request | None:
        fields = self._form_fields(response)
        if not fields:
            return None
        select_name = next((name for name, _ in fields if name.endswith("$Drp_RowCount")), "")
        if not select_name:
            return None
        fields = self._replace_form_value(fields, select_name, str(self.page_size))
        fields = self._replace_form_value(fields, "__EVENTTARGET", select_name)
        fields = self._replace_form_value(fields, "__EVENTARGUMENT", "")
        action = response.css("form#Form::attr(action)").get() or response.url
        return FormRequest(
            url=urljoin(response.url, action),
            method="POST",
            formdata=fields,
            callback=self.parse_results_page,
            errback=self.page_size_failed,
            meta={
                "query_key": query_key,
                "query_text": query_text,
                "page_size_attempted": True,
                "page_size_refresh": True,
                "page_count": response.meta.get("page_count", 0),
                "result_url": response.meta.get("result_url", response.url),
            },
            dont_filter=True,
            priority=20,
        )

    def _postback_next_page(self, response: scrapy.http.Response, query_key: str, query_text: str) -> Request | None:
        fields = self._form_fields(response)
        if not fields:
            self.logger.warning("No ASP.NET form found; cannot paginate further for query %r", query_text)
            return None
        image_name = ""
        for name in response.css("form#Form input[type='image']::attr(name)").getall():
            if name.endswith("$ImgBtn_NextPage"):
                image_name = name
                break
        if not image_name:
            for name in response.css("form input[type='image']::attr(name)").getall():
                if name.endswith("$ImgBtn_NextPage"):
                    image_name = name
                    break
        if not image_name:
            self.logger.warning("Next-page image button was not found for %r", query_text)
            return None
        fields = self._replace_form_value(fields, "__EVENTTARGET", "")
        fields = self._replace_form_value(fields, "__EVENTARGUMENT", "")
        fields.extend([(image_name + ".x", "1"), (image_name + ".y", "1")])
        action = response.css("form#Form::attr(action)").get() or response.url
        return FormRequest(
            url=urljoin(response.url, action),
            method="POST",
            formdata=fields,
            callback=self.parse_results_page,
            errback=self.results_failed,
            meta={
                "query_key": query_key,
                "query_text": query_text,
                "page_size_attempted": True,
                "page_size_refresh": False,
                "page_count": response.meta.get("page_count", 0) + 1,
                "result_url": response.meta.get("result_url", response.url),
            },
            dont_filter=True,
            priority=10,
        )

    def page_size_failed(self, failure: Any) -> Iterable[Request]:
        request = failure.request
        self.logger.warning("Page-size change was rejected; continuing with original page size: %s", failure.value)
        yield Request(
            request.meta.get("result_url", request.url),
            callback=self.parse_results_page,
            errback=self.results_failed,
            meta={
                "query_key": request.meta["query_key"],
                "query_text": request.meta["query_text"],
                "page_size_attempted": True,
                "page_size_refresh": False,
                "page_count": 0,
                "result_url": request.meta.get("result_url", request.url),
            },
            dont_filter=True,
        )

    def parse_full_record_page(self, response: scrapy.http.Response) -> Iterable[dict[str, Any]]:
        record = dict(response.meta["book_record"])
        parsed = parse_full_record(response.text)
        fields = parsed.get("fields", {})
        record["full_record_fields"] = fields
        record["full_record_text"] = parsed.get("text", "")
        record["raw_full_html"] = response.text[:2_000_000]
        record["full_record_fetched"] = bool(fields or parsed.get("title"))
        record["full_record_url"] = response.url
        if not record["full_record_fetched"]:
            self.logger.warning("Full-record response had no recognized metadata fields: %s", response.url)
            yield self._failure_item("full_record", record.get("source_key"), response.meta.get("query_key"),
                                     response.url, "full record page had no recognizable fields")
        if parsed.get("title") and not record.get("title"):
            record["title"] = parsed["title"]

        # Enrich high-value columns only when the full form supplies a value.
        for key in ("primary_author", "publisher", "publication_year", "subject", "isbn", "issn", "language", "call_number"):
            value = fields.get(key)
            if isinstance(value, list):
                value = " ؛ ".join(str(v) for v in value)
            if value and not record.get(key):
                record[key] = str(value)
        try:
            yield BookRecord.model_validate(record).model_dump()
        except Exception as exc:
            self.logger.warning("Could not validate full record for %s: %s", record.get("source_key"), exc)
            yield self._failure_item("full_record", record.get("source_key"), response.meta.get("query_key"),
                                     response.url, f"validation: {exc}")

    def full_record_failed(self, failure: Any) -> Iterable[dict[str, Any]]:
        if self._check_blocked(failure):
            return
        record = failure.request.meta.get("book_record", {})
        self.logger.warning("Full bibliographic record failed for %s: %s", record.get("source_key"), failure.value)
        yield self._failure_item("full_record", record.get("source_key"), failure.request.meta.get("query_key"),
                                 failure.request.url, repr(failure.value))

    def search_failed(self, failure: Any) -> Iterable[dict[str, Any]]:
        if self._check_blocked(failure):
            yield self._query_finished_item(failure.request.meta["query_key"], "failed", error="blocked: HTTP 403")
            return
        request = failure.request
        self.logger.error("Search API request failed for %r: %s", request.meta.get("query_text"), failure.value)
        yield self._query_finished_item(request.meta["query_key"], "failed", error=str(failure.value))

    def results_failed(self, failure: Any) -> Iterable[dict[str, Any]]:
        if self._check_blocked(failure):
            yield self._query_finished_item(failure.request.meta["query_key"], "failed", error="blocked: HTTP 403")
            return
        request = failure.request
        self.logger.error("Result-page request failed for %r: %s", request.meta.get("query_text"), failure.value)
        yield self._query_finished_item(request.meta["query_key"], "failed", error=str(failure.value))

    def api_failed(self, failure: Any) -> None:
        if self._check_blocked(failure):
            return
        self.logger.error("Simorgh API initialization failed: %s", failure.value)

    @staticmethod
    def _failure_item(kind: str, source_key: str | None, query_key: str | None, url: str | None, error: str) -> dict[str, Any]:
        return {"_kind": "failure", "failure_kind": kind, "source_key": source_key, "query_key": query_key,
                "url": url, "error": error}

    def _query_params(self, query_text: str) -> dict[str, Any]:
        return {
            "query": normalize_text(query_text),
            "field": self.field_code,
            "server": self.server_id,
            "language": self.language,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "categories": "1",
        }

    def _query_finished_item(self, query_key: str, status: str, error: str | None = None) -> dict[str, Any]:
        state = self.query_state.get(query_key, {})
        return {
            "_kind": "query_finished",
            "query_key": query_key,
            "status": status,
            "result_count": state.get("result_count"),
            "pages_read": state.get("pages_read", 0),
            "error": error,
        }

    def _query_key(self, query_text: str) -> str:
        # Filters are part of the identity: the same words with another language or year
        # range are a different search with different results.
        params = self._query_params(query_text)
        identity = json.dumps(params, ensure_ascii=False, sort_keys=True) + "|books-only"
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def _query_completed(self, query_key: str) -> bool:
        try:
            connection = sqlite3.connect(self.database_path, timeout=3)
            try:
                row = connection.execute(
                    "SELECT status FROM search_queries WHERE query_key=?", (query_key,)
                ).fetchone()
                if not (row and row[0] == "completed"):
                    return False
                if self.fetch_full_records:
                    pending = connection.execute(
                        "SELECT 1 FROM query_books qb JOIN books b ON b.id=qb.book_id "
                        "WHERE qb.query_key=? AND b.full_record_url IS NOT NULL "
                        "AND b.full_record_fetched=0 LIMIT 1",
                        (query_key,),
                    ).fetchone()
                    if pending:
                        return False
                failures = connection.execute(
                    "SELECT 1 FROM failed_records WHERE query_key=? AND resolved_at IS NULL LIMIT 1",
                    (query_key,),
                ).fetchone()
                return failures is None
            finally:
                connection.close()
        except sqlite3.Error:
            return False
