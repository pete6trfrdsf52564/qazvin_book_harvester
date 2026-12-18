from pathlib import Path

from qazvinbooks.parsing import parse_full_record, parse_result_page
from qazvinbooks.normalize import fts_query, normalize_text

FIXTURE = Path(__file__).parent / "fixtures" / "search_results_sample.html"


def test_parse_sample_search_results():
    page = FIXTURE.read_text(encoding="utf-8")
    records, paging = parse_result_page(page, "https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_QISID=123")

    assert len(records) == 10
    assert paging["total"] == 27
    assert paging["per_page"] == 10
    first = records[0]
    assert first["title"] == "پايتون براي برنامه نويسان"
    assert first["source_rec_id"] == "29"
    assert first["source_mfn"] == "38531"
    assert first["primary_author"] == "ديتل، پل ج."
    assert first["publisher"] == "فناوري نوين"
    assert first["publication_year"] == "۱۴۰۰"
    assert "_RQ=FullRec" in first["full_record_url"]
    assert first["call_number"] is not None


def test_persian_normalization():
    assert normalize_text("كِتاب يي ۱۲۳") == "کتاب ی ی 123"
    assert fts_query("پایتون مقدماتی") == '"پایتون"* AND "مقدماتی"*'


def test_parse_generic_full_record_fields():
    sample = """
    <html><body>
      <h1>کتاب آزمایشی</h1>
      <div><span class="SearchResult_header4">شابک</span><span class="leftAlignLtr">978-1-23</span></div>
      <div><span class="SearchResult_header4">ناشر</span><span class="leftAlignLtr">انتشارات نمونه</span></div>
      <table><tr><td>سال انتشار</td><td>۱۴۰۲</td></tr></table>
    </body></html>
    """
    parsed = parse_full_record(sample)
    assert parsed["title"] == "کتاب آزمایشی"
    assert parsed["fields"]["isbn"] == "978-1-23"
    assert parsed["fields"]["publisher"] == "انتشارات نمونه"
    assert parsed["fields"]["publication_year"] == "۱۴۰۲"


def test_normalized_english_full_record_labels():
    parsed = parse_full_record("<table><tr><td>ISBN</td><td>978-1-23</td></tr><tr><td>Publisher</td><td>Example Press</td></tr></table>")
    assert parsed["fields"]["isbn"] == "978-1-23"
    assert parsed["fields"]["publisher"] == "Example Press"
