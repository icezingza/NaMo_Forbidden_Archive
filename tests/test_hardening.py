"""Tests for API auth, merged /session/chat, safe word across engines, card age."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import server
from core.aftercare_gate import GATE, is_stop_request
from core.api_auth import check_startup
from core.character_age import CharacterAgeError, check_card_data, check_known_cards
from core.thai_match import is_safe_word
from memory_service import app as memory_app

ENGINES = ["omega", "rinlada", "seraphina", "dark", "ultimate"]


class _FakeEngine:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[str] = []

    def process_input(self, text: str, session_id: str = "default"):
        self.calls.append(text)
        return {
            "text": f"reply-from-{self.name}",
            "media_trigger": {"image": None, "audio": None, "tts": None},
            "system_status": {"arousal": "40"},
        }


class _StreamEngine(_FakeEngine):
    async def stream_input(self, text: str, session_id: str = "default"):
        self.calls.append(text)
        yield f"stream-from-{self.name}"


@pytest.fixture
def fake_engines(monkeypatch):
    engines = {name: _StreamEngine(name) for name in ENGINES}
    monkeypatch.setattr(server._EngineRegistry, "get", classmethod(lambda cls, name: engines[name]))
    monkeypatch.setattr(server.settings, "default_engine", "omega")
    GATE._active.clear()
    yield engines
    GATE._active.clear()


@pytest.fixture
def client():
    return TestClient(server.app)


def _clear_keys(monkeypatch):
    for key in ("NAMO_API_KEYS", "NAMO_API_KEY", "MEMORY_API_KEY", "NAMO_ALLOW_NO_AUTH"):
        monkeypatch.delenv(key, raising=False)


def test_auth_required_when_key_configured(monkeypatch, client):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("NAMO_API_KEYS", "secret-one:standard,secret-two")
    assert client.get("/v1/health").status_code == 200
    assert client.get("/v1/engines").status_code == 401
    assert client.post("/chat", json={"text": "hi"}).status_code == 401
    assert client.post("/session/chat", json={"text": "hi"}).status_code == 401
    assert client.get("/v1/engines", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/v1/engines", headers={"X-API-Key": "secret-one"}).status_code == 200
    assert (
        client.get("/v1/engines", headers={"Authorization": "Bearer secret-two"}).status_code == 200
    )


def test_dev_mode_without_key_allows_loopback_bind(monkeypatch, client):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("NAMO_HOST", "127.0.0.1")
    assert client.get("/v1/engines").status_code == 200


def test_no_key_on_public_bind_is_rejected(monkeypatch, client):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("NAMO_HOST", "0.0.0.0")
    assert client.get("/v1/engines").status_code == 401
    assert client.get("/v1/health").status_code == 200
    with pytest.raises(RuntimeError):
        check_startup("namo-api", [], "0.0.0.0")
    assert check_startup("namo-api", [], "127.0.0.1") == "dev-loopback"
    assert check_startup("namo-api", ["k"], "0.0.0.0") == "auth"


def test_memory_service_requires_key(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("MEMORY_API_KEY", "mem-secret")
    mc = TestClient(memory_app)
    assert mc.get("/health").status_code == 200
    assert mc.post("/recall", json={"query": "x"}).status_code == 401
    assert (
        mc.post("/recall", json={"query": "x"}, headers={"X-API-Key": "mem-secret"}).status_code
        == 200
    )


def test_session_chat_is_single_endpoint_with_both_fields(fake_engines, client):
    # Routers are included lazily by FastAPI, so count through the OpenAPI schema.
    operations = server.app.openapi()["paths"].get("/session/chat", {})
    assert list(operations) == ["post"]
    res = client.post("/session/chat", json={"text": "สวัสดี", "session_id": "merge"})
    assert res.status_code == 200
    data = res.json()
    assert data["response"] == "reply-from-omega"
    assert data["narrative"] == data["response"]
    assert "emotion_state" in data


def test_safe_word_detection():
    assert is_safe_word("อภัย")
    assert is_safe_word("  อภัย ")
    assert not is_safe_word("ขออภัย")
    assert not is_safe_word("ขออภัยที่ตอบช้า")
    assert is_stop_request("หยุด")
    assert is_stop_request("พอแล้ว")
    assert not is_stop_request("อย่าหยุดนะ")


@pytest.mark.parametrize("engine", ENGINES)
def test_safe_word_stops_every_engine_before_selection(fake_engines, client, engine):
    sid = f"safe-{engine}"
    res = client.post("/session/chat", json={"text": "อภัย", "session_id": sid, "engine": engine})
    assert res.status_code == 200
    data = res.json()
    assert data["engine"] == "aftercare"
    assert data["status"]["aftercare"] is True
    assert data["narrative"] == data["response"]
    assert fake_engines[engine].calls == []

    # aftercare stays until a clear resume phrase
    again = client.post(
        "/chat", json={"text": "เล่าต่อหน่อย", "session_id": sid, "engine": engine}
    ).json()
    assert again["engine"] == "aftercare"
    assert fake_engines[engine].calls == []

    resumed = client.post(
        "/v1/chat", json={"text": "พร้อมแล้ว", "session_id": sid, "engine": engine}
    ).json()
    assert resumed["engine"] != "aftercare"
    assert fake_engines[engine].calls == ["พร้อมแล้ว"]


@pytest.mark.parametrize("engine", ENGINES)
def test_apology_does_not_trigger_safe_word(fake_engines, client, engine):
    res = client.post(
        "/chat", json={"text": "ขออภัยที่มาช้า", "session_id": f"ap-{engine}", "engine": engine}
    ).json()
    assert res["engine"] != "aftercare"
    assert fake_engines[engine].calls == ["ขออภัยที่มาช้า"]


def test_other_stop_request_enters_aftercare(fake_engines, client):
    res = client.post(
        "/session/chat", json={"text": "หยุดก่อน", "session_id": "stop", "engine": "dark"}
    ).json()
    assert res["engine"] == "aftercare"
    assert fake_engines["dark"].calls == []


def test_stream_respects_safe_word(fake_engines, client):
    res = client.post(
        "/v1/chat/stream", json={"text": "อภัย", "session_id": "stream", "engine": "rinlada"}
    )
    assert res.status_code == 200
    assert "aftercare" in res.text
    assert "stream-from-rinlada" not in res.text
    assert fake_engines["rinlada"].calls == []


def test_card_age_check_refuses_under_21(tmp_path):
    check_card_data({"character": {"age": 26, "user_age": 30}})
    with pytest.raises(CharacterAgeError):
        check_card_data({"character": {"age": 19}})
    with pytest.raises(CharacterAgeError):
        check_card_data({"characters": [{"name": "x", "age": "20"}]})
    checked = check_known_cards()
    assert checked
    card = tmp_path / "card.json"
    card.write_text(json.dumps({"age": 17}), encoding="utf-8")
    from core.character_age import check_card_file

    with pytest.raises(CharacterAgeError):
        check_card_file(card)


def test_data_paths_migrate_legacy_file(tmp_path, monkeypatch):
    from core import data_paths

    monkeypatch.setenv("NAMO_DATA_DIR", str(tmp_path / "private"))
    target = data_paths.data_file("memory_history.json")
    assert target.parent == tmp_path / "private"
