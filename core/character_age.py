"""Minimum-age check for character cards and presets (21+).

Every character card that is loaded is checked. If a card states an age for any
character or for the user below 21, loading is refused.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

MIN_ADULT_AGE = 21

_AGE_KEYS = frozenset({"age", "user_age", "character_age", "char_age", "partner_age", "อายุ"})
_TEXT_AGE = re.compile(r"(?:อายุ|age)\s*[:：=]?\s*(\d{1,3})\s*(?:ปี|years?)?", re.I)


class CharacterAgeError(ValueError):
    """A character card declares a character younger than the minimum age."""


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        m = re.search(r"\d{1,3}", value)
        if m:
            return int(m.group(0))
    return None


def find_ages(data: Any, path: str = "") -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            here = f"{path}.{key}" if path else str(key)
            if str(key).strip().lower() in _AGE_KEYS:
                age = _to_int(value)
                if age is not None:
                    found.append((here, age))
                    continue
            found.extend(find_ages(value, here))
    elif isinstance(data, list):
        for i, item in enumerate(data):
            found.extend(find_ages(item, f"{path}[{i}]"))
    return found


def check_card_data(
    data: Any, source: str = "character card", minimum: int = MIN_ADULT_AGE
) -> None:
    too_young = [(p, a) for p, a in find_ages(data) if a < minimum]
    if too_young:
        detail = ", ".join(f"{p}={a}" for p, a in too_young)
        raise CharacterAgeError(
            f"{source}: อายุต่ำกว่า {minimum} ({detail}) ปฏิเสธการโหลด character card นี้"
        )


def check_card_text(
    text: str, source: str = "character card", minimum: int = MIN_ADULT_AGE
) -> None:
    too_young = [
        int(m.group(1)) for m in _TEXT_AGE.finditer(text or "") if int(m.group(1)) < minimum
    ]
    if too_young:
        raise CharacterAgeError(
            f"{source}: อายุต่ำกว่า {minimum} ({too_young}) ปฏิเสธการโหลด character card นี้"
        )


def check_card_file(path: str | Path, minimum: int = MIN_ADULT_AGE) -> None:
    p = Path(path)
    if not p.is_file():
        return
    raw = p.read_text(encoding="utf-8-sig", errors="replace")
    if p.suffix.lower() == ".json":
        try:
            check_card_data(json.loads(raw), str(p), minimum)
            return
        except json.JSONDecodeError:
            pass
    check_card_text(raw, str(p), minimum)


def check_known_cards(root: str | Path | None = None) -> list[str]:
    """Check every known character card / preset shipped or configured. Returns checked paths."""
    base = Path(root) if root else Path(__file__).resolve().parents[1]
    candidates: list[Path] = []
    candidates += sorted((base / "local" / "slowburn" / "presets").glob("*.json"))
    candidates.append(base / "local" / "slowburn" / "config.json")
    for name in ("08_CHARACTER_CARD.txt",):
        candidates.append(base / "local" / "project" / "files" / name)
        candidates.append(base / "local" / "project" / "revised" / name)
    candidates.append(base / "dark_namo_character.json")
    checked = []
    for path in candidates:
        if path.is_file():
            check_card_file(path, MIN_ADULT_AGE)
            checked.append(str(path))
    return checked
