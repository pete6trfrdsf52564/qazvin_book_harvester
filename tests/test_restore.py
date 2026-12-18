"""Database restoration from workflow artifacts, with the GitHub API mocked."""

import io
import json
import zipfile

import restore_artifact

from qazvinbooks.storage import BookStore


def _zip_of(path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(path, "qazvin_books.sqlite3")
    return buf.getvalue()


def test_restores_newest_valid_snapshot_and_skips_corrupt(tmp_path, monkeypatch):
    good = tmp_path / "good.sqlite3"
    store = BookStore(good)
    store.upsert_book({"source_key": "simorgh:g:1:1", "title": "کتاب"})
    store.close()
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a database" * 100)

    artifacts = [
        {"id": 2, "created_at": "2026-12-18T10:00:00Z", "expired": False, "workflow_run": {"id": 20},
         "archive_download_url": "corrupt"},
        {"id": 1, "created_at": "2026-12-17T10:00:00Z", "expired": False, "workflow_run": {"id": 10},
         "archive_download_url": "good"},
    ]
    monkeypatch.setattr(restore_artifact, "list_artifacts", lambda repo, token, name: artifacts)
    monkeypatch.setattr(restore_artifact, "_download_zip",
                        lambda url, token: _zip_of(corrupt if url == "corrupt" else good))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    target = tmp_path / "data" / "qazvin_books.sqlite3"
    info = tmp_path / "restore.json"
    monkeypatch.setattr("sys.argv", ["x", "--database", str(target), "--info", str(info)])
    assert restore_artifact.main() == 0
    result = json.loads(info.read_text())
    assert result["restored"] is True and result["artifact"]["id"] == 1
    assert result["tried"][0]["result"].startswith("skipped")
    store = BookStore(target)
    try:
        assert store.stats()["books"] == 1
    finally:
        store.close()


def test_no_snapshot_starts_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(restore_artifact, "list_artifacts", lambda repo, token, name: [])
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    info = tmp_path / "restore.json"
    monkeypatch.setattr("sys.argv", ["x", "--database", str(tmp_path / "db.sqlite3"), "--info", str(info)])
    assert restore_artifact.main() == 0
    assert json.loads(info.read_text())["restored"] is False


def test_list_artifacts_excludes_expired_and_current_run(monkeypatch):
    payload = {"artifacts": [
        {"id": 1, "created_at": "2026-12-01", "expired": True, "workflow_run": {"id": 1}},
        {"id": 2, "created_at": "2026-12-02", "expired": False, "workflow_run": {"id": 99}},
        {"id": 3, "created_at": "2026-12-03", "expired": False, "workflow_run": {"id": 3}},
    ]}
    monkeypatch.setattr(restore_artifact, "_get", lambda url, token, accept=None: json.dumps(payload).encode())
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    assert [a["id"] for a in restore_artifact.list_artifacts("o/r", "t", "qazvin-db")] == [3]
