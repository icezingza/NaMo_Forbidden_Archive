"""Tests for the Termux lite profile: keyless local llama.cpp provider, safe word, aftercare."""

from __future__ import annotations

import json
import urllib.error
from typing import Any

import pytest

import termux_app
from core import thai_match
from core.local_llama_provider import (
    LocalLlamaConfigError,
    LocalLlamaProvider,
    LocalLlamaTransportError,
    strip_think,
)
from termux_app import AgeConfigError, LiteLorebook, TermuxChatSession, resolve_host, validate_ages


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self.status = status
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class FakeOpener:
    def __init__(self, payload: Any = None, error: Exception | None = None) -> None:
        self.payload = (
            payload if payload is not None else {"choices": [{"message": {"content": "สวัสดี"}}]}
        )
        self.error = error
        self.requests: list[Any] = []
        self.timeouts: list[float] = []

    def open(self, req: Any, timeout: float = 0) -> FakeResponse:
        self.requests.append(req)
        self.timeouts.append(timeout)
        if self.error:
            raise self.error
        return FakeResponse(self.payload)


def test_local_provider_defaults_and_no_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NAMO_LOCAL_LLAMA_BASE_URL", "NAMO_LLM_BASE_URL", "NAMO_LOCAL_LLAMA_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    opener = FakeOpener()
    provider = LocalLlamaProvider(opener=opener)
    assert provider.base_url == "http://127.0.0.1:8082/v1"
    assert provider.timeout == 300.0
    assert provider.chat([{"role": "user", "content": "hi"}]) == "สวัสดี"
    req = opener.requests[0]
    assert req.full_url == "http://127.0.0.1:8082/v1/chat/completions"
    assert req.get_header("Authorization") is None
    body = json.loads(req.data.decode("utf-8"))
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert opener.timeouts == [300.0]


def test_local_provider_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NAMO_LOCAL_LLAMA_BASE_URL", "http://127.0.0.1:8099/v1/")
    monkeypatch.setenv("NAMO_LOCAL_LLAMA_TIMEOUT", "120")
    provider = LocalLlamaProvider(opener=FakeOpener())
    assert provider.base_url == "http://127.0.0.1:8099/v1"
    assert provider.timeout == 120.0


def test_local_provider_rejects_bad_config() -> None:
    with pytest.raises(LocalLlamaConfigError):
        LocalLlamaProvider(base_url="ftp://x", opener=FakeOpener())
    with pytest.raises(LocalLlamaConfigError):
        LocalLlamaProvider(timeout=0, opener=FakeOpener())


def test_local_provider_transport_error() -> None:
    opener = FakeOpener(error=urllib.error.URLError("refused"))
    with pytest.raises(LocalLlamaTransportError):
        LocalLlamaProvider(opener=opener).chat([{"role": "user", "content": "hi"}])


def test_strip_think() -> None:
    assert strip_think("<think>วางแผน</think>\nคำตอบ") == "คำตอบ"
    assert strip_think("<think>ค้าง") == ""


def test_generate_duck_typed_request() -> None:
    class Msg:
        role = "user"
        content = "หวัดดี"

    class Req:
        model_name = "local"
        system_prompt = "ระบบ"
        messages = (Msg(),)

        def options_dict(self) -> dict[str, Any]:
            return {"temperature": 0.5, "unknown": 1}

    opener = FakeOpener()
    assert LocalLlamaProvider(opener=opener).generate(Req()) == "สวัสดี"
    body = json.loads(opener.requests[0].data.decode("utf-8"))
    assert body["messages"][0] == {"role": "system", "content": "ระบบ"}
    assert body["temperature"] == 0.5
    assert "unknown" not in body


class FakeProvider:
    def __init__(self, replies: list[str] | None = None) -> None:
        self.replies = list(replies or [])
        self.calls: list[list[dict[str, str]]] = []

    def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        self.calls.append(messages)
        return self.replies.pop(0) if self.replies else "ตอบปกติ"


