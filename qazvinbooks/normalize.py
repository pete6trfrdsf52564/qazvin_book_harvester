"""Persian/Arabic-script normalization helpers used for deduplication and FTS."""

from __future__ import annotations

import re
import unicodedata

_DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)
_CHAR_TRANSLATION = str.maketrans(
    {
        "ي": "ی",
        "ى": "ی",
        "ك": "ک",
        "ڪ": "ک",
        "ۀ": "ه",
        "ە": "ه",
        "ؤ": "و",
        "إ": "ا",
        "أ": "ا",
        "ٱ": "ا",
        "ـ": "",
        "\u200f": "",
        "\u200e": "",
        "\u202a": "",
        "\u202b": "",
        "\u202c": "",
        "\u202d": "",
        "\u202e": "",
        "\ufeff": "",
        "\u200c": " ",
    }
)
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
_SPACE = re.compile(r"\s+")


def normalize_text(value: object | None) -> str:
    """Return a stable Persian/Arabic-aware form without mutating source text."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = text.translate(_DIGIT_TRANSLATION).translate(_CHAR_TRANSLATION)
    text = _DIACRITICS.sub("", text)
    text = _SPACE.sub(" ", text).strip()
    return text


def fts_query(value: str) -> str:
    """Build a safe AND/prefix FTS5 expression from user-entered search text."""
    tokens = [token for token in normalize_text(value).split(" ") if token]
    if not tokens:
        return ""
    # Quote each token to prevent user-provided FTS operators from changing the query.
    return " AND ".join('"' + token.replace('"', '""') + '"*' for token in tokens)


# ---------------------------------------------------------------------------
# Display-safe cleanup, ISBN helpers and number parsing (added for data quality)
# ---------------------------------------------------------------------------

_BIDI_MARKS = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_DISPLAY_CHARS = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ڪ": "ک"})
_ISBN_CHARS = re.compile(r"[^0-9Xx]")
_ISBN_CANDIDATE = re.compile(r"(?:97[89][\s\-‐]?)?(?:[0-9][\s\-‐]?){9}[0-9Xx]")


def clean_display(value: object | None) -> str | None:
    """Normalize Arabic-script variants for display while keeping words, ZWNJ and digits.

    Unlike :func:`normalize_text` this keeps case, Persian digits and the zero-width
    non-joiner, so the text stays readable in an application UI.
    """
    if value is None:
        return None
    text = unicodedata.normalize("NFC", str(value))
    text = _BIDI_MARKS.sub("", text).translate(_DISPLAY_CHARS)
    text = _SPACE.sub(" ", text).strip()
    return text or None


def to_ascii_digits(value: str) -> str:
    return value.translate(_DIGIT_TRANSLATION)


def _isbn10_valid(digits: str) -> bool:
    if len(digits) != 10 or not digits[:9].isdigit() or not (digits[9].isdigit() or digits[9] == "X"):
        return False
    total = sum((10 - i) * int(ch) for i, ch in enumerate(digits[:9]))
    total += 10 if digits[9] == "X" else int(digits[9])
    return total % 11 == 0


def _isbn13_valid(digits: str) -> bool:
    if len(digits) != 13 or not digits.isdigit():
        return False
    total = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(digits[:12]))
    return (10 - total % 10) % 10 == int(digits[12])


def isbn10_to_13(digits: str) -> str:
    core = "978" + digits[:9]
    total = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(core))
    return core + str((10 - total % 10) % 10)


def parse_isbns(value: object | None) -> list[dict[str, object]]:
    """Find every ISBN-like token in a field and report the canonical form and validity.

    Returns a list of ``{"raw", "normalized", "isbn13", "valid"}`` dicts. Invalid values are
    reported, never dropped, so data-quality reports can flag them.
    """
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    found: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in items:
        text = to_ascii_digits(_BIDI_MARKS.sub("", str(item)))
        for match in _ISBN_CANDIDATE.finditer(text):
            raw = match.group(0)
            digits = _ISBN_CHARS.sub("", raw).upper()
            if digits in seen:
                continue
            seen.add(digits)
            if len(digits) == 10:
                valid = _isbn10_valid(digits)
                isbn13 = isbn10_to_13(digits) if valid else None
            elif len(digits) == 13:
                valid = _isbn13_valid(digits)
                isbn13 = digits if valid else None
            else:
                valid, isbn13 = False, None
            found.append({"raw": raw.strip(), "normalized": digits, "isbn13": isbn13, "valid": valid})
        if not found and str(item).strip():
            digits = _ISBN_CHARS.sub("", text).upper()
            if digits:
                found.append({"raw": str(item).strip(), "normalized": digits, "isbn13": None, "valid": False})
    return found


def is_valid_isbn(value: str) -> bool:
    digits = _ISBN_CHARS.sub("", to_ascii_digits(str(value))).upper()
    return _isbn10_valid(digits) if len(digits) == 10 else _isbn13_valid(digits)


_YEAR = re.compile(r"(?<!\d)(1[2-4]\d\d|19\d\d|20\d\d)(?!\d)")
_PAGES = re.compile(r"(\d{1,5})\s*(?:ص\b|ص\.|صفحه|p\b|p\.|pages?)", re.IGNORECASE)


def parse_year(value: object | None) -> int | None:
    """Return the first plausible Solar Hijri (12xx-14xx) or Gregorian year as an int."""
    if value is None:
        return None
    match = _YEAR.search(to_ascii_digits(str(value)))
    return int(match.group(1)) if match else None


def parse_page_count(value: object | None) -> int | None:
    """Extract a page count from a physical description such as «۳۲۰ ص.: مصور»."""
    if value is None:
        return None
    text = to_ascii_digits(_BIDI_MARKS.sub("", " ".join(value) if isinstance(value, list) else str(value)))
    match = _PAGES.search(text)
    if not match:
        return None
    pages = int(match.group(1))
    return pages if 0 < pages < 100000 else None
