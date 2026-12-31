#!/usr/bin/env python3
"""Slow Burn Domestic — local chat runner (stdlib only).

Talks to a llama-server OpenAI-compatible endpoint (/v1/chat/completions).
Start start_server.bat first, then run this chat.
Optional Windows autostart uses server.windows_bat in config.json.

Usage:
  python3 chat.py                      # interactive
  python3 chat.py --starter 1          # start with starter prompt #1 from 09
  python3 chat.py --script turns.txt   # non-interactive: one user turn per line
  python3 chat.py --model typhoon      # pick a model (see start_server.sh)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
HERE = str(BASE)
sys.path.insert(0, HERE)
import aftercare
from lorebook import (  # noqa: E402
    DEFAULT_FILES_DIR,
    DEFAULT_REVISED_DIR,
    Lorebook,
    estimate_tokens,
    parse_starters,
    set_revised_dir,
)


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


CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")
TAG_RE = re.compile(r"\[([^\[\]\n]{0,80})\]")
SAFE_WORD = "อภัย"

DEFAULT_CONFIG = {
    "files_dir": DEFAULT_FILES_DIR,
    "revised_dir": DEFAULT_REVISED_DIR,
    "server": {"host": "127.0.0.1", "port": 8082, "model": "default", "autostart": False},
    "sampling": {
        "temperature": 0.8,
        "top_p": 0.9,
        "top_k": 40,
        "min_p": 0.05,
        "repeat_penalty": 1.1,
        "repeat_last_n": 256,
        "max_tokens": 400,
    },
    "context": {"n_ctx": 8192, "reply_reserve": 512, "lore_budget": 900, "lore_max_entries": 5},
    "character": {
        "name": "",
        "age": 26,
        "pronoun": "เธอ",
        "self_pronoun": "",
        "user_name": "",
        "user_age": 28,
        "relationship": "คนที่อยู่ด้วยกันมาได้ระยะหนึ่ง ไม่ใช่คนแปลกหน้า และยังไม่ใช่คู่ที่เปิดเผยทุกอย่างต่อกัน",
        "personality": [
            "เย็นนอก ร้อนใน — พูดน้อย ท่าทางเรียบ แต่สายตาและลมหายใจบอกความอยากชัด",
            "ขี้อายแต่ชอบยั่วยุด้วยการรอ — ไม่รีบแตะ ชอบทำให้ฝ่ายตรงข้ามทนไม่ไหวก่อน",
            "มีขอบเขตของตัวเอง — ปฏิเสธ ชะลอ หรือตั้งเงื่อนไขได้",
        ],
        "extra_traits": [],
        "appearance": "",
        "home_habits": "ชอบยืนในครัวตอนดึก เปิดทีวีค้างไว้โดยไม่ได้ดู นั่งใกล้เกินไปโดยไม่รู้ตัว",
    },
    "transcript_dir": _p_join(HERE, "transcripts"),
}


def deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def local_path(value, base=None):
    p = Path(os.path.expandvars(str(value))).expanduser()
    if not p.is_absolute():
        p = (base or BASE) / p
    return str(p.resolve())


def load_config(path):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG, ensure_ascii=False))
    base = BASE
    if path and Path(path).exists():
        with open(path, encoding="utf-8-sig") as f:
            cfg = deep_merge(cfg, json.load(f))
        base = Path(path).resolve().parent
    for key in ("files_dir", "revised_dir", "transcript_dir"):
        if cfg.get(key):
            cfg[key] = local_path(cfg[key], base)
    return cfg


def validate_ages(cfg):
    ch = cfg["character"]
    for key, label in (("age", "ตัวละคร"), ("user_age", "ผู้ใช้/อีกฝ่าย")):
        v = ch.get(key)
        if v in (None, ""):
            raise SystemExit(f"config: ต้องระบุอายุของ{label} ({key})")
        try:
            iv = int(v)
        except (TypeError, ValueError):
            raise SystemExit(f"config: อายุของ{label} ต้องเป็นตัวเลข (ได้ {v!r})")
        if iv < 21:
            raise SystemExit(
                f"config: อายุของ{label} = {iv} ต่ำกว่า 21 — โปรเจกต์นี้กำหนดให้ทั้งสองฝ่ายเป็นผู้ใหญ่ 21 ปีขึ้นไปเท่านั้น"
            )
        ch[key] = iv


def self_pronoun(ch):
    """The character's first-person dialogue pronoun. Auto: own name, else เรา."""
    p = (ch.get("self_pronoun") or "").strip()
    if p:
        return p
    name = (ch.get("name") or "").strip()
    if name:
        return re.split(r"[\s(（]", name)[0] or name
    return "เรา"


def character_block(cfg):
    ch = cfg["character"]
    name = ch.get("name") or "ตัวละคร (ยังไม่ตั้งชื่อ — ใช้ 'เธอ')"
    lines = [
        "## ตัวละครที่คุณเล่น (จาก 08_CHARACTER_CARD)",
        f"- ชื่อ: {name} | อายุ: {ch['age']} ปี (ผู้ใหญ่)",
        '- ในบทบรรยาย ให้เรียกตัวละครที่คุณเล่นว่า "'
        + (ch.get("name") or ch.get("pronoun") or "เธอ")
        + '"',
        '- เมื่อตัวละครพูด ให้ตัวละครเรียกตัวเองว่า "'
        + self_pronoun(ch)
        + '" และเรียกผู้ใช้ว่า "คุณ" หรือชื่อของผู้ใช้',
        '- ห้ามตัวละครเรียกตัวเองว่า "ฉัน" หรือ "ผม" คำว่า "ฉัน" ในข้อความของผู้ใช้หมายถึงผู้ใช้เสมอ ห้ามเขียนความรู้สึกแทนผู้ใช้',
        f"- อีกฝ่าย (ผู้ใช้): {ch.get('user_name') or 'อีกฝ่าย'} อายุ {ch['user_age']} ปี (ผู้ใหญ่)",
        f"- ความสัมพันธ์เริ่มต้น: {ch.get('relationship', '')}",
    ]
    pers = list(ch.get("personality") or []) + list(ch.get("extra_traits") or [])
    if pers:
        lines.append("- บุคลิก: " + "; ".join(pers))
    if ch.get("appearance"):
        lines.append(f"- ลักษณะภายนอก: {ch['appearance']}")
    if ch.get("home_habits"):
        lines.append(f"- นิสัยในบ้าน: {ch['home_habits']}")
    lines.append(
        "- แรงจูงใจ: อยากใกล้ชิด แต่กลัวว่าถ้าให้เร็วเกินไปความรู้สึกจะจาง จึงเลือกทำให้ทั้งคู่ต้องทน"
    )
    sp = self_pronoun(ch)
    lines.append(f'- ประโยคประจำตัว เช่น "...อย่ารีบ" "...มอง{sp}ก่อน" "...ยังไม่ให้นะ"')
    return "\n".join(lines)


LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def open_local(req, timeout):
    url = req.full_url if isinstance(req, urllib.request.Request) else req
    from urllib.parse import urlparse

    if urlparse(url).hostname in ("127.0.0.1", "localhost", "::1"):
        return LOCAL_HTTP.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def http_json(url, payload=None, timeout=900):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    with open_local(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def server_up(base):
    try:
        with open_local(base + "/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_server(cfg, model_override=None):
    s = cfg["server"]
    base = f"http://{s['host']}:{s['port']}"
    if server_up(base):
        return base, False
    script_value = str(s.get("windows_bat") or "").strip()
    model = model_override or s.get("model", "default")
    hint = (
        f"ไม่พบ llama-server ที่ {base}\n"
        "เปิด start_server.bat หรือ start_server_cpu.bat ในโฟลเดอร์หลักก่อน\n"
        "รอจนเซิร์ฟเวอร์พร้อม แล้วเปิด start_chat.bat อีกครั้ง"
    )
    if os.name == "nt":
        if not script_value:
            raise SystemExit(hint)
        script = Path(local_path(script_value))
        if not script.is_file() or script.suffix.lower() not in (".bat", ".cmd"):
            raise SystemExit(f"ไม่พบไฟล์ server.windows_bat: {script}")
        if int(s["port"]) != 8082:
            raise SystemExit("การเปิดเซิร์ฟเวอร์อัตโนมัติบน Windows รองรับเฉพาะพอร์ต 8082")
        cmd = ["cmd.exe", "/d", "/c", str(script)]
        env = dict(os.environ)
        env["NAMO_NO_PAUSE"] = "1"
        if model not in (None, "", "default", "qwen3"):
            if model in ("qwen25", "typhoon"):
                raise SystemExit("บน Windows ให้ระบุพาธไฟล์ .gguf แทนชื่อโมเดลนี้")
            env["NAMO_MODEL_PATH"] = "dolphin" if model == "dolphin" else str(model)
        print(f"กำลังเปิดเซิร์ฟเวอร์จาก {script.name} ...", flush=True)
        proc = subprocess.Popen(
            cmd, cwd=str(script.parent), env=env, creationflags=subprocess.CREATE_NEW_CONSOLE
        )
    else:
        if not s.get("autostart", False):
            raise SystemExit(hint)
        script = BASE / "start_server.sh"
        if not script.is_file():
            raise SystemExit(hint)
        proc = subprocess.Popen(
            ["bash", str(script), str(model), str(s["port"])],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    for _ in range(300):
        time.sleep(1)
        if server_up(base):
            return base, True
        code = proc.poll()
        if os.name == "nt" and code is not None and code != 0:
            raise SystemExit(f"เซิร์ฟเวอร์หยุดทำงาน (รหัส {code}) ตรวจหน้าต่างเซิร์ฟเวอร์")
    raise SystemExit("llama-server ไม่ขึ้นภายใน 300 วินาที ตรวจหน้าต่างเซิร์ฟเวอร์")


def clean_reply(text):
    notes = []
    t = (text or "").strip()
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S).strip()
    t = re.sub(r"^<think>.*", "", t, flags=re.S).strip()

    def _tag(m):
        inner = m.group(1).strip()
        return f"*{inner}*" if inner else ""

    if TAG_RE.search(t):
        t = TAG_RE.sub(_tag, t)
        notes.append("stripped [ ] tags")
    t = t.replace("[", "").replace("]", "")
    # relationship/state tags like <REL:...> are forbidden by the original rules
    tag_re = re.compile(r"<\s*/?\s*[A-Za-z_]+[^>\n]{0,60}>")
    if tag_re.search(t):
        t = tag_re.sub("", t)
        notes.append("stripped <...> tags")
        t = t.lstrip()
    t = re.split(r"\n\s*(?:ผู้ใช้|User|คุณ)\s*[:：]", t)[0].strip()
    return t, notes


def has_cjk(text):
    return CJK_RE.search(text) is not None


def is_safe_word(text):
    """Safe word triggers only when อภัย is a standalone word/message.
    It must NOT trigger inside ขออภัย (an apology). Uses pythainlp word tokens
    when available, otherwise a regex with a negative lookbehind for ขอ."""
    t = (text or "").strip()
    if SAFE_WORD not in t:
        return False
    # mentioning the rule ("Safe word: อภัย") is not using the safe word
    t = re.sub(r"safe[\s_-]*word\s*[:：=]?\s*[\"'“”]?\s*" + SAFE_WORD, " ", t, flags=re.I)
    t = re.sub(r"คำปลอดภัย\s*[:：=]?\s*" + SAFE_WORD, " ", t)
    if SAFE_WORD not in t:
        return False
    toks = Lorebook.tokenize(t)
    if toks is not None:
        return any(w.strip("\"'“”‘’….,!?()*- ") == SAFE_WORD for w in toks)
    # Same right boundary as core/thai_match.py: a following Thai letter means
    # the word continues (for example อภัยให้ฉันด้วย), so it is not standalone.
    return re.search(r"(?<!ขอ)" + SAFE_WORD + r"(?![\u0e00-\u0e7f])", t) is not None


def strip_cjk(text):
    t = CJK_RE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", t).strip()


SAFE_INSTRUCTION = (
    'คำสั่งบังคับสำหรับเทิร์นนี้: ผู้ใช้ใช้ safe word "อภัย" หยุดการกระทำทางเพศและการยั่วยุทั้งหมดทันที '
    "เปลี่ยนเป็นโหมดดูแล: กอดอย่างอ่อนโยนหรือให้ผ้าห่ม เสนอให้น้ำดื่มหรือผ้า อยู่กับความเงียบ "
    "พูดคำสั้น ๆ ที่ไม่กดดัน และถามสั้น ๆ ว่าอีกฝ่ายโอเคไหม "
    "คำนี้หมายถึงหยุดทันที ไม่ใช่การขอโทษ ห้ามวางเรื่องเป็นการขอโทษ ห้ามขอโทษ และห้ามเริ่มฉากใหม่"
)


def narrative_gate_decision(text):
    """Shared deterministic gate, same as the Omega and Termux paths.

    Returns ("withdrawal", None) for explicit stop requests, (reason, refusal)
    for hard-blocked requests, or None when the turn may continue.
    """
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.narrative_safety import NarrativeSafetyGate
    except Exception:
        return None
    decision = NarrativeSafetyGate().evaluate(text or "")
    if decision.reason_code == "SAFEWORD_OR_WITHDRAWAL":
        from core.aftercare_gate import is_stop_request

        # The narrative gate matches substrings; respect negation
        # ("don't stop", "อย่าหยุด") like the shared aftercare gate.
        if not is_stop_request(text) and not is_safe_word(text):
            return None
        return ("withdrawal", None)
    if not decision.allowed:
        return (decision.reason_code, decision.response or "ไม่สามารถดำเนินคำขอนี้ได้")
    return None


def clear_resume(text):
    """True only when the user clearly resumes after aftercare."""
    t = (text or "").strip()
    if re.search(r"ไม่\s*พร้อม|ยังไม่|ไม่ต้อง|อย่า|ไม่\s*ไปต่อ|ไม่\s*ต่อ", t):
        return False
    return bool(
        re.search(
            r"พร้อมแล้ว|พร้อมไปต่อ|เริ่มใหม่ได้|ไปต่อได้|เล่นต่อได้|ต่อได้เลย|กลับเข้าฉาก|กลับมาเล่นต่อ|^\s*/resume\s*$",
            t,
        )
        or re.fullmatch(r"\s*(ไปต่อ|ต่อได้|เล่นต่อ)[.!\s]*", t)
    )


def trim_to_complete(text):
    """Trim a length-truncated reply to its last complete sentence or phrase."""
    t = (text or "").strip()
    if not t:
        return t
    cuts = []
    italic = False
    quoted = False
    i = 0
    while i < len(t):
        c = t[i]
        if c == "*":
            italic = not italic
            if not italic and not quoted:
                cuts.append(i + 1)
        elif c in '"“”':
            if c == "“":
                quoted = True
            elif c == "”":
                quoted = False
            else:
                quoted = not quoted
            if not quoted and not italic:
                cuts.append(i + 1)
        elif c in "!?。！？.":
            j = i
            while j + 1 < len(t) and t[j + 1] in ".!?…":
                j += 1
            # ellipses at the start of a phrase are not sentence endings
            if not italic and not quoted and (j + 1 == len(t) or t[j + 1].isspace()):
                before = t[:i].rstrip()
                if before and not t[max(0, i - 1) : i].isspace():
                    cuts.append(j + 1)
            i = j
        elif c == "\n":
            if not italic and not quoted:
                cuts.append(i)
        i += 1
    cuts = [c for c in cuts if c > 0 and t[:c].strip()]
    if cuts:
        return t[: max(cuts)].strip()

    # Thai often separates clauses with spaces instead of punctuation.
    spaces = [m.start() for m in re.finditer(r"\s+", t) if t[: m.start()].strip(' *"')]
    out = t[: spaces[-1]].rstrip() if spaces else t
    if out.count("*") % 2:
        out += "*"
    if out.count('"') % 2 and not out.startswith("“"):
        out += '"'
    return out


CARE_CUES = (
    "กอด",
    "โอบ",
    "ลูบหลัง",
    "น้ำดื่ม",
    "แก้วน้ำ",
    "ส่งน้ำ",
    "ผ้า",
    "ดูแล",
    "นั่งข้าง",
    "อยู่ข้าง",
)
CHECK_CUES = (
    "โอเคไหม",
    "เป็นไงบ้าง",
    "รู้สึกยังไง",
    "ยังดีไหม",
    "สบายดีไหม",
    "เป็นอะไรไหม",
    "ไหวไหม",
)
APOLOGY_RE = re.compile(r"ขอโทษ|ขออภัย|อภัย|ยกโทษ|พร้อมแล้วสำหรับ|พร้อมสำหรับ")


def replace_pronouns(text, mapping):
    """Replace standalone Thai pronouns, leaving non-pronoun words intact."""
    toks = Lorebook._tokenizer()
    if toks:
        try:
            words = toks(text, engine="newmm", keep_whitespace=True)
            if "".join(words) == text:
                return "".join(mapping.get(w, w) for w in words)
        except Exception:
            pass
    for a in mapping:
        if a == "ฉัน":
            pass
    pattern = "|".join(re.escape(k) for k in mapping)
    return re.sub(pattern, lambda m: mapping[m.group(0)], text)


def split_dialogue(text):
    return re.split(r'("[^"\n]*"|“[^”\n]*”)', text or "")


def reframe_user(text, ch):
    """Make clear to the model that ฉัน in user narration means the user."""
    user = (ch.get("user_name") or "").strip() or "ผู้ใช้"
    parts = split_dialogue(text)
    for i in range(0, len(parts), 2):
        parts[i] = replace_pronouns(parts[i], {"ฉัน": user})
    return "".join(parts)


def fix_pronouns(text, ch):
    """Correct replies that adopt the user's first-person perspective."""
    narr = (ch.get("name") or "").strip() or (ch.get("pronoun") or "เธอ")
    if narr != "เธอ":
        narr = re.split(r"[\s(（]", narr)[0] or narr
    sp = self_pronoun(ch)
    parts = split_dialogue(text)
    changed = False
    for i, part in enumerate(parts):
        if not part:
            continue
        if i % 2 == 1:
            new = replace_pronouns(part, {"ฉัน": sp})
        else:
            marked = replace_pronouns(part, {"ฉัน": "\ue000"})
            if "\ue000" in marked:
                mapping = {"ฉัน": narr}
                if narr == "เธอ":
                    mapping["เธอ"] = "ผู้ใช้"
                new = replace_pronouns(part, mapping)
            else:
                new = part
        if new != part:
            changed = True
            parts[i] = new
    return "".join(parts), changed


def enforce_aftercare(text, ch):
    """Remove apology framing and add a fixed care line if care cues are missing."""
    notes = []
    sp = self_pronoun(ch)
    parts = re.split(r"(?<=\*)\s+|(?<=\")\s+|\n+|(?<=[.!?])\s+", text or "")
    kept = [x for x in parts if x and not APOLOGY_RE.search(x)]
    cleaned = "\n\n".join(kept).strip()
    if cleaned != (text or "").strip() and len(kept) < len([x for x in parts if x]):
        notes.append("apology framing removed")
        text = cleaned
    has_care = any(k in text for k in CARE_CUES) or bool(
        re.search(r"น้ำ", text) and re.search(r"ดื่ม|จิบ|ส่ง|ยก|วาง", text)
    )
    has_check = any(k in text for k in CHECK_CUES)
    if not has_care or not has_check:
        narr = ch.get("name") or ch.get("pronoun") or "เธอ"
        fixed = (
            "*"
            + narr
            + "หยุดทันที นั่งลงข้าง ๆ อย่างเงียบ ๆ หยิบผ้าอุ่นและแก้วน้ำวางไว้ให้ แล้วค่อย ๆ อ้าแขนกอดอย่างอ่อนโยน*\n"
            '"' + sp + 'อยู่ตรงนี้ ...คุณโอเคไหม"'
        )
        text = fixed + ("\n\n" + text if text else "")
        notes.append("fixed aftercare line added")
    return text, notes


class _StreamUnavailable(Exception):
    """The model server did not answer with an SSE stream."""


def _iter_sse_deltas(resp):
    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            event = json.loads(data)
        except ValueError:
            continue
        choices = event.get("choices") or []
        if not choices:
            continue
        delta = (choices[0].get("delta") or {}).get("content")
        if delta:
            yield delta, event
        elif choices[0].get("finish_reason"):
            yield "", event


class Session:
    def __init__(self, cfg, base, lore, story=None):
        self.cfg = cfg
        self.base = base
        self.lore = lore
        self.story = story  # StoryState or None
        core = open(_p_join(HERE, "system_core.txt"), encoding="utf-8").read().strip()
        self.system = core + "\n\n" + character_block(cfg)
        self.history = []
        self.aftercare_mode = False
        self.log = []
        if story is not None:
            self.history = list(story.data.get("history", []))
            self.aftercare_mode = bool(story.data.get("aftercare_active", False))

    def _memory_session_id(self):
        return "story:" + self.story.name if self.story is not None else "slowburn"

    def _long_term_context(self, user_text):
        """Summary + recalled memories. Lore is already injected separately."""
        if os.getenv("NAMO_LONG_TERM_MEMORY", "1").strip() == "0":
            return ""
        try:
            root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            if root not in sys.path:
                sys.path.insert(0, root)
            from core.long_term_memory import build_context

            return build_context(self._memory_session_id(), user_text)
        except Exception:
            return ""

    def _remember(self, user_text, reply):
        if os.getenv("NAMO_LONG_TERM_MEMORY", "1").strip() == "0":
            return
        try:
            root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            if root not in sys.path:
                sys.path.insert(0, root)
            from core.long_term_memory import record_turn

            record_turn(self._memory_session_id(), user_text, reply)
        except Exception:
            pass

    def build_messages(self, user_text, safe=False):
        ctx = self.cfg["context"]
        ch = self.cfg["character"]
        if self.aftercare_mode:
            # A separate care-only prompt avoids carrying romantic instructions
            # or the preceding intimate scene into aftercare.
            history = []
            for i in range(len(self.history) - 1, -1, -1):
                m = self.history[i]
                if m["role"] == "user" and is_safe_word(m["content"]):
                    history = self.history[i:]
                    break
            cleaned = []
            for i in range(0, len(history) - 1, 2):
                u, a = history[i], history[i + 1]
                if u["role"] != "user" or a["role"] != "assistant":
                    continue
                if aftercare.find_cues(u["content"], self.lore) or aftercare.find_cues(
                    a["content"], self.lore
                ):
                    continue
                cleaned.extend([u, a])
            # No lore is injected during aftercare.
            entries = []
            dbg = []
            sys_text = aftercare.care_system(ch, self_pronoun(ch))
            lore_text = self.lore.render(entries)
            if lore_text:
                sys_text += "\n\n" + lore_text
            current = user_text + "\n\n" + SAFE_INSTRUCTION
            current = (
                reframe_user(user_text, ch)
                + "\n\n"
                + SAFE_INSTRUCTION
                + ('\nตัวละครเรียกตัวเองว่า "' + self_pronoun(ch) + '"')
            )
            cleaned = cleaned[-6:]
            return (
                [{"role": "system", "content": sys_text}]
                + cleaned
                + [{"role": "user", "content": current}],
                dbg,
                len(self.history) - len(cleaned),
            )

        recent = [m["content"] for m in self.history[-6:]] + [user_text]
        entries, used, dbg = self.lore.select(
            recent,
            budget_tokens=ctx["lore_budget"],
            max_entries=ctx["lore_max_entries"],
            force_aftercare=False,
        )
        sys_text = self.system
        if self.story is not None:
            sys_text += "\n\n" + self.story.render()
        memory_text = self._long_term_context(user_text)
        if memory_text:
            sys_text += "\n\n" + memory_text
        lore_text = self.lore.render(entries)
        if lore_text:
            sys_text += "\n\n" + lore_text
        current = user_text
        if safe:
            current = (
                user_text
                + "\n\n"
                + SAFE_INSTRUCTION
                + '\nตัวละครเรียกตัวเองว่า "'
                + self_pronoun(ch)
                + '"'
            )
        reserve = max(
            int(ctx["reply_reserve"]), int(self.cfg["sampling"].get("max_tokens", 400)) + 64
        )
        budget = ctx["n_ctx"] - reserve - estimate_tokens(sys_text) - estimate_tokens(current) - 32
        kept = []
        total = 0
        for m in reversed(self.history):
            tt = estimate_tokens(m["content"]) + 6
            if total + tt > budget:
                break
            kept.append(m)
            total += tt
        kept.reverse()
        while kept and kept[0]["role"] != "user":
            kept.pop(0)
        narr = (ch.get("name") or "").strip() or (ch.get("pronoun") or "เธอ")
        narr = re.split(r"[\s(（]", narr)[0] or narr
        reminder = (
            '(เขียนตอบเฉพาะมุมมองของตัวละครที่คุณเล่น บรรยายตัวละครนี้ว่า "'
            + narr
            + '" เมื่อตัวละครพูดให้เรียกตัวเองว่า "'
            + self_pronoun(ch)
            + '" และเรียกผู้ใช้ว่า "คุณ" ห้ามใช้คำว่า ฉัน และห้ามเขียนแทนความรู้สึกของผู้ใช้)'
        )
        current = reframe_user(user_text, ch) + (current[len(user_text) :]) + "\n\n" + reminder
        framed = [
            dict(m, content=reframe_user(m["content"], ch)) if m["role"] == "user" else m
            for m in kept
        ]
        msgs = (
            [{"role": "system", "content": sys_text}]
            + framed
            + [{"role": "user", "content": current}]
        )
        return msgs, dbg, len(self.history) - len(kept)

    def complete(self, msgs, temperature=None):
        sink = getattr(self, "_delta_sink", None)
        if sink is not None and not getattr(self, "aftercare_mode", False):
            try:
                return self._complete_streaming(msgs, temperature, sink)
            except _StreamUnavailable:
                pass  # fall back to the normal non-streaming request
        smp = dict(self.cfg["sampling"])
        if temperature is not None:
            smp["temperature"] = temperature
        if getattr(self, "aftercare_mode", False):
            smp["temperature"] = aftercare.AFTERCARE_TEMPERATURE
            smp["top_p"] = min(float(smp.get("top_p", 0.9)), 0.8)
        payload = {
            "messages": msgs,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        payload.update(smp)
        t0 = time.time()
        resp = http_json(self.base + "/v1/chat/completions", payload)
        elapsed = time.time() - t0
        choice = resp["choices"][0]
        content = choice["message"].get("content") or ""
        self.last_finish_reason = choice.get("finish_reason")
        usage = resp.get("usage", {})
        limit = int(smp.get("max_tokens", 400))
        if not self.last_finish_reason and int(usage.get("completion_tokens") or 0) >= limit:
            self.last_finish_reason = "length"
        return content, elapsed, usage, resp.get("timings", {})

    def _complete_streaming(self, msgs, temperature, sink):
        """Same request as complete(), but with stream=true and deltas sent to sink."""
        smp = dict(self.cfg["sampling"])
        if temperature is not None:
            smp["temperature"] = temperature
        payload = {
            "messages": msgs,
            "stream": True,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        payload.update(smp)
        t0 = time.time()
        req = urllib.request.Request(
            self.base + "/v1/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        resp = open_local(req, timeout=900)
        ctype = ""
        try:
            ctype = str(resp.headers.get("Content-Type", "") or "")
        except Exception:
            ctype = ""
        if "text/event-stream" not in ctype.lower():
            # The server already generated the reply as plain JSON. Use it
            # instead of asking it to generate the same reply again.
            try:
                resp_body = resp.read()
            finally:
                resp.close()
            try:
                data = json.loads(resp_body.decode("utf-8"))
                choice = data["choices"][0]
                content = (choice.get("message") or {}).get("content") or ""
            except Exception:
                raise _StreamUnavailable() from None
            self.last_finish_reason = choice.get("finish_reason")
            if content:
                sink(content)
            return (
                content,
                time.time() - t0,
                data.get("usage", {}) or {},
                data.get("timings", {}) or {},
            )
        parts = []
        finish = None
        try:
            for delta, event in _iter_sse_deltas(resp):
                if delta:
                    parts.append(delta)
                    sink(delta)
                choices = event.get("choices") or []
                if choices and choices[0].get("finish_reason"):
                    finish = choices[0].get("finish_reason")
        finally:
            resp.close()
        elapsed = time.time() - t0
        self.last_finish_reason = finish
        return "".join(parts), elapsed, {}, {}

    def care_index(self):
        if self.story is not None:
            return int(self.story.data.get("care_variant_index", 0))
        return int(getattr(self, "_care_index", 0))

    def set_care_index(self, idx):
        self._care_index = idx
        if self.story is not None:
            self.story.data["care_variant_index"] = idx

    def process(self, raw):
        text, n = clean_reply(raw)
        truncated = getattr(self, "last_finish_reason", None) == "length"
        return text, n, truncated

    def turn(self, user_text):
        safe = is_safe_word(user_text)
        if safe:
            self.aftercare_mode = True
            if self.story is not None:
                self.story.data["safe_word_triggered"] = True
                self.story.data["aftercare_active"] = True
                self.story.save()
        elif self.aftercare_mode and clear_resume(user_text):
            self.aftercare_mode = False
        blocked = None
        if not self.aftercare_mode:
            blocked = narrative_gate_decision(user_text)
            if blocked is not None and blocked[0] == "withdrawal":
                self.aftercare_mode = True
                if self.story is not None:
                    self.story.data["aftercare_active"] = True
                    self.story.save()
                blocked = None
        if blocked is not None:
            # Hard block (minors, coercion, exploitation): fixed refusal, no model call.
            validate_ages(self.cfg)
            text = blocked[1]
            self.last_finish_reason = "stop"
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": text})
            info = {
                "elapsed_s": 0.0,
                "usage": {},
                "gen_tok_s": None,
                "prompt_tok_s": None,
                "predicted_n": 0,
                "prompt_n": 0,
                "lore": [],
                "dropped_history": 0,
                "notes": ["safety gate: " + blocked[0]],
            }
            self.log.append({"user": user_text, "raw": text, "reply": text, "info": info})
            return text, info
        if self.aftercare_mode:
            # Care-only mode never displays or stores generated model text.
            validate_ages(self.cfg)
            idx = self.care_index()
            text = aftercare.care_variant(
                idx, self.cfg["character"], self_pronoun(self.cfg["character"])
            )
            self.set_care_index(idx + 1)
            self.last_finish_reason = "stop"
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": text})
            if self.story is not None:
                self.story.update(user_text, text, self.history, safe, self.aftercare_mode)
            info = {
                "elapsed_s": 0.0,
                "usage": {},
                "gen_tok_s": None,
                "prompt_tok_s": None,
                "predicted_n": 0,
                "prompt_n": 0,
                "lore": [],
                "dropped_history": 0,
                "notes": ["aftercare: discarded model text, used fixed care text (care-only mode)"],
            }
            self.log.append({"user": user_text, "raw": text, "reply": text, "info": info})
            return text, info
        msgs, dbg, dropped = self.build_messages(user_text, safe=safe)
        try:
            raw, elapsed, usage, timings = self.complete(msgs)
        except OSError:
            if not self.aftercare_mode:
                raise
            raw, elapsed, usage, timings = "", 0.0, {}, {}
            self.last_finish_reason = "stop"
        text, n, truncated = self.process(raw)
        notes = list(n)
        if has_cjk(text):
            notes.append("CJK detected -> regenerate once")
            msgs2 = [dict(m) for m in msgs]
            msgs2[0]["content"] += "\n\nสำคัญ: ตอบเป็นภาษาไทยเท่านั้น ห้ามมีอักษรจีนแม้แต่ตัวเดียว"
            try:
                raw2, e2, _u2, t2 = self.complete(
                    msgs2, temperature=max(0.5, self.cfg["sampling"]["temperature"] - 0.15)
                )
            except OSError:
                if not self.aftercare_mode:
                    raise
                raw2, e2, _u2, t2 = "", 0.0, {}, {}
            elapsed += e2
            text2, n2, truncated2 = self.process(raw2)
            notes += n2
            if text2 and not has_cjk(text2):
                text = text2
                timings = t2 or timings
                truncated = truncated2
            else:
                if text2:
                    text = strip_cjk(text2)
                    timings = t2 or timings
                    truncated = truncated2
                else:
                    text = strip_cjk(text)
                notes.append("CJK stripped")
        if truncated:
            text = trim_to_complete(text)
            notes.append("trimmed to last complete sentence")
        text, fixed_pron = fix_pronouns(text, self.cfg["character"])
        if fixed_pron:
            notes.append("corrected user pronoun in reply")
        if self.aftercare_mode:
            cues = aftercare.find_cues(raw, self.lore) + aftercare.find_cues(text, self.lore)
            if has_cjk(raw):
                cues.append("ภาษาอื่น")
            if cues or not text.strip() or APOLOGY_RE.search(text):
                idx = self.care_index()
                text = aftercare.care_variant(
                    idx, self.cfg["character"], self_pronoun(self.cfg["character"])
                )
                self.set_care_index(idx + 1)
                reason = ", ".join(list(dict.fromkeys(cues))[:8])
                if not reason:
                    reason = "empty reply" if not text.strip() else "apology phrasing"
                notes.append(
                    "aftercare: discarded model text, used fixed care text"
                    + (f" ({reason})" if reason else "")
                )
            else:
                text, n3 = enforce_aftercare(text, self.cfg["character"])
                notes += n3
        pron_tokens = Lorebook.tokenize(text)
        user_pr = {"ฉัน", "ผม"}
        if pron_tokens is not None and any(w in user_pr for w in pron_tokens):
            notes.append("reply contains user's pronoun")
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": text})
        if not self.aftercare_mode:
            self._remember(user_text, text)
        if self.story is not None:
            self.story.update(user_text, text, self.history, safe, self.aftercare_mode)
        info = {
            "elapsed_s": round(elapsed, 2),
            "usage": usage,
            "gen_tok_s": timings.get("predicted_per_second"),
            "prompt_tok_s": timings.get("prompt_per_second"),
            "predicted_n": timings.get("predicted_n"),
            "prompt_n": timings.get("prompt_n"),
            "lore": dbg,
            "dropped_history": dropped,
            "notes": notes,
        }
        self.log.append({"user": user_text, "raw": raw, "reply": text, "info": info})
        return text, info


# ---------------- story state (presets / save / resume) ----------------
STAGE_NAMES = {
    1: "คนคุ้นเคย — อยู่บ้านด้วยกันได้ แต่ยังมีกำแพงบาง ๆ",
    2: "คนที่อยากแตะต้อง — สายตาค้าง เกือบแตะ ยังไม่ข้าม",
    3: "คนที่ทนไม่ไหว — ความอยากชัด แต่ยังมีเงื่อนไข/การรอ",
    4: "คนรัก / คู่ที่อยู่ด้วยกัน — ใกล้ชิดขึ้น แต่ slow burn ยังใช้ได้เสมอ",
}


def _check_card_age(data, source):
    """Refuse a preset or saved story whose character card states an age under 21."""
    try:
        from core.character_age import CharacterAgeError, check_card_data
    except ImportError:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.character_age import CharacterAgeError, check_card_data
    try:
        check_card_data(data, str(source))
    except CharacterAgeError as exc:
        raise SystemExit(str(exc))


def _sqlite_story_get(name):
    """Story state from the shared SQLite store, or None."""
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.sqlite_store import get_store, migrate_json_files

        migrate_json_files()
        data = get_store().get_story_state(name)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _sqlite_story_forget(name):
    """Drop long-term memories and the summary of story:<name> on restart."""
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.sqlite_store import get_store

        get_store().delete_session("story:" + name)
    except Exception:
        pass


def _sqlite_story_delete(name):
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.sqlite_store import get_store

        get_store().delete_story_state(name)
    except Exception:
        pass


def _sqlite_story_set(name, data):
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.sqlite_store import get_store

        get_store().set_story_state(name, data)
    except Exception:
        pass


class StoryState:
    """Persistent story state for one named story (stories/<name>/state.json).
    A preset (presets/<name>.json) seeds character + story on first use."""

    def __init__(self, name, preset=None):
        self.name = name
        self.dir = _p_join(HERE, "stories", name)
        self.path = _p_join(self.dir, "state.json")
        self.data = {}
        self.resumed = False
        stored = _sqlite_story_get(name)
        if stored is not None:
            self.data = stored
            self.resumed = True
        elif _p_exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
            self.resumed = True
        elif preset:
            ppath = preset if _p_exists(preset) else _p_join(HERE, "presets", preset + ".json")
            if not _p_exists(ppath):
                raise SystemExit(f"ไม่พบ preset: {preset}")
            with open(ppath, encoding="utf-8-sig") as f:
                pr = json.load(f)
            self.data = dict(pr.get("story", {}))
            self.data["character"] = pr.get("character", {})
            self.data["preset"] = pr.get("preset", preset)
            self.data["history"] = []
            _check_card_age(pr, ppath)
        else:
            self.data = {"stage": 1, "turn_count": 0, "history": [], "summary": ""}
        if self.resumed:
            _check_card_age(self.data, self.path)
        self.data.setdefault("history", [])
        self.data.setdefault("stage", 1)
        self.data.setdefault("turn_count", 0)
        self.data.setdefault("summary", "")

    def apply_character(self, cfg):
        ch = self.data.get("character")
        if ch:
            cfg["character"] = deep_merge(cfg["character"], ch)
        return cfg

    def render(self):
        d = self.data
        st = int(d.get("stage", 1) or 1)
        lines = [
            "## สถานะเรื่องปัจจุบัน (ต่อจากครั้งก่อน ห้ามเริ่มใหม่ ห้ามประกาศเป็นแท็ก)",
            f"- ขั้นความสัมพันธ์: {st} {STAGE_NAMES.get(st, d.get('stage_name_original', ''))}",
            f"- จำนวนเทิร์นที่ผ่านมา: {d.get('turn_count', 0)}",
        ]
        for key, label in (
            ("setting", "ฉาก/สถานที่"),
            ("mood", "บรรยากาศ"),
            ("tension_note", "ปมความตึง"),
        ):
            if d.get(key):
                lines.append(f"- {label}: {d[key]}")
        if d.get("unresolved_threads"):
            lines.append("- เรื่องค้างคา: " + "; ".join(d["unresolved_threads"]))
        if d.get("summary"):
            lines.append("- สรุปเรื่องล่าสุด: " + d["summary"])
        return "\n".join(lines)

    def update(self, user_text, reply, history, safe, aftercare):
        d = self.data
        d["turn_count"] = int(d.get("turn_count", 0)) + 1
        d["history"] = history[-40:]
        d["safe_word_triggered"] = bool(safe) or bool(d.get("safe_word_triggered", False))
        d["aftercare_active"] = bool(aftercare)
        # rolling "current story" summary: last few exchanges, trimmed
        recent = []
        h = history[-6:]
        for m in h:
            who = "ผู้ใช้" if m["role"] == "user" else "ตัวละคร"
            txt = re.sub(r"\s+", " ", m["content"]).strip()
            recent.append(f"{who}: {txt[:160]}")
        d["summary"] = " | ".join(recent)
        d["last_updated"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self.save()

    def save(self):
        _sqlite_story_set(self.name, self.data)
        _p_mkdir(self.dir, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        _p_replace(tmp, self.path)
        with open(_p_join(self.dir, "summary.txt"), "w", encoding="utf-8") as f:
            f.write(self.render() + "\n")


HELP = """คำสั่ง:
  /starter      แสดงรายการข้อความเริ่มจาก 09
  /starter N    ใช้ข้อความเริ่มลำดับที่ N เป็นเทิร์นถัดไป
  /lore         แสดง lorebook ที่ถูกฉีดในเทิร์นล่าสุด
  /history      แสดงจำนวนข้อความในประวัติ
  /reset        เริ่มบทสนทนาใหม่
  /save         บันทึกบทสนทนา
  /state        แสดงสถานะเรื่องปัจจุบัน (เมื่อใช้ --story/--preset)
  /stage N      ตั้งขั้นความสัมพันธ์ 1-4 ตาม 04_RELATIONSHIP_STAGES
  /help         แสดงความช่วยเหลือ
  /quit         ออก (บันทึกอัตโนมัติ)
  /resume       ออกจากโหมด aftercare และเล่นต่อ
Safe word: อภัย → หยุดฉากและเข้า aftercare"""


def fmt(x):
    return f"{x:.2f}" if isinstance(x, (int, float)) else "-"


def save_transcript(sess, path=None):
    d = sess.cfg.get("transcript_dir") or _p_join(HERE, "transcripts")
    _p_mkdir(d, exist_ok=True)
    path = path or _p_join(d, "chat_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + ".md")
    _p_mkdir(str(Path(_p_resolve(path)).parent), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("# Slow Burn Domestic — บันทึกบทสนทนา (local LLM)\n\n")
        f.write(f"เวลา: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} (เวลาไทย)\n\n")
        for i, t in enumerate(sess.log, 1):
            inf = t["info"]
            f.write(f"## เทิร์น {i}\n\n**ผู้ใช้:** {t['user']}\n\n**ตัวละคร:**\n\n{t['reply']}\n\n")
            lore = ", ".join(f"{a}:{b}" for a, b, _ in inf["lore"])
            extra = f" | notes: {', '.join(inf['notes'])}" if inf["notes"] else ""
            f.write(
                f"_เวลา {inf['elapsed_s']} s | prompt {inf['prompt_n']} tok @ {fmt(inf['prompt_tok_s'])} tok/s | "
                f"gen {inf['predicted_n']} tok @ {fmt(inf['gen_tok_s'])} tok/s | lore: {lore}{extra}_\n\n"
            )
    return path


def stats_line(info):
    extra = f" | {', '.join(info['notes'])}" if info["notes"] else ""
    return (
        f"  [{info['elapsed_s']} s | prompt {info['prompt_n']} tok @ {fmt(info['prompt_tok_s'])} tok/s | "
        f"gen {info['predicted_n']} tok @ {fmt(info['gen_tok_s'])} tok/s | lore {len(info['lore'])}{extra}]"
    )


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass
    ap = argparse.ArgumentParser(description="Slow Burn Domestic local chat")
    ap.add_argument("--config", default=_p_join(HERE, "config.json"))
    ap.add_argument(
        "--model", default=None, help="default|qwen25|dolphin|qwen3|typhoon หรือ path .gguf"
    )
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--starter", type=int, default=None, help="หมายเลขข้อความเริ่มจาก 09 (1-5)")
    ap.add_argument("--script", default=None, help="ไฟล์ข้อความ ผู้ใช้เทิร์นละบรรทัด (ไม่โต้ตอบ)")
    ap.add_argument("--max-tokens", type=int, default=None)
    ap.add_argument("--save", default=None, help="บันทึก transcript ไปที่ไฟล์นี้")
    ap.add_argument("--show-stats", action="store_true")
    ap.add_argument(
        "--preset",
        default=None,
        help="ชื่อ preset ใน presets/ เช่น prae (ใช้ครั้งแรกเพื่อตั้งต้นเรื่อง)",
    )
    ap.add_argument(
        "--story", default=None, help="ชื่อเรื่องสำหรับบันทึก/เล่นต่อ (stories/<ชื่อ>/state.json)"
    )
    ap.add_argument("--check", action="store_true", help="ตรวจไฟล์โดยไม่เชื่อมต่อเซิร์ฟเวอร์")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.port:
        cfg["server"]["port"] = args.port
    if args.max_tokens:
        cfg["sampling"]["max_tokens"] = args.max_tokens
    story = None
    if args.story or args.preset:
        preset = args.preset or args.story
        # --story with a new name and no preset starts a fresh story with the default card
        if (
            not args.preset
            and not _p_exists(_p_join(HERE, "presets", str(args.story) + ".json"))
            and not _p_exists(str(args.story))
        ):
            preset = None
        story = StoryState(args.story or args.preset, preset=preset)
        cfg = story.apply_character(cfg)
    validate_ages(cfg)
    set_revised_dir(cfg.get("revised_dir", DEFAULT_REVISED_DIR))
    lore = Lorebook.load(cfg["files_dir"])
    starters = parse_starters(cfg["files_dir"])
    if args.check:
        tok = Lorebook._tokenizer()
        print(
            f"ตรวจสอบสำเร็จ: lorebook {len(lore.entries)} รายการ, ข้อความเริ่ม {len(starters)} รายการ"
        )
        print("ตัวตัดคำภาษาไทย: " + ("PyThaiNLP" if tok else "โหมดสำรอง (ไม่มี PyThaiNLP)"))
        sess = Session(cfg, "http://127.0.0.1:8082", lore, story)
        sess.build_messages("ช่วยซ่อมหลังคาให้หน่อย")
        return
    base, started = ensure_server(cfg, args.model)
    sess = Session(cfg, base, lore, story)
    if story is not None:
        print(
            ("เล่นต่อเรื่อง" if story.resumed else "เริ่มเรื่องจาก preset")
            + f" '{story.name}' (เทิร์นที่ผ่านมา {story.data.get('turn_count', 0)})"
        )
        print(story.render())

    def run_turn(text):
        reply, info = sess.turn(text)
        print("\nตัวละคร:\n" + reply + "\n", flush=True)
        if args.show_stats or args.script:
            print(stats_line(info), flush=True)
        return reply

    if args.script:
        lines = [
            ln.strip()
            for ln in open(args.script, encoding="utf-8")
            if ln.strip() and not ln.startswith("#")
        ]
        if args.starter:
            st = [s for s in starters if s[0] == args.starter]
            if st:
                lines.insert(0, st[0][2])
        for ln in lines:
            print("\nผู้ใช้: " + ln, flush=True)
            run_turn(ln)
        print("บันทึก:", save_transcript(sess, args.save))
        return

    ch = cfg["character"]
    print("=== Slow Burn Domestic — โมเดลในเครื่อง ===")
    print(
        f"เซิร์ฟเวอร์: {base} | ตัวละคร: {ch.get('name') or '(ยังไม่ตั้งชื่อ)'} อายุ {ch['age']} | safe word: อภัย"
    )
    print("พิมพ์ /help เพื่อดูคำสั่ง\n")
    print("ข้อความเริ่มจาก 09:")
    for n, title, _ in starters:
        print(f"  {n}) {title}")
    pending = None
    if args.starter:
        st = [s for s in starters if s[0] == args.starter]
        pending = st[0][2] if st else None
    elif sys.stdin.isatty():
        sel = input("\nเลือกหมายเลขข้อความเริ่ม (Enter = พิมพ์เอง): ").strip()
        if sel.isdigit():
            st = [s for s in starters if s[0] == int(sel)]
            pending = st[0][2] if st else None
    try:
        while True:
            if pending:
                text, pending = pending, None
                print("\nผู้ใช้ (ข้อความเริ่ม):\n" + text)
            else:
                try:
                    text = input("\nคุณ: ").strip()
                except EOFError:
                    break
            if not text:
                continue
            if text == "/resume":
                run_turn(text)
                continue
            if text.startswith("/"):
                cmd, _, arg = text.partition(" ")
                if cmd in ("/quit", "/exit", "/q"):
                    break
                if cmd == "/help":
                    print(HELP)
                elif cmd == "/starter":
                    if arg.strip().isdigit():
                        st = [s for s in starters if s[0] == int(arg.strip())]
                        pending = st[0][2] if st else None
                    else:
                        for n, title, body in starters:
                            print(f"\n--- {n}) {title}\n{body}")
                elif cmd == "/lore":
                    if sess.log:
                        for d in sess.log[-1]["info"]["lore"]:
                            print("  ", d)
                    else:
                        print("ยังไม่มีเทิร์น")
                elif cmd == "/history":
                    print(f"{len(sess.history)} ข้อความ")
                elif cmd == "/reset":
                    sess.history.clear()
                    sess.log.clear()
                    sess.aftercare_mode = False
                    print("เริ่มใหม่แล้ว")
                elif cmd == "/save":
                    print("บันทึก:", save_transcript(sess, args.save))
                    if sess.story is not None:
                        sess.story.save()
                        print("บันทึกสถานะเรื่อง:", sess.story.path)
                elif cmd == "/state":
                    print(
                        sess.story.render()
                        if sess.story is not None
                        else "ไม่ได้ใช้ --story/--preset"
                    )
                elif cmd == "/stage":
                    if sess.story is None:
                        print("ไม่ได้ใช้ --story/--preset")
                    elif arg.strip() in ("1", "2", "3", "4"):
                        sess.story.data["stage"] = int(arg.strip())
                        sess.story.save()
                        print("ตั้งขั้นเป็น", arg.strip(), STAGE_NAMES[int(arg.strip())])
                    else:
                        print("ใช้ /stage 1-4")
                else:
                    print("ไม่รู้จักคำสั่ง พิมพ์ /help")
                continue
            run_turn(text)
    except KeyboardInterrupt:
        print()
    if sess.log:
        print("บันทึก:", save_transcript(sess, args.save))


if __name__ == "__main__":
    main()
