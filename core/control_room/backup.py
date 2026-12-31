"""Backup Manager for NRE Control Room.

Executes deterministic timestamped backups of state files, memory stores, and vector indexes.
Supports rotation retention policy to keep disk usage controlled.
"""

from __future__ import annotations

import logging
import os
import time
import zipfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class BackupManager:
    """Manages system state backups and rotation retention policies."""

    def __init__(
        self,
        base_dir: Path | None = None,
        backup_dir: Path | None = None,
        max_backups: int = 10,
    ) -> None:
        self._uses_data_dir = base_dir is None
        self.base_dir = base_dir or Path(".")
        if backup_dir is None:
            if base_dir is None:
                from core.data_paths import backup_dir as _default_backup_dir

                backup_dir = _default_backup_dir()
            else:
                backup_dir = self.base_dir / "backups"
        self.backup_dir = backup_dir
        self.max_backups = max_backups
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def trigger_backup(self) -> dict[str, Any]:
        """Execute a full state backup archive.

        Returns metadata summary of the created backup.
        """
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        archive_name = f"namo_backup_{timestamp}.zip"
        archive_path = self.backup_dir / archive_name

        if self._uses_data_dir:
            from core.data_paths import data_file

            data_targets = [
                data_file(n)
                for n in (
                    "memory_history.json",
                    "memory_protocol.json",
                    "namo_state.json",
                    "chat_profile.json",
                    "Rinlada_Memory.json",
                )
            ]
        else:
            data_targets = [
                self.base_dir / n
                for n in (
                    "memory_history.json",
                    "memory_protocol.json",
                    "namo_state.json",
                    "chat_profile.json",
                    "Rinlada_Memory.json",
                )
            ]
        targets = [self.base_dir / "vector_db", *data_targets, self.base_dir / "system.yaml"]
        # The state ledger lives in <repo>/state, not in the data directory.
        ledger = self.base_dir / "state" / "namo_state.json"
        if ledger.is_file() and ledger not in targets:
            targets.append(ledger)
        from core.sqlite_store import db_path

        sqlite_file = db_path()

        included_files = []
        start_time = time.time()

        snapshot = None
        if sqlite_file.is_file():
            snapshot = self._sqlite_snapshot(sqlite_file)

        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            if snapshot is not None:
                zipf.write(snapshot, arcname="namo.sqlite3")
                included_files.append("namo.sqlite3")
            for target in targets:
                if not target.exists():
                    continue

                if target.is_file():
                    arcname = target.name
                    if target == ledger:
                        # Keep the ledger separate from a legacy data/namo_state.json.
                        arcname = "state/namo_state.json"
                    zipf.write(target, arcname=arcname)
                    included_files.append(arcname)
                elif target.is_dir():
                    for root, _, files in os.walk(target):
                        for file in files:
                            full_path = Path(root) / file
                            arcname = full_path.relative_to(self.base_dir)
                            zipf.write(full_path, arcname=str(arcname))
                            included_files.append(str(arcname))

        if snapshot is not None:
            try:
                snapshot.unlink()
            except OSError:
                pass
        try:
            os.chmod(archive_path, 0o600)
        except OSError:
            pass

        file_size = archive_path.stat().st_size
        duration = round(time.time() - start_time, 3)

        # Enforce retention policy
        self._rotate_backups()

        summary = {
            "status": "success",
            "archive_name": archive_name,
            "archive_path": str(archive_path.resolve()),
            "size_bytes": file_size,
            "file_count": len(included_files),
            "duration_seconds": duration,
            "timestamp": timestamp,
        }
        logger.info("Backup created successfully: %s (%d bytes)", archive_name, file_size)
        return summary

    @staticmethod
    def _sqlite_snapshot(source: Path) -> Path | None:
        """Consistent copy of the WAL-mode database via the sqlite3 backup API."""
        import sqlite3
        import tempfile

        fd, tmp = tempfile.mkstemp(prefix="namo-backup-", suffix=".sqlite3")
        os.close(fd)
        try:
            os.chmod(tmp, 0o600)
            src = sqlite3.connect(str(source), timeout=30)
            try:
                dst = sqlite3.connect(tmp)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
            return Path(tmp)
        except sqlite3.Error as err:
            logger.warning("SQLite backup failed: %s", err)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return None

    def _rotate_backups(self) -> None:
        """Delete oldest backups if total exceeds max_backups."""
        backups = sorted(
            [f for f in self.backup_dir.glob("namo_backup_*.zip") if f.is_file()],
            key=lambda x: x.stat().st_mtime,
        )

        while len(backups) > self.max_backups:
            oldest = backups.pop(0)
            try:
                oldest.unlink()
                logger.info("Removed old backup due to retention policy: %s", oldest.name)
            except Exception as err:
                logger.warning("Failed to delete old backup %s: %s", oldest.name, err)

    def list_backups(self) -> list[dict[str, Any]]:
        """List all existing backup archives with metadata."""
        backups = sorted(
            [f for f in self.backup_dir.glob("namo_backup_*.zip") if f.is_file()],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )

        return [
            {
                "name": b.name,
                "path": str(b.resolve()),
                "size_bytes": b.stat().st_size,
                "created_at": time.ctime(b.stat().st_mtime),
            }
            for b in backups
        ]
