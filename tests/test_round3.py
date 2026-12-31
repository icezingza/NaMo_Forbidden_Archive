"""Round 3: emotion route, password defaults, per-session state deletion."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_emotion_analyze_alias_and_text_route():
    flask = pytest.importorskip("flask")
    from emotion_fusion_engine.app import app

    client = app.test_client()
    for path in ("/analyze/text", "/analyze"):
        response = client.post(path, json={"text": "วันนี้มีความสุขมาก"})
        assert response.status_code == 200
        assert "emotion" in response.get_json()
    assert flask is not None


def test_compose_emotion_uses_flask_and_text_route():
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "emotion_fusion_engine.app" in compose
    assert "core.emotion_engine:app" not in compose
    assert "http://emotion:8092/analyze/text" in compose
    assert "Flask" in Path("requirements.txt").read_text(encoding="utf-8")


def test_no_hardcoded_neo4j_password_default(monkeypatch):
    monkeypatch.delenv("NEO4J_PASSWORD", raising=False)
    from core.memory_service_v2 import Neo4jMemoryService

    service = Neo4jMemoryService.__new__(Neo4jMemoryService)
    # Constructor without connecting: inspect source default instead of connecting.
    source = Path("core/memory_service_v2.py").read_text(encoding="utf-8")
    assert 'os.getenv("NEO4J_PASSWORD", "password")' not in source
    assert service is not None
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "NEO4J_PASSWORD:?" in compose
    assert "NEO4J_PASSWORD:-" not in compose


def test_delete_session_removes_saved_state_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NAMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NAMO_SQLITE_PATH", str(tmp_path / "data" / "namo.sqlite3"))
    monkeypatch.setenv("NAMO_API_KEYS", "round3-key")

    rel = tmp_path / "state" / "relationship_engine"
    fus = tmp_path / "state" / "fusion_engine"
    rel.mkdir(parents=True)
    fus.mkdir(parents=True)
    (rel / "gone.json").write_text("{}", encoding="utf-8")
    (fus / "gone.json").write_text("{}", encoding="utf-8")
    (rel / "keep.json").write_text("{}", encoding="utf-8")
    ledger = tmp_path / "state" / "namo_state.json"
    ledger.write_text(
        json.dumps(
            {"schema_version": 1, "sessions": {"gone": {"state": {}}, "keep": {"state": {}}}}
        ),
        encoding="utf-8",
    )

    import server

    client = TestClient(server.app)
    response = client.delete("/v1/sessions/gone", headers={"X-API-Key": "round3-key"})
    assert response.status_code == 200
    files = response.json()["state_files"]
    assert files["relationship_files"] == 1
    assert files["fusion_files"] == 1
    assert files["ledger_entries"] == 1
    assert not (rel / "gone.json").exists()
    assert not (fus / "gone.json").exists()
    assert (rel / "keep.json").exists()
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert "gone" not in saved["sessions"]
    assert "keep" in saved["sessions"]


def test_compose_mounts_state_directory():
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert compose.count("./state:/app/state:rw") >= 1
