# Data model

`books` is a normalized-enough application table for offline search. Source identifiers are retained separately from the local primary key.

`book_fields` stores arbitrary label/value fields from the Simorgh full-record page. This intentionally avoids dropping fields whose markup or label changes between catalog records.

`result_fields_json` and `full_record_fields_json` preserve grouped fields for export/reprocessing. `raw_card_html` and `raw_full_html` are audit snapshots, not book content files.

`books_fts` indexes title, creators, subject, publisher, abstract/full-record text, and remaining metadata. It uses SQLite's built-in `unicode61` tokenizer after Persian character normalization.

No tables exist for physical copies, circulation, loans, stock status, cover downloads, or book-file binaries.