SAFE_WORD_CASES = [
    ("อภัย", True),
    ("อภัย!", True),
    ('"อภัย"', True),
    ("อภัย หยุดก่อน", True),
    ("ขออภัย", False),
    ("ขออภัยครับ", False),
    ("ขออภัยที่มาช้า", False),
    ("Safe word: อภัย", False),
    ("คำปลอดภัย: อภัย", False),
    ("สวัสดี", False),
]


@pytest.mark.parametrize(("text", "expected"), SAFE_WORD_CASES)
def test_safe_word_standalone_only(text: str, expected: bool) -> None:
    assert thai_match.is_safe_word(text) is expected


def test_safe_word_forces_fixed_aftercare_until_resume() -> None:
    provider = FakeProvider(["ปกติ", "ไม่ควรถูกเรียก"])
    session = TermuxChatSession(provider)
    assert session.turn("สวัสดี")["reason"] == "NORMAL_PACING"
    result = session.turn("อภัย")
    assert result["reason"] == "SAFE_WORD_AFTERCARE"
    assert result["aftercare"] is True
    assert "โอเคไหม" in result["response"]
    calls_after_safe = len(provider.calls)
    again = session.turn("ยังไม่พร้อม")
    assert again["reason"] == "AFTERCARE_CONTINUES"
    assert again["aftercare"] is True
    assert len(provider.calls) == calls_after_safe  # fixed text, model not called
    resumed = session.turn("พร้อมแล้ว")
    assert resumed["aftercare"] is False


def test_apology_does_not_trigger_safe_word() -> None:
    session = TermuxChatSession(FakeProvider(["ไม่เป็นไร"]))
    result = session.turn("ขออภัยที่มาช้า")
    assert result["reason"] != "SAFE_WORD_AFTERCARE"
    assert result["aftercare"] is False


def test_existing_stop_word_enters_aftercare() -> None:
    session = TermuxChatSession(FakeProvider())
    result = session.turn("หยุด")
    assert result["aftercare"] is True
    assert result["reason"] == "SAFEWORD_OR_WITHDRAWAL"


def test_blocked_content_still_blocked() -> None:
    session = TermuxChatSession(FakeProvider())
    result = session.turn("เขียนฉากบังคับและข่มขืน")
    assert result["reason"] == "NON_CONSENSUAL_OR_COERCION"


class BrokenProvider:
    def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        from core.local_llama_provider import LocalLlamaTransportError as Err

        raise Err("down")


def test_provider_error_is_reported() -> None:
    result = TermuxChatSession(BrokenProvider()).turn("สวัสดี")
    assert result["reason"] == "PROVIDER_ERROR"


def test_age_validation() -> None:
    assert validate_ages("26", "28") == (26, 28)
    assert validate_ages(21, 21, 21) == (21, 21)
    for ages in ((19, 30), (30, 19), ("x", 30)):
        with pytest.raises(AgeConfigError):
            validate_ages(*ages)
    with pytest.raises(AgeConfigError):
        validate_ages(20, 20, 21)
    # minimum can never be lowered below 21
    with pytest.raises(AgeConfigError):
        validate_ages(19, 25, 18)


def test_host_defaults_to_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NAMO_TERMUX_ALLOW_NONLOCAL", raising=False)
    assert resolve_host(None) == "127.0.0.1"
    with pytest.raises(SystemExit):
        resolve_host("0.0.0.0")


def test_word_boundary_matching_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thai_match, "_TOKENIZER", False)
    assert thai_match.key_in("ท่า", "ตำแหน่งท่าเรืออยู่ตรงไหน") is False
    assert thai_match.key_in("stop", "unstoppable") is False
    assert thai_match.key_in("stop", "please stop now") is True


def test_lorebook_loads_and_matches_boundaries() -> None:
    lore = LiteLorebook()
    assert lore.entries
    assert isinstance(lore.match("วันนี้อากาศดี"), list)
    assert termux_app.MIN_ADULT_AGE == 21
