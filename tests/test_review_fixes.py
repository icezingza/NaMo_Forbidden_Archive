"""Regression tests for review findings on PRs #53-#56."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import stat
import sys
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

import server
from core import sqlite_store
from core.sqlite_store import SQLiteStore, migrate_json_files


def _legacy_protocol_db(tmp_path, monkeypatch):
    """A database as PR #56 left it: rows migrated, documents not populated."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("NAMO_DATA_DIR", str(data))
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(data / "namo.sqlite3"))
    records = [
        {
            "content": content,
            "type": "contextual",
            "session_id": sid,
            "id": rid,
            "created_at": "2025-10-08T04:50:40",
        }
        for content, sid, rid in (("ชอบชาอุ่น", "s1", "mem_1"), ("ชอบแมวส้ม", "s2", "mem_2"))
    ]
    (data / "memory_protocol.json").write_text(
        json.dumps({"records": records, "protocol_metadata": {}}, ensure_ascii=False), "utf-8"
    )
    (data / "memory_history.json").write_text(
        json.dumps(
            [
                {"session_id": "s1", "user": "สวัสดี", "bot": "หวัดดี"},
                {"session_id": "s2", "user": "ไปไหน", "bot": "ไปสวน"},
            ],
            ensure_ascii=False,
        ),
        "utf-8",
    )
    store = SQLiteStore(data / "namo.sqlite3")
    migrate_json_files(store, root=tmp_path / "root")
    with store._lock, store._conn:
        store._conn.execute("DELETE FROM kv WHERE key LIKE 'doc:%'")
        store._conn.execute("DELETE FROM kv WHERE key = 'upgraded:legacy_documents_v1'")
    return store


def test_upgrade_makes_migrated_protocol_records_visible(tmp_path, monkeypatch):
    store = _legacy_protocol_db(tmp_path, monkeypatch)
    assert store.get_document("memory_protocol") is None
    migrate_json_files(store, root=tmp_path / "root")
    doc = store.get_document("memory_protocol")
    assert sorted(r["content"] for r in doc["records"]) == ["ชอบชาอุ่น", "ชอบแมวส้ม"]
    history = store.get_document("memory_history")
    assert [h["session_id"] for h in history] == ["s1", "s2"]
    store.close()

    import memory_service

    manager = memory_service.MemoryManager()
    assert len(manager.memory["records"]) == 2


def test_upgrade_is_idempotent_and_never_restores_deleted_sessions(tmp_path, monkeypatch):
    store = _legacy_protocol_db(tmp_path, monkeypatch)
    store.delete_session("s1")
    migrate_json_files(store, root=tmp_path / "root")
    doc = store.get_document("memory_protocol")
    assert [r["id"] for r in doc["records"]] == ["mem_2"]
    assert [h["session_id"] for h in store.get_document("memory_history")] == ["s2"]
    store.delete_session("s2")
    migrate_json_files(store, root=tmp_path / "root")
    assert store.get_document("memory_protocol")["records"] == []
    assert store.get_document("memory_history") == []
    store.close()


def test_delete_session_removes_compatibility_history_everywhere(tmp_path, monkeypatch):
    from adapters.memory import MemoryAdapter

    monkeypatch.setenv("NAMO_DATA_DIR", str(tmp_path))
    adapter = MemoryAdapter()
    adapter.store_interaction("ความลับหนึ่ง", "ตอบหนึ่ง", session_id="del-1")
    adapter.store_interaction("อีกเรื่อง", "ตอบสอง", session_id="keep-2")
    store = sqlite_store.get_store()
    store.set_summary("del-1", "สรุปความลับ", 1, "deterministic")
    exported = store.export_session("del-1")
    assert exported["history"] and exported["history"][0]["user"] == "ความลับหนึ่ง"
    store.delete_session("del-1")
    assert store.recent("del-1") == []
    assert store.get_summary("del-1") == ""
    history = store.get_document("memory_history")
    assert all(h.get("session_id") != "del-1" for h in history)
    assert adapter.get_last_conversation()["session_id"] == "keep-2"
    exported = store.export_session("del-1")
    assert exported["history"] == [] and exported["memories"] == []


def test_retention_expires_summaries_and_history(tmp_path):
    store = SQLiteStore(tmp_path / "r.sqlite3")
    old = time.time() - 10 * 86400
    store.add_memory("a", "ความลับเก่า", created_at=old)
    store.set_summary("a", "สรุปความลับเก่า", 1, "deterministic")
    store.add_memory("b", "เก่าของ b", created_at=old)
    store.add_memory("b", "ใหม่ของ b")
    store.set_summary("b", "เก่าของ b\nใหม่ของ b", 2, "deterministic")
    store.set_document(
        "memory_history",
        [{"session_id": "a", "user": "x", "timestamp": "2020-01-01T00:00:00Z"}],
    )
    assert store.apply_retention(5) == 2
    assert store.get_summary("a") == ""
    assert "เก่าของ b" not in store.get_summary("b")
    assert "ใหม่ของ b" in store.get_summary("b")
    assert store.get_document("memory_history") == []
    store.close()


