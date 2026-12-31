"""One generation pipeline for streaming and non-streaming chat.

Order of checks is the same for both paths:
1. safe word / stop request / sticky aftercare (``core.aftercare_gate``), before
   any engine is selected;
2. engine selection;
3. generation, with ``<think>`` blocks and stray control tokens filtered by
   ``core.stream_filter``.

The character-card age check (21+) runs at startup and whenever a card is loaded.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from typing import Any

from core.stream_filter import ThinkTagFilter, clean_text

# The original user text of the current turn, without recalled memory prefixed.
# Engines that run their own safe-word check must look at this, not at the
# memory-prefixed engine input.
ORIGINAL_USER_TEXT: ContextVar[str | None] = ContextVar("namo_original_user_text", default=None)


def original_user_text(engine_input: str) -> str:
    value = ORIGINAL_USER_TEXT.get()
    return engine_input if value is None else value


def memory_enabled() -> bool:
    return os.getenv("NAMO_LONG_TERM_MEMORY", "1").strip() != "0"


def with_memory_context(text: str, session_id: str) -> str:
    """Prefix the token-budgeted long-term memory context to the engine input."""
    if not memory_enabled():
        return text
    try:
        from core.long_term_memory import build_context

        context = build_context(session_id, text)
    except Exception:
        return text
    if not context:
        return text
    return "[ความจำระยะยาว]\n" + context + "\n\n[ข้อความของผู้ใช้]\n" + text


def engine_records_itself(engine: Any) -> bool:
    """The dark engine already stores each turn through MemoryAdapter."""
    return engine is not None and engine.__class__.__name__ == "DarkNaMoSystem"


def remember_turn(text: str, session_id: str, reply: str, engine: Any = None) -> None:
    if not memory_enabled() or not reply:
        return
    try:
        from core.long_term_memory import record_turn

        record_turn(session_id, text, reply, store_rows=not engine_records_itself(engine))
    except Exception:
        pass


def _gate(text: str, session_id: str) -> dict[str, Any] | None:
    from core.aftercare_gate import GATE

    return GATE.check(text, session_id)


async def generate(
    text: str,
    session_id: str,
    resolve_engine: Callable[[], Any],
) -> tuple[dict[str, Any], str]:
    """Non-streaming generation. Returns (result, engine name)."""
    gated = _gate(text, session_id)
    if gated is not None:
        return gated, "aftercare"
    engine = resolve_engine()
    token = ORIGINAL_USER_TEXT.set(text)
    try:
        result = engine.process_input(with_memory_context(text, session_id), session_id=session_id)
        if asyncio.iscoroutine(result):
            result = await result
    finally:
        ORIGINAL_USER_TEXT.reset(token)
    if isinstance(result.get("text"), str):
        result = dict(result)
        result["text"] = clean_text(result["text"])
        remember_turn(text, session_id, result["text"], engine=engine)
    return result, engine.__class__.__name__


async def _iterate(stream: Any) -> AsyncIterator[str]:
    if hasattr(stream, "__anext__"):
        async for chunk in stream:
            yield chunk
    else:
        for chunk in stream:
            yield chunk


async def stream(
    text: str,
    session_id: str,
    resolve_engine: Callable[[], Any],
) -> tuple[AsyncIterator[str], str, Any]:
    """Streaming generation. Returns (chunk iterator, engine name, engine or None)."""
    gated = _gate(text, session_id)
    if gated is not None:

        async def care() -> AsyncIterator[str]:
            yield gated["text"]

        return care(), "aftercare", None

    engine = resolve_engine()

    async def chunks() -> AsyncIterator[str]:
        flt = ThinkTagFilter()
        collected: list[str] = []
        token = ORIGINAL_USER_TEXT.set(text)
        try:
            engine_text = with_memory_context(text, session_id)
            if hasattr(engine, "stream_input"):
                source = engine.stream_input(engine_text, session_id=session_id)
                if asyncio.iscoroutine(source):
                    source = await source
            else:
                result = engine.process_input(engine_text, session_id=session_id)
                if asyncio.iscoroutine(result):
                    result = await result
                source = iter([result["text"]])
        finally:
            ORIGINAL_USER_TEXT.reset(token)
        token = ORIGINAL_USER_TEXT.set(text)
        try:
            async for chunk in _iterate(source):
                piece = flt.feed(chunk if isinstance(chunk, str) else str(chunk))
                if piece:
                    collected.append(piece)
                    yield piece
        finally:
            ORIGINAL_USER_TEXT.reset(token)
        tail = flt.flush()
        if tail:
            collected.append(tail)
            yield tail
        remember_turn(text, session_id, "".join(collected), engine=engine)

    return chunks(), engine.__class__.__name__, engine
