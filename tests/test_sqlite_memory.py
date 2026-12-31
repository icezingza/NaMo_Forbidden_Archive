"""SQLite store, migration, session export/delete, long-term memory."""

from __future__ import annotations

import json
import os
import stat

from fastapi.testclient import TestClient

import server
from core import sqlite_store
from core.long_term_memory import build_context, record_turn
from core.sqlite_store import SQLiteStore, migrate_json_files


def test_wal_and_permissions(tmp_path):
    store = SQLiteStore(tmp_path / "db" / "namo.sqlite3")
    mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(store.path.parent).st_mode) == 0o700
    store.close()


def test_search_thai_and_english(tmp_path):
    store = SQLiteStore(tmp_path / "s.sqlite3")
    store.add_memory("a", "วันนี้อากาศดีที่เชียงใหม่")
    store.add_memory("a", "We visited the old library together")
    store.add_memory("a", '{"type": "profile_snapshot", "note": "nothing"}')
    thai = [r["content"] for r in store.search("เชียงใหม่", session_id="a")]
    assert "วันนี้อากาศดีที่เชียงใหม่" in thai
    assert not any("profile_snapshot" in t for t in thai)
    eng = [r["content"] for r in store.search("library", session_id="a")]
    assert eng == ["We visited the old library together"]
    store.close()


def test_search_like_fallback(tmp_path, monkeypatch):
    store = SQLiteStore(tmp_path / "l.sqlite3")
    store.fts_enabled = False
    store.add_memory("a", "วันนี้อากาศดีที่เชียงใหม่")
    store.add_memory("a", "We visited the old library together")
    assert store.search("เชียงใหม่", session_id="a")[0]["content"] == "วันนี้อากาศดีที่เชียงใหม่"
    assert store.search("library", session_id="a")[0]["content"].startswith("We visited")
    store.close()


def test_migration_idempotent_and_keeps_bak(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("NAMO_DATA_DIR", str(data))
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(data / "namo.sqlite3"))
    history = [{"session_id": "s1", "user": "สวัสดี", "bot": "สวัสดีค่ะ"}]
    (data / "memory_history.json").write_text(json.dumps(history, ensure_ascii=False), "utf-8")
    (data / "memory_protocol.json").write_text(
        json.dumps({"records": [{"content": "จำได้ว่าชอบชา"}], "protocol_metadata": {}}),
        "utf-8",
    )
    root = tmp_path / "root"
    story = root / "local" / "slowburn" / "stories" / "เรื่อง"
    story.mkdir(parents=True)
    (story / "state.json").write_text(json.dumps({"turn_count": 3}), "utf-8")
    store = SQLiteStore(data / "namo.sqlite3")
    first = migrate_json_files(store, root=root)
    assert first["memory_history"] == 1
    assert first["memory_protocol"] == 1
    assert first["story_state"] == 1
    assert (data / "memory_history.json").exists()
    assert (data / "memory_history.json.bak").exists()
    assert (story / "state.json").exists() and (story / "state.json.bak").exists()
    assert store.get_story_state("เรื่อง") == {"turn_count": 3}
    assert migrate_json_files(store, root=root) == {}
    assert len(store.recent("s1")) == 1
    store.close()


def test_retention(tmp_path):
    import time

    store = SQLiteStore(tmp_path / "r.sqlite3")
    store.add_memory("a", "old", created_at=time.time() - 10 * 86400)
    store.add_memory("a", "new")
    assert store.apply_retention(0) == 0
    assert store.apply_retention(5) == 1
    assert [r["content"] for r in store.recent("a")] == ["new"]
    store.close()


def test_summary_every_n_turns_and_context_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("NAMO_SUMMARY_EVERY_N_TURNS", "3")
    store = SQLiteStore(tmp_path / "m.sqlite3")
    for i in range(2):
        assert not record_turn("s", f"ถาม {i} เรื่องแมวส้ม", f"ตอบ {i}", store=store)[
            "summary_updated"
        ]
    assert record_turn("s", "ถาม 2", "ตอบ 2", store=store)["summary_updated"]
    assert "แมวส้ม" in store.get_summary("s")
    ctx = build_context("s", "แมวส้ม", store=store, budget_tokens=40)
    assert "สรุปเรื่องที่ผ่านมา" in ctx
    from core.long_term_memory import estimate_tokens

    assert estimate_tokens(ctx) <= 45
    store.close()


def test_session_export_and_delete_require_key(monkeypatch):
    monkeypatch.setenv("NAMO_API_KEYS", "k1")
    store = sqlite_store.get_store()
    store.add_memory("sess-x", "ความลับของเซสชัน")
    client = TestClient(server.app)
    assert client.get("/v1/sessions/sess-x/export").status_code == 401
    assert client.delete("/v1/sessions/sess-x").status_code == 401
    headers = {"X-API-Key": "k1"}
    exported = client.get("/v1/sessions/sess-x/export", headers=headers)
    assert exported.status_code == 200
    assert exported.json()["memories"][0]["content"] == "ความลับของเซสชัน"
    deleted = client.delete("/v1/sessions/sess-x", headers=headers)
    assert deleted.status_code == 200 and deleted.json()["memories_deleted"] == 1
    assert client.get("/v1/sessions/sess-x/export", headers=headers).json()["memories"] == []


def test_pipeline_injects_memory_after_gate(monkeypatch):
    from core.aftercare_gate import GATE
    from core.generation_pipeline import with_memory_context

    store = sqlite_store.get_store()
    store.add_memory("p1", "user: เราไปเชียงใหม่กัน")
    text = with_memory_context("เชียงใหม่เป็นยังไง", "p1")
    assert "เชียงใหม่" in text and text.endswith("เชียงใหม่เป็นยังไง")
    GATE._active.clear()
