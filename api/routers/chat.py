"""Chat, session and streaming endpoints."""

from __future__ import annotations

import asyncio
import json
import uuid

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from api import deps

router = APIRouter()


@router.post("/chat")
@router.post("/session/chat")
async def chat_with_namo(payload: deps.ChatInput, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if not deps.compat._rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="rate_limit_exceeded")

    if payload.session_id:
        session_id = payload.session_id
    elif request.url.path.rstrip("/").endswith("/session/chat"):
        # Compatibility route: callers that omit session_id share "default".
        session_id = "default"
    else:
        session_id = str(uuid.uuid4())
    deps._touch_session(session_id)
    result, engine_name = await deps._gated_or_engine(payload, session_id)

    media = deps._normalize_media(result.get("media_trigger") or {}, deps._get_base_url(request))
    deps.compat._store_memory_if_enabled(
        session_id, payload.text, result["text"], result["system_status"]
    )

    return {
        "response": result["text"],
        "session_id": session_id,
        "media": media,
        "status": result["system_status"],
        "engine": engine_name,
        **deps._compat_fields(result),
    }


@router.post("/v1/chat")
async def chat_with_namo_v1(
    payload: deps.ChatInput,
    request: Request,
    x_api_key: str | None = Header(default=None),
):
    client_ip = request.client.host if request.client else "unknown"
    if not deps.compat._rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="rate_limit_exceeded")

    from core.api_auth import extract_key

    plan, allowed = deps._resolve_plan(extract_key(request.headers) or x_api_key)
    if not allowed and deps.compat.settings.namo_api_keys:
        raise HTTPException(status_code=401, detail="invalid_api_key")

    session_id = payload.session_id or str(uuid.uuid4())
    deps._touch_session(session_id)
    result, engine_name = await deps._gated_or_engine(payload, session_id)

    media = deps._normalize_media(result.get("media_trigger") or {}, deps._get_base_url(request))
    deps.compat._store_memory_if_enabled(
        session_id, payload.text, result["text"], result["system_status"]
    )
    usage_event = {
        "endpoint": "/v1/chat",
        "session_id": session_id,
        "plan": plan,
        "engine": engine_name,
        "text_length": len(payload.text),
    }
    allocation_status = result["system_status"].get("context_allocation")
    if allocation_status is not None:
        usage_event["context_allocation"] = allocation_status
    model_route = result["system_status"].get("model_route")
    if isinstance(model_route, dict):
        usage_event["model_route"] = model_route
    state_ledger = result["system_status"].get("state_ledger")
    if isinstance(state_ledger, dict):
        usage_event["state_ledger"] = state_ledger
    deps.compat._log_usage(usage_event)

    return {
        "response": result["text"],
        "session_id": session_id,
        "media": media,
        "status": result["system_status"],
        "plan": plan,
        "engine": engine_name,
        "narrative": result["text"],
    }


@router.post("/session/reset")
async def session_reset(payload: deps.ChatInput):
    """Reset session state and arousal."""
    session_id = payload.session_id or "default"
    from core.aftercare_gate import GATE

    GATE.reset(session_id)
    active_engine = deps.compat._EngineRegistry.get(deps.compat.settings.default_engine)
    deps._STATE_ATTRS = (
        "_session_states",
        "_session_arousal",
        "_session_intensity",
        "session_history",
    )
    for attr in deps._STATE_ATTRS:
        store = getattr(active_engine, attr, None)
        if isinstance(store, dict):
            store.pop(session_id, None)
    return {"status": "reset", "session_id": session_id}


