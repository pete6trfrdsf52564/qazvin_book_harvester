import base64
import json

from qazvinbooks.protocol import FIELD_CODES, build_do_search_body, decode_result_url


def test_search_payload_matches_books_only_scope():
    assert FIELD_CODES["title"] == "0"
    assert FIELD_CODES["author"] == "1"
    assert FIELD_CODES["isbn"] == "9"
    body = build_do_search_body("پایتون", "14", "ghazvinuni", "0", "", "", 477)
    outer = json.loads(body)
    inner = json.loads(base64.b64decode(outer["Content"]).decode("utf-8"))
    params = {row["searchTermId"]: row["value"] for row in inner["Params"]}
    assert params["SearchInputItem1"] == "پایتون"
    assert params["DatabaseCategoriesRegion"] == "1"
    assert params["SimorghServersRegion"] == "ghazvinuni"


def test_decode_search_result_url():
    url = "https%3a%2f%2flib.qazvin.iau.ir%2fportal%2ftabid%2f41%2fDefault.aspx%3f_QISID%3d45842"
    encoded = base64.b64encode(url.encode()).decode()
    assert decode_result_url({"Content": encoded}).endswith("_QISID=45842")


def test_uidx_schema_detects_search_regions_and_book_category():
    from pathlib import Path

    from qazvinbooks.protocol import inspect_uidx

    xml_file = Path(__file__).parent / "fixtures" / "uidx_sample.xml"
    import base64

    encoded = base64.b64encode(xml_file.read_bytes()).decode("ascii")
    field_ids, categories, servers = inspect_uidx(encoded)
    assert "SearchInputItem1" in field_ids
    assert "SimorghServersRegion" in field_ids
    assert "DatabaseCategoriesRegion" in field_ids
    assert "1" in categories
    assert "ghazvinuni" in servers
