"""FastAPI application factory for the NaMo API."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional in minimal environments

    def load_dotenv() -> None:
        return None


load_dotenv()

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from config import settings, setup_logging  # noqa: E402
from core.exceptions import NamoAPIError, error_payload  # noqa: E402

setup_logging()
logger = logging.getLogger("namo.server")

from api import deps  # noqa: E402
from api.routers import admin, chat, health, memory, ui  # noqa: E402


async def _session_cleanup_loop() -> None:
    while True:
        await asyncio.sleep(settings.session_ttl_seconds)
        deps.cleanup_expired_sessions()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from core.api_auth import check_startup, configured_api_keys
    from core.character_age import check_known_cards

    mode = check_startup("namo-api", configured_api_keys())
    logger.info("[Auth]: startup mode %s", mode)
    checked = check_known_cards()
    try:
        from core.sqlite_store import get_store, migrate_json_files

        counts = migrate_json_files()
        removed = get_store().apply_retention()
        logger.info("[SQLite]: migration %s, retention removed %d", counts, removed)
    except Exception as exc:
        logger.warning("[SQLite]: migration skipped: %s", type(exc).__name__)
    logger.info("[AgeCheck]: %d character cards checked (minimum age 21)", len(checked))
    task = asyncio.create_task(_session_cleanup_loop())
    await deps._control_room.scheduler.start()
    yield
    await deps._control_room.scheduler.stop()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _require_api_key(request: Request, call_next):
    """Require an API key on every endpoint except health checks and the static web UI."""
    from core.api_auth import PUBLIC_PATHS, configured_api_keys, request_allowed

    path = request.url.path
    if path == "/ui/age-confirm" and request.method == "POST":
        return await ui.confirm_age(request)
    gate = ui.age_gate_response(request)
    if gate is not None:
        return gate
    public = path in PUBLIC_PATHS or path == "/ui" or path.startswith("/ui/")
    if not public and path.startswith("/media/"):
        from core.api_auth import media_token_valid

        keys = configured_api_keys()
        if keys and media_token_valid(path, request.query_params.get("namo_media"), keys):
            return await call_next(request)
    if request.method == "OPTIONS" or public:
        return await call_next(request)
    if not request_allowed(request.headers, configured_api_keys()):
        return JSONResponse(status_code=401, content={"detail": "invalid_or_missing_api_key"})
    return await call_next(request)


async def _handle_namo_error(request: Request, exc: NamoAPIError) -> JSONResponse:
    logger.warning("[API]: %s (%s)", exc.error_code, exc.message)
    detail = exc.detail if deps.compat.settings.debug else None
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.message, exc.error_code, detail),
    )


async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    detail = str(exc.errors()) if deps.compat.settings.debug else None
    return JSONResponse(
        status_code=422,
        content=error_payload("Invalid request", "VALIDATION_ERROR", detail),
    )


async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("[API]: unhandled error: %s", type(exc).__name__)
    detail = f"{type(exc).__name__}: {exc}" if deps.compat.settings.debug else None
    return JSONResponse(
        status_code=500,
        content=error_payload("Internal server error", "INTERNAL_ERROR", detail),
    )


def create_app() -> FastAPI:
    app = FastAPI(title="NaMo Forbidden Archive v9.0 (Omega Sensory)", lifespan=lifespan)
    app.middleware("http")(_require_api_key)
    app.add_exception_handler(NamoAPIError, _handle_namo_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)

    cors_origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for path, static_app, name in ui.MOUNTS:
        app.mount(path, static_app, name=name)
    for module in (ui, chat, memory, health, admin):
        app.include_router(module.router)
    return app