@router.post("/v1/chat/stream")
async def chat_stream(
    payload: deps.ChatInput,
    request: Request,
    x_api_key: str | None = Header(default=None),
):
    client_ip = request.client.host if request.client else "unknown"
    if not deps.compat._rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="rate_limit_exceeded")

    from core.api_auth import extract_key

    plan, allowed = deps._resolve_plan(extract_key(request.headers) or x_api_key)
    if not allowed and deps.compat.settings.namo_api_keys:
        raise HTTPException(status_code=401, detail="invalid_api_key")

    session_id = payload.session_id or str(uuid.uuid4())
    deps._touch_session(session_id)
    from core.generation_pipeline import stream as pipeline_stream

    chunks, engine_name, active_engine = await pipeline_stream(
        payload.text, session_id, lambda: deps._resolve_engine_from_payload(payload)
    )

    async def _event_stream():
        full_text: list[str] = []
        try:
            async for chunk in chunks:
                full_text.append(chunk)
                data = json.dumps(
                    {
                        "chunk": chunk,
                        "session_id": session_id,
                        "plan": plan,
                        "engine": engine_name,
                    },
                    ensure_ascii=False,
                )
                yield f"data: {data}\n\n"
        except Exception as exc:
            deps.logger.error(
                f"[StreamError]: Exception during stream for session {session_id}: {exc}"
            )
            error_payload = {"error": "stream_failed", "detail": str(exc)}
            err = json.dumps(error_payload, ensure_ascii=False)
            yield f"data: {err}\n\n"
        finally:
            assembled = "".join(full_text)
            deps.compat._store_memory_if_enabled(session_id, payload.text, assembled)
            allocation_status = None
            allocation_getter = getattr(active_engine, "get_context_allocation_status", None)
            if callable(allocation_getter):
                allocation_status = allocation_getter(session_id)
            model_route_status = None
            route_getter = getattr(active_engine, "get_model_route_status", None)
            if callable(route_getter):
                candidate = route_getter(session_id)
                if isinstance(candidate, dict):
                    model_route_status = candidate
            state_ledger_status = None
            ledger_getter = getattr(active_engine, "get_state_ledger_status", None)
            if callable(ledger_getter):
                candidate = ledger_getter(session_id)
                if isinstance(candidate, dict):
                    state_ledger_status = candidate
            usage_event = {
                "endpoint": "/v1/chat/stream",
                "session_id": session_id,
                "plan": plan,
                "engine": engine_name,
                "text_length": len(payload.text),
            }
            if allocation_status is not None:
                usage_event["context_allocation"] = allocation_status
            if model_route_status is not None:
                usage_event["model_route"] = model_route_status
            if state_ledger_status is not None:
                usage_event["state_ledger"] = state_ledger_status
            deps.compat._log_usage(usage_event)
            done_payload = {"done": True, "session_id": session_id, "engine": engine_name}
            if allocation_status is not None:
                done_payload["context_allocation"] = allocation_status
            if model_route_status is not None:
                done_payload["model_route"] = model_route_status
            if state_ledger_status is not None:
                done_payload["state_ledger"] = state_ledger_status
            done_msg = json.dumps(done_payload)
            yield f"data: {done_msg}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream")


@router.get("/v1/status/stream")
async def status_stream(request: Request):
    """Streams the real-time status of the default engine."""
    active_engine = deps.compat._EngineRegistry.get(deps.compat.settings.default_engine)

    async def _event_stream():
        while True:
            try:
                # Check if client is still connected
                if await request.is_disconnected():
                    break

                status = active_engine.get_status()
                status["control_room"] = deps._control_room.get_full_status()
                data = json.dumps(status, ensure_ascii=False)
                yield f"data: {data}\n\n"
                await asyncio.sleep(1)  # Update interval
            except asyncio.CancelledError:
                break
            except Exception:
                # If engine fails, send an error and break
                yield f"data: {json.dumps({'error': 'Engine status unavailable'})}\n\n"
                break

    return StreamingResponse(_event_stream(), media_type="text/event-stream")


@router.get("/v1/engines")
def list_engines():
    """List all registered persona engines."""
    return {
        "engines": deps.compat._EngineRegistry.available(),
        "default": deps.compat.settings.default_engine,
    }
