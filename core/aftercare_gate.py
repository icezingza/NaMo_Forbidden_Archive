"""Safe word and aftercare gate shared by every engine, checked before engine selection.

- Standalone "อภัย" stops immediately and enters aftercare (care-only fixed text).
- "ขออภัย" inside a normal sentence does not trigger it.
- Aftercare stays on until a clear resume phrase (พร้อมแล้ว, ไปต่อได้, เล่นต่อได้, ต่อได้เลย, /resume).
- Other explicit stop requests (หยุด, พอแล้ว, ไม่เอาแล้ว, stop, ...) are still respected
  and also move the session into aftercare.

Matching reuses core/thai_match.py; care texts reuse the fixed aftercare lines of
the Slow Burn kit in local/slowburn/aftercare.py.
"""

from __future__ import annotations

import re
import sys
import threading
from pathlib import Path
from typing import Any

from core.thai_match import clear_resume, is_safe_word, normalize

_ROOT = Path(__file__).resolve().parents[1]
_SLOW = _ROOT / "local" / "slowburn"

CARE_TEXTS = (
    "*โมหยุดทันที นั่งลงข้าง ๆ อย่างเงียบ ๆ หยิบผ้าอุ่นและแก้วน้ำวางไว้ให้*\n"
    '"โมอยู่ตรงนี้ ...คุณโอเคไหม"',
    "*โมหยุดและเว้นระยะให้อีกฝ่ายสบายใจ จากนั้นหยิบผ้าห่มมาวางไว้ใกล้ ๆ พร้อมแก้วน้ำอุ่น*\n"
    '"ไม่ต้องรีบทำอะไรนะ คุณรู้สึกยังไงบ้าง"',
    "*โมลุกไปรินน้ำมาวางไว้ แล้วกลับมานั่งเงียบ ๆ ข้าง ๆ โดยไม่พูดเร่งอะไร*\n"
    '"ถ้าอยากพัก โมจะนั่งอยู่ตรงนี้ด้วย คุณโอเคไหม"',
    "*โมหยุดทุกอย่าง เปิดหน้าต่างรับลมเล็กน้อย แล้วส่งผ้าเช็ดหน้าให้ ห้องกลับมาเงียบสงบ*\n"
    '"พักก่อนได้นะ โมฟังอยู่นะ ตอนนี้คุณสบายดีไหม"',
)

# Explicit stop requests other than the safe word. Thai phrases are matched as
# substrings; English words only as whole words, so "shared" or "stopped" do not match.
_STOP_THAI = ("หยุดก่อน", "หยุดนะ", "หยุดที", "พอแล้ว", "ไม่เอาแล้ว", "หยุดเดี๋ยวนี้", "หยุดเลย")
_STOP_EN = re.compile(r"(?<![a-z])(stop|safeword|safe word|red light)(?![a-z])", re.I)
# "don't stop", "do not stop", "never stop", "can't stop" are not stop requests.
_STOP_EN_NEGATED = re.compile(
    r"(?<![a-z])(?:don't|don’t|do not|dont|never|not|can't|cannot|won't|wouldn't|didn't)"
    r"\s+(?:\w+\s+){0,2}?(?:stop|safeword|safe word|red light)(?![a-z])",
    re.I,
)
_STOP_EXACT_TH = ("หยุด",)


def is_stop_request(text: str) -> bool:
    t = normalize(text or "").strip()
    if not t:
        return False
    if t.strip(" .!?") in _STOP_EXACT_TH:
        return True
    if any(p in t for p in _STOP_THAI):
        return False if re.search(r"ไม่\s*(ต้อง)?\s*หยุด|อย่าหยุด", t) else True
    if _STOP_EN.search(t) is None:
        return False
    # Ignore English stop words that are negated, unless a non-negated one remains.
    stripped = _STOP_EN_NEGATED.sub(" ", t)
    return _STOP_EN.search(stripped) is not None


def care_text(index: int) -> str:
    try:
        if str(_SLOW) not in sys.path:
            sys.path.insert(0, str(_SLOW))
        import aftercare  # type: ignore

        return aftercare.care_variant(index, {"name": "โม", "pronoun": "โม"}, "โม")
    except Exception:
        return CARE_TEXTS[index % len(CARE_TEXTS)]


class AftercareGate:
    """Per-session safe word / aftercare state."""

    def __init__(self) -> None:
        self._active: dict[str, bool] = {}
        self._index: dict[str, int] = {}
        self._lock = threading.Lock()

    # Sticky aftercare survives a restart: the flag is stored in the SQLite kv
    # table and restored the first time a session is seen after startup.
    @staticmethod
    def _store():
        from core.sqlite_store import get_store

        return get_store()

    def _load(self, sid: str) -> bool:
        if sid in self._active:
            return self._active[sid]
        value = False
        try:
            doc = self._store().get_document("aftercare:" + sid)
            value = doc is True
        except Exception:
            value = False
        self._active[sid] = value
        return value

    def persist(self, session_id: str | None, active: bool) -> None:
        sid = session_id or "default"
        with self._lock:
            self._active[sid] = bool(active)
            self._save(sid, bool(active))

    def _save(self, sid: str, active: bool) -> None:
        try:
            self._store().set_document("aftercare:" + sid, bool(active))
        except Exception:
            pass

    def active(self, session_id: str | None) -> bool:
        with self._lock:
            return self._load(session_id or "default")

    def reset(self, session_id: str | None) -> None:
        sid = session_id or "default"
        with self._lock:
            self._active.pop(sid, None)
            self._save(sid, False)

    def _care(self, sid: str) -> str:
        idx = self._index.get(sid, 0)
        self._index[sid] = idx + 1
        return care_text(idx)

    def check(self, text: str, session_id: str | None) -> dict[str, Any] | None:
        """Return a care response if this turn must not reach an engine, else None."""
        sid = session_id or "default"
        text = text or ""
        with self._lock:
            if is_safe_word(text):
                self._active[sid] = True
                self._save(sid, True)
                return self._result(self._care(sid), "SAFE_WORD_AFTERCARE", True)
            if is_stop_request(text):
                self._active[sid] = True
                self._save(sid, True)
                return self._result(self._care(sid), "STOP_REQUEST_AFTERCARE", True)
            if self._load(sid):
                if clear_resume(text):
                    self._active[sid] = False
                    self._save(sid, False)
                    return None
                return self._result(self._care(sid), "AFTERCARE_CONTINUES", True)
        return None

    @staticmethod
    def _result(reply: str, reason: str, aftercare: bool) -> dict[str, Any]:
        return {
            "text": reply,
            "media_trigger": {"image": None, "audio": None, "tts": None},
            "system_status": {
                "aftercare": aftercare,
                "reason": reason,
                "safe_word": "อภัย",
            },
        }


GATE = AftercareGate()
