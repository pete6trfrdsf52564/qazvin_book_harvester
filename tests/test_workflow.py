"""Static checks of the GitHub Actions workflow (no workflow is executed)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "crawler.yml"


def load():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    data["on"] = data.pop(True, data.get("on"))  # PyYAML reads the key `on` as True
    return data


def test_triggers_manual_and_scheduled():
    data = load()
    assert "workflow_dispatch" in data["on"] and data["on"]["schedule"][0]["cron"]
    inputs = data["on"]["workflow_dispatch"]["inputs"]
    assert {"terms", "field", "max_pages", "force", "retry_failed", "runner"} <= set(inputs)


def test_runs_tests_before_crawling_on_python_312():
    data = load()
    crawl = data["jobs"]["crawl"]
    assert crawl["needs"] == "test"
    for job in data["jobs"].values():
        versions = [s["with"]["python-version"] for s in job["steps"] if "setup-python" in str(s.get("uses"))]
        assert versions == ["3.12"]
    assert any("pytest" in str(s.get("run")) for s in data["jobs"]["test"]["steps"])


def test_one_crawl_at_a_time():
    data = load()
    assert data["concurrency"]["cancel-in-progress"] is False


def test_restore_then_crawl_then_upload_order():
    steps = load()["jobs"]["crawl"]["steps"]
    names = [s.get("name", "") for s in steps]
    assert names.index("Restore latest database snapshot") < names.index("Crawl catalog metadata")
    assert names.index("Crawl catalog metadata") < names.index("Upload database snapshot")


def test_artifact_paths_match_cli_outputs():
    steps = {s.get("name"): s for s in load()["jobs"]["crawl"]["steps"]}
    db = steps["Upload database snapshot"]
    assert db["with"]["name"] == "qazvin-db" and db["with"]["path"] == "data/qazvin_books.sqlite3"
    assert "steps.verify.outputs.ok == 'true'" in db["if"]  # only verified snapshots
    exports = steps["Upload exports"]["with"]["path"]
    assert "exports/books.jsonl" in exports and "exports/qazvin_books_app.sqlite3" in exports
    export_cmd = steps["Export JSONL, app database and report"]["run"]
    assert "--output exports/books.jsonl" in export_cmd
    assert "--output exports/qazvin_books_app.sqlite3" in export_cmd
    assert "--artifact-name qazvin-db" in steps["Restore latest database snapshot"]["run"]


def test_no_secrets_in_repository_files():
    import re

    patterns = [re.compile(p) for p in (r"ghp_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}",
                                        r"AKIA[0-9A-Z]{16}", r"AIza[0-9A-Za-z_\-]{30,}")]
    for path in ROOT.rglob("*"):
        if path.is_file() and ".git" not in path.parts and path.suffix in {".py", ".yml", ".yaml", ".md", ".toml", ".txt", ".cfg"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pattern in patterns:
                assert not pattern.search(text), f"possible secret in {path}"
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets.QB_PROXY_URL" in workflow and "secrets.GITHUB_TOKEN" in workflow


def test_gitignore_excludes_data_and_secrets():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in ("data/", "exports/", "logs/", "reports/", "*.sqlite3", "*.jsonl", ".env"):
        assert entry in ignore


def test_terms_are_split_without_byte_level_tools():
    steps = {s.get("name"): s for s in load()["jobs"]["crawl"]["steps"]}
    run = steps["Resolve search terms"]["run"]
    # `tr` splits bytes and broke Persian input in the first live workflow run.
    assert "tr " not in run and "re.split" in run
