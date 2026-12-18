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
