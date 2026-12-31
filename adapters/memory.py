"""Memory Adapter — interface for storing interaction history.

Supports both local JSON persistence and optional remote memory service API.
"""

import json
import os
from datetime import UTC, datetime
from typing import Any

import requests

from config import settings


def _fallback_memory_key() -> str | None:
    """When MEMORY_API_KEY is empty the memory service accepts the API keys."""
    try:
        from core.api_auth import configured_memory_keys

        keys = configured_memory_keys()
        return keys[0] if keys else None
    except Exception:
        return None


class MemoryAdapter:
    """
    Wrapper for interaction history (user queries + bot responses + metadata).
    Integrates local JSON storage with optional remote memory service.
    """

    def __init__(self, db_file: str | None = None) -> None:
        # Default storage is the shared SQLite store. An explicit db_file keeps
        # the legacy JSON behaviour (used by tests and custom paths).
        self._sqlite = db_file is None
        if db_file is None:
            from core.data_paths import data_file

            db_file = str(data_file("memory_history.json"))
        self.db_file = db_file
        self._memory_url: str | None = settings.memory_api_url
        self._memory_key: str | None = settings.memory_api_key

        if not self._sqlite and not os.path.exists(self.db_file):
            with open(self.db_file, "w") as f:
                json.dump([], f)

        remote = f" + remote({self._memory_url})" if self._memory_url else ""
        storage = "sqlite" if self._sqlite else self.db_file
        print(f"[MemoryAdapter]: Initialized. Storage: {storage}{remote}")

    def store_interaction(
        self,
        user_input: str,
        response: str,
        emotions: Any = None,
        *,
        arousal_level: int | None = None,
        infection_status: str | None = None,
        session_id: str | None = None,
        desire_map: dict | None = None,
    ) -> None:
        """บันทึกบทสนทนาพร้อม metadata ลง local JSON และ (optionally) memory service."""
        entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "session_id": session_id,
            "user": user_input,
            "bot": response,
            "state_snapshot": emotions,
            "arousal_level": arousal_level,
            "infection_status": infection_status,
            "desire_map": desire_map,
        }
        # Drop None values to keep the file tidy
        entry = {k: v for k, v in entry.items() if v is not None}

        # 1. Local store (SQLite by default)
        if self._sqlite:
            try:
                from core.sqlite_store import get_store, migrate_json_files

                migrate_json_files()
                store = get_store()
                history = store.get_document("memory_history")
                if not isinstance(history, list):
                    history = []
                history.append(entry)
                store.set_document("memory_history", history)
                text = "\n".join(
                    part
                    for part in (
                        f"user: {user_input}" if user_input else "",
                        f"assistant: {response}" if response else "",
                    )
                    if part
                )
                if text:
                    store.add_memory(session_id, text, source="memory_adapter", meta=entry)
            except Exception as exc:
                print(f"[MemoryAdapter]: sqlite write error: {exc}")
            if self._memory_url:
                self._forward_to_service(user_input, response, session_id, entry)
            return
        try:
            with open(self.db_file, "r+") as f:
                history: list = json.load(f)
                history.append(entry)
                f.seek(0)
                json.dump(history, f, ensure_ascii=False, indent=4)
        except Exception as exc:
            print(f"[MemoryAdapter]: local write error: {exc}")

        # 2. Forward to memory service when configured (unified store)
        if self._memory_url:
            self._forward_to_service(user_input, response, session_id, entry)

    def _forward_to_service(
        self,
        user_input: str,
        response: str,
        session_id: str | None,
        metadata: dict,
    ) -> None:
        payload = {
            "content": f"user: {user_input}\nassistant: {response}",
            "type": "contextual",
            "session_id": session_id,
            "metadata": metadata,
        }
        headers: dict[str, str] = {}
        key = self._memory_key or _fallback_memory_key()
        if key:
            headers["x-api-key"] = key
        try:
            requests.post(self._memory_url, json=payload, headers=headers, timeout=2)
        except requests.RequestException as exc:
            print(f"[MemoryAdapter]: remote forward failed: {exc}")

    def get_last_conversation(self) -> dict | None:
        """ดึงบทสนทนาล่าสุดมาดูบริบท"""
        if self._sqlite:
            try:
                from core.sqlite_store import get_store

                history = get_store().get_document("memory_history")
                return history[-1] if isinstance(history, list) and history else None
            except Exception:
                return None
        try:
            with open(self.db_file) as f:
                history: list = json.load(f)
                return history[-1] if history else None
        except Exception:
            return None
