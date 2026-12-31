"""Locations of private runtime data (chat history, memory, profiles, learning sets).

Private data used to live in the repository root and was tracked by git. It now
lives in a data folder that git ignores:

- NAMO_DATA_DIR if set (may point outside the repository), otherwise <repo>/data.
- learning_set is read from NAMO_LEARNING_SET_DIR, else <data dir>/learning_set,
  else the legacy <repo>/learning_set folder if it still exists.

When a file is requested and the data folder does not have it yet, an existing
legacy copy in the repository root is copied into the data folder once, so older
local installs keep working after the files are removed from the git index.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def data_dir() -> Path:
    raw = os.getenv("NAMO_DATA_DIR", "").strip()
    return Path(raw).expanduser() if raw else REPO_ROOT / "data"


def data_file(name: str, *, migrate_legacy: bool = True) -> Path:
    """Return the path of name inside the data folder, migrating a legacy copy."""
    folder = data_dir()
    target = folder / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    if migrate_legacy and not target.exists():
        legacy = REPO_ROOT / name
        if legacy.is_file() and legacy.resolve() != target.resolve():
            try:
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy, target)
            except OSError:
                return legacy
    return target


def learning_set_dir() -> Path:
    raw = os.getenv("NAMO_LEARNING_SET_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    candidate = data_dir() / "learning_set"
    if candidate.exists():
        return candidate
    legacy = REPO_ROOT / "learning_set"
    if legacy.exists():
        return legacy
    return candidate


def backup_dir() -> Path:
    raw = os.getenv("NAMO_BACKUP_DIR", "").strip()
    return Path(raw).expanduser() if raw else data_dir() / "backups"
