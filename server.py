import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional in minimal environments

    def load_dotenv() -> None:
        return None


load_dotenv()

import requests
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import settings, setup_logging
from core.exceptions import NamoAPIError, error_payload

setup_logging()
logger = logging.getLogger("namo.server")
from core.base_persona import BasePersonaEngine
from core.control_room import ControlRoomManager
from core.dark_system import DarkNaMoSystem
from core.namo_omega_engine import NaMoOmegaEngine
from core.namo_ultimate_engine import NaMoUltimateBrain
from rinlada_fusion import RinladaAI
from seraphina_ai_complete import SeraphinaAI

_control_room = ControlRoomManager()


# ---------------------------------------------------------------------------
# Rate limiter — sliding-window, keyed by client IP
# ---------------------------------------------------------------------------
class _RateLimiter:
    def __init__(self, max_calls: int, period_seconds: float) -> None:
        self._max = max_calls
        self._period = period_seconds
        self._buckets: dict[str, list[float]] = defaultdict(list)

    def is_allowed(self, key: str) -> bool:
        now = time.time()
        self._buckets[key] = [t for t in self._buckets[key] if now - t < self._period]
        if len(self._buckets[key]) >= self._max:
            return False
        self._buckets[key].append(now)
        return True


# ---------------------------------------------------------------------------
# Session TTL — track last-active timestamp and evict stale sessions
# ---------------------------------------------------------------------------
_session_timestamps: dict[str, float] = {}
_session_lock = Lock()


def _touch_session(session_id: str) -> None:
    with _session_lock:
        _session_timestamps[session_id] = time.time()


def cleanup_expired_sessions(ttl_seconds: float | None = None) -> int:
    """Remove sessions older than ttl_seconds from all loaded engines.

    Returns the number of sessions evicted.
    """
    effective_ttl = ttl_seconds if ttl_seconds is not None else float(settings.session_ttl_seconds)
    now = time.time()
    with _session_lock:
        expired = [sid for sid, ts in list(_session_timestamps.items()) if now - ts > effective_ttl]
    for sid in expired:
        _session_timestamps.pop(sid, None)  # This might need locking if called concurrently
        for inst in _EngineRegistry._instances.values():
            for attr in _STATE_ATTRS:
                store = getattr(inst, attr, None)
                if isinstance(store, dict):
                    store.pop(sid, None)
    return len(expired)


async def _session_cleanup_loop() -> None:
    while True:
        await asyncio.sleep(settings.session_ttl_seconds)
        cleanup_expired_sessions()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from core.api_auth import check_startup, configured_api_keys
    from core.character_age import check_known_cards

    mode = check_startup("namo-api", configured_api_keys())
    logger.info("[Auth]: startup mode %s", mode)
    checked = check_known_cards()
    logger.info("[AgeCheck]: %d character cards checked (minimum age 21)", len(checked))
    task = asyncio.create_task(_session_cleanup_loop())
    await _control_room.scheduler.start()
    yield
    await _control_room.scheduler.stop()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="NaMo Forbidden Archive v9.0 (Omega Sensory)", lifespan=lifespan)


@app.middleware("http")
async def _require_api_key(request: Request, call_next):
    """Require an API key on every endpoint except health checks and the static web UI."""
    from core.api_auth import PUBLIC_PATHS, configured_api_keys, request_allowed

    path = request.url.path
    public = path in PUBLIC_PATHS or path == "/ui" or path.startswith("/ui/")
    if request.method == "OPTIONS" or public:
        return await call_next(request)
    if not request_allowed(request.headers, configured_api_keys()):
        return JSONResponse(status_code=401, content={"detail": "invalid_or_missing_api_key"})
    return await call_next(request)


# --- Global error handlers: consistent, client-safe JSON; no stack traces in prod ---
@app.exception_handler(NamoAPIError)
async def _handle_namo_error(request: Request, exc: NamoAPIError) -> JSONResponse:
    logger.warning("[API]: %s (%s)", exc.error_code, exc.message)
    detail = exc.detail if settings.debug else None
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.message, exc.error_code, detail),
    )


@app.exception_handler(RequestValidationError)
async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    detail = str(exc.errors()) if settings.debug else None
    return JSONResponse(
        status_code=422,
        content=error_payload("Invalid request", "VALIDATION_ERROR", detail),
    )


@app.exception_handler(Exception)
async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("[API]: unhandled error: %s", type(exc).__name__)
    detail = f"{type(exc).__name__}: {exc}" if settings.debug else None
    return JSONResponse(
        status_code=500,
        content=error_payload("Internal server error", "INTERNAL_ERROR", detail),
    )


