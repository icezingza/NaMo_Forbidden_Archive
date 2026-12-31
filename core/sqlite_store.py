"""One SQLite store for memory, sessions and story state.

- File: ``<NAMO_DATA_DIR or data>/namo.sqlite3`` (gitignored), WAL mode.
- File permissions are restricted to the owner where the OS allows it.
- Thai search uses FTS5 over a space-joined token column produced with the
  tokenizer in ``core/thai_match.py`` (pythainlp when installed). When FTS5 is
  not available, search falls back to LIKE.
- ``migrate_json_files`` imports the old JSON files once, keeps the originals
  as ``.bak`` and logs counts. Running it again does nothing.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core.data_paths import data_dir
from core.thai_match import tokenize

logger = logging.getLogger("namo.sqlite")

_WORD = re.compile(r"[A-Za-z0-9_]+")
_THAI_RUN = re.compile(r"[\u0e00-\u0e7f]+")


def db_path() -> Path:
    raw = os.getenv("NAMO_SQLITE_PATH", "").strip()
    return Path(raw).expanduser() if raw else data_dir() / "namo.sqlite3"


def tokenize_for_search(text: str) -> list[str]:
    """Tokens for indexing and queries: Thai words plus lowercase English words."""
    text = text or ""
    words = tokenize(text)
    if words is None:
        # No pythainlp: English words plus Thai character trigrams.
        words = []
        for run in re.findall(r"[A-Za-z0-9_]+|[\u0e00-\u0e7f]+", text):
            if _THAI_RUN.fullmatch(run):
                if len(run) <= 3:
                    words.append(run)
                else:
                    words.extend(run[i : i + 3] for i in range(len(run) - 2))
            else:
                words.append(run)
    return [w.strip().lower() for w in words if w.strip()]


def _restrict(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class SQLiteStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else db_path()
        parent = self.path.parent
        parent_existed = parent.exists()
        parent.mkdir(parents=True, exist_ok=True)
        # Only restrict a directory this store created, or the private default
        # data directory. Never chmod an arbitrary existing parent such as /tmp
        # when NAMO_SQLITE_PATH points into a shared directory.
        try:
            default_parent = data_dir().resolve()
        except OSError:
            default_parent = data_dir()
        try:
            is_default = parent.resolve() == default_parent
        except OSError:
            is_default = False
        if not parent_existed or is_default:
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.fts_enabled = self._init_schema()
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                _restrict(p)

    # ------------------------------------------------------------------ schema
    def _init_schema(self) -> bool:
        with self._lock, self._conn:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT 'default',
                    role TEXT NOT NULL DEFAULT 'memory',
                    content TEXT NOT NULL,
                    tokens TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'api',
                    created_at REAL NOT NULL,
                    meta TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_memories_session ON memories(session_id);
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    meta TEXT
                );
                CREATE TABLE IF NOT EXISTS summaries (
                    session_id TEXT PRIMARY KEY,
                    summary TEXT NOT NULL,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    method TEXT NOT NULL DEFAULT 'deterministic',
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS story_state (
                    name TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """)
            try:
                self._conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts "
                    "USING fts5(tokens, content='memories', content_rowid='id')"
                )
                self._conn.executescript("""
                    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                        INSERT INTO memories_fts(rowid, tokens) VALUES (new.id, new.tokens);
                    END;
                    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, tokens)
                        VALUES ('delete', old.id, old.tokens);
                    END;
                    """)
                return True
            except sqlite3.OperationalError:
                logger.warning("[SQLite]: FTS5 unavailable; search falls back to LIKE")
                return False

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------------------------------------------------------------- memories
    def add_memory(
        self,
        session_id: str | None,
        content: str,
        *,
        role: str = "memory",
        source: str = "api",
        meta: dict | None = None,
        created_at: float | None = None,
    ) -> int:
        sid = session_id or "default"
        tokens = " ".join(tokenize_for_search(content))
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO memories(session_id, role, content, tokens, source, created_at, meta)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    role,
                    content,
                    tokens,
                    source,
                    created_at if created_at is not None else time.time(),
                    json.dumps(meta, ensure_ascii=False) if meta else None,
                ),
            )
            self._conn.execute(
                "INSERT INTO sessions(session_id, turn_count, updated_at) VALUES (?, 0, ?)"
                " ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
                (sid, time.time()),
            )
            return int(cur.lastrowid)

    def search(
        self,
        query: str,
        *,
        session_id: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Recall memories matching the query (Thai or English).

        FTS5 ranks candidates by bm25. A candidate is kept only when enough of
        the query tokens occur in it, so a single shared Thai trigram does not
        produce a false match. When FTS5 is unavailable, LIKE is used instead.
        """
        terms = list(dict.fromkeys(tokenize_for_search(query)))
        if not terms:
            return []
        needed = 1 if len(terms) <= 2 else max(2, (len(terms) + 2) // 3)
        rows: list[sqlite3.Row] = []
        with self._lock:
            if self.fts_enabled:
                match = " OR ".join('"' + t.replace('"', "") + '"' for t in terms)
                sql = (
                    "SELECT m.* FROM memories_fts f JOIN memories m ON m.id = f.rowid "
                    "WHERE memories_fts MATCH ?"
                )
                params: list[Any] = [match]
                if session_id:
                    sql += " AND m.session_id = ?"
                    params.append(session_id)
                sql += " ORDER BY bm25(memories_fts), m.id DESC LIMIT ?"
                params.append(max(limit * 5, 20))
                try:
                    rows = self._conn.execute(sql, params).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            else:
                clauses = " OR ".join(
                    ["(lower(m.content) LIKE ? OR m.tokens LIKE ?)" for _ in terms]
                )
                params = []
                for t in terms:
                    params.extend([f"%{t}%", f"%{t}%"])
                sql = f"SELECT m.* FROM memories m WHERE ({clauses})"
                if session_id:
                    sql += " AND m.session_id = ?"
                    params.append(session_id)
                sql += " ORDER BY m.id DESC LIMIT ?"
                params.append(max(limit * 5, 20))
                rows = self._conn.execute(sql, params).fetchall()
        kept = []
        wanted = set(terms)
        for row in rows:
            have = set((row["tokens"] or "").split())
            hits = len(wanted & have)
            if hits == 0:
                # LIKE path for content that was indexed before tokenization changed.
                low = (row["content"] or "").lower()
                hits = sum(1 for t in wanted if t in low)
            if hits >= needed:
                kept.append(dict(row))
            if len(kept) >= limit:
                break
        return kept

    def recent(self, session_id: str | None, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memories WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id or "default", limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def count_turns(self, session_id: str | None) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT turn_count FROM sessions WHERE session_id = ?", (session_id or "default",)
            ).fetchone()
        return int(row["turn_count"]) if row else 0

    def bump_turn(self, session_id: str | None) -> int:
        sid = session_id or "default"
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO sessions(session_id, turn_count, updated_at) VALUES (?, 1, ?)"
                " ON CONFLICT(session_id) DO UPDATE SET turn_count = turn_count + 1,"
                " updated_at = excluded.updated_at",
                (sid, time.time()),
            )
        return self.count_turns(sid)

    # --------------------------------------------------------------- summaries
    def set_summary(self, session_id: str | None, summary: str, turns: int, method: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO summaries(session_id, summary, turn_count, method, updated_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET"
                " summary=excluded.summary, turn_count=excluded.turn_count,"
                " method=excluded.method, updated_at=excluded.updated_at",
                (session_id or "default", summary, turns, method, time.time()),
            )

    def get_summary(self, session_id: str | None) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT summary FROM summaries WHERE session_id = ?", (session_id or "default",)
            ).fetchone()
        return row["summary"] if row else ""

    # ------------------------------------------------------------- story state
    def set_story_state(self, name: str, state: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO story_state(name, state, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(name) DO UPDATE SET state=excluded.state,"
                " updated_at=excluded.updated_at",
                (name, json.dumps(state, ensure_ascii=False), time.time()),
            )

    def delete_story_state(self, name: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM story_state WHERE name = ?", (name,))

    def get_story_state(self, name: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT state FROM story_state WHERE name = ?", (name,)
            ).fetchone()
        return json.loads(row["state"]) if row else None

    # ----------------------------------------------------------- export/delete
    @staticmethod
    def _entry_session(entry: Any) -> str:
        if isinstance(entry, dict):
            sid = entry.get("session_id")
            if sid:
                return str(sid)
        return "default"

    def _doc_entries_for_session(self, name: str, session_id: str, key: str | None) -> list:
        doc = self.get_document(name)
        items = doc.get(key, []) if key and isinstance(doc, dict) else doc
        if not isinstance(items, list):
            return []
        return [e for e in items if self._entry_session(e) == session_id]

    def export_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            memories = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT id, session_id, role, content, source, created_at, meta"
                    " FROM memories WHERE session_id = ? ORDER BY id",
                    (session_id,),
                ).fetchall()
            ]
            summary = self._conn.execute(
                "SELECT summary, turn_count, method, updated_at FROM summaries WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            session = self._conn.execute(
                "SELECT session_id, turn_count, updated_at FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return {
            "session_id": session_id,
            "session": dict(session) if session else None,
            "summary": dict(summary) if summary else None,
            "memories": memories,
            "history": self._doc_entries_for_session("memory_history", session_id, None),
            "protocol_records": self._doc_entries_for_session(
                "memory_protocol", session_id, "records"
            ),
        }

    def _drop_doc_session(self, name: str, session_id: str, key: str | None) -> int:
        """Remove one session's entries from a compatibility document. Caller holds lock."""
        row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (f"doc:{name}",)).fetchone()
        if row is None:
            return 0
        try:
            doc = json.loads(row["value"])
        except ValueError:
            return 0
        if key is not None:
            if not isinstance(doc, dict) or not isinstance(doc.get(key), list):
                return 0
            items = doc[key]
        else:
            if not isinstance(doc, list):
                return 0
            items = doc
        kept = [e for e in items if self._entry_session(e) != session_id]
        removed = len(items) - len(kept)
        if not removed:
            return 0
        if key is not None:
            doc[key] = kept
            value = doc
        else:
            value = kept
        self._conn.execute(
            "UPDATE kv SET value = ? WHERE key = ?",
            (json.dumps(value, ensure_ascii=False, default=str), f"doc:{name}"),
        )
        return removed

    def delete_session(self, session_id: str) -> dict[str, int]:
        """Delete a session everywhere: rows, FTS index, summaries, sessions and
        the compatibility documents (memory_history, memory_protocol)."""
        with self._lock, self._conn:
            n = self._conn.execute(
                "DELETE FROM memories WHERE session_id = ?", (session_id,)
            ).rowcount
            s = self._conn.execute(
                "DELETE FROM summaries WHERE session_id = ?", (session_id,)
            ).rowcount
            self._conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            h = self._drop_doc_session("memory_history", session_id, None)
            p = self._drop_doc_session("memory_protocol", session_id, "records")
            if self.fts_enabled:
                try:
                    self._conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
                except sqlite3.OperationalError:
                    pass
        # Also remember the deletion so later upgrade steps never bring it back.
        self._mark_deleted_session(session_id)
        return {
            "memories_deleted": n,
            "summaries_deleted": s,
            "history_deleted": h,
            "protocol_deleted": p,
        }

    def _mark_deleted_session(self, session_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)",
                (f"deleted_session:{session_id}", str(time.time())),
            )

    def deleted_sessions(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key FROM kv WHERE key LIKE 'deleted_session:%'"
            ).fetchall()
        return {r["key"][len("deleted_session:") :] for r in rows}

    def clear_session_memories(self, session_id: str) -> dict[str, int]:
        """Forget a session's long-term memories and summary (story restart)."""
        return self.delete_session(session_id)

    def apply_retention(self, days: float | None = None) -> int:
        """Delete memories older than the retention window. 0 or unset disables it."""
        if days is None:
            try:
                days = float(os.getenv("NAMO_MEMORY_RETENTION_DAYS", "0") or 0)
            except ValueError:
                days = 0
        if not days or days <= 0:
            return 0
        cutoff = time.time() - days * 86400
        with self._lock, self._conn:
            affected = [
                r["session_id"]
                for r in self._conn.execute(
                    "SELECT DISTINCT session_id FROM memories WHERE created_at < ?", (cutoff,)
                ).fetchall()
            ]
            removed = self._conn.execute(
                "DELETE FROM memories WHERE created_at < ?", (cutoff,)
            ).rowcount
            # Summaries are built from memory rows, so expired details must not
            # survive inside a summary. Rebuild from what is left, or drop it.
            for sid in affected:
                rows = self._conn.execute(
                    "SELECT content FROM memories WHERE session_id = ? ORDER BY id", (sid,)
                ).fetchall()
                if not rows:
                    self._conn.execute("DELETE FROM summaries WHERE session_id = ?", (sid,))
                    continue
                lines: list[str] = []
                for r in rows:
                    line = (r["content"] or "").strip()
                    if line and line not in lines:
                        lines.append(line)
                if len(lines) > 24:
                    lines = lines[:12] + lines[-12:]
                self._conn.execute(
                    "UPDATE summaries SET summary = ?, method = 'retention-rebuild',"
                    " updated_at = ? WHERE session_id = ?",
                    ("\n".join(lines), time.time(), sid),
                )
            # Summaries whose session has no memory rows left at all.
            self._conn.execute(
                "DELETE FROM summaries WHERE session_id NOT IN"
                " (SELECT DISTINCT session_id FROM memories)"
                " AND updated_at < ?",
                (cutoff,),
            )
            self._expire_doc_history(cutoff)
            return removed

    def _expire_doc_history(self, cutoff: float) -> None:
        """Drop compatibility history entries older than the cutoff. Caller holds lock."""
        from datetime import datetime

        row = self._conn.execute(
            "SELECT value FROM kv WHERE key = ?", ("doc:memory_history",)
        ).fetchone()
        if row is None:
            return
        try:
            doc = json.loads(row["value"])
        except ValueError:
            return
        if not isinstance(doc, list):
            return
        kept = []
        for entry in doc:
            stamp = entry.get("timestamp") if isinstance(entry, dict) else None
            ts = None
            if isinstance(stamp, str):
                try:
                    ts = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    ts = None
            if ts is not None and ts < cutoff:
                continue
            kept.append(entry)
        if len(kept) != len(doc):
            self._conn.execute(
                "UPDATE kv SET value = ? WHERE key = ?",
                (json.dumps(kept, ensure_ascii=False, default=str), "doc:memory_history"),
            )

    # ------------------------------------------------------------- documents
    def get_document(self, name: str) -> Any:
        """Return a JSON document previously stored under ``name`` (or None)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM kv WHERE key = ?", (f"doc:{name}",)
            ).fetchone()
        return json.loads(row["value"]) if row else None

    def set_document(self, name: str, value: Any) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)",
                (f"doc:{name}", json.dumps(value, ensure_ascii=False, default=str)),
            )

    def list_documents(self, prefix: str = "") -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key FROM kv WHERE key LIKE ? ORDER BY key", (f"doc:{prefix}%",)
            ).fetchall()
        return [r["key"][4:] for r in rows]

    # --------------------------------------------------------------- migration
    def _migrated(self, key: str) -> bool:
        with self._lock:
            return (
                self._conn.execute("SELECT 1 FROM kv WHERE key = ?", (key,)).fetchone() is not None
            )

    def _mark(self, key: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)", (key, str(time.time()))
            )


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _backup(path: Path) -> None:
    """Copy the original beside itself as ``<name>.bak`` without removing it."""
    bak = path.with_name(path.name + ".bak")
    if path.exists() and not bak.exists():
        bak.write_bytes(path.read_bytes())
        try:
            os.chmod(bak, 0o600)
        except OSError:
            pass


def migrate_json_files(
    store: SQLiteStore | None = None, root: Path | None = None
) -> dict[str, int]:
    """Import legacy JSON files once. Idempotent. Returns counts per source."""
    from core.data_paths import REPO_ROOT

    store = store or get_store()
    folder = data_dir()
    counts: dict[str, int] = {}

    def candidates(name: str) -> list[Path]:
        found = []
        # Prefer the data directory; use a legacy copy in the repo root only
        # when the data directory has no file of that name.
        paths = [folder / name]
        if not (folder / name).is_file():
            paths.append(REPO_ROOT / name)
        for p in paths:
            if p.is_file() and p not in found:
                found.append(p)
        return found

    # memory_history.json: list of interactions
    key = "migrated:memory_history"
    if not store._migrated(key):
        n = 0
        for path in candidates("memory_history.json"):
            data = _load_json(path)
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    text = "\n".join(
                        part
                        for part in (
                            f"user: {item.get('user')}" if item.get("user") else "",
                            f"assistant: {item.get('bot')}" if item.get("bot") else "",
                        )
                        if part
                    )
                    if text:
                        store.add_memory(
                            item.get("session_id"), text, source="memory_history.json", meta=item
                        )
                        n += 1
            _backup(path)
        store._mark(key)
        counts["memory_history"] = n

    key = "migrated:memory_protocol"
    if not store._migrated(key):
        n = 0
        for path in candidates("memory_protocol.json"):
            data = _load_json(path)
            records = data.get("records", []) if isinstance(data, dict) else []
            for rec in records:
                if isinstance(rec, dict) and rec.get("content"):
                    store.add_memory(
                        rec.get("session_id"),
                        str(rec["content"]),
                        source="memory_protocol.json",
                        meta=rec,
                    )
                    n += 1
            _backup(path)
        store._mark(key)
        counts["memory_protocol"] = n

    key = "migrated:chat_memory"
    if not store._migrated(key):
        n = 0
        for path in candidates("chat_memory.json"):
            data = _load_json(path)
            items = (
                data
                if isinstance(data, list)
                else (data.get("history", []) if isinstance(data, dict) else [])
            )
            for item in items:
                text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                if text:
                    store.add_memory(None, text, source="chat_memory.json")
                    n += 1
            _backup(path)
        store._mark(key)
        counts["chat_memory"] = n

    key = "migrated:rinlada_memory"
    if not store._migrated(key):
        n = 0
        for path in candidates("Rinlada_Memory.json"):
            data = _load_json(path)
            memories = data.get("memories", []) if isinstance(data, dict) else []
            for item in memories if isinstance(memories, list) else []:
                text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                if text:
                    store.add_memory(None, text, source="Rinlada_Memory.json")
                    n += 1
            _backup(path)
        store._mark(key)
        counts["rinlada_memory"] = n

    key = "migrated:story_state"
    if not store._migrated(key):
        n = 0
        stories = (root or REPO_ROOT) / "local" / "slowburn" / "stories"
        if stories.is_dir():
            for state_file in sorted(stories.glob("*/state.json")):
                data = _load_json(state_file)
                if isinstance(data, dict):
                    store.set_story_state(state_file.parent.name, data)
                    n += 1
                    _backup(state_file)
        store._mark(key)
        counts["story_state"] = n

    upgraded = sync_legacy_documents(store)
    if upgraded:
        counts.update(upgraded)

    if counts:
        logger.info("[SQLite]: migration counts %s", counts)
    return counts


def _protocol_record(row: dict[str, Any]) -> dict[str, Any]:
    """Turn a migrated memories row back into a memory_protocol record."""
    meta = None
    if row.get("meta"):
        try:
            meta = json.loads(row["meta"])
        except (TypeError, ValueError):
            meta = None
    rec = dict(meta) if isinstance(meta, dict) else {"content": row.get("content", "")}
    rec.setdefault("content", row.get("content", ""))
    rec.setdefault("type", "contextual")
    if row.get("session_id") and not rec.get("session_id"):
        rec["session_id"] = row["session_id"]
    if not rec.get("id"):
        rec["id"] = f"migrated_{row.get('id')}"
    if not rec.get("created_at"):
        from datetime import UTC, datetime

        rec["created_at"] = datetime.fromtimestamp(
            float(row.get("created_at") or 0), UTC
        ).isoformat()
    return rec


def sync_legacy_documents(store: SQLiteStore) -> dict[str, int]:
    """Make migrated legacy records visible to the compatibility documents.

    PR #56 imported memory_protocol.json and memory_history.json into the
    ``memories`` table, but MemoryManager reads ``doc:memory_protocol`` and
    MemoryAdapter reads ``doc:memory_history``. This upgrade copies the rows
    that are still present in ``memories`` into those documents once. It reads
    only the table, never the legacy JSON files, and skips sessions that were
    deleted, so data the user deleted is never restored. Idempotent.
    """
    key = "upgraded:legacy_documents_v1"
    if store._migrated(key):
        return {}
    counts: dict[str, int] = {}
    deleted = store.deleted_sessions()
    with store._lock:
        rows = [
            dict(r)
            for r in store._conn.execute(
                "SELECT id, session_id, content, source, created_at, meta FROM memories"
                " WHERE source IN ('memory_protocol.json', 'memory_history.json')"
                " ORDER BY id"
            ).fetchall()
        ]
    rows = [r for r in rows if (r["session_id"] or "default") not in deleted]

    proto_rows = [r for r in rows if r["source"] == "memory_protocol.json"]
    if proto_rows:
        doc = store.get_document("memory_protocol")
        if not isinstance(doc, dict):
            doc = {"records": [], "protocol_metadata": {}}
        records = doc.setdefault("records", [])
        if not isinstance(records, list):
            records = doc["records"] = []
        known = {r.get("id") for r in records if isinstance(r, dict) and r.get("id")}
        added = 0
        for row in proto_rows:
            rec = _protocol_record(row)
            if rec.get("id") in known:
                continue
            records.append(rec)
            known.add(rec.get("id"))
            added += 1
        doc.setdefault("protocol_metadata", {})
        if added:
            store.set_document("memory_protocol", doc)
        counts["protocol_document"] = added

    hist_rows = [r for r in rows if r["source"] == "memory_history.json"]
    if hist_rows:
        history = store.get_document("memory_history")
        if not isinstance(history, list):
            history = []
        seen = {json.dumps(e, sort_keys=True, ensure_ascii=False, default=str) for e in history}
        added = 0
        prefix = []
        for row in hist_rows:
            meta = None
            if row.get("meta"):
                try:
                    meta = json.loads(row["meta"])
                except (TypeError, ValueError):
                    meta = None
            entry = meta if isinstance(meta, dict) else {"user": row.get("content", "")}
            marker = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)
            if marker in seen:
                continue
            seen.add(marker)
            prefix.append(entry)
            added += 1
        if added:
            # Migrated entries are older than anything written after the upgrade.
            store.set_document("memory_history", prefix + history)
        counts["history_document"] = added

    store._mark(key)
    return counts


_STORE: SQLiteStore | None = None
_STORE_PATH: Path | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> SQLiteStore:
    global _STORE, _STORE_PATH
    wanted = db_path()
    with _STORE_LOCK:
        if _STORE is None or _STORE_PATH != wanted:
            if _STORE is not None:
                _STORE.close()
            _STORE = SQLiteStore(wanted)
            _STORE_PATH = wanted
        return _STORE
