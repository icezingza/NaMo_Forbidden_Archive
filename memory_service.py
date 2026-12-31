import json
import logging
import os
from datetime import datetime
from threading import Lock

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

from config import settings, setup_logging
from core.exceptions import NamoAPIError, error_payload

setup_logging()
logger = logging.getLogger("namo.memory")

# --- Pydantic Models based on OpenAPI Spec ---


class EmotionContext(BaseModel):
    """
    Defines the emotional context of a memory record.
    """

    sentiment_score: float | None = Field(None, ge=-1, le=1)
    emotion_type: str | None = None  # In a real scenario, this would be an Enum
    intensity: int | None = Field(None, ge=1, le=10)


class MemoryStorageRequest(BaseModel):
    """
    Represents a request to store a new memory.
    """

    content: str
    type: str = "contextual"
    session_id: str | None = None
    emotion_context: EmotionContext | None = None
    dharma_tags: list[str] | None = None  # We will map this to Dark Erotic Concepts
    sin_stats: dict | None = None


class MemoryRecord(MemoryStorageRequest):
    """
    Represents a memory record that has been stored.

    Inherits from MemoryStorageRequest and adds fields for the record's ID
    and creation timestamp.
    """

    id: str
    created_at: datetime
    dark_concepts: list[str] | None = None  # Remapped from dharma_tags on store


class MemoryQuery(BaseModel):
    """
    Defines a query for recalling memories from the service.
    """

    query: str | None = None
    memory_types: list[str] | None = ["short-term", "long-term", "contextual"]
    emotion_filter: EmotionContext | None = None
    # Re-mapped field
    dark_concepts_filter: list[str] | None = None
    time_range: dict[str, datetime] | None = None
    limit: int = 10


# --- Augmented MemoryManager ---