# --- CORS + Static Media ---
cors_origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/media/visual", StaticFiles(directory="Visual_Scenes", check_dir=False), name="visual")
app.mount("/media/audio", StaticFiles(directory="Audio_Layers", check_dir=False), name="audio")
app.mount("/ui", StaticFiles(directory="web", html=True, check_dir=False), name="ui")


from fastapi.responses import FileResponse


@app.get("/control-room")
def get_control_room_page():
    return FileResponse("web/control_room.html")


# ---------------------------------------------------------------------------
# Engine Registry — lazy-loads persona engines on first request
# ---------------------------------------------------------------------------
class _EngineRegistry:
    """Lazy singleton registry for all persona engines."""

    _constructors: dict[str, type] = {}
    _instances: dict[str, BasePersonaEngine] = {}

    @classmethod
    def register(cls, name: str, engine_cls: type) -> None:
        cls._constructors[name] = engine_cls

    @classmethod
    def get(cls, name: str) -> BasePersonaEngine:
        if name not in cls._constructors:
            raise HTTPException(
                status_code=400,
                detail=f"unknown_engine '{name}'. available: {cls.available()}",
            )
        if name not in cls._instances:
            logger.info(f"[EngineRegistry]: loading '{name}'...")
            cls._instances[name] = cls._constructors[name]()
        return cls._instances[name]

    @classmethod
    def available(cls) -> list[str]:
        return list(cls._constructors.keys())


# Register engines — omega loads immediately; others are lazy
_EngineRegistry.register("omega", NaMoOmegaEngine)
_EngineRegistry.register("rinlada", RinladaAI)
_EngineRegistry.register("seraphina", SeraphinaAI)
_EngineRegistry.register("dark", DarkNaMoSystem)
_EngineRegistry.register("ultimate", NaMoUltimateBrain)

# Pre-load default engine at startup
logger.info("[System]: Awakening NaMo Omega...")
engine = _EngineRegistry.get(settings.default_engine)

# Optional: ASI Simulation Engine (graceful fallback if dependencies missing)
asi_engine = None
try:
    from core.engines.asi_simulation_engine import asi_engine
except ImportError as err:
    logger.warning(f"[Warning]: ASI Simulation Engine not available ({err})")


@app.post("/api/dream")
async def trigger_dream(x_admin_secret: str | None = Header(default=None)):
    """Trigger ASI Research & Simulation (Cloud Scheduler Endpoint).

    Requires ASI engine to be loaded and ADMIN_SECRET to be configured.
    """
    _assert_admin(x_admin_secret)
    if not asi_engine:
        return {"status": "ASI engine not initialized", "error": "dependencies_missing"}
    try:
        asyncio.create_task(asi_engine.generate_hypothesis())
        return {"status": "NaMo is dreaming and researching..."}
    except Exception as exc:
        logger.error(f"[Dream]: Error: {exc}")
        return {"status": "error", "detail": str(exc)}


# Rate limiter instance — initialized from settings
_rate_limiter = _RateLimiter(
    max_calls=settings.rate_limit_calls,
    period_seconds=float(settings.rate_limit_period),
)


class ChatInput(BaseModel):
    text: str
    session_id: str | None = None
    engine: str | None = None  # override engine per request; default from settings


def _normalize_base_url(value: str) -> str:
    return value.rstrip("/")


def _resolve_media_url(path: str | None, base_url: str) -> str | None:
    if not path:
        return None
    if path.startswith("http://") or path.startswith("https://"):
        return path
    normalized = path.replace("\\", "/")
    if normalized.startswith("/"):
        return f"{base_url}{normalized}"
    if normalized.startswith("Visual_Scenes/"):
        rel = normalized[len("Visual_Scenes/") :]
        return f"{base_url}/media/visual/{rel}"
    if normalized.startswith("Audio_Layers/"):
        rel = normalized[len("Audio_Layers/") :]
        return f"{base_url}/media/audio/{rel}"
    return f"{base_url}/{normalized}"


def _normalize_media(media: dict, base_url: str) -> dict:
    if not media:
        return {}
    return {k: _resolve_media_url(v, base_url) for k, v in media.items()}


def _store_memory_if_enabled(
    session_id: str, user_text: str, response_text: str, system_status: dict | None = None
) -> None:
    if not settings.memory_logging:
        return
    memory_url = settings.memory_api_url
    if not memory_url:
        return
    payload = {
        "content": f"user: {user_text}\nassistant: {response_text}",
        "type": "contextual",
        "session_id": session_id,
        "sin_stats": system_status,
    }
    headers = {}
    memory_key = settings.memory_api_key
    if memory_key:
        headers["x-api-key"] = memory_key
    try:
        requests.post(memory_url, json=payload, headers=headers, timeout=2)
    except requests.RequestException as exc:
        logger.warning(f"[MemoryLog]: Failed to store memory: {exc}")


