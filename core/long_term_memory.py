"""Long-term memory: rolling summaries and a token-budgeted prompt context.

- Every ``NAMO_SUMMARY_EVERY_N_TURNS`` turns (default 8) a rolling summary of the
  session is stored in the SQLite store.
- The local model is used for the summary when it is available. Otherwise a
  deterministic fallback keeps the last key lines, so tests never need a model.
- ``build_context`` returns summary + top-k recalled memories + relevant lore,
  trimmed to a token budget.

Callers must run the safe-word/aftercare gate first. This module never runs for
a turn that the gate stops.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable

from core.sqlite_store import SQLiteStore, get_store

logger = logging.getLogger("namo.long_term_memory")


def _int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def summary_interval() -> int:
    return _int_env("NAMO_SUMMARY_EVERY_N_TURNS", 8)


def estimate_tokens(text: str) -> int:
    """Rough token estimate that works for Thai (about 3 characters per token)."""
    return max(1, (len(text or "") + 2) // 3) if text else 0


def deterministic_summary(previous: str, lines: list[str], max_lines: int = 24) -> str:
    """Keep earlier summary lines plus the latest key lines, without duplicates."""
    kept: list[str] = []
    for line in (previous or "").splitlines() + lines:
        line = line.strip()
        if line and line not in kept:
            kept.append(line)
    if len(kept) <= max_lines:
        return "\n".join(kept)
    # Keep the opening lines (names, places, promises) and the latest lines.
    head = max_lines // 2
    return "\n".join(kept[:head] + kept[-(max_lines - head) :])


def _local_model_summary(previous: str, lines: list[str]) -> str | None:
    if os.getenv("NAMO_SUMMARY_USE_MODEL", "1").strip() == "0":
        return None
    provider = os.getenv("NAMO_LLM_PROVIDER", "").strip().lower()
    if provider not in {"local_llama", "llamacpp", "llama_cpp", "llama.cpp"}:
        return None
    try:
        from core.local_llama_provider import LocalLlamaProvider

        client = LocalLlamaProvider(timeout=20)
        if not client.health(timeout=1.5):
            return None
        prompt = (
            "สรุปเรื่องต่อไปนี้เป็นภาษาไทยสั้น ๆ ไม่เกิน 8 บรรทัด "
            "คงชื่อตัวละคร สถานที่ และข้อเท็จจริงสำคัญไว้\n\n"
            + (f"สรุปเดิม:\n{previous}\n\n" if previous else "")
            + "บทสนทนาล่าสุด:\n"
            + "\n".join(lines)
        )
        text = client.chat([{"role": "user", "content": prompt}], temperature=0.2, max_tokens=300)
        return text.strip() or None
    except Exception as exc:
        logger.info("[LTM]: local model summary unavailable: %s", type(exc).__name__)
        return None


def record_turn(
    session_id: str | None,
    user_text: str,
    reply: str,
    *,
    store: SQLiteStore | None = None,
    summarizer: Callable[[str, list[str]], str | None] | None = None,
    store_rows: bool = True,
) -> dict:
    """Store one turn and refresh the rolling summary every N turns.

    ``store_rows=False`` only updates the turn counter and summary, for engines
    that already stored the turn themselves.
    """
    store = store or get_store()
    sid = session_id or "default"
    if store_rows:
        store.add_memory(sid, f"user: {user_text}", role="user", source="turn")
        store.add_memory(sid, f"assistant: {reply}", role="assistant", source="turn")
    turns = store.bump_turn(sid)
    updated = False
    if turns % summary_interval() == 0:
        recent = store.recent(sid, limit=summary_interval() * 2)
        lines = [r["content"] for r in recent if r.get("source") in ("turn", "memory_adapter")]
        previous = store.get_summary(sid)
        fn = summarizer or _local_model_summary
        summary = fn(previous, lines)
        method = "model" if summary else "deterministic"
        if not summary:
            summary = deterministic_summary(previous, lines)
        store.set_summary(sid, summary, turns, method)
        updated = True
    store.apply_retention()
    return {"turns": turns, "summary_updated": updated}


def build_context(
    session_id: str | None,
    query: str,
    *,
    lore: Iterable[str] = (),
    store: SQLiteStore | None = None,
    budget_tokens: int | None = None,
    top_k: int | None = None,
) -> str:
    """Summary + top-k recalled memories + relevant lore, within a token budget."""
    store = store or get_store()
    sid = session_id or "default"
    budget = budget_tokens or _int_env("NAMO_MEMORY_CONTEXT_TOKENS", 600)
    k = top_k or _int_env("NAMO_MEMORY_TOP_K", 4)
    sections: list[str] = []
    summary = store.get_summary(sid)
    if summary:
        sections.append("[สรุปเรื่องที่ผ่านมา]\n" + summary)
    recalled = [
        r["content"]
        for r in store.search(query, session_id=sid, limit=k + 2)
        if r.get("content") and query.strip() and query.strip() not in r["content"]
    ][:k]
    if recalled:
        sections.append("[ความทรงจำที่เกี่ยวข้อง]\n" + "\n".join(f"- {m}" for m in recalled))
    lore_items = [str(x) for x in lore if str(x).strip()]
    if lore_items:
        sections.append("[Lore]\n" + "\n".join(lore_items))

    out: list[str] = []
    used = 0
    for section in sections:
        cost = estimate_tokens(section)
        if used + cost <= budget:
            out.append(section)
            used += cost
            continue
        remaining = budget - used
        if remaining > 20:
            out.append(section[: remaining * 3])
        break
    return "\n\n".join(out)
