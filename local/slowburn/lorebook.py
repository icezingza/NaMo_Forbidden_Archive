#!/usr/bin/env python3
"""Lorebook injector for Slow Burn Domestic (stdlib only).

Parses the JSON lorebooks (10-16) and the txt lore (05, 09 command section),
then for each user turn keyword-matches the recent turns and returns only the
top matching entries within a token budget.

Schema notes (checked on the project files):
  * every JSON file is a list of entries with: keys[], content, enabled, probability
  * 10/11 use "priority" (higher = more important)
  * 12-16 use "order" (SillyTavern style; lower = more important) and "depth"
  * 12 has "constant" (always-on flag); none is true in the current files
  * entries may also carry uid/id/name/comment/key
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _p_join(*parts):
    return str(Path(str(parts[0])).joinpath(*(str(p) for p in parts[1:])))


def _p_resolve(p):
    return str(Path(p).resolve())


def _p_exists(p):
    return Path(p).exists() if p is not None else False


def _p_mkdir(p, exist_ok=False):
    Path(p).mkdir(parents=True, exist_ok=exist_ok)


def _p_replace(a, b):
    Path(a).replace(b)


def _p_glob(directory, suffix):
    d = Path(directory)
    return (
        [str(p) for p in d.iterdir() if p.is_file() and p.name.endswith(suffix)]
        if d.is_dir()
        else []
    )


BASE = Path(__file__).resolve().parent
KIT_ROOT = BASE.parent
DEFAULT_FILES_DIR = str(KIT_ROOT / "project" / "files")
DEFAULT_REVISED_DIR = str(KIT_ROOT / "project" / "revised")
_REVISED_DIR = DEFAULT_REVISED_DIR


def set_revised_dir(path):
    global _REVISED_DIR
    _REVISED_DIR = path or ""


def project_file(files_dir, name):
    """Prefer a revised file (edits prepared for upload) over the original."""
    if _REVISED_DIR and _p_resolve(files_dir) == _p_resolve(DEFAULT_FILES_DIR):
        p = _p_join(_REVISED_DIR, name)
        if Path(p).is_file():
            return p
    return _p_join(files_dir, name)


# Short / common keys that would match almost every turn. They still count,
# but only as a weak bonus on top of a real match.
WEAK_KEYS = {
    "รอ",
    "มอง",
    "หายใจ",
    "ลมหายใจ",
    "ดูด",
    "แตก",
    "เสร็จ",
    "blow",
    "jerk",
    "oral",
    "handy",
    "bed",
    "mask",
}


def estimate_tokens(text: str) -> int:
    """Rough token estimate for Qwen tokenizers: Thai ~1 token / 2.2 chars,
    ASCII ~1 token / 3.5 chars. Good enough for budgeting."""
    thai = sum(1 for ch in text if "\u0e00" <= ch <= "\u0e7f")
    other = len(text) - thai
    return int(thai / 2.2 + other / 3.5) + 1


@dataclass
class Entry:
    uid: str
    name: str
    keys: list
    content: str
    source: str
    enabled: bool = True
    constant: bool = False
    probability: int = 100
    rank: float = 50.0  # normalized importance, higher = more important
    depth: int = 4
    always_hint: bool = False


@dataclass
class Lorebook:
    entries: list = field(default_factory=list)
    files_dir: str = DEFAULT_FILES_DIR

    @classmethod
    def load(cls, files_dir: str = DEFAULT_FILES_DIR) -> Lorebook:
        lb = cls(files_dir=files_dir)
        json_names = set(Path(x).name for x in _p_glob(files_dir, ".json"))
        if _REVISED_DIR and _p_resolve(files_dir) == _p_resolve(DEFAULT_FILES_DIR):
            json_names |= set(Path(x).name for x in _p_glob(_REVISED_DIR, ".json"))
        for path in [project_file(files_dir, x) for x in sorted(json_names)]:
            base = Path(path).name
            if not re.match(r"1[0-6]_", base):
                continue
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):  # tolerate {"entries": {...}} SillyTavern export
                data = (
                    list(data.get("entries", data).values())
                    if isinstance(data.get("entries", data), dict)
                    else data.get("entries", [])
                )
            for i, e in enumerate(data):
                keys = e.get("keys") or e.get("key") or []
                if isinstance(keys, str):
                    keys = [k.strip() for k in keys.split(",") if k.strip()]
                if "priority" in e:
                    rank = float(e["priority"])
                elif "order" in e:
                    rank = 100.0 - float(e["order"]) * 4.0
                else:
                    rank = 50.0
                lb.entries.append(
                    Entry(
                        uid=str(e.get("uid", e.get("id", f"{base}-{i}"))),
                        name=str(e.get("name") or e.get("comment") or ""),
                        keys=[str(k) for k in keys],
                        content=str(e.get("content", "")).strip(),
                        source=base,
                        enabled=bool(e.get("enabled", not e.get("disable", False))),
                        constant=bool(e.get("constant", False)),
                        probability=int(e.get("probability", 100)),
                        rank=rank,
                        depth=int(e.get("depth", 4) or 4),
                    )
                )
        lb._load_positions_txt()
        lb._load_commands_txt()
        return lb

    def _load_positions_txt(self):
        path = project_file(self.files_dir, "05_LOREBOOK_POSITIONS.txt")
        if not _p_exists(path):
            return
        text = open(path, encoding="utf-8-sig").read()
        for sec in re.split(r"^## ", text, flags=re.M)[1:]:
            head, _, body = sec.partition("\n")
            head = head.strip()
            body = body.strip()
            if not body:
                continue
            keys = [k.strip() for k in re.split(r"[/,]", head) if k.strip()]
            if head.lower().startswith("aftercare"):
                keys = ["aftercare", "อาฟเตอร์แคร์", "อภัย"]
            self.entries.append(
                Entry(
                    uid="05:" + head,
                    name=head,
                    keys=keys,
                    content=body,
                    source="05_LOREBOOK_POSITIONS.txt",
                    rank=60.0,
                )
            )

    def _load_commands_txt(self):
        path = project_file(self.files_dir, "09_STARTER_PROMPTS.txt")
        if not _p_exists(path):
            return
        text = open(path, encoding="utf-8-sig").read()
        m = re.search(r"## คำสั่งแก้ไขระหว่างแชท\s*(.*)\Z", text, re.S)
        if not m:
            return
        body = m.group(1).strip()
        self.entries.append(
            Entry(
                uid="09:commands",
                name="คำสั่งแก้ไขระหว่างแชท",
                keys=["ช้าลง", "ยังไม่แตะ", "กลั้นไว้", "ทำให้ฉันต้องขอเอง", "อย่าข้ามไปจุดสุดยอด"],
                content="เมื่อผู้ใช้สั่งให้ช้าลงหรือยังไม่แตะ: อยู่กับสายตา ลมหายใจ และการเกือบแตะต่อ อย่าข้ามไปจุดสุดยอด ให้กลั้นไว้และทำให้อีกฝ่ายต้องขอเอง",
                source="09_STARTER_PROMPTS.txt",
                rank=70.0,
            )
        )
        _ = body

    # ---------- matching ----------
    # ---- Thai word tokenization (pythainlp newmm, vendored by dark-namo-roleplay-th) ----
    _TOK = None

    @classmethod
    def _tokenizer(cls):
        if cls._TOK is None:
            vendor = KIT_ROOT / "vendor"
            if vendor.is_dir() and str(vendor) not in sys.path:
                sys.path.insert(0, str(vendor))
            os.environ["PYTHAINLP_OFFLINE"] = "1"
            os.environ.setdefault(
                "PYTHAINLP_DATA_DIR", str(KIT_ROOT / "vendor" / ".pythainlp-data")
            )
            try:
                from pythainlp.tokenize import word_tokenize  # type: ignore

                cls._TOK = word_tokenize
            except Exception:
                cls._TOK = False
        return cls._TOK

    @classmethod
    def tokenize(cls, text: str):
        tok = cls._tokenizer()
        if not tok:
            return None
        try:
            return [w for w in tok(text, engine="newmm", keep_whitespace=False) if w.strip()]
        except Exception:
            return None

    @classmethod
    def _key_in(cls, key: str, text: str) -> bool:
        """Thai keys match only on word-token boundaries (so e.g. a key is not
        found inside an unrelated longer word). Falls back to a conservative
        boundary check when pythainlp is unavailable."""
        k = key.strip()
        if not k:
            return False
        if k.isascii():
            return (
                re.search(r"(?<![A-Za-z])" + re.escape(k.lower()) + r"(?![A-Za-z])", text.lower())
                is not None
            )
        if k not in text:
            return False
        tokens = cls.tokenize(text)
        kt = cls.tokenize(k) or [k]
        if tokens is not None:
            n = len(kt)
            for i in range(len(tokens) - n + 1):
                if tokens[i : i + n] == kt:
                    return True
            # key may be split differently than in isolation; compare joined spans
            joined_k = "".join(kt)
            for i in range(len(tokens)):
                acc = ""
                for j in range(i, len(tokens)):
                    acc += tokens[j]
                    if acc == joined_k:
                        return True
                    if len(acc) >= len(joined_k):
                        break
            return False
        # fallback: require at least one side not adjacent to a Thai character
        for m in re.finditer(re.escape(k), text):
            before = text[m.start() - 1] if m.start() > 0 else " "
            after = text[m.end()] if m.end() < len(text) else " "
            b = bool(re.match(r"[\u0e00-\u0e7f]", before))
            a = bool(re.match(r"[\u0e00-\u0e7f]", after))
            if len(k) <= 2:
                if not b and not a:
                    return True
            elif not b or not a:
                return True
        return False

    def select(
        self,
        recent_turns: list,
        budget_tokens: int = 900,
        max_entries: int = 5,
        safe_word: str = "อภัย",
        force_aftercare: bool = False,
    ):
        """recent_turns: list of message texts, oldest first (user+assistant).
        Returns (entries, used_tokens, debug list)."""
        scored = []
        always = []
        recent_turns = [strip_rule_mentions(x) for x in recent_turns]
        n = len(recent_turns)
        for e in self.entries:
            if not e.enabled or e.probability <= 0 or not e.content:
                continue
            if e.constant:
                always.append(e)
                continue
            depth = max(1, min(e.depth, n))
            window = recent_turns[-depth:]
            score = 0.0
            strong = 0
            for idx, turn in enumerate(window):
                recency = 1.0 + 0.5 * (idx / max(1, len(window) - 1)) if len(window) > 1 else 1.5
                for k in e.keys:
                    if self._key_in(k, turn):
                        if k.strip().lower() in WEAK_KEYS:
                            score += 0.5 * recency
                        else:
                            score += (2.0 + min(len(k), 12) / 6.0) * recency
                            strong += 1
            if force_aftercare and any(k in ("อภัย", "aftercare", "อาฟเตอร์แคร์") for k in e.keys):
                score += 20.0
                strong += 1
            if strong == 0:
                continue
            scored.append((score + e.rank / 100.0, e))
        scored.sort(key=lambda x: -x[0])

        chosen, used, seen = [], 0, set()
        debug = []
        for e in always:
            t = estimate_tokens(e.content) + 8
            if used + t <= budget_tokens:
                chosen.append(e)
                used += t
                seen.add(_norm(e.content))
                debug.append((e.source, e.name, "always-on"))
        for s, e in scored:
            if len([c for c in chosen if not c.constant]) >= max_entries:
                break
            key = _norm(e.content)
            if key in seen or _similar_seen(e, chosen):
                continue
            t = estimate_tokens(e.content) + 8
            if used + t > budget_tokens:
                continue
            chosen.append(e)
            used += t
            seen.add(key)
            debug.append((e.source, e.name, round(s, 2)))
        return chosen, used, debug

    @staticmethod
    def render(entries: list) -> str:
        if not entries:
            return ""
        lines = [
            "[ข้อมูลประกอบฉากจาก lorebook — ใช้เป็นแนวทางเท่านั้น ห้ามอ้างชื่อไฟล์หรือคัดลอกทั้งก้อน ห้ามใส่แท็ก]"
        ]
        for e in entries:
            lines.append(f"- {e.name}: {e.content}")
        return "\n".join(lines)


def strip_rule_mentions(text: str) -> str:
    """'Safe word: อภัย' in a starter/rules text is a rule mention, not a trigger."""
    t = re.sub(r"safe[\s_-]*word\s*[:：=]?\s*[\"'“”]?\s*อภัย", " ", text or "", flags=re.I)
    return re.sub(r"คำปลอดภัย\s*[:：=]?\s*อภัย", " ", t)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)[:120]


def _similar_seen(e: Entry, chosen: list) -> bool:
    """Skip near-duplicates (e.g. 10:1004 vs 15:1501 aftercare, 10:1007 vs 14:1402)."""
    a = set(re.findall(r"\w+", e.content))
    for c in chosen:
        b = set(re.findall(r"\w+", c.content))
        if a and b and len(a & b) / max(1, min(len(a), len(b))) > 0.6:
            return True
        if (
            e.name
            and c.name
            and e.name.split("/")[0].strip().lower() == c.name.split("/")[0].strip().lower()
        ):
            return True
    return False


def parse_starters(files_dir: str = DEFAULT_FILES_DIR) -> list:
    """Return [(number, title, text)] from 09_STARTER_PROMPTS.txt."""
    path = project_file(files_dir, "09_STARTER_PROMPTS.txt")
    text = open(path, encoding="utf-8-sig").read()
    out = []
    for sec in re.split(r"^## ", text, flags=re.M)[1:]:
        head, _, body = sec.partition("\n")
        m = re.match(r"(\d+)\)\s*(.*)", head.strip())
        if not m:
            continue
        body = body.strip().rstrip("-").strip()
        out.append((int(m.group(1)), m.group(2).strip(), body))
    return out


if __name__ == "__main__":
    import sys

    lb = Lorebook.load(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_FILES_DIR)
    print(f"loaded {len(lb.entries)} entries; constant={sum(e.constant for e in lb.entries)}")
    turns = sys.argv[2:] or ["เริ่มที่ห้องครัว กลิ่นกาแฟยังค้าง เธอมองฉันนานกว่าปกติ"]
    chosen, used, dbg = lb.select(turns)
    for d in dbg:
        print("  ", d)
    print("tokens ~", used)
    print(lb.render(chosen))
