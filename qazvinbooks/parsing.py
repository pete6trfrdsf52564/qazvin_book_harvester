"""HTML parsing for Simorgh result cards and full bibliographic records."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from lxml import etree, html

from .normalize import normalize_text
from .quality import stable_source_key

_RECORD_NO = re.compile(r"رکورد\s*شماره\s*([0-9۰-۹٠-٩]+)")

_LABEL_MAP = {
    "پدیدآور اصلی": "primary_author",
    "پديدآور اصلي": "primary_author",
    "ناشر": "publisher",
    "سال انتشار": "publication_year",
    "موضوع": "subject",
    "شابک": "isbn",
    "شابا": "issn",
    "زبان اثر": "language",
    "شماره بازیابی": "call_number",
    "چکیده": "abstract",
    "عنوان": "title",
    "عنوان اصلی": "original_title",
    "عنوان فرعی": "subtitle",
    "ویرایش": "edition",
    "مشخصات ظاهری": "physical_description",
    "محل نشر": "publication_place",
    "تاریخ نشر": "publication_year",
    "مجموعه": "series",
    "پدیدآور": "authors",
    "پديدآور": "authors",
    "نویسنده": "authors",
    "نويسنده": "authors",
    "نویسندگان": "authors",
    "مولف": "authors",
    "مؤلف": "authors",
    "ISBN": "isbn",
    "ISSN": "issn",
    "Publisher": "publisher",
    "Author": "authors",
    "Creator": "authors",
    "Language": "language",
    "Edition": "edition",
    "Physical description": "physical_description",
    "Publication": "publication_place",
    "Subtitle": "subtitle",
    "Abstract": "abstract",
    "Subject": "subject",
    "Title": "title",
    "Notes": "notes",
    "Summary": "abstract",
    "Date": "publication_year",
    "Year": "publication_year",
    # Common Simorgh / Iranian MARC display labels.
    "عنوان و نام پدیدآور": "title_statement",
    "وضعیت ویراست": "edition",
    "ویراست": "edition",
    "مشخصات نشر": "publication_place",
    "یادداشت": "notes",
    "یادداشت کلی": "notes",
    "خلاصه": "abstract",
    "توضیحات": "description",
    "شناسه افزوده": "authors",
    "سرشناسه": "primary_author",
    "رده بندی کنگره": "call_number",
    "رده بندی دیویی": "dewey",
    "شماره کتابشناسی ملی": "national_bibliography_number",
    "زبان": "language",
    "نوع مدرک": "material_type",
    "تعداد صفحات": "physical_description",
}


_NORMALIZED_LABEL_MAP = {normalize_text(label): field for label, field in _LABEL_MAP.items()}


def _text(node: etree._Element | None) -> str:
    if node is None:
        return ""
    return " ".join(" ".join(node.itertext()).split())


def _first_text(node: etree._Element, xpath: str) -> str:
    found = node.xpath(xpath)
    return _text(found[0]) if found else ""


def _query_values(url: str) -> dict[str, str]:
    parsed = urlparse(url)
    return {key: values[0] for key, values in parse_qs(parsed.query).items() if values}


def _field_add(target: dict[str, list[str]], label: str, value: str) -> None:
    label = normalize_text(label).strip(" :：")
    value = " ".join(value.split())
    if not label or not value:
        return
    values = target[label]
    if value not in values:
        values.append(value)


def _canonical_fields(fields: dict[str, list[str]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for label, values in fields.items():
        key = _NORMALIZED_LABEL_MAP.get(label, label)
        value: Any = values[0] if len(values) == 1 else values
        if key in result:
            old = result[key]
            if not isinstance(old, list):
                old = [old]
            result[key] = old + (value if isinstance(value, list) else [value])
        else:
            result[key] = value
    return result


def parse_result_page(page_html: str, page_url: str) -> tuple[list[dict[str, Any]], dict[str, int | str]]:
    """Parse visible catalog result cards and paging metadata from a result page."""
    if not page_html.strip():
        return [], {}
    document = html.fromstring(page_html)
    table_nodes = document.xpath("//table[contains(@id, 'DataList_srch_Detail')]")
    if table_nodes:
        rows = table_nodes[0].xpath("./tr|./tbody/tr")
    else:
        rows = document.xpath("//tr[.//a[contains(@href, '_RQ=FullRec')]]")

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        # The actual title link is inside DocInfoTitle; the other FullRec link says "فرم کامل".
        title_links = row.xpath(
            ".//*[contains(concat(' ', normalize-space(@class), ' '), ' DocInfoTitle ')]"
            "//a[contains(@href, '_RQ=FullRec')]"
        )
        if not title_links:
            candidates = row.xpath(".//a[contains(@href, '_RQ=FullRec')]")
            title_links = [a for a in candidates if _text(a) not in {"فرم کامل", "Full record"}]
        if not title_links:
            continue

        title_link = title_links[0]
        title = _text(title_link)
        if not title:
            continue
        record_url = urljoin(page_url, title_link.get("href", ""))
        params = _query_values(record_url)
        rec_id = params.get("RecId")
        rnum = params.get("RNum")

        result_fields: dict[str, list[str]] = defaultdict(list)
        field_blocks = row.xpath(
            ".//*[contains(concat(' ', normalize-space(@class), ' '), ' SimBoblioWithDigLibWidth ')]"
            "//*[contains(concat(' ', normalize-space(@class), ' '), ' rtlDir ')]"
        )
        for block in field_blocks:
            labels = block.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), ' SearchResult_header4 ')]")
            if not labels:
                continue
            label = _text(labels[0])
            values = block.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), ' leftAlignLtr ')]")
            value = " ؛ ".join(v for v in (_text(v) for v in values) if v)
            if not value:
                # Fallback: remove the label text from the containing field block.
                value = _text(block).replace(label, "", 1).strip()
            _field_add(result_fields, label, value)

        field_dict = _canonical_fields(result_fields)
        material_type = _first_text(
            row,
            ".//*[contains(concat(' ', normalize-space(@class), ' '), ' DocInfoTitle ')]"
            "//*[contains(concat(' ', normalize-space(@class), ' '), ' SearchResult_header2 ')]",
        ).strip("[] \u200c") or None

        server_text = _first_text(
            row,
            ".//*[contains(concat(' ', normalize-space(@class), ' '), ' DocnfoServerSec ')]",
        )
        mfn_match = _RECORD_NO.search(server_text)
        source_mfn = normalize_text(mfn_match.group(1)) if mfn_match else None
        call_number_nodes = row.xpath(
            ".//div[@id='CallNoSec']//*[contains(concat(' ', normalize-space(@class), ' '), ' leftAlignLtr ')]"
        )
        call_number = _text(call_number_nodes[0]) if call_number_nodes else None
        if call_number and _RECORD_NO.search(call_number):
            call_number = None

        # RecId is a per-search sequence number and must not be used as identity.
        # The GetVolList link carries the real MFN, database id and server name; it is
        # parsed from the href only and never requested.
        vol_links = row.xpath(".//a[contains(@href, '_RQ=GetVolList')]/@href")
        vol_params = _query_values(urljoin(page_url, vol_links[0])) if vol_links else {}
        source_server = vol_params.get("_Sname")
        source_db_id = vol_params.get("_dbId")
        if vol_params.get("_mfn"):
            source_mfn = normalize_text(vol_params["_mfn"])
        source_key = stable_source_key(source_server, source_db_id, source_mfn) or ""
        if not source_key:
            stable = normalize_text(title) + "|" + normalize_text(field_dict.get("primary_author", ""))
            # No MFN: fall back to a content fingerprint (flagged by its prefix).
            source_key = "fingerprint:" + hashlib.sha256(stable.encode("utf-8")).hexdigest()
        if source_key in seen:
            continue
        seen.add(source_key)

        full_record_links = row.xpath(".//a[contains(@href, '_RQ=FullRec')]")
        # Store only the bibliographic record URL; never follow GetVolList/holdings links.
        full_record_url = record_url if params.get("_RQ") == "FullRec" else None
        if not full_record_url and full_record_links:
            full_record_url = urljoin(page_url, full_record_links[-1].get("href", ""))

        records.append(
            {
                "source_key": source_key,
                "source_server": source_server,
                "source_db_id": source_db_id,
                "source_rec_id": rec_id,
                "source_mfn": source_mfn,
                "source_rnum": rnum,
                "title": title,
                "material_type": material_type,
                "primary_author": field_dict.get("primary_author"),
                "publisher": field_dict.get("publisher"),
                "publication_year": field_dict.get("publication_year"),
                "subject": field_dict.get("subject"),
                "isbn": field_dict.get("isbn"),
                "issn": field_dict.get("issn"),
                "language": field_dict.get("language"),
                "call_number": call_number,
                "record_url": record_url,
                "full_record_url": full_record_url,
                "result_fields": field_dict,
                "raw_card_html": etree.tostring(row, encoding="unicode", method="html"),
            }
        )

    paging: dict[str, int | str] = {}
    for key, input_name in {
        "start": "hf_SIndex",
        "end": "hf_EIndex",
        "per_page": "hf_ResInPerPage",
        "total": "hf_TotalResultCount",
        "max_count": "hf_MaxCount",
        "qisid": "hf_QIS_Id",
        "db_id": "hf_DbId",
        "is_end": "hf_IsEndOfFile",
    }.items():
        values = document.xpath(f"//input[contains(@name, '${input_name}') or @name='{input_name}']/@value")
        if values:
            val = values[0]
            if key == "qisid":
                paging[key] = val
            else:
                try:
                    paging[key] = int(val)
                except ValueError:
                    paging[key] = val

    count_text = " ".join(document.xpath("//*[contains(@id, 'lbl_ResultDesc')]//text()"))
    if "total" not in paging:
        total_match = re.search(r"تعداد\s*کل\s*نتیجه\s*جستجو\s*:\s*([0-9۰-۹٠-٩]+)", count_text)
        if total_match:
            paging["total"] = int(normalize_text(total_match.group(1)))
    return records, paging


def parse_full_record(page_html: str) -> dict[str, Any]:
    """Extract generic label/value metadata while retaining the original full HTML."""
    if not page_html.strip():
        return {"fields": {}, "text": "", "title": None}
    document = html.fromstring(page_html)
    for node in document.xpath("//script|//style|//noscript"):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)

    fields: dict[str, list[str]] = defaultdict(list)

    # Simorgh versions differ in their full-record markup; collect label/value pairs generically.
    for label_node in document.xpath(
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' SearchResult_header4 ')]"
    ):
        label = _text(label_node)
        parent = label_node.getparent()
        if parent is None:
            continue
        values = parent.xpath(
            ".//*[contains(concat(' ', normalize-space(@class), ' '), ' leftAlignLtr ')]"
        )
        if not values:
            siblings = label_node.xpath("following-sibling::*[1]")
            values = siblings
        value = " ؛ ".join(v for v in (_text(v) for v in values) if v)
        if not value:
            value = _text(parent).replace(label, "", 1).strip()
        _field_add(fields, label, value)

    # Also capture two-or-more-column table rows, which are common in detailed MARC displays.
    for row in document.xpath("//tr"):
        cells = row.xpath("./th|./td")
        if len(cells) >= 2:
            label = _text(cells[0])
            value = " ؛ ".join(_text(cell) for cell in cells[1:] if _text(cell))
            if label and value and len(label) < 120:
                _field_add(fields, label, value)

    full_text = "\n".join(line.strip() for line in document.text_content().splitlines() if line.strip())
    title = _first_text(document, "//h1|//*[contains(concat(' ', normalize-space(@class), ' '), ' DocInfoTitle ')]")
    return {
        "fields": _canonical_fields(fields),
        "text": full_text[:1_500_000],
        "title": title or None,
    }


def parse_total_from_html(page_html: str) -> int | None:
    _, paging = parse_result_page(page_html, "https://example.invalid/")
    value = paging.get("total")
    return int(value) if isinstance(value, int) else None


def json_safe(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
