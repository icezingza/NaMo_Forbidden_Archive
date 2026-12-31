"""Admin, control room and ASI dream endpoints."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Header
from pydantic import BaseModel

from api import deps

router = APIRouter()


@router.post("/api/dream")
async def trigger_dream(x_admin_secret: str | None = Header(default=None)):
    """Trigger ASI Research & Simulation (Cloud Scheduler Endpoint).

    Requires ASI engine to be loaded and ADMIN_SECRET to be configured.
    """
    deps._assert_admin(x_admin_secret)
    if not deps.compat.asi_engine:
        return {"status": "ASI engine not initialized", "error": "dependencies_missing"}
    try:
        asyncio.create_task(deps.compat.asi_engine.generate_hypothesis())
        return {"status": "NaMo is dreaming and researching..."}
    except Exception as exc:
        deps.logger.error(f"[Dream]: Error: {exc}")
        return {"status": "error", "detail": str(exc)}


@router.get("/v1/admin/sessions")
def list_sessions(x_admin_secret: str | None = Header(default=None)):
    """List active sessions for all loaded engines.

    Protected by X-Admin-Secret header (requires ADMIN_SECRET env var).
    When ADMIN_SECRET is not set, the endpoint is open (dev mode).
    """
    deps._assert_admin(x_admin_secret)
    return {
        "sessions": {
            name: deps._collect_session_keys(inst)
            for name, inst in deps.compat._EngineRegistry._instances.items()
        }
    }


@router.get("/v1/admin/explain")
def explain_decision(x_admin_secret: str | None = Header(default=None)):
    """Admin endpoint to explain AI decision process."""
    deps._assert_admin(x_admin_secret)
    return {
        "explanation": {
            name: (
                inst.fusion_engine.explain()
                if hasattr(inst, "fusion_engine")
                else "No fusion engine"
            )  # noqa: E501
            for name, inst in deps.compat._EngineRegistry._instances.items()
        }
    }


@router.delete("/v1/admin/sessions/{session_id}")
def clear_session(
    session_id: str,
    x_admin_secret: str | None = Header(default=None),
):
    """Purge a session from all loaded engines.

    Removes the session from every per-session state store
    (_session_states, _session_arousal, _session_intensity, session_history).
    Returns which engines actually had data for that session.
    """
    deps._assert_admin(x_admin_secret)
    cleared: dict[str, bool] = {}
    for name, inst in deps.compat._EngineRegistry._instances.items():
        removed = False
        for attr in deps._STATE_ATTRS:
            store = getattr(inst, attr, None)
            if isinstance(store, dict) and session_id in store:
                del store[session_id]
                removed = True
        cleared[name] = removed
    return {"session_id": session_id, "cleared_from": cleared}


@router.get("/v1/control-room/status")
def control_room_status(x_admin_secret: str | None = Header(default=None)):
    """Full Control Room status report (registry, backups, security, tasks)."""
    deps._assert_admin(x_admin_secret)
    return deps._control_room.get_full_status()


@router.post("/v1/control-room/backup")
def trigger_backup(x_admin_secret: str | None = Header(default=None)):
    """Trigger manual state backup."""
    deps._assert_admin(x_admin_secret)
    return deps._control_room.backup.trigger_backup()


@router.get("/v1/control-room/audit")
def security_audit(x_admin_secret: str | None = Header(default=None)):
    """Run security audit scan."""
    deps._assert_admin(x_admin_secret)
    return deps._control_room.auditor.run_audit()


@router.get("/v1/control-room/registry")
def agent_registry():
    """Get active agent registry summary."""
    return deps._control_room.registry.get_summary()


class RouteRequestPayload(BaseModel):
    text: str
    requested_engine: str | None = None


@router.post("/v1/control-room/route")
def route_task(payload: RouteRequestPayload):
    """Fast deterministic task routing endpoint."""
    return deps._control_room.router.route(
        user_input=payload.text,
        requested_engine=payload.requested_engine,
        default_engine=deps.compat.settings.default_engine,
    )


class AnalyzeRequestPayload(BaseModel):
    topic: str
    context: str | None = None


@router.post("/v1/control-room/analyze")
def analyze_architecture(payload: AnalyzeRequestPayload):
    """Run 7-step architecture analysis."""
    return deps._control_room.analyzer.analyze(topic=payload.topic, context=payload.context)
