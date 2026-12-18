"""Data-quality helpers: stable identifiers, field derivation, validation and change hashes.

Nothing in this module drops a record. Problems are reported as flags that are stored
with the record, so incomplete data stays visible and can be repaired later.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .normalize import clean_display, normalize_text, parse_isbns, parse_page_count, parse_year

# Fields every useful record should have. Missing ones are flagged, not fatal.
EXPECTED_FIELDS = ("title", "primary_author", "publisher", "publication_year", "subject")

# Fields that make up the bibliographic content. Their hash detects changed records.
CONTENT_FIELDS = (
    "title", "subtitle", "material_type", "primary_author", "authors", "publisher",
    "publication_place", "publication_year", "edition", "subject", "subjects", "isbn",
    "issn", "language", "description", "abstract", "physical_description", "page_count",
    "call_number", "result_fields", "full_record_fields",
)

SOURCE_NAMESPACE = "lib.qazvin.iau.ir"


def stable_source_key(server: str | None, db_id: str | None, mfn: str | None) -> str | None:
    """Build a key that does not depend on the search session.

    ``RecId`` in Simorgh result links is a per-search sequence number (29, 30, 31... for one
    query), so it collides between searches. The MFN together with the server and database
    id identifies the catalog record itself.
    """
    if not mfn:
        return None
    return f"simorgh:{server or 'unknown'}:{db_id or '0'}:{mfn}"


def stable_id(source_key: str) -> str:
    """A short, permanent identifier an offline app can use as its primary key."""
    return hashlib.sha256(f"{SOURCE_NAMESPACE}|{source_key}".encode("utf-8")).hexdigest()[:24]


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_as_list(item))
        return out
    text = str(value)
    parts = [p.strip() for p in text.replace("؛", ";").split(";")]
    return [p for p in parts if p]


def _first(value: Any) -> str | None:
    items = _as_list(value)
    return items[0] if items else None


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        cleaned = clean_display(value)
        if not cleaned:
            continue
        key = normalize_text(cleaned)
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def enrich(record: dict[str, Any]) -> dict[str, Any]:
    """Derive the structured columns from result-card and full-record fields."""
    full = record.get("full_record_fields") or {}
    card = record.get("result_fields") or {}

    def pick(*keys: str) -> Any:
        for source in (full, card):
            for key in keys:
                if source.get(key):
                    return source[key]
        return None

    for column, keys in {
        "subtitle": ("subtitle",),
        "edition": ("edition",),
        "publication_place": ("publication_place",),
        "physical_description": ("physical_description",),
        "abstract": ("abstract",),
        "description": ("description", "notes"),
        "language": ("language",),
        "publisher": ("publisher",),
        "publication_year": ("publication_year",),
        "isbn": ("isbn",),
        "issn": ("issn",),
    }.items():
        if not record.get(column):
            value = pick(*keys)
            if value:
                record[column] = " ؛ ".join(_as_list(value))

    authors = _as_list(record.get("primary_author")) + _as_list(full.get("primary_author"))
    authors += _as_list(full.get("authors")) + _as_list(card.get("authors"))
    record["authors"] = _dedupe(list(record.get("authors") or []) + authors)
    if not record.get("primary_author") and record["authors"]:
        record["primary_author"] = record["authors"][0]

    subjects = _as_list(record.get("subject")) + _as_list(full.get("subject")) + _as_list(card.get("subject"))
    record["subjects"] = _dedupe(list(record.get("subjects") or []) + subjects)
    if not record.get("subject") and record["subjects"]:
        record["subject"] = " ؛ ".join(record["subjects"])

    if record.get("page_count") is None:
        record["page_count"] = parse_page_count(record.get("physical_description"))

    for column in ("title", "subtitle", "primary_author", "publisher", "publication_place",
                   "edition", "subject", "language", "call_number", "material_type"):
        if record.get(column):
            record[column] = clean_display(record[column])
    return record


def assess(record: dict[str, Any]) -> dict[str, Any]:
    """Return quality information for a record: missing fields, ISBN checks, year."""
    missing = [name for name in EXPECTED_FIELDS if not record.get(name)]
    isbns = parse_isbns(record.get("isbn"))
    flags: list[str] = []
    if any(not item["valid"] for item in isbns):
        flags.append("invalid_isbn")
    if not isbns:
        flags.append("no_isbn")
    year = parse_year(record.get("publication_year"))
    if record.get("publication_year") and year is None:
        flags.append("unparsed_year")
    if record.get("full_record_url") and not record.get("full_record_fetched"):
        flags.append("full_record_missing")
    if missing:
        flags.append("missing_fields")
    valid = [item for item in isbns if item["valid"]]
    return {
        "missing_fields": missing,
        "flags": flags,
        "isbns": isbns,
        "isbn_normalized": (valid[0]["isbn13"] if valid else (isbns[0]["normalized"] if isbns else None)),
        "isbn_valid": bool(valid),
        "year_int": year,
        "is_complete": not missing and record.get("full_record_fetched", False),
    }


def content_hash(record: dict[str, Any]) -> str:
    """Hash of the bibliographic content only (not timestamps, URLs or raw HTML)."""
    payload = {key: record.get(key) for key in CONTENT_FIELDS}
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def duplicate_fingerprint(record: dict[str, Any]) -> str:
    """Fingerprint for duplicate detection between different source records."""
    year = parse_year(record.get("publication_year")) or ""
    author = normalize_text(_first(record.get("authors")) or record.get("primary_author") or "")
    stable = "|".join((normalize_text(record.get("title") or ""), author, str(year)))
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()[:32]
