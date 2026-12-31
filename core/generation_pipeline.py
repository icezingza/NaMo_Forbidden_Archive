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
from collections.abc import AsyncIterator, Callable
from typing import Any

from core.stream_filter import ThinkTagFilter, clean_text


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
    result = engine.process_input(text, session_id=session_id)
    if asyncio.iscoroutine(result):
        result = await result
    if isinstance(result.get("text"), str):
        result = dict(result)
        result["text"] = clean_text(result["text"])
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
        if hasattr(engine, "stream_input"):
            source = engine.stream_input(text, session_id=session_id)
            if asyncio.iscoroutine(source):
                source = await source
        else:
            result = engine.process_input(text, session_id=session_id)
            if asyncio.iscoroutine(result):
                result = await result
            source = iter([result["text"]])
        async for chunk in _iterate(source):
            piece = flt.feed(chunk if isinstance(chunk, str) else str(chunk))
            if piece:
                yield piece
        tail = flt.flush()
        if tail:
            yield tail

    return chunks(), engine.__class__.__name__, engine