def test_custom_sqlite_parent_is_not_chmodded(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o1777)
    store = SQLiteStore(shared / "namo.sqlite3")
    mode = stat.S_IMODE(shared.stat().st_mode)
    store.close()
    assert mode == 0o1777
    assert stat.S_IMODE((shared / "namo.sqlite3").stat().st_mode) == 0o600


def test_story_restart_clears_story_memories():
    from local.slowburn import chat

    store = sqlite_store.get_store()
    store.add_memory("story:แพร", "ความจำเก่าของเรื่อง")
    store.set_summary("story:แพร", "สรุปเก่า", 1, "deterministic")
    chat._sqlite_story_forget("แพร")
    assert store.recent("story:แพร") == []
    assert store.get_summary("story:แพร") == ""


def test_data_dir_created_on_fresh_install(tmp_path, monkeypatch):
    from core.data_paths import data_file

    target = tmp_path / "fresh" / "data"
    monkeypatch.setenv("NAMO_DATA_DIR", str(target))
    path = data_file("memory_history.json")
    assert path.parent.is_dir()


def test_backup_includes_sqlite_and_uses_data_dir(tmp_path, monkeypatch):
    from core.control_room import ControlRoomManager

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("NAMO_DATA_DIR", str(data))
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(data / "namo.sqlite3"))
    monkeypatch.delenv("NAMO_BACKUP_DIR", raising=False)
    store = sqlite_store.get_store()
    store.add_memory("bk", "ข้อมูลในฐานข้อมูล")
    manager = ControlRoomManager()
    assert manager.backup._uses_data_dir
    summary = manager.backup.trigger_backup()
    archive = summary["archive_path"]
    assert str(data / "backups") in archive
    with zipfile.ZipFile(archive) as zf:
        assert "namo.sqlite3" in zf.namelist()
        zf.extract("namo.sqlite3", tmp_path / "out")
    conn = sqlite3.connect(tmp_path / "out" / "namo.sqlite3")
    row = conn.execute("SELECT content FROM memories WHERE session_id='bk'").fetchone()
    conn.close()
    assert row[0] == "ข้อมูลในฐานข้อมูล"
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(archive).st_mode) == 0o600


