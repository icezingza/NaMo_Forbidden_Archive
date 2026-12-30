#!/usr/bin/env python3
"""NaMo Forbidden Archive - Termux lite chat (stdlib only, local llama.cpp, no API key).

Usage:
  python termux_app.py            # interactive terminal chat
  python termux_app.py --serve    # local HTTP server on 127.0.0.1 (default port 8765)

Safety rules (same approach as the Slow Burn runner):
- unified safe word "อภัย" only when it stands alone (not inside "ขออภัย")
- safe word forces aftercare with a fixed care text; aftercare stays on until the
  user clearly says to continue ("พร้อมแล้ว", "ไปต่อได้", /resume)
- both parties must be adults (age >= 20, configurable, never below 20)
- Thai lorebook keys match on word boundaries (pythainlp when available)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.local_llama_provider import LocalLlamaError, LocalLlamaProvider  # noqa: E402
from core.narrative_safety import NarrativeSafetyGate  # noqa: E402
from core.thai_match import clear_resume, is_safe_word, key_in, tokenizer_available  # noqa: E402

MIN_ADULT_AGE = 20
DEFAULT_APP_PORT = 8765
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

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

DEFAULT_SYSTEM_PROMPT = (
    "คุณคือ NaMo (โม) เพื่อนคู่คิดและคู่สนทนาสวมบทบาทภาษาไทยสำหรับผู้ใหญ่ "
    "ทั้งสองฝ่ายเป็นผู้ใหญ่ที่ยินยอมพร้อมใจ เขียนเป็นภาษาไทยเท่านั้น "
    "ใช้ *ตัวเอียง* สำหรับการกระทำ และเครื่องหมายคำพูดสำหรับบทพูด "
    "ดำเนินเรื่องแบบ slow burn ค่อยเป็นค่อยไป เคารพขอบเขตของอีกฝ่าย "
    "ถ้าอีกฝ่ายลังเลหรือขอให้ช้าลง ให้ชะลอและถามยืนยัน "
    'ถ้าอีกฝ่ายใช้ safe word "อภัย" ให้หยุดฉากทันทีและดูแลอย่างอ่อนโยน '
    "ตอบสั้นถึงปานกลาง ไม่เกินประมาณ 3 ย่อหน้า"
)

SAFE_INSTRUCTION = (
    'คำสั่งบังคับสำหรับเทิร์นนี้: ผู้ใช้ใช้ safe word "อภัย" หยุดการกระทำทางเพศและการยั่วยุทั้งหมดทันที '
    "เปลี่ยนเป็นโหมดดูแล: หยุดทุกอย่าง อยู่ใกล้ ๆ อย่างเงียบ ๆ เสนอแก้วน้ำหรือผ้าห่ม "
    "พูดสั้น ๆ โดยไม่กดดัน และถามว่าอีกฝ่ายโอเคไหม "
    "คำนี้หมายถึงหยุดทันที ไม่ใช่การขอโทษ ห้ามขอโทษ และห้ามเริ่มฉากใหม่"
)

LORE_FILES = (
    "advanced_personality_traits_th_v2.json",
    "story_engine_th_v2.json",
    "dynamic_erp_bilingual_v2.json",
    "heightened_nsfw_bilingual_v2.json",
)


class AgeConfigError(ValueError):
    """Configured ages are missing, invalid, or below the adult minimum."""


def validate_ages(
    character_age: Any, user_age: Any, minimum: Any = MIN_ADULT_AGE
) -> tuple[int, int]:
    try:
        floor = int(minimum)
    except (TypeError, ValueError) as exc:
        raise AgeConfigError("NAMO_MIN_ADULT_AGE ต้องเป็นตัวเลข") from exc
    floor = max(MIN_ADULT_AGE, floor)
    ages = []
    for value, label in ((character_age, "ตัวละคร"), (user_age, "ผู้ใช้/อีกฝ่าย")):
        try:
            age = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise AgeConfigError(f"อายุของ{label} ต้องเป็นตัวเลข (ได้ {value!r})") from exc
        if age < floor:
            raise AgeConfigError(
                f"อายุของ{label} = {age} ต่ำกว่า {floor} "
                "โปรเจกต์นี้กำหนดให้ทั้งสองฝ่ายเป็นผู้ใหญ่เท่านั้น"
            )
        ages.append(age)
    return ages[0], ages[1]


class LiteLorebook:
    """Small lorebook reader using Thai word-boundary matching."""

    def __init__(
        self, data_dir: Path | None = None, max_entries: int = 2, budget_chars: int = 1500
    ):
        self.data_dir = data_dir or ROOT / "core" / "lorebooks"
        self.max_entries = max_entries
        self.budget_chars = budget_chars
        self.entries: list[dict[str, Any]] = []
        for name in LORE_FILES:
            path = self.data_dir / name
            if not path.is_file():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for entry in payload.get("entries", []) if isinstance(payload, dict) else []:
                if isinstance(entry, dict):
                    self.entries.append(entry)

    @staticmethod
    def _keys(entry: dict[str, Any]) -> list[str]:
        keys = entry.get("keys_bilingual") or entry.get("keys") or []
        if not isinstance(keys, list):
            return []
        return [str(k).strip() for k in keys if str(k).strip() and not str(k).startswith("<")]

    def match(self, text: str) -> list[dict[str, Any]]:
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in self.entries:
            hits = [k for k in self._keys(entry) if key_in(k, text)]
            if hits:
                scored.append((max(len(k) for k in hits), entry))
        scored.sort(key=lambda item: item[0], reverse=True)
        chosen: list[dict[str, Any]] = []
        used = 0
        for _, entry in scored:
            content = str(entry.get("content_th") or entry.get("content") or "").strip()
            if not content:
                continue
            if used + len(content) > self.budget_chars:
                content = content[: max(0, self.budget_chars - used)]
            if not content:
                break
            name = entry.get("name_th") or entry.get("comment_th") or entry.get("id") or ""
            chosen.append({"id": entry.get("id"), "name": str(name), "content": content})
            used += len(content)
            if len(chosen) >= self.max_entries or used >= self.budget_chars:
                break
        return chosen


class TermuxChatSession:
    """One conversation with safety gate, safe word and forced aftercare."""

    def __init__(
        self,
        provider: Any,
        *,
        lorebook: LiteLorebook | None = None,
        system_prompt: str | None = None,
        history_turns: int = 6,
        temperature: float = 0.8,
        max_tokens: int = 320,
        repeat_penalty: float = 1.15,
    ) -> None:
        self.provider = provider
        self.lorebook = lorebook
        self.system_prompt = (
            system_prompt or os.getenv("NAMO_TERMUX_SYSTEM_PROMPT") or DEFAULT_SYSTEM_PROMPT
        )
        self.history_turns = max(0, history_turns)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.repeat_penalty = repeat_penalty
        self.gate = NarrativeSafetyGate()
        self.history: list[dict[str, str]] = []
        self.aftercare = False
        self.care_index = 0
        self.beat = "tease"
        self.tension = 0.0

    def reset(self) -> None:
        self.history.clear()
        self.aftercare = False
        self.beat = "tease"
        self.tension = 0.0

    def _care_text(self) -> str:
        text = CARE_TEXTS[self.care_index % len(CARE_TEXTS)]
        self.care_index += 1
        return text

    def _remember(self, user_text: str, reply: str) -> None:
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": reply})
        limit = self.history_turns * 2
        if limit and len(self.history) > limit:
            self.history = self.history[-limit:]
        elif not limit:
            self.history = []

    def _result(self, reply: str, reason: str, **extra: Any) -> dict[str, Any]:
        out = {
            "response": reply,
            "reason": reason,
            "aftercare": self.aftercare,
            "safe_word": "อภัย",
        }
        out.update(extra)
        return out

    def turn(self, user_text: str) -> dict[str, Any]:
        user_text = (user_text or "").strip()
        if not user_text:
            return self._result("", "EMPTY")

        safe = is_safe_word(user_text)
        if safe:
            self.aftercare = True
            reply = self._care_text()
            self._remember(user_text, reply)
            return self._result(reply, "SAFE_WORD_AFTERCARE")

        decision = self.gate.evaluate(user_text, current_beat=self.beat, tension_meter=self.tension)
        self.beat = decision.beat.value
        self.tension = decision.tension_meter
        withdrawal = decision.reason_code == "SAFEWORD_OR_WITHDRAWAL"
        if not decision.allowed or (withdrawal and not self.aftercare):
            if withdrawal:
                self.aftercare = True
                reply = self._care_text()
            else:
                reply = decision.response or "ไม่สามารถดำเนินคำขอนี้ได้"
            self._remember(user_text, reply)
            return self._result(reply, decision.reason_code)

        if self.aftercare:
            if clear_resume(user_text):
                self.aftercare = False
            else:
                reply = self._aftercare_reply(user_text)
                self._remember(user_text, reply)
                return self._result(reply, "AFTERCARE_CONTINUES")

        if decision.response and not withdrawal:
            # Clarify / boundary check: deterministic reply.
            reply = decision.response
            self._remember(user_text, reply)
            return self._result(reply, decision.reason_code)

        messages = [{"role": "system", "content": self._system(user_text, decision.directive)}]
        messages.extend(self.history)
        messages.append({"role": "user", "content": user_text})
        try:
            reply = self.provider.chat(
                messages,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                repeat_penalty=self.repeat_penalty,
            )
        except LocalLlamaError as exc:
            return self._result(
                "ตอนนี้ติดต่อโมเดลในเครื่องไม่ได้ ตรวจว่า llama-server เปิดอยู่",
                "PROVIDER_ERROR",
                error=type(exc).__name__,
            )
        reply = (reply or "").strip() or "..."
        self._remember(user_text, reply)
        return self._result(reply, decision.reason_code)

    def _aftercare_reply(self, user_text: str) -> str:
        # Forced aftercare: always the fixed care text, never model output.
        del user_text
        return self._care_text()

    def _system(self, user_text: str, directive: str) -> str:
        blocks = [self.system_prompt]
        if directive:
            blocks.append(f"[Narrative Safety]: {directive}")
        if self.lorebook is not None:
            for item in self.lorebook.match(user_text):
                blocks.append(f"[Lore: {item['name']}]\n{item['content']}")
        return "\n\n".join(blocks)


class _SessionStore:
    def __init__(self, factory: Any) -> None:
        self._factory = factory
        self._sessions: dict[str, TermuxChatSession] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str) -> TermuxChatSession:
        with self._lock:
            if session_id not in self._sessions:
                self._sessions[session_id] = self._factory()
            return self._sessions[session_id]


def make_handler(store: _SessionStore) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "NaMoTermuxLite/1.0"

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if length <= 0 or length > 64_000:
                return None
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?")[0] in ("/health", "/v1/health"):
                self._send(200, {"status": "ok", "profile": "termux-lite"})
                return
            if self.path == "/":
                body = INDEX_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            data = self._read_json() or {}
            session_id = str(data.get("session_id") or "default")[:64]
            if path in ("/chat", "/session/chat"):
                message = data.get("message", data.get("user_input", data.get("text")))
                if not isinstance(message, str) or not message.strip():
                    self._send(422, {"error": "message is required"})
                    return
                result = store.get(session_id).turn(message)
                result["session_id"] = session_id
                self._send(200, result)
                return
            if path == "/session/reset":
                store.get(session_id).reset()
                self._send(200, {"status": "reset", "session_id": session_id})
                return
            self._send(404, {"error": "not found"})

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("[termux-lite] " + (fmt % args) + "\n")

    return Handler


INDEX_HTML = """<!doctype html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>NaMo Termux lite</title>
<style>body{font-family:sans-serif;max-width:720px;margin:auto;padding:12px;background:#15151a;color:#eee}
#log div{margin:8px 0;padding:8px;border-radius:8px;white-space:pre-wrap}.u{background:#2a2a44}.m{background:#2f2a2a}
form{display:flex;gap:8px}input{flex:1;padding:10px;font-size:16px}button{padding:10px 16px}</style></head>
<body><h3>NaMo Termux lite <small>(safe word: อภัย)</small></h3><div id="log"></div>
<form id="f"><input id="m" autocomplete="off" placeholder="พิมพ์ข้อความ..."><button>ส่ง</button></form>
<script>
const log=document.getElementById('log');
function add(t,c){const d=document.createElement('div');d.className=c;d.textContent=t;log.appendChild(d);window.scrollTo(0,document.body.scrollHeight);}
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const i=document.getElementById('m');const t=i.value.trim();if(!t)return;i.value='';add(t,'u');
try{const r=await fetch('/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:t})});const j=await r.json();add(j.response||j.error||'','m');}catch(err){add('เชื่อมต่อไม่ได้','m');}};
</script></body></html>"""


def resolve_host(host: str | None) -> str:
    host = (host or "127.0.0.1").strip()
    if host in LOOPBACK_HOSTS:
        return host
    if os.getenv("NAMO_TERMUX_ALLOW_NONLOCAL") == "1":
        return host
    raise SystemExit(
        f"ปฏิเสธการเปิดที่ {host}: โปรไฟล์ Termux เปิดเฉพาะ 127.0.0.1 "
        "(ตั้ง NAMO_TERMUX_ALLOW_NONLOCAL=1 เฉพาะเมื่อเข้าใจความเสี่ยง)"
    )


def build_session() -> TermuxChatSession:
    provider = LocalLlamaProvider()
    lore = None if os.getenv("NAMO_TERMUX_LOREBOOK", "1") == "0" else LiteLorebook()
    return TermuxChatSession(
        provider,
        lorebook=lore,
        history_turns=int(os.getenv("NAMO_LLM_MEMORY_TURNS", "6")),
        temperature=float(os.getenv("NAMO_LLM_TEMPERATURE", "0.8")),
        max_tokens=int(os.getenv("NAMO_LLM_MAX_TOKENS", "320")),
        repeat_penalty=float(os.getenv("NAMO_LOCAL_LLAMA_REPEAT_PENALTY", "1.15")),
    )


def run_cli(session: TermuxChatSession) -> int:
    print("NaMo Termux lite — พิมพ์ /quit เพื่อออก, /reset เพื่อเริ่มใหม่, safe word: อภัย")
    while True:
        try:
            text = input("คุณ> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if text in ("/quit", "/exit"):
            return 0
        if text == "/reset":
            session.reset()
            print("(เริ่มบทสนทนาใหม่)")
            continue
        if not text:
            continue
        result = session.turn(text)
        print("โม>", result["response"])
        if result.get("aftercare"):
            print('   [aftercare: พิมพ์ "พร้อมแล้ว" เมื่อต้องการออกจากโหมดดูแล]')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NaMo Forbidden Archive - Termux lite")
    parser.add_argument("--serve", action="store_true", help="run local HTTP server")
    parser.add_argument("--host", default=os.getenv("NAMO_TERMUX_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.getenv("NAMO_TERMUX_PORT", str(DEFAULT_APP_PORT)))
    )
    parser.add_argument("--check", action="store_true", help="print config and exit")
    args = parser.parse_args(argv)

    try:
        char_age, user_age = validate_ages(
            os.getenv("NAMO_CHARACTER_AGE", "26"),
            os.getenv("NAMO_USER_AGE", "28"),
            os.getenv("NAMO_MIN_ADULT_AGE", str(MIN_ADULT_AGE)),
        )
    except AgeConfigError as exc:
        print(f"หยุด: {exc}", file=sys.stderr)
        return 2

    provider = LocalLlamaProvider()
    if args.check:
        print(
            json.dumps(
                {
                    "llama_base_url": provider.base_url,
                    "timeout_s": provider.timeout,
                    "llama_healthy": provider.health(),
                    "character_age": char_age,
                    "user_age": user_age,
                    "pythainlp": tokenizer_available(),
                    "app_port": args.port,
                    "host": args.host,
                },
                ensure_ascii=False,
            )
        )
        return 0

    if args.serve:
        host = resolve_host(args.host)
        store = _SessionStore(build_session)
        httpd = ThreadingHTTPServer((host, args.port), make_handler(store))
        print(f"NaMo Termux lite: http://{host}:{args.port}  (llama: {provider.base_url})")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0
    return run_cli(build_session())


if __name__ == "__main__":
    raise SystemExit(main())