class MemoryManager:
    """
    Manages the persistence of memory records to a JSON file.

    This class handles loading, saving, storing, and recalling memory records.
    It also provides a thematic re-mapping feature to translate concepts.
    """

    def __init__(self, file_path: str | None = None):
        """
        Initializes the MemoryManager.

        Args:
            file_path: The path to the JSON file. If None, it defaults to the
                       MEMORY_FILE_PATH environment variable, or "memory_protocol.json".
        """
        self.file_path = file_path or settings.memory_file_path
        # Default storage is the shared SQLite store. An explicit path keeps JSON.
        self._sqlite = not self.file_path or self.file_path == "memory_protocol.json"
        if self._sqlite:
            from core.data_paths import data_file

            self.file_path = str(data_file("memory_protocol.json"))
        self.memory = self.load_memory()
        self._lock = Lock()

    def load_memory(self) -> dict:
        """
        Loads memory records from the JSON file.

        If the file does not exist, it creates a new one with an empty structure.

        Returns:
            A dictionary containing the loaded memory data.
        """
        if getattr(self, "_sqlite", False):
            from core.sqlite_store import get_store, migrate_json_files

            migrate_json_files()
            data = get_store().get_document("memory_protocol")
            if isinstance(data, dict):
                data.setdefault("records", [])
                data.setdefault("protocol_metadata", {})
                return data
            return {"records": [], "protocol_metadata": {}}
        if not os.path.exists(self.file_path):
            logger.info("[MemoryService]: creating new memory file: %s", self.file_path)
            # Added a top-level key to store records
            return {"records": [], "protocol_metadata": {}}  # noqa: B909
        with open(self.file_path, encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {"records": [], "protocol_metadata": {}}

    def _refresh_from_store(self) -> None:
        """Reload the SQLite-backed document so external edits are respected."""
        if getattr(self, "_sqlite", False):
            self.memory = self.load_memory()

    def save_memory(self):
        """
        Saves the current memory state to the JSON file.

        Uses a custom JSON encoder to handle datetime objects.
        """

        # Custom JSON encoder to handle datetime
        class DateTimeEncoder(json.JSONEncoder):
            def default(self, o):
                if isinstance(o, datetime):
                    return o.isoformat()
                return json.JSONEncoder.default(self, o)

        if getattr(self, "_sqlite", False):
            from core.sqlite_store import get_store

            get_store().set_document("memory_protocol", self.memory)
            return
        # Atomic write: write to a temporary file then rename
        temp_path = self.file_path + ".tmp"
        try:
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(self.memory, f, indent=2, ensure_ascii=False, cls=DateTimeEncoder)
            os.replace(temp_path, self.file_path)
        except Exception:
            logger.exception("Failed to save memory to disk.")
            raise

    def store_record(self, memory_request: MemoryStorageRequest) -> MemoryRecord:
        """
        Stores a new memory record.

        Assigns a unique ID and timestamp, performs thematic re-mapping, and
        saves the new record to the memory file.

        Args:
            memory_request: The request object containing the memory data.

        Returns:
            The newly created MemoryRecord object.
        """
        with self._lock:
            # Another process (the API) may have changed the shared document, for
            # example DELETE /v1/sessions/{id}. Re-read it so a stale in-memory
            # copy is never written back over those changes.
            self._refresh_from_store()
            new_id = f"mem_{int(datetime.now().timestamp())}_{len(self.memory['records'])}"
            record_data = memory_request.model_dump()
            record_data["id"] = new_id
            record_data["created_at"] = datetime.now()

            # Thematic Re-mapping
            if record_data.get("dharma_tags"):
                record_data["dark_concepts"] = self.remap_to_dark(record_data.pop("dharma_tags"))

            new_record = MemoryRecord(**record_data)
            self.memory["records"].append(new_record.model_dump())
            self.save_memory()
            return new_record

    def recall_records(self, query: MemoryQuery) -> list[MemoryRecord]:
        """
        Recalls memory records based on a query.

        Filters records based on the provided criteria in the MemoryQuery object.
        This implementation provides filtering by memory types and dark concepts.

        Args:
            query: The query object specifying recall parameters.

        Returns:
            A list of MemoryRecord objects.
        """
        with self._lock:
            self._refresh_from_store()
            # To prevent parroting and ensure thread safety, we copy the list inside the lock.
            # A more sophisticated approach would filter by recency or content similarity.
            searchable_records = list(self.memory.get("records", []))

        # In a real-world scenario, this filtering would be done by a database or a search engine for performance.  # noqa: E501
        # This is a demonstration of in-memory filtering.
        filtered_records = searchable_records  # include the latest record

        # Filter by memory_types
        if query.memory_types:
            filtered_records = [
                rec for rec in filtered_records if rec.get("type") in query.memory_types
            ]

        # Filter by dark_concepts (which were remapped from dharma_tags)
        if query.dark_concepts_filter:
            filtered_records = [
                rec
                for rec in filtered_records
                if rec.get("dark_concepts")
                and any(
                    concept in rec["dark_concepts"] for concept in query.dark_concepts_filter
                )  # noqa: E501
            ]

        # NOTE: Full-text search on 'query.query', emotion filtering, and time range filtering are not implemented here for brevity.  # noqa: E501
        # A production system would use a search library like Whoosh, Elasticsearch, or a vector database.  # noqa: E501

        # Apply limit and return
        records_to_return = filtered_records[-query.limit :]
        return [MemoryRecord(**rec) for rec in records_to_return]

    def remap_to_dark(self, dharma_tags: list[str]) -> list[str]:
        """
        Remaps a list of "dharma tags" to "dark erotic concepts".

        Args:
            dharma_tags: A list of tags to be remapped.

        Returns:
            A list of remapped tags.
        """
        mapping = {
            "metta": "Obsession",
            "karuna": "Sadistic Empathy",
            "mudita": "Conquest Joy",
            "upekkha": "Cold Detachment",
            "anicca": "Erosion of Will",
            "dukkha": "Managed Suffering",
            "anatta": "Identity Dissolution",
        }
        return [mapping.get(tag, tag) for tag in dharma_tags]


# --- FastAPI App ---

app = FastAPI(title="Infinity Awareness Engine - Memory Service")


@app.on_event("startup")
async def _memory_startup_check() -> None:
    from core.api_auth import check_startup, configured_memory_keys

    mode = check_startup("memory-service", configured_memory_keys())
    logger.info("[Auth]: memory service startup mode %s", mode)


memory_manager = MemoryManager()  # Will now respect the MEMORY_FILE_PATH env var


@app.middleware("http")
async def _require_memory_key(request: Request, call_next):
    """Require an API key on every memory endpoint except /health."""
    from core.api_auth import PUBLIC_PATHS, configured_memory_keys, request_allowed

    if request.method != "OPTIONS" and request.url.path not in PUBLIC_PATHS:
        if not request_allowed(request.headers, configured_memory_keys()):
            return JSONResponse(status_code=401, content={"detail": "invalid_or_missing_api_key"})
    return await call_next(request)


# --- Global error handlers: consistent, client-safe JSON; no stack traces in prod ---
@app.exception_handler(NamoAPIError)
async def _handle_namo_error(request: Request, exc: NamoAPIError) -> JSONResponse:
    logger.warning("[MemoryService]: %s (%s)", exc.error_code, exc.message)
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
    logger.exception("[MemoryService]: unhandled error: %s", type(exc).__name__)
    detail = f"{type(exc).__name__}: {exc}" if settings.debug else None
    return JSONResponse(
        status_code=500,
        content=error_payload("Internal server error", "INTERNAL_ERROR", detail),
    )


def get_memory_manager() -> MemoryManager:
    """FastAPI dependency wrapper for the memory manager."""
    return memory_manager


@app.post("/store", response_model=MemoryRecord)
async def store(
    request: MemoryStorageRequest,
    manager: MemoryManager = Depends(get_memory_manager),  # noqa: B008
):
    """
    Stores a new memory record in the memory service.

    Thematic re-mapping from 'dharma_tags' to 'dark_concepts' is applied
    automatically if 'dharma_tags' are provided in the request.

    Args:
        request: A MemoryStorageRequest object from the request body.

    Returns:
        The created MemoryRecord object.
    """
    try:
        stored_record = manager.store_record(request)
        return stored_record
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/recall", response_model=list[MemoryRecord])
async def recall(
    query: MemoryQuery,
    manager: MemoryManager = Depends(get_memory_manager),  # noqa: B008
):
    """
    Recalls memory records based on a query.

    This is a simplified implementation that returns the most recent records
    up to the specified limit.

    Args:
        query: A MemoryQuery object from the request body.

    Returns:
        A list of matching MemoryRecord objects.
    """
    try:
        records = manager.recall_records(query)
        return records
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/health")
async def health_check(manager: MemoryManager = Depends(get_memory_manager)):  # noqa: B008
    """
    Provides a health check endpoint for the memory service.

    Returns:
        A dictionary with the service status and the current number of records.
    """
    return {"status": "ok", "memory_records": len(manager.memory.get("records", []))}


logger.info("[MemoryService]: module loaded; ready to run with Uvicorn.")
