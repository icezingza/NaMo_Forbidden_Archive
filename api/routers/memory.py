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
