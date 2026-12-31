"""Regression tests for review round 2."""

from __future__ import annotations

import zipfile

from fastapi.testclient import TestClient


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("NAMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(tmp_path / "data" / "namo.sqlite3"))
    monkeypatch.setenv("NAMO_API_KEYS", "round2-key")
    import server

    return TestClient(server.app)


def test_memory_service_does_not_resurrect_deleted_protocol_records(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    import memory_service

    manager = memory_service.MemoryManager()
    manager.store_record(
        memory_service.MemoryStorageRequest(content="ชอบชาอุ่น", session_id="gone")
    )
    manager.store_record(memory_service.MemoryStorageRequest(content="ชอบแมว", session_id="keep"))

    headers = {"X-API-Key": "round2-key"}
    deleted = client.delete("/v1/sessions/gone", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json()["protocol_deleted"] == 1

    recalled = manager.recall_records(memory_service.MemoryQuery())
    assert [r.session_id for r in recalled] == ["keep"]

    manager.store_record(memory_service.MemoryStorageRequest(content="ใหม่", session_id="keep"))
    exported = client.get("/v1/sessions/gone/export", headers=headers).json()
    assert exported["protocol_records"] == []
    kept = client.get("/v1/sessions/keep/export", headers=headers).json()
    assert sorted(r["content"] for r in kept["protocol_records"]) == ["ชอบแมว", "ใหม่"]


def test_delete_session_clears_engine_history_and_aftercare(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    headers = {"X-API-Key": "round2-key"}
    from api import deps
    from core.aftercare_gate import GATE

    engine = deps.compat._EngineRegistry.get(deps.compat.settings.default_engine)
    engine.session_history["wipe"] = [{"role": "user", "content": "ความลับ"}]
    client.post("/v1/chat", json={"text": "อภัย", "session_id": "wipe"}, headers=headers)
    assert GATE.active("wipe") is True

    response = client.delete("/v1/sessions/wipe", headers=headers)
    assert response.status_code == 200
    assert "wipe" not in engine.session_history
    assert GATE.active("wipe") is False


def test_ui_loads_when_started_outside_repo_root(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    gated = client.get("/ui/")
    assert gated.status_code == 200
    assert "age-confirm" in gated.text
    page = client.get("/ui/", cookies={"namo_age_confirmed": "1"})
    assert page.status_code == 200
    assert "age-confirm" not in page.text


def test_backup_includes_state_ledger(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "namo_state.json").write_text('{"sessions": {}}', encoding="utf-8")
    monkeypatch.setenv("NAMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(tmp_path / "data" / "namo.sqlite3"))
    from core.control_room.backup import BackupManager
    from core.sqlite_store import get_store

    get_store()
    result = BackupManager().trigger_backup()
    with zipfile.ZipFile(result["archive_path"]) as archive:
        names = archive.namelist()
    assert "state/namo_state.json" in names
    assert "namo.sqlite3" in names
