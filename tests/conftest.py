"""Isolate the SQLite store per test so memory never leaks between tests."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(tmp_path / "namo.sqlite3"))
    monkeypatch.setenv("NAMO_SUMMARY_USE_MODEL", "0")
    yield
