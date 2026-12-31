"""PC real-model fixes: local context window, lorebook budget, fallback text."""

from __future__ import annotations

import pytest

from core.namo_omega_engine import NaMoOmegaEngine


def _local_engine(monkeypatch: pytest.MonkeyPatch, tmp_path) -> NaMoOmegaEngine:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("NAMO_LLM_CONTEXT_WINDOW", raising=False)
    monkeypatch.setenv("NAMO_LLM_PROVIDER", "local_llama")
    monkeypatch.setenv("NAMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    return NaMoOmegaEngine()


def test_local_context_window_follows_server_props(monkeypatch, tmp_path) -> None:
    engine = _local_engine(monkeypatch, tmp_path)
    provider = engine.model_router._providers["local_llama"]
    monkeypatch.setattr(provider, "context_size", lambda timeout=3.0: 4096)
    engine._sync_local_context_window()
    assert engine.llm_context_window == 4096
    assert engine.context_allocator.config.context_window == 4096


def test_explicit_context_window_is_kept(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NAMO_LLM_CONTEXT_WINDOW", "8192")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("NAMO_LLM_PROVIDER", "local_llama")
    monkeypatch.chdir(tmp_path)
    engine = NaMoOmegaEngine()
    provider = engine.model_router._providers["local_llama"]
    monkeypatch.setattr(provider, "context_size", lambda timeout=3.0: 4096)
    engine._sync_local_context_window()
    assert engine.llm_context_window == 8192


def test_unreachable_server_retries_probe(monkeypatch, tmp_path) -> None:
    engine = _local_engine(monkeypatch, tmp_path)
    provider = engine.model_router._providers["local_llama"]
    calls = {"n": 0}

    def probe(timeout=3.0):
        calls["n"] += 1
        return None if calls["n"] == 1 else 4096

    monkeypatch.setattr(provider, "context_size", probe)
    engine._sync_local_context_window()
    assert engine.llm_context_window == 8192
    engine._sync_local_context_window()
    assert engine.llm_context_window == 4096


def test_lorebook_placements_dropped_when_over_budget(monkeypatch, tmp_path) -> None:
    engine = _local_engine(monkeypatch, tmp_path)
    engine.llm_context_window = 4096
    from core.context_allocator import AllocatorConfig, ContextAllocator

    engine.context_allocator = ContextAllocator(
        AllocatorConfig(context_window=4096, response_reserve=engine.llm_max_tokens)
    )
    system = "ระบบ " * 200
    messages = [
        {"role": "developer", "content": "[LOREBOOK PLACEMENT: HISTORY_DEPTH]\n" + "ก" * 3000},
        {"role": "developer", "content": "[LOREBOOK PLACEMENT: HISTORY_DEPTH]\n" + "ข" * 1500},
        {"role": "user", "content": "สวัสดี"},
    ]
    fitted = engine._fit_lorebook_placements(system, messages, "s")
    assert fitted[-1] == {"role": "user", "content": "สวัสดี"}
    total = engine.context_allocator._count_tokens(system) + sum(
        engine.context_allocator._count_tokens(m["content"]) + 4 for m in fitted
    )
    assert total <= 4096 - engine.llm_max_tokens - 64
    assert len(fitted) < len(messages)


def test_small_prompt_keeps_lorebook(monkeypatch, tmp_path) -> None:
    engine = _local_engine(monkeypatch, tmp_path)
    messages = [
        {"role": "developer", "content": "[LOREBOOK PLACEMENT: HISTORY_DEPTH]\nสั้น"},
        {"role": "user", "content": "สวัสดี"},
    ]
    assert engine._fit_lorebook_placements("ระบบ", messages, "s") == messages


def test_fallback_hides_memory_scaffolding() -> None:
    text = (
        "[ความจำระยะยาว]\n[ความทรงจำที่เกี่ยวข้อง]\n- assistant: ก่อนหน้า\n\n"
        "[ข้อความของผู้ใช้]\nเมื่อกี้ผมบอกว่าผมชื่ออะไร"
    )
    assert NaMoOmegaEngine._fallback_user_text(text) == "เมื่อกี้ผมบอกว่าผมชื่ออะไร"
    assert NaMoOmegaEngine._fallback_user_text("สวัสดี") == "สวัสดี"