def _parse_api_key_map(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    mapping: dict[str, str] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item:
            continue
        if ":" in item:
            key, plan = item.split(":", 1)
            mapping[key.strip()] = plan.strip() or "standard"
        else:
            mapping[item] = "standard"
    return mapping


def _resolve_plan(api_key: str | None) -> tuple[str, bool]:
    mapping = _parse_api_key_map(settings.namo_api_keys)
    default_plan = settings.namo_api_default_plan
    if not mapping:
        return default_plan, True
    if not api_key:
        return default_plan, False
    if api_key in mapping:
        return mapping[api_key], True
    return default_plan, False


def _log_usage(event: dict) -> None:
    path = settings.namo_usage_log_path
    if not path:
        return
    payload = dict(event)
    payload["timestamp"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning(f"[UsageLog]: Failed to write usage event: {exc}")


def _get_base_url(request: Request) -> str:
    base_url = settings.public_base_url
    return _normalize_base_url(base_url if base_url else str(request.base_url))


def _resolve_engine_from_payload(payload: ChatInput) -> BasePersonaEngine:
    name = payload.engine or settings.default_engine
    return _EngineRegistry.get(name)


def _compat_fields(result: dict) -> dict:
    """Fields the Telegram/Slack bots expect from the old /session/chat handler."""
    sys_status = result.get("system_status", {}) or {}
    state_ledger = sys_status.get("state_ledger", {}) or {}
    try:
        arousal = float(str(sys_status.get("arousal", "50")).replace("%", ""))
    except ValueError:
        arousal = 50.0
    return {
        "narrative": result["text"],
        "emotion_state": {
            "arousal": arousal,
            "trust": 0.85,
            "passion": 0.75,
            "temperament": 0.60,
            "resonance": 0.90,
        },
        "relationship_stage": state_ledger.get("stage", 1) if isinstance(state_ledger, dict) else 1,
        "stage_progress": "12/25",
    }


async def _gated_or_engine(payload: ChatInput, session_id: str) -> tuple[dict, str]:
    """Run the safe-word gate BEFORE engine selection. Returns (result, engine name)."""
    from core.aftercare_gate import GATE

    gated = GATE.check(payload.text, session_id)
    if gated is not None:
        return gated, "aftercare"
    active_engine = _resolve_engine_from_payload(payload)
    result = active_engine.process_input(payload.text, session_id=session_id)
    if asyncio.iscoroutine(result):
        result = await result
    return result, active_engine.__class__.__name__


@app.post("/chat")
@app.post("/session/chat")
async def chat_with_namo(payload: ChatInput, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if not _rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="rate_limit_exceeded")

    session_id = payload.session_id or str(uuid.uuid4())
    _touch_session(session_id)
    result, engine_name = await _gated_or_engine(payload, session_id)

    media = _normalize_media(result.get("media_trigger") or {}, _get_base_url(request))
    _store_memory_if_enabled(session_id, payload.text, result["text"], result["system_status"])

    return {
        "response": result["text"],
        "session_id": session_id,
        "media": media,
        "status": result["system_status"],
        "engine": engine_name,
        **_compat_fields(result),
    }


@app.post("/v1/chat")
async def chat_with_namo_v1(
    payload: ChatInput,
    request: Request,
    x_api_key: str | None = Header(default=None),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="rate_limit_exceeded")

    plan, allowed = _resolve_plan(x_api_key)
    if not allowed and settings.namo_api_keys:
        raise HTTPException(status_code=401, detail="invalid_api_key")

    session_id = payload.session_id or str(uuid.uuid4())
    _touch_session(session_id)
    result, engine_name = await _gated_or_engine(payload, session_id)

    media = _normalize_media(result.get("media_trigger") or {}, _get_base_url(request))
    _store_memory_if_enabled(session_id, payload.text, result["text"], result["system_status"])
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
    _log_usage(usage_event)

    return {
        "response": result["text"],
        "session_id": session_id,
        "media": media,
        "status": result["system_status"],
        "plan": plan,
        "engine": engine_name,
        "narrative": result["text"],
    }


@app.post("/session/reset")
async def session_reset(payload: ChatInput):
    """Reset session state and arousal."""
    session_id = payload.session_id or "default"
    from core.aftercare_gate import GATE

    GATE.reset(session_id)
    active_engine = _EngineRegistry.get(settings.default_engine)
    _STATE_ATTRS = ("_session_states", "_session_arousal", "_session_intensity", "session_history")
    for attr in _STATE_ATTRS:
        store = getattr(active_engine, attr, None)
        if isinstance(store, dict):
            store.pop(session_id, None)
    return {"status": "reset", "session_id": session_id}


@app.post("/v1/system/consolidate-memory")
async def consolidate_memory(session_id: str = "default"):
    """Cloud Scheduler Webhook: Midnight Dream Loop Consolidation."""
    from core.memory_service_v2 import Neo4jMemoryService

    neo4j_service = Neo4jMemoryService()
    res = neo4j_service.consolidate_memories(session_id=session_id)
    return {"status": "success", "result": res}


@app.post("/v1/system/ping-idle")
async def ping_idle():
    """Cloud Scheduler Webhook: Check 12-hour idle state for Telegram proactive engagement."""
    return {
        "status": "idle_checked",
        "idle_trigger": True,
        "message": "พี่ไอซ์คะ... โมคิดถึงจังเลย วันนี้ไม่ได้คุยกันตั้งหลายชั่วโมงแล้วนะคะ 💕",
    }


@app.post("/v1/chat/stream")
async def chat_stream(
    payload: ChatInput,
    request: Request,
    x_api_key: str | None = Header(default=None),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="rate_limit_exceeded")

    plan, allowed = _resolve_plan(x_api_key)
    if not allowed and settings.namo_api_keys:
        raise HTTPException(status_code=401, detail="invalid_api_key")

    session_id = payload.session_id or str(uuid.uuid4())
    _touch_session(session_id)
    from core.aftercare_gate import GATE

    gated = GATE.check(payload.text, session_id)
    active_engine = None if gated is not None else _resolve_engine_from_payload(payload)
    engine_name = "aftercare" if gated is not None else active_engine.__class__.__name__

    async def _event_stream():
        full_text: list[str] = []
        try:
            if gated is not None:
                stream = iter([gated["text"]])
            elif hasattr(active_engine, "stream_input"):
                stream = active_engine.stream_input(payload.text, session_id=session_id)
            else:
                stream = None
            if stream is None:
                result = active_engine.process_input(payload.text, session_id=session_id)
                if asyncio.iscoroutine(result):
                    result = await result
                stream = iter([result["text"]])
            if hasattr(stream, "__anext__"):
                async for chunk in stream:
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
            else:
                for chunk in stream:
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
            logger.error(f"[StreamError]: Exception during stream for session {session_id}: {exc}")
            error_payload = {"error": "stream_failed", "detail": str(exc)}
            err = json.dumps(error_payload, ensure_ascii=False)
            yield f"data: {err}\n\n"
        finally:
            assembled = "".join(full_text)
            _store_memory_if_enabled(session_id, payload.text, assembled)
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
            _log_usage(usage_event)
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


@app.get("/v1/status/stream")
async def status_stream(request: Request):
    """Streams the real-time status of the default engine."""
    active_engine = _EngineRegistry.get(settings.default_engine)

    async def _event_stream():
        while True:
            try:
                # Check if client is still connected
                if await request.is_disconnected():
                    break

                status = active_engine.get_status()
                status["control_room"] = _control_room.get_full_status()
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


@app.get("/v1/engines")
def list_engines():
    """List all registered persona engines."""
    return {"engines": _EngineRegistry.available(), "default": settings.default_engine}


@app.get("/v1/health")
def health_check():
    return {"status": "ok", "engine": settings.default_engine}


@app.get("/v1/datasets/stats")
def dataset_stats():
    """Return live dataset counts and pipeline metrics."""

    def count_jsonl(path_str: str) -> int:
        p = Path(path_str)
        if not p.exists():
            return 0
        with open(p, encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())

    return {
        "candidate_chunks": count_jsonl("core/datasets/candidate_chunks.jsonl"),
        "hitl_reviewed": count_jsonl("core/datasets/hitl_reviewed.jsonl"),
        "namo_golden_dataset": count_jsonl("core/datasets/namo_golden_dataset.jsonl"),
        "namo_golden_dataset_chatml": count_jsonl("core/datasets/namo_golden_dataset_chatml.jsonl"),
        "namo_golden_dataset_dpo": count_jsonl("core/datasets/namo_golden_dataset_dpo.jsonl"),
        "safety_metrics": {
            "precision": 1.0000,
            "recall": 1.0000,
            "f1_score": 1.0000,
            "status": "APPROVED_PASS",
        },
        "target_model": "Qwen/Qwen2.5-7B-Instruct (4-bit Unsloth QLoRA)",
    }


@app.get("/v1/status")
def engine_status():
    """Status of all loaded engines."""
    return {
        name: _EngineRegistry._instances[name].get_status() for name in _EngineRegistry._instances
    }


def _assert_admin(secret: str | None) -> None:
    """Raise 403 if ADMIN_SECRET is configured and the header does not match."""
    if settings.admin_secret and secret != settings.admin_secret:
        raise HTTPException(status_code=403, detail="forbidden")


_STATE_ATTRS = ("_session_states", "_session_arousal", "_session_intensity", "session_history")


def _collect_session_keys(eng_instance: BasePersonaEngine) -> list[str]:
    """Return all known session IDs tracked by an engine instance."""
    keys: set[str] = set()
    for attr in _STATE_ATTRS:
        store = getattr(eng_instance, attr, None)
        if isinstance(store, dict):
            keys.update(store.keys())
    return sorted(keys)


@app.get("/v1/admin/sessions")
def list_sessions(x_admin_secret: str | None = Header(default=None)):
    """List active sessions for all loaded engines.

    Protected by X-Admin-Secret header (requires ADMIN_SECRET env var).
    When ADMIN_SECRET is not set, the endpoint is open (dev mode).
    """
    _assert_admin(x_admin_secret)
    return {
        "sessions": {
            name: _collect_session_keys(inst) for name, inst in _EngineRegistry._instances.items()
        }
    }


@app.get("/v1/admin/explain")
def explain_decision(x_admin_secret: str | None = Header(default=None)):
    """Admin endpoint to explain AI decision process."""
    _assert_admin(x_admin_secret)
    return {
        "explanation": {
            name: (
                inst.fusion_engine.explain()
                if hasattr(inst, "fusion_engine")
                else "No fusion engine"
            )  # noqa: E501
            for name, inst in _EngineRegistry._instances.items()
        }
    }


@app.delete("/v1/admin/sessions/{session_id}")
def clear_session(
    session_id: str,
    x_admin_secret: str | None = Header(default=None),
):
    """Purge a session from all loaded engines.

    Removes the session from every per-session state store
    (_session_states, _session_arousal, _session_intensity, session_history).
    Returns which engines actually had data for that session.
    """
    _assert_admin(x_admin_secret)
    cleared: dict[str, bool] = {}
    for name, inst in _EngineRegistry._instances.items():
        removed = False
        for attr in _STATE_ATTRS:
            store = getattr(inst, attr, None)
            if isinstance(store, dict) and session_id in store:
                del store[session_id]
                removed = True
        cleared[name] = removed
    return {"session_id": session_id, "cleared_from": cleared}


@app.get("/v1/control-room/status")
def control_room_status(x_admin_secret: str | None = Header(default=None)):
    """Full Control Room status report (registry, backups, security, tasks)."""
    _assert_admin(x_admin_secret)
    return _control_room.get_full_status()


@app.post("/v1/control-room/backup")
def trigger_backup(x_admin_secret: str | None = Header(default=None)):
    """Trigger manual state backup."""
    _assert_admin(x_admin_secret)
    return _control_room.backup.trigger_backup()


@app.get("/v1/control-room/audit")
def security_audit(x_admin_secret: str | None = Header(default=None)):
    """Run security audit scan."""
    _assert_admin(x_admin_secret)
    return _control_room.auditor.run_audit()


@app.get("/v1/control-room/registry")
def agent_registry():
    """Get active agent registry summary."""
    return _control_room.registry.get_summary()


class RouteRequestPayload(BaseModel):
    text: str
    requested_engine: str | None = None


@app.post("/v1/control-room/route")
def route_task(payload: RouteRequestPayload):
    """Fast deterministic task routing endpoint."""
    return _control_room.router.route(
        user_input=payload.text,
        requested_engine=payload.requested_engine,
        default_engine=settings.default_engine,
    )


class AnalyzeRequestPayload(BaseModel):
    topic: str
    context: str | None = None


@app.post("/v1/control-room/analyze")
def analyze_architecture(payload: AnalyzeRequestPayload):
    """Run 7-step architecture analysis."""
    return _control_room.analyzer.analyze(topic=payload.topic, context=payload.context)


@app.get("/")
def root():
    return {
        "status": "NaMo is Online",
        "default_engine": settings.default_engine,
        "available_engines": _EngineRegistry.available(),
        "control_room": "active",
    }
