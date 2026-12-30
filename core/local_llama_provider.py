"""Keyless client for a local llama.cpp ``llama-server`` (OpenAI-compatible /v1).

Uses only the Python standard library (``urllib``), so it runs on Termux without
compiled wheels. No API key is required or sent. Environment variables:

- ``NAMO_LOCAL_LLAMA_BASE_URL``: default ``http://127.0.0.1:8082/v1``
- ``NAMO_LOCAL_LLAMA_TIMEOUT``: read timeout in seconds, default ``300``
- ``NAMO_LOCAL_LLAMA_MODEL``: model name sent in the request, default ``local``
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

try:  # ModelRouter validates isinstance(provider, BaseProvider).
    from core.model_router import BaseProvider
except Exception:  # pragma: no cover - requests may be absent on Termux
    BaseProvider = object  # type: ignore[assignment,misc]

DEFAULT_BASE_URL = "http://127.0.0.1:8082/v1"
DEFAULT_TIMEOUT = 300.0
DEFAULT_MODEL = "local"

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S)
_THINK_OPEN = re.compile(r"^\s*<think>.*", re.S)

_ALLOWED_OPTIONS = frozenset(
    {
        "temperature",
        "max_tokens",
        "top_p",
        "stop",
        "seed",
        "presence_penalty",
        "frequency_penalty",
        "repeat_penalty",
    }
)


class LocalLlamaError(RuntimeError):
    """Base error for the local llama.cpp provider."""


class LocalLlamaConfigError(LocalLlamaError, ValueError):
    """Invalid provider configuration."""


class LocalLlamaTransportError(LocalLlamaError):
    """The local server could not be reached or timed out."""


class LocalLlamaHTTPError(LocalLlamaError):
    """The local server returned a non-success status."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"local llama.cpp server returned HTTP {status_code}")


class LocalLlamaResponseError(LocalLlamaError):
    """The local server returned a malformed response."""


def strip_think(text: str) -> str:
    """Remove Qwen-style <think> blocks from a reply."""
    t = _THINK_BLOCK.sub("", text or "")
    if "<think>" in t:
        t = _THINK_OPEN.sub("", t)
    return t.strip()


def _env_timeout() -> float:
    raw = os.getenv("NAMO_LOCAL_LLAMA_TIMEOUT")
    if not raw:
        return DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError as exc:
        raise LocalLlamaConfigError("NAMO_LOCAL_LLAMA_TIMEOUT must be a number.") from exc
    if not math.isfinite(value) or value <= 0:
        raise LocalLlamaConfigError("NAMO_LOCAL_LLAMA_TIMEOUT must be positive.")
    return value


class LocalLlamaProvider(BaseProvider):
    """Synchronous Chat Completions client for a local llama.cpp server."""

    keyless = True

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        model: str | None = None,
        disable_thinking: bool = True,
        opener: Any = None,
    ) -> None:
        resolved = (
            base_url
            or os.getenv("NAMO_LOCAL_LLAMA_BASE_URL")
            or os.getenv("NAMO_LLM_BASE_URL")
            or DEFAULT_BASE_URL
        ).rstrip("/")
        parsed = urlparse(resolved)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise LocalLlamaConfigError("base_url must be an http(s) URL.")
        self.base_url = resolved
        self.timeout = float(timeout) if timeout is not None else _env_timeout()
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise LocalLlamaConfigError("timeout must be positive.")
        self.model = model or os.getenv("NAMO_LOCAL_LLAMA_MODEL") or DEFAULT_MODEL
        self.disable_thinking = disable_thinking
        self._opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", 200)
                body = resp.read()
        except urllib.error.HTTPError as exc:
            raise LocalLlamaHTTPError(exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LocalLlamaTransportError("local llama.cpp server is unreachable.") from exc
        if not 200 <= int(status) < 300:
            raise LocalLlamaHTTPError(int(status))
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise LocalLlamaResponseError("response is not valid JSON.") from exc
        if not isinstance(parsed, dict):
            raise LocalLlamaResponseError("response must be a JSON object.")
        return parsed

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        **options: Any,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
        }
        for key, value in options.items():
            if key in _ALLOWED_OPTIONS and value is not None:
                payload[key] = value
        if self.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        body = self._post("/chat/completions", payload)
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LocalLlamaResponseError("response schema is invalid.") from exc
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise LocalLlamaResponseError("response content must be a string.")
        return strip_think(content)

    def generate(self, request: Any) -> str:
        """ModelRouter-compatible entry point (duck-typed ``ModelRequest``)."""
        messages: list[dict[str, str]] = []
        system_prompt = getattr(request, "system_prompt", "")
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        for message in getattr(request, "messages", ()):
            messages.append({"role": message.role, "content": message.content})
        options = request.options_dict() if hasattr(request, "options_dict") else {}
        return self.chat(messages, model=getattr(request, "model_name", None), **options)

    def health(self, timeout: float = 3.0) -> bool:
        root = self.base_url[: -len("/v1")] if self.base_url.endswith("/v1") else self.base_url
        req = urllib.request.Request(f"{root}/health", method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 300
        except Exception:
            return False
