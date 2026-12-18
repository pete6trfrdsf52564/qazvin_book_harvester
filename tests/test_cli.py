import json

import pytest

from qazvinbooks import cli
from qazvinbooks.storage import BookStore


def test_terms_parsing_dedupes_variants(tmp_path):
    terms = tmp_path / "terms.txt"
    terms.write_text("# comment\nپايتون\nپایتون\n\nریاضی\n", encoding="utf-8")
    args = cli.build_parser().parse_args(["crawl", "--terms-file", str(terms), "--terms", "فیزیک، ریاضی", "--query", "شیمی"])
    assert cli._read_queries(args) == ["شیمی", "فیزیک", "ریاضی", "پايتون"]


def test_offline_commands(tmp_path, capsys):
    db = tmp_path / "db.sqlite3"
    store = BookStore(db)
    store.upsert_book({"source_key": "simorgh:g:1:1", "title": "آموزش پایتون", "primary_author": "علی"})
    store.close()
    for argv in (["stats", "--database", str(db)],
                 ["search", "پايتون", "--database", str(db)],
                 ["export-jsonl", "--database", str(db), "--output", str(tmp_path / "b.jsonl")],
                 ["export-app-db", "--database", str(db), "--output", str(tmp_path / "app.sqlite3")],
                 ["check-db", "--database", str(db)],
                 ["report", "--database", str(db), "--json", str(tmp_path / "r.json"), "--markdown", str(tmp_path / "r.md")]):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(argv)
        assert exit_info.value.code == 0, argv
    out = capsys.readouterr().out
    assert "آموزش پایتون" in out and '"integrity": "ok"' in out
    assert (tmp_path / "b.jsonl").exists() and (tmp_path / "app.sqlite3").exists()


def test_check_db_detects_corruption(tmp_path):
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"garbage" * 1000)
    assert cli.cmd_check_db(cli.build_parser().parse_args(["check-db", "--database", str(bad)])) == cli.EXIT_DB_CORRUPT
    missing = cli.build_parser().parse_args(["check-db", "--database", str(tmp_path / "none.sqlite3"), "--allow-missing"])
    assert cli.cmd_check_db(missing) == cli.EXIT_OK


def test_crawl_without_terms_is_usage_error(tmp_path):
    args = cli.build_parser().parse_args(["crawl", "--database", str(tmp_path / "db.sqlite3")])
    assert cli.cmd_crawl(args) == cli.EXIT_USAGE


def test_retry_failed_nothing_to_do(tmp_path, capsys):
    db = tmp_path / "db.sqlite3"
    BookStore(db).close()
    args = cli.build_parser().parse_args(["retry-failed", "--database", str(db)])
    assert cli.cmd_retry_failed(args) == cli.EXIT_OK
    assert "Nothing to retry" in capsys.readouterr().out
    assert json  # keep import used
