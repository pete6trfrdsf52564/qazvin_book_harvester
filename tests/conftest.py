from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

RESULT_URL = "https://lib.qazvin.iau.ir/portal/tabid/41/Default.aspx?_QISID=43461"


@pytest.fixture
def results_html() -> str:
    return (FIXTURES / "search_results_sample.html").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that tries to open a real socket. Tests use mocked responses only."""
    import socket

    def guard(*args, **kwargs):
        raise RuntimeError("Network access is disabled in tests")

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket, "create_connection", guard)
