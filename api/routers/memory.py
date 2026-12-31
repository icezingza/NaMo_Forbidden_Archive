"""Memory consolidation and idle webhook endpoints."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.post("/v1/system/consolidate-memory")
async def consolidate_memory(session_id: str = "default"):
    """Cloud Scheduler Webhook: Midnight Dream Loop Consolidation."""
    from core.memory_service_v2 import Neo4jMemoryService

    neo4j_service = Neo4jMemoryService()
    res = neo4j_service.consolidate_memories(session_id=session_id)
    return {"status": "success", "result": res}


@router.post("/v1/system/ping-idle")
async def ping_idle():
    """Cloud Scheduler Webhook: Check 12-hour idle state for Telegram proactive engagement."""
    return {
        "status": "idle_checked",
        "idle_trigger": True,
        "message": "พี่ไอซ์คะ... โมคิดถึงจังเลย วันนี้ไม่ได้คุยกันตั้งหลายชั่วโมงแล้วนะคะ 💕",
    }


@router.get("/v1/sessions/{session_id}/export")
async def export_session(session_id: str):
    """Export one session (memories, summary, turn count) as JSON."""
    from core.sqlite_store import get_store

    return get_store().export_session(session_id)


@router.delete("/v1/sessions/{session_id}")
async def delete_session(session_id: str):
    """Delete one session's memories and summary."""
    from core.sqlite_store import get_store

    result = get_store().delete_session(session_id)
    # The SQLite rows are gone, but a loaded engine still holds this session's
    # recent turns in memory and would send them to the model on the next turn.
    # Drop that in-process state, and the sticky aftercare flag, as well.
    from api import deps
    from core.aftercare_gate import GATE

    engines_cleared: dict[str, bool] = {}
    for name, inst in deps.compat._EngineRegistry._instances.items():
        removed = False
        for attr in (*deps._STATE_ATTRS, "_session_relationships", "_session_fusion"):
            store = getattr(inst, attr, None)
            if isinstance(store, dict) and session_id in store:
                del store[session_id]
                removed = True
        engines_cleared[name] = removed
    GATE.reset(session_id)
    from core.session_cleanup import delete_session_state_files

    state_files = delete_session_state_files(session_id)
    return {
        "status": "deleted",
        "session_id": session_id,
        **result,
        "engines_cleared": engines_cleared,
        "state_files": state_files,
    }
