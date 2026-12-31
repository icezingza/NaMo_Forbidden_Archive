"""Delete per-session state files that live outside SQLite."""

from __future__ import annotations

from pathlib import Path


def _safe_state_key(session_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in session_id)


def delete_session_state_files(session_id: str) -> dict[str, int]:
    """Remove per-session state saved outside SQLite.

    Covers state/relationship_engine/<session>.json, state/fusion_engine/<session>.json
    and the session entry in the state ledger (state/namo_state.json).
    """
    import json
    import os
    import tempfile

    removed = {"relationship_files": 0, "fusion_files": 0, "ledger_entries": 0}
    if not session_id or session_id in (".", ".."):
        return removed
    key = _safe_state_key(session_id)
    root = Path("state")
    for folder, label in (
        ("relationship_engine", "relationship_files"),
        ("fusion_engine", "fusion_files"),
    ):
        path = root / folder / f"{key}.json"
        try:
            if path.is_file():
                path.unlink()
                removed[label] = 1
        except OSError:
            pass

    ledger_path = root / "namo_state.json"
    if ledger_path.is_file():
        try:
            from core.state_ledger import StateLedger

            lock = StateLedger._path_locks.setdefault(ledger_path.resolve(), None)
            if lock is None:
                from threading import RLock

                lock = RLock()
                StateLedger._path_locks[ledger_path.resolve()] = lock
            with lock:
                data = json.loads(ledger_path.read_text(encoding="utf-8"))
                sessions = data.get("sessions")
                if isinstance(sessions, dict) and session_id in sessions:
                    del sessions[session_id]
                    fd, tmp = tempfile.mkstemp(
                        dir=ledger_path.parent, prefix=".namo_state.", suffix=".tmp"
                    )
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        json.dump(data, handle, ensure_ascii=False, indent=2)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(tmp, ledger_path)
                    removed["ledger_entries"] = 1
        except (OSError, ValueError):
            pass
    return removed
