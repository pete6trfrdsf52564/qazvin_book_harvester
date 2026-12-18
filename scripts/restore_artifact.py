#!/usr/bin/env python3
"""Restore the newest valid database snapshot from earlier GitHub Actions runs.

GitHub Actions artifacts are temporary (they expire after their retention period), so
every run uploads a new snapshot and older ones stay available until they expire. This
script walks the snapshots from newest to oldest, downloads each one, and keeps the first
that passes ``PRAGMA integrity_check``. If none exists, the crawl starts with an empty
database.

Environment: GITHUB_TOKEN (needs ``actions: read``), GITHUB_REPOSITORY, GITHUB_RUN_ID.
Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _get(url: str, token: str, accept: str = "application/vnd.github+json") -> bytes:
    request = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "qazvin-book-harvester-restore"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def _download_zip(url: str, token: str) -> bytes:
    """Artifact downloads redirect to blob storage, which must not receive the token."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                                   "Accept": "application/vnd.github+json",
                                                   "User-Agent": "qazvin-book-harvester-restore"})
    try:
        with opener.open(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        location = exc.headers["Location"]
    with urllib.request.urlopen(urllib.request.Request(location, headers={"User-Agent": "qazvin-book-harvester-restore"}),
                                timeout=300) as response:
        return response.read()


def list_artifacts(repo: str, token: str, name: str) -> list[dict]:
    artifacts: list[dict] = []
    page = 1
    while page <= 5:
        data = json.loads(_get(f"{API}/repos/{repo}/actions/artifacts?name={name}&per_page=100&page={page}", token))
        batch = data.get("artifacts", [])
        artifacts.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    current = os.environ.get("GITHUB_RUN_ID")
    usable = [a for a in artifacts if not a.get("expired")
              and str((a.get("workflow_run") or {}).get("id")) != str(current)]
    return sorted(usable, key=lambda a: a.get("created_at", ""), reverse=True)


def integrity_ok(path: Path) -> bool:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            ok = connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            has_books = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='books'").fetchone() is not None
            return ok and has_books
        finally:
            connection.close()
    except sqlite3.Error:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--artifact-name", default="qazvin-db")
    parser.add_argument("--database", default="data/qazvin_books.sqlite3")
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--info", default="reports/restore.json")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    info_path = Path(args.info)
    info_path.parent.mkdir(parents=True, exist_ok=True)
    target = Path(args.database)
    target.parent.mkdir(parents=True, exist_ok=True)

    def finish(info: dict) -> int:
        info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(info, ensure_ascii=False))
        return 0

    if target.exists() and integrity_ok(target):
        return finish({"restored": False, "reason": "local database already present and valid"})
    if not token or not repo:
        return finish({"restored": False, "reason": "GITHUB_TOKEN or GITHUB_REPOSITORY not set"})

    try:
        candidates = list_artifacts(repo, token, args.artifact_name)
    except Exception as exc:  # network/API problem: start fresh rather than fail the run
        return finish({"restored": False, "reason": f"could not list artifacts: {exc}"})

    tried = []
    for artifact in candidates[: args.max_candidates]:
        entry = {"id": artifact["id"], "created_at": artifact.get("created_at"),
                 "run_id": (artifact.get("workflow_run") or {}).get("id")}
        try:
            blob = _download_zip(artifact["archive_download_url"], token)
            with tempfile.TemporaryDirectory() as tmp:
                with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                    members = [m for m in archive.namelist() if m.endswith(".sqlite3")]
                    if not members:
                        raise ValueError("no .sqlite3 file in artifact")
                    archive.extract(members[0], tmp)
                    restored = Path(tmp) / members[0]
                if not integrity_ok(restored):
                    raise ValueError("integrity_check failed")
                partial = target.with_suffix(".restore-tmp")
                shutil.copyfile(restored, partial)
                os.replace(partial, target)
            entry["result"] = "restored"
            tried.append(entry)
            return finish({"restored": True, "artifact": entry, "tried": tried,
                           "size_bytes": target.stat().st_size})
        except Exception as exc:
            entry["result"] = f"skipped: {exc}"
            tried.append(entry)
    return finish({"restored": False, "reason": "no valid snapshot found", "tried": tried})


if __name__ == "__main__":
    sys.exit(main())
