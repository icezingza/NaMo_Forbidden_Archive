"""NaMo API entry point.

The application lives in the ``api`` package: ``api.app`` builds the FastAPI app,
``api.deps`` holds shared dependencies and ``api.routers`` holds the routes.
This module stays as the entry point used by uvicorn, Docker and the tests
(``uvicorn server:app``) and re-exports the shared objects.
"""

import requests  # noqa: F401  (tests patch server.requests.post)

# Load .env before the engine registry is built: engines read OPENAI_API_KEY,
# NAMO_LLM_ENABLED and NAMO_LLM_PROVIDER from os.environ at construction time.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - optional in minimal environments
    pass

from api import deps  # noqa: F401
from api.app import create_app, lifespan  # noqa: F401
from api.deps import (  # noqa: F401
    _STATE_ATTRS,
    ChatInput,
    _collect_session_keys,
    _compat_fields,
    _EngineRegistry,
    _gated_or_engine,
    _get_base_url,
    _log_usage,
    _normalize_base_url,
    _normalize_media,
    _parse_api_key_map,
    _rate_limiter,
    _RateLimiter,
    _resolve_plan,
    _session_timestamps,
    _store_memory_if_enabled,
    _touch_session,
    asi_engine,
    cleanup_expired_sessions,
    engine,
    settings,
)

app = create_app()
