"""Shared dependencies for the NaMo API routers.

Holds settings-backed helpers, the rate limiter, session tracking, the engine
registry and the control room manager. ``server.py`` re-exports these names so
existing imports and test patches keep working.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from threading import Lock

import requests
from fastapi import HTTPException, Request
from pydantic import BaseModel

from config import settings  # noqa: F401  (resolved through compat)
from core.base_persona import BasePersonaEngine
from core.control_room import ControlRoomManager
from core.dark_system import DarkNaMoSystem
from core.namo_omega_engine import NaMoOmegaEngine
from core.namo_ultimate_engine import NaMoUltimateBrain
from rinlada_fusion import RinladaAI
from seraphina_ai_complete import SeraphinaAI

logger = logging.getLogger("namo.server")


# ---------------------------------------------------------------------------
# Compatibility lookups
# ---------------------------------------------------------------------------
# Existing tests patch names on the ``server`` module (for example
# ``server._store_memory_if_enabled`` or ``server.settings``). Routers resolve
# these patchable names through ``compat`` so those patches keep working after
# the split. When ``server`` is not imported, the local definitions are used.

_PATCHABLE = frozenset(
    {
        "settings",
        "requests",
        "_store_memory_if_enabled",
        "_log_usage",
        "_rate_limiter",
        "_EngineRegistry",
        "engine",
        "asi_engine",
    }
)


class _Compat:
    def __getattr__(self, name: str):
        if name in _PATCHABLE:
            srv = sys.modules.get("server")
            if srv is not None and hasattr(srv, name):
                return getattr(srv, name)
        return globals()[name]


compat = _Compat()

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
    effective_ttl = (
        ttl_seconds if ttl_seconds is not None else float(compat.settings.session_ttl_seconds)
    )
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
engine = _EngineRegistry.get(compat.settings.default_engine)

# Optional: ASI Simulation Engine (graceful fallback if dependencies missing)
asi_engine = None
try:
    from core.engines.asi_simulation_engine import asi_engine  # noqa: F401
except ImportError as err:
    logger.warning(f"[Warning]: ASI Simulation Engine not available ({err})")


# Rate limiter instance — initialized from settings
_rate_limiter = _RateLimiter(
    max_calls=compat.settings.rate_limit_calls,
    period_seconds=float(compat.settings.rate_limit_period),
)


class ChatInput(BaseModel):
    text: str
    session_id: str | None = None
    engine: str | None = None  # override engine per request; default from settings


def _normalize_base_url(value: str) -> str:
    return value.rstrip("/")


def _sign_media_url(url: str) -> str:
    """Add a per-file token so <img>/<audio> tags can load media when keys are set."""
    from urllib.parse import urlsplit

    from core.api_auth import configured_api_keys, media_token

    keys = configured_api_keys()
    path = urlsplit(url).path
    if not keys or not path.startswith("/media/"):
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}namo_media={media_token(path, keys)}"


def _resolve_media_url(path: str | None, base_url: str) -> str | None:
    url = _resolve_media_url_unsigned(path, base_url)
    return _sign_media_url(url) if url else url


def _resolve_media_url_unsigned(path: str | None, base_url: str) -> str | None:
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
    if not compat.settings.memory_logging:
        return
    memory_url = compat.settings.memory_api_url
    if not memory_url:
        return
    payload = {
        "content": f"user: {user_text}\nassistant: {response_text}",
        "type": "contextual",
        "session_id": session_id,
        "sin_stats": system_status,
    }
    headers = {}
    memory_key = compat.settings.memory_api_key
    if not memory_key:
        from adapters.memory import _fallback_memory_key

        memory_key = _fallback_memory_key()
    if memory_key:
        headers["x-api-key"] = memory_key
    try:
        compat.requests.post(memory_url, json=payload, headers=headers, timeout=2)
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
    mapping = _parse_api_key_map(compat.settings.namo_api_keys)
    default_plan = compat.settings.namo_api_default_plan
    if not mapping:
        return default_plan, True
    if not api_key:
        return default_plan, False
    if api_key in mapping:
        return mapping[api_key], True
    single = os.getenv("NAMO_API_KEY", "").strip()
    if single and api_key and hmac.compare_digest(api_key.encode(), single.encode()):
        return default_plan, True
    return default_plan, False


def _log_usage(event: dict) -> None:
    path = compat.settings.namo_usage_log_path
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
    base_url = compat.settings.public_base_url
    return _normalize_base_url(base_url if base_url else str(request.base_url))


def _resolve_engine_from_payload(payload: ChatInput) -> BasePersonaEngine:
    name = payload.engine or compat.settings.default_engine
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

    from core.generation_pipeline import generate

    return await generate(payload.text, session_id, lambda: _resolve_engine_from_payload(payload))


def _assert_admin(secret: str | None) -> None:
    """Raise 403 if ADMIN_SECRET is configured and the header does not match."""
    if compat.settings.admin_secret and secret != compat.settings.admin_secret:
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
