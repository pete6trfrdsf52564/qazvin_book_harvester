"""Protocol helpers reconstructed from the supplied Simorgh HAR capture."""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlparse
from xml.etree import ElementTree

BASE = "https://lib.qazvin.iau.ir"

FIELD_CODES = {
    "all": "14",
    "title": "0",
    "author": "1",
    "subject": "2",
    "publisher": "4",
    "authors": "17",
    "call_number": "8",
    "isbn": "9",
}

SEARCH_IDS = {
    "query": "SearchInputItem1",
    "field": "searchEntries1",
    "operator2": "SearchInputItemOperator2",
    "query2": "SearchInputItem2",
    "field2": "searchEntries2",
    "operator3": "SearchInputItemOperator3",
    "query3": "SearchInputItem3",
    "field3": "searchEntries3",
    "digital_resources": "DigitalResources",
    "language": "DocumentLanguageItem",
    "date_from": "DocumentDateFrom",
    "date_to": "DocumentDateTo",
    "servers": "SimorghServersRegion",
    "categories": "DatabaseCategoriesRegion",
    "field_type1": "searchEntries1Type",
    "field_type2": "searchEntries2Type",
    "field_type3": "searchEntries3Type",
}


def extract_module_id(page_html: str, fallback: int = 477) -> int:
    match = re.search(r"(?:moduleID\s*[:=]\s*|ModuleID\s*=\s*)(\d+)", page_html, re.IGNORECASE)
    return int(match.group(1)) if match else fallback


def inspect_uidx(encoded_content: str) -> tuple[set[str], set[str], set[str]]:
    xml_text = base64.b64decode(encoded_content).decode("utf-8", errors="replace")
    root = ElementTree.fromstring(xml_text)
    field_ids = {node.attrib.get("id", "") for node in root.iter() if node.tag in {"Item", "Region"}}
    category_ids = {
        node.attrib.get("id", "")
        for node in root.iter()
        if node.tag == "Item" and node.attrib.get("ItemType") == "CheckboxListItem"
    }
    server_ids = {
        node.attrib.get("id", "")
        for node in root.iter()
        if node.tag in {"Item", "TreeCheckBox"}
    }
    return field_ids, category_ids, server_ids


def build_do_search_body(
    query_text: str,
    field_code: str,
    server_id: str,
    language: str,
    date_from: str,
    date_to: str,
    module_id: int,
) -> bytes:
    """Build the Base64-wrapped JSON body observed on the Simorgh DoSearch request."""
    params = [
        {"searchTermId": SEARCH_IDS["query"], "itemType": "Standard", "value": query_text},
        {"searchTermId": SEARCH_IDS["field"], "itemType": "Multichoice", "value": field_code},
        {"searchTermId": SEARCH_IDS["operator2"], "itemType": "Multichoice", "value": "0"},
        {"searchTermId": SEARCH_IDS["query2"], "itemType": "Standard", "value": ""},
        {"searchTermId": SEARCH_IDS["field2"], "itemType": "Multichoice", "value": "14"},
        {"searchTermId": SEARCH_IDS["operator3"], "itemType": "Multichoice", "value": "0"},
        {"searchTermId": SEARCH_IDS["query3"], "itemType": "Standard", "value": ""},
        {"searchTermId": SEARCH_IDS["field3"], "itemType": "Multichoice", "value": "14"},
        {"searchTermId": SEARCH_IDS["digital_resources"], "itemType": "CheckboxList", "value": ""},
        {"searchTermId": SEARCH_IDS["language"], "itemType": "Multichoice", "value": language},
        {"searchTermId": SEARCH_IDS["date_from"], "itemType": "Standard", "value": date_from},
        {"searchTermId": SEARCH_IDS["date_to"], "itemType": "Standard", "value": date_to},
        {"searchTermId": SEARCH_IDS["servers"], "itemType": "TreeCheckboxList", "value": server_id},
        # Category 1 = books. Category 4 = theses and is intentionally excluded.
        {"searchTermId": SEARCH_IDS["categories"], "itemType": "CheckboxList", "value": "1"},
        {"searchTermId": SEARCH_IDS["field_type1"], "itemType": "NONE", "value": "-1"},
        {"searchTermId": SEARCH_IDS["field_type2"], "itemType": "NONE", "value": "-1"},
        {"searchTermId": SEARCH_IDS["field_type3"], "itemType": "NONE", "value": "-1"},
    ]
    inner = {"TabName": "AdvancSrch_td", "Params": params}
    encoded = base64.b64encode(
        json.dumps(inner, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    outer = {"Content": encoded, "Encoding": "Base64", "PortalID": 0, "ModuleID": module_id}
    return json.dumps(outer).encode("utf-8")


def decode_result_url(response_json: dict[str, Any]) -> str:
    encoded_url = base64.b64decode(response_json["Content"]).decode("utf-8", errors="replace")
    result_url = unquote(encoded_url)
    if not result_url.startswith(("http://", "https://")):
        result_url = urljoin(BASE, result_url)
    if urlparse(result_url).hostname != "lib.qazvin.iau.ir":
        raise ValueError("Search API returned an unexpected host")
    return result_url
