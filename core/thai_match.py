"""Thai word-boundary matching and the unified safe word "อภัย".

Pure standard library. Uses pythainlp (newmm) word tokens when pythainlp is
installed; otherwise falls back to a conservative boundary check. The approach
follows the Slow Burn runner (pythainlp word boundaries, safe word only when it
stands alone and not inside the apology "ขออภัย").
"""

from __future__ import annotations

import os
import re
import sys

SAFE_WORD = "อภัย"

_THAI = re.compile(r"[\u0e00-\u0e7f]")
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\ufeff]")
_RULE_MENTION = (
    re.compile(r"safe[\s_-]*word\s*[:：=]?\s*[\"'“”]?\s*" + SAFE_WORD, re.I),
    re.compile(r"คำปลอดภัย\s*[:：=]?\s*" + SAFE_WORD),
)
_TRIM = "\"'“”‘’….,!?()*- :;/"

_TOKENIZER = None


def normalize(text: str) -> str:
    return _ZERO_WIDTH.sub("", text or "")


def _tokenizer():
    global _TOKENIZER
    if _TOKENIZER is None:
        vendor = os.getenv("NAMO_PYTHAINLP_VENDOR")
        if vendor and os.path.isdir(vendor) and vendor not in sys.path:
            sys.path.insert(0, vendor)
        os.environ.setdefault("PYTHAINLP_OFFLINE", "1")
        try:
            from pythainlp.tokenize import word_tokenize  # type: ignore

            _TOKENIZER = word_tokenize
        except Exception:
            _TOKENIZER = False
    return _TOKENIZER


def tokenizer_available() -> bool:
    return bool(_tokenizer())


def tokenize(text: str) -> list[str] | None:
    tok = _tokenizer()
    if not tok:
        return None
    try:
        return [w for w in tok(text, engine="newmm", keep_whitespace=False) if w.strip()]
    except Exception:
        return None


def _is_thai(ch: str) -> bool:
    return bool(ch) and _THAI.match(ch) is not None


def key_in(key: str, text: str) -> bool:
    """True when ``key`` occurs in ``text`` as a whole word (Thai word boundary)."""
    k = normalize(key).strip()
    t = normalize(text)
    if not k or not t:
        return False
    if k.isascii():
        pattern = r"(?<![A-Za-z0-9_])" + re.escape(k.lower()) + r"(?![A-Za-z0-9_])"
        return re.search(pattern, t.lower()) is not None
    if k not in t:
        return False
    tokens = tokenize(t)
    if tokens is not None:
        kt = tokenize(k) or [k]
        joined_k = "".join(kt)
        n = len(kt)
        for i in range(len(tokens) - n + 1):
            if tokens[i : i + n] == kt:
                return True
        for i in range(len(tokens)):
            acc = ""
            for j in range(i, len(tokens)):
                acc += tokens[j]
                if acc == joined_k:
                    return True
                if len(acc) >= len(joined_k):
                    break
        return False
    # Fallback without pythainlp: at least one side must not touch a Thai letter.
    for m in re.finditer(re.escape(k), t):
        before = t[m.start() - 1] if m.start() > 0 else " "
        after = t[m.end()] if m.end() < len(t) else " "
        b = _is_thai(before)
        a = _is_thai(after)
        if len(k) <= 2:
            if not b and not a:
                return True
        elif not b and not a:
            # Without a tokenizer, a key glued to other Thai letters (แมว in
            # แมวน้ำ, น้ำ in แม่น้ำ) is treated as part of a longer word.
            return True
    return False


def strip_rule_mentions(text: str) -> str:
    t = text
    for pattern in _RULE_MENTION:
        t = pattern.sub(" ", t)
    return t


def is_safe_word(text: str) -> bool:
    """Safe word triggers only when "อภัย" is a standalone word/message.

    It must not trigger inside "ขออภัย" (an apology) or when a rules text merely
    mentions it ("Safe word: อภัย").
    """
    t = normalize(text).strip()
    if SAFE_WORD not in t:
        return False
    t = strip_rule_mentions(t)
    if SAFE_WORD not in t:
        return False
    tokens = tokenize(t)
    if tokens is not None:
        return any(w.strip(_TRIM) == SAFE_WORD for w in tokens)
    return re.search(r"(?<!ขอ)" + SAFE_WORD + r"(?![\u0e00-\u0e7f])", t) is not None


_RESUME_NO = re.compile(r"ไม่\s*พร้อม|ยังไม่|ไม่ต้อง|อย่า|ไม่\s*ไปต่อ|ไม่\s*ต่อ")
_RESUME_YES = re.compile(
    r"พร้อมแล้ว|พร้อมไปต่อ|เริ่มใหม่ได้|ไปต่อได้|เล่นต่อได้|ต่อได้เลย|กลับเข้าฉาก|กลับมาเล่นต่อ|^\s*/resume\s*$"
)
_RESUME_SHORT = re.compile(r"\s*(ไปต่อ|ต่อได้|เล่นต่อ)[.!\s]*")


def clear_resume(text: str) -> bool:
    """True only when the user clearly asks to leave aftercare."""
    t = normalize(text).strip()
    if _RESUME_NO.search(t):
        return False
    return bool(_RESUME_YES.search(t) or _RESUME_SHORT.fullmatch(t))
