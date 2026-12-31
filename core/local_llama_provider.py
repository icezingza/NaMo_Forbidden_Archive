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

    def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        **options: Any,
    ):
        """Yield reply deltas from llama-server using ``stream: true`` (SSE).

        Deltas pass through the shared think-tag filter. If the server does not
        stream (for example it answers with a plain JSON body), the full reply is
        yielded once, so callers can always iterate.
        """
        from core.stream_filter import ThinkTagFilter

        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "stream": True,
        }
        for key, value in options.items():
            if key in _ALLOWED_OPTIONS and value is not None:
                payload[key] = value
        if self.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=data,
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        try:
            resp = self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raise LocalLlamaHTTPError(exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LocalLlamaTransportError("local llama.cpp server is unreachable.") from exc

        flt = ThinkTagFilter()
        with resp:
            content_type = ""
            headers = getattr(resp, "headers", None)
            if headers is not None:
                content_type = str(headers.get("Content-Type", "") or "")
            if "text/event-stream" not in content_type.lower():
                body = resp.read()
                try:
                    parsed = json.loads(body.decode("utf-8"))
                    content = parsed["choices"][0]["message"].get("content") or ""
                except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                    raise LocalLlamaResponseError("response schema is invalid.") from exc
                text = flt.feed(str(content)) + flt.flush()
                if text.strip():
                    yield text.strip()
                return
            leading = True
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    event = json.loads(data_str)
                except ValueError:
                    continue
                choices = event.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content")
                if delta is None:
                    delta = (choices[0].get("message") or {}).get("content")
                if not delta:
                    continue
                piece = flt.feed(str(delta))
                if leading:
                    piece = piece.lstrip()
                    if piece:
                        leading = False
                if piece:
                    yield piece
            tail = flt.flush()
            if leading:
                tail = tail.lstrip()
            tail = tail.rstrip()
            if tail:
                yield tail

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

    def context_size(self, timeout: float = 3.0) -> int | None:
        """Return the server's per-slot context size (`n_ctx`) from `/props`.

        Returns `None` when the server cannot be reached or does not report it.
        """
        root = self.base_url[: -len("/v1")] if self.base_url.endswith("/v1") else self.base_url
        req = urllib.request.Request(f"{root}/props", method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                props = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None
        if not isinstance(props, dict):
            return None
        candidates = [props.get("n_ctx")]
        settings = props.get("default_generation_settings")
        if isinstance(settings, dict):
            candidates.append(settings.get("n_ctx"))
        for value in candidates:
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return None

    def health(self, timeout: float = 3.0) -> bool:
        root = self.base_url[: -len("/v1")] if self.base_url.endswith("/v1") else self.base_url
        req = urllib.request.Request(f"{root}/health", method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 300
        except Exception:
            return False
