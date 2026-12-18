from qazvinbooks.normalize import (
    clean_display,
    fts_query,
    is_valid_isbn,
    normalize_text,
    parse_isbns,
    parse_page_count,
    parse_year,
)


def test_arabic_and_persian_letters_unify():
    assert normalize_text("كتاب علمي") == normalize_text("کتاب علمی")
    assert normalize_text("دانشگاهٔ") == normalize_text("دانشگاه")
    assert normalize_text("مؤسسه") == "موسسه"
    assert normalize_text("۱۴۰۲ ١٤٠٢") == "1402 1402"


def test_zwnj_tatweel_diacritics_and_bidi_marks():
    assert normalize_text("می‌شود") == "می شود"
    assert normalize_text("كـتـاب") == "کتاب"
    assert normalize_text("کِتابُ") == "کتاب"
    assert normalize_text("\u200fQA\u200e 76") == "qa 76"


def test_clean_display_keeps_readable_text():
    assert clean_display("كتاب\u200eهاي  علمي") == "کتابهای علمی"
    assert clean_display("می‌شود") == "می‌شود"  # ZWNJ kept for display
    assert clean_display("  ") is None


def test_fts_query_is_safe():
    assert fts_query('پايتون "OR" NEAR') == '"پایتون"* AND """or"""* AND "near"*'
    assert fts_query("   ") == ""


def test_isbn_validation():
    assert is_valid_isbn("978-0-306-40615-7")
    assert is_valid_isbn("0-306-40615-2")
    assert is_valid_isbn("0-8044-2957-X")
    assert not is_valid_isbn("978-0-306-40615-8")
    assert is_valid_isbn("۹۷۸-۰-۳۰۶-۴۰۶۱۵-۷")


def test_parse_isbns_reports_invalid_values_instead_of_dropping():
    found = parse_isbns("شابک: 978-0-306-40615-7 ؛ 978-0-306-40615-8")
    assert [f["valid"] for f in found] == [True, False]
    assert found[0]["isbn13"] == "9780306406157"
    ten = parse_isbns("0306406152")[0]
    assert ten["valid"] and ten["isbn13"] == "9780306406157"
    junk = parse_isbns("ندارد")
    assert junk == [] or junk[0]["valid"] is False


def test_year_and_page_count():
    assert parse_year("۱۴۰۰") == 1400
    assert parse_year("تهران، ۱۳۹۸.") == 1398
    assert parse_year("2021") == 2021
    assert parse_year("بی‌تا") is None
    assert parse_page_count("۳۲۰ ص.: مصور، جدول") == 320
    assert parse_page_count("xii, 450 p.") == 450
    assert parse_page_count("مصور") is None
