"""Local token estimate and relationship-tag stripping."""

from __future__ import annotations

from core.namo_omega_engine import NaMoOmegaEngine
from core.stream_filter import ThinkTagFilter, clean_text


def test_local_llama_uses_conservative_token_estimate(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("NAMO_LLM_BASE_URL", raising=False)
    monkeypatch.setenv("NAMO_LLM_PROVIDER", "local_llama")
    monkeypatch.chdir(tmp_path)
    engine = NaMoOmegaEngine()
    assert engine.context_allocator._estimation_method == "conservative_unicode:local_llama"
    thai = "สวัสดีโม วันนี้อากาศดีนะ"
    assert engine.context_allocator._count_tokens(thai) >= len(thai)


def test_rel_tags_removed() -> None:
    assert clean_text("<REL:STRANGER>   *ยิ้ม* สวัสดี") == "*ยิ้ม* สวัสดี"
    f = ThinkTagFilter()
    out = f.feed("<REL:NE") + f.feed("ARBY>  \nสวัสดี") + f.flush()
    assert "REL" not in out
    assert "สวัสดี" in out
    f = ThinkTagFilter()
    out = f.feed("ราคา < 5") + f.flush()
    assert out == "ราคา < 5"