def test_cli_host_controls_keyless_startup(monkeypatch):
    from core.api_auth import bind_host, check_startup, request_allowed

    for key in ("NAMO_HOST", "HOST", "UVICORN_HOST", "NAMO_API_KEYS", "NAMO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys, "argv", ["uvicorn", "server:app", "--host", "0.0.0.0"])
    assert bind_host() == "0.0.0.0"
    with pytest.raises(RuntimeError):
        check_startup("namo-api", [])
    monkeypatch.setenv("NAMO_ALLOW_NO_AUTH", "1")
    with pytest.raises(RuntimeError):
        check_startup("namo-api", [])
    assert not request_allowed({}, [])
    monkeypatch.setattr(sys, "argv", ["uvicorn", "server:app", "--host=127.0.0.1"])
    assert check_startup("namo-api", []) == "dev-loopback"


def _no_keys(monkeypatch):
    for key in ("NAMO_API_KEYS", "NAMO_API_KEY", "NAMO_HOST", "HOST"):
        monkeypatch.delenv(key, raising=False)


def test_session_chat_keeps_default_session(monkeypatch):
    _no_keys(monkeypatch)
    client = TestClient(server.app)
    r = client.post("/session/chat", json={"text": "สวัสดี"})
    assert r.status_code == 200
    assert r.json()["session_id"] == "default"
    r2 = client.post("/chat", json={"text": "สวัสดี"})
    assert r2.json()["session_id"] != "default"


def test_bearer_key_accepted_by_plan_check(monkeypatch):
    monkeypatch.delenv("NAMO_API_KEY", raising=False)
    monkeypatch.setenv("NAMO_API_KEYS", "bearer-key:vip")
    client = TestClient(server.app)
    r = client.post(
        "/v1/chat", json={"text": "สวัสดี"}, headers={"Authorization": "Bearer bearer-key"}
    )
    assert r.status_code == 200


def test_media_token_allows_browser_media(monkeypatch):
    from core.api_auth import media_token

    monkeypatch.setenv("NAMO_API_KEYS", "media-key")
    client = TestClient(server.app)
    path = "/media/visual/does-not-exist.png"
    assert client.get(path).status_code == 401
    token = media_token(path, ["media-key"])
    assert client.get(path + "?namo_media=" + token).status_code == 404
    assert client.get(path + "?namo_media=bad").status_code == 401


def test_ui_age_gate_blocks_until_confirmed(monkeypatch):
    _no_keys(monkeypatch)
    client = TestClient(server.app)
    r = client.get("/ui/")
    assert r.status_code == 200
    assert "21" in r.text and "age-confirm" in r.text
    assert "index-BfwRVzUE.js" not in r.text
    r = client.post("/ui/age-confirm", data={"next": "/ui/"}, follow_redirects=False)
    assert r.status_code == 303
    assert "namo_age_confirmed=1" in r.headers.get("set-cookie", "")
    client.cookies.set("namo_age_confirmed", "1")
    r = client.get("/ui/")
    assert "index-BfwRVzUE.js" in r.text


def test_dotenv_loaded_before_engine_registry():
    with open("server.py", encoding="utf-8") as f:
        src = f.read()
    assert src.index("load_dotenv()") < src.index("from api import deps")


def test_sticky_aftercare_survives_restart():
    from core.aftercare_gate import AftercareGate

    gate = AftercareGate()
    assert gate.check("อภัย", "sticky") is not None
    fresh = AftercareGate()  # simulates a restart
    result = fresh.check("เล่าต่อหน่อย", "sticky")
    assert result is not None and result["system_status"]["reason"] == "AFTERCARE_CONTINUES"
    assert fresh.check("ขออภัยที่มาช้า", "other") is None
    assert fresh.check("เล่นต่อได้", "sticky") is None
    assert AftercareGate().check("เล่าต่อ", "sticky") is None


def test_negated_english_stop_is_not_stop():
    from core.aftercare_gate import is_stop_request

    assert is_stop_request("stop")
    assert not is_stop_request("don't stop")
    assert not is_stop_request("do not stop")
    assert is_stop_request("don't stop, stop")


def test_slowburn_fallback_requires_right_boundary(monkeypatch):
    from local.slowburn import chat

    monkeypatch.setattr(chat.Lorebook, "tokenize", staticmethod(lambda t: None))
    assert chat.is_safe_word("อภัย")
    assert not chat.is_safe_word("ขออภัย")
    assert not chat.is_safe_word("อภัยให้ฉันด้วย")


def test_stream_filter_buffers_all_control_tokens():
    from core.stream_filter import ThinkTagFilter

    for token in ("<|eot_id|>", "<|start_header_id|>", "<|end_header_id|>", "<|begin_of_text|>"):
        f = ThinkTagFilter()
        out = f.feed("ก่อน " + token[:5])
        out += f.feed(token[5:] + " หลัง")
        out += f.flush()
        assert "<|" not in out, (token, out)
        assert "ก่อน" in out and "หลัง" in out


def test_dark_engine_uses_original_user_text():
    from core.generation_pipeline import ORIGINAL_USER_TEXT, original_user_text

    prefixed = "[ความจำระยะยาว]\n- อภัย\n\n[ข้อความของผู้ใช้]\nเล่าต่อ"
    assert original_user_text(prefixed) == prefixed
    token = ORIGINAL_USER_TEXT.set("เล่าต่อ")
    try:
        assert original_user_text(prefixed) == "เล่าต่อ"
    finally:
        ORIGINAL_USER_TEXT.reset(token)


def test_slowburn_stream_fallback_reuses_json(monkeypatch):
    from local.slowburn import chat

    calls = {"n": 0}

    class Resp(io.BytesIO):
        headers = {"Content-Type": "application/json"}

    def fake_open(req, timeout=0):
        calls["n"] += 1
        body = {"choices": [{"message": {"content": "คำตอบ"}, "finish_reason": "stop"}]}
        return Resp(json.dumps(body).encode())

    monkeypatch.setattr(chat, "open_local", fake_open)
    sess = chat.Session.__new__(chat.Session)
    sess.cfg = {"sampling": {}}
    sess.base = "http://127.0.0.1:1"
    sess._delta_sink = lambda d: None
    out = sess.complete([{"role": "user", "content": "hi"}])
    assert out[0] == "คำตอบ"
    assert calls["n"] == 1


def test_slowburn_safety_gate_blocks_before_model(monkeypatch):
    from local.slowburn import chat

    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("model must not be called")

    monkeypatch.setattr(chat.Session, "complete", boom)
    monkeypatch.setattr(chat, "validate_ages", lambda cfg: None)
    sess = chat.Session.__new__(chat.Session)
    sess.cfg = {"character": {"name": "โม", "age": 26}}
    sess.history = []
    sess.aftercare_mode = False
    sess.story = None
    sess.log = []
    sess.turn("หยุด")
    assert sess.aftercare_mode
    assert called["n"] == 0
