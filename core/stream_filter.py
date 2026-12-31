"""Incremental filter for streamed model output.

Removes Qwen-style ``<think>...</think>`` blocks and stray control tokens such as
``<|im_end|>`` even when a tag is split across chunks. The same filter is used by
the streaming and non-streaming paths so both return the same text.
"""

from __future__ import annotations

import re

_STRAY = re.compile(
    r"<\|(?:im_start|im_end|endoftext|eot_id|start_header_id|end_header_id|begin_of_text)\|>"
    r"|</?think>"
)
_OPEN = "<think>"
_CLOSE = "</think>"
_PARTIAL_CANDIDATES = (
    _OPEN,
    _CLOSE,
    "<|im_start|>",
    "<|im_end|>",
    "<|endoftext|>",
    "<|eot_id|>",
    "<|start_header_id|>",
    "<|end_header_id|>",
    "<|begin_of_text|>",
)


def _partial_suffix_len(text: str) -> int:
    """Length of the longest suffix of text that is a proper prefix of a tag."""
    best = 0
    for tag in _PARTIAL_CANDIDATES:
        for size in range(1, min(len(tag) - 1, len(text)) + 1):
            if text.endswith(tag[:size]):
                best = max(best, size)
    if text.endswith("<|") or text.endswith("<"):
        best = max(best, 1)
    return best


class ThinkTagFilter:
    """Feed chunks in, get clean text out. Call flush() at the end."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, chunk: str) -> str:
        self._buf += chunk or ""
        out: list[str] = []
        while True:
            if self._in_think:
                end = self._buf.find(_CLOSE)
                if end < 0:
                    keep = _partial_suffix_len(self._buf)
                    self._buf = self._buf[len(self._buf) - keep :] if keep else ""
                    break
                self._buf = self._buf[end + len(_CLOSE) :]
                self._in_think = False
                continue
            start = self._buf.find(_OPEN)
            if start >= 0:
                out.append(self._clean(self._buf[:start]))
                self._buf = self._buf[start + len(_OPEN) :]
                self._in_think = True
                continue
            keep = _partial_suffix_len(self._buf)
            emit = self._buf[: len(self._buf) - keep] if keep else self._buf
            self._buf = self._buf[len(emit) :]
            out.append(self._clean(emit))
            break
        return "".join(out)

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        if self._in_think:
            self._in_think = False
            return ""
        return self._clean(rest)

    @staticmethod
    def _clean(text: str) -> str:
        return _STRAY.sub("", text)


def clean_text(text: str) -> str:
    """Filter a complete reply with the same rules as the streaming filter."""
    f = ThinkTagFilter()
    return (f.feed(text or "") + f.flush()).strip()
