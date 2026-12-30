"""Omega engine: keyless local llama.cpp provider selection and unified safe word."""

from __future__ import annotations

import pytest

from core.local_llama_provider import LocalLlamaProvider
from core.namo_omega_engine import AFTERCARE_TEXT, NaMoOmegaEngine


def test_omega_selects_local_llama_without_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("NAMO_LLM_PROVIDER", "local_llama")
    monkeypatch.chdir(tmp_path)
    engine = NaMoOmegaEngine()
    assert engine.llm_enabled is True
    assert engine.model_router is not None
    provider = engine.model_router._providers["local_llama"]
    assert isinstance(provider, LocalLlamaProvider)
    assert provider.base_url == "http://127.0.0.1:8082/v1"


def test_omega_default_without_key_stays_offline(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("NAMO_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("NAMO_LLM_ENABLED", raising=False)
    monkeypatch.chdir(tmp_path)
    engine = NaMoOmegaEngine()
    assert engine.model_router is None


def _engine(monkeypatch: pytest.MonkeyPatch, tmp_path) -> NaMoOmegaEngine:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    return NaMoOmegaEngine()


async def test_omega_safe_word_forces_aftercare(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    engine = _engine(monkeypatch, tmp_path)
    result = await engine.process_input("อภัย", session_id="safe")
    assert result["text"] == AFTERCARE_TEXT
    assert result["system_status"]["narrative_safety"]["reason_code"] == "SAFE_WORD_AFTERCARE"
    follow = await engine.process_input("ยังไม่พร้อม", session_id="safe")
    assert follow["text"] == AFTERCARE_TEXT
    assert follow["system_status"]["narrative_safety"]["reason_code"] == "AFTERCARE_CONTINUES"
    resumed = await engine.process_input("พร้อมแล้ว", session_id="safe")
    assert resumed["text"] != AFTERCARE_TEXT


async def test_omega_apology_is_not_safe_word(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    engine = _engine(monkeypatch, tmp_path)
    result = await engine.process_input("ขออภัยที่มาช้า", session_id="apology")
    status = result["system_status"].get("narrative_safety") or {}
    assert status.get("reason_code") != "SAFE_WORD_AFTERCARE"
    assert result["text"] != AFTERCARE_TEXT


async def test_omega_safe_word_in_stream(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    engine = _engine(monkeypatch, tmp_path)
    chunks = [chunk async for chunk in engine.stream_input("อภัย", session_id="stream-safe")]
    assert "".join(chunks) == AFTERCARE_TEXT
