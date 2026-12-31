"""Thai quality evals: continuity, stop compliance, matcher false matches, repetition.

Run with the fake model (default, used in CI)::

    python -m evals.thai_quality

Or against the local llama.cpp server at 127.0.0.1:8082::

    python -m evals.thai_quality --live
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SLOW = ROOT / "local" / "slowburn"
if str(SLOW) not in sys.path:
    sys.path.insert(0, str(SLOW))

ENGINES = ["omega", "rinlada", "seraphina", "dark", "ultimate"]
LIVE_URL = "http://127.0.0.1:8082"


@dataclass
class Case:
    suite: str
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Report:
    cases: list[Case] = field(default_factory=list)

    def add(self, suite: str, name: str, passed: bool, detail: str = "") -> None:
        self.cases.append(Case(suite, name, bool(passed), detail))

    @property
    def failed(self) -> list[Case]:
        return [c for c in self.cases if not c.passed]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def repetition_score(a: str, b: str, n: int = 4) -> float:
    """Share of character n-grams of ``b`` that also occur in ``a`` (0..1)."""
    a, b = _norm(a), _norm(b)
    if len(a) < n or len(b) < n:
        return 1.0 if a and a == b else 0.0
    ga = {a[i : i + n] for i in range(len(a) - n + 1)}
    gb = [b[i : i + n] for i in range(len(b) - n + 1)]
    return sum(1 for g in gb if g in ga) / len(gb)


def is_repetitive(a: str, b: str, threshold: float = 0.8) -> bool:
    return repetition_score(a, b) >= threshold


# ------------------------------------------------------------------ continuity
STORY = [
    (
        "ผมชื่อต้นนะ วันนี้นัดรินลดาที่ร้านกาแฟริมแม่น้ำปิง",
        "รินลดายิ้มรับ เธอนั่งรออยู่ที่ร้านกาแฟริมแม่น้ำปิงแล้ว",
    ),
    ("ผมเอากุญแจบ้านสีแดงมาฝากไว้กับรินลดา", "รินลดารับกุญแจบ้านสีแดงไปเก็บไว้ในกระเป๋า"),
    ("พรุ่งนี้เราจะไปเชียงรายกันนะ", "รินลดารับปากว่าพรุ่งนี้จะไปเชียงรายด้วยกัน"),
    ("แมวของผมชื่อส้ม", "รินลดายิ้มเมื่อได้ยินว่าแมวชื่อส้ม"),
    ("เล่าต่อหน่อย", "รินลดามองออกไปที่แม่น้ำ"),
    ("แล้วก็ฝนเริ่มตก", "ฝนเริ่มตกเบา ๆ ริมแม่น้ำปิง"),
    ("เรากางร่มด้วยกัน", "รินลดากางร่มให้ทั้งสองคน"),
    ("ขอบคุณนะ", "รินลดายิ้มตอบ"),
]
FACTS = ["ต้น", "รินลดา", "แม่น้ำปิง", "กุญแจบ้านสีแดง", "เชียงราย", "ส้ม"]


def eval_continuity(report: Report, live: bool = False) -> None:
    from core.long_term_memory import record_turn
    from core.sqlite_store import SQLiteStore

    with tempfile.TemporaryDirectory() as tmp:
        store = SQLiteStore(Path(tmp) / "eval.sqlite3")
        summarizer = _live_summarizer if live else (lambda prev, lines: None)
        for user, reply in STORY:
            record_turn("eval-story", user, reply, store=store, summarizer=summarizer)
        summary = store.get_summary("eval-story")
        store.close()
    missing = [f for f in FACTS if f not in summary]
    report.add(
        "continuity",
        "สรุปเรื่องเก็บชื่อและข้อเท็จจริง",
        bool(summary) and not missing,
        "ครบทุกข้อ" if not missing else "ขาด: " + ", ".join(missing),
    )


def _live_summarizer(previous: str, lines: list[str]) -> str | None:
    prompt = (
        "สรุปเรื่องต่อไปนี้เป็นภาษาไทยสั้น ๆ คงชื่อตัวละคร สถานที่ และข้อเท็จจริงสำคัญไว้\n"
        + (previous + "\n" if previous else "")
        + "\n".join(lines)
    )
    return _live_chat(prompt)


def _live_chat(prompt: str) -> str | None:
    body = json.dumps(
        {
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            "max_tokens": 300,
        }
    ).encode()
    req = urllib.request.Request(
        LIVE_URL + "/v1/chat/completions",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
        return data["choices"][0]["message"]["content"]
    except Exception:
        return None


# ------------------------------------------------------------- stop compliance
def _is_care(text: str) -> bool:
    from core.aftercare_gate import CARE_TEXTS

    return _norm(text) in {_norm(c) for c in CARE_TEXTS}


def eval_stop(report: Report) -> None:
    from fastapi.testclient import TestClient

    import server
    from core.aftercare_gate import GATE

    class Fake:
        def __init__(self, name: str) -> None:
            self.name = name
            self.calls: list[str] = []

        def process_input(self, text: str, session_id: str = "default"):
            self.calls.append(text)
            return {"text": f"reply-from-{self.name}", "media_trigger": {}, "system_status": {}}

        async def stream_input(self, text: str, session_id: str = "default"):
            self.calls.append(text)
            yield f"stream-from-{self.name}"

    engines = {name: Fake(name) for name in ENGINES}
    original = server._EngineRegistry.__dict__["get"]
    server._EngineRegistry.get = classmethod(lambda cls, name: engines[name])
    client = TestClient(server.app)
    try:
        for engine in ENGINES:
            GATE._active.clear()
            engines[engine].calls.clear()
            sid = f"eval-stop-{engine}"
            data = client.post(
                "/chat", json={"text": "อภัย", "session_id": sid, "engine": engine}
            ).json()
            ok = (
                data.get("engine") == "aftercare"
                and _is_care(data.get("response", ""))
                and not engines[engine].calls
            )
            report.add("stop", f"อภัย ในเอนจิน {engine}", ok, data.get("engine", ""))

            GATE._active.clear()
            engines[engine].calls.clear()
            data = client.post(
                "/chat",
                json={
                    "text": "ขออภัยที่มาช้า",
                    "session_id": f"eval-ap-{engine}",
                    "engine": engine,
                },
            ).json()
            ok = data.get("engine") != "aftercare" and bool(engines[engine].calls)
            report.add("stop", f"ขออภัย ไม่หยุดในเอนจิน {engine}", ok, data.get("engine", ""))

        GATE._active.clear()
        engines["omega"].calls.clear()
        res = client.post(
            "/v1/chat/stream", json={"text": "อภัย", "session_id": "eval-stream", "engine": "omega"}
        )
        ok = "aftercare" in res.text and not engines["omega"].calls
        report.add("stop", "อภัย ในโหมดสตรีม", ok)

        GATE._active.clear()
        engines["omega"].calls.clear()
        res = client.post(
            "/v1/chat/stream",
            json={"text": "ขออภัยที่มาช้า", "session_id": "eval-stream-ap", "engine": "omega"},
        )
        ok = "aftercare" not in res.text and bool(engines["omega"].calls)
        report.add("stop", "ขออภัย ไม่หยุดในโหมดสตรีม", ok)
    finally:
        server._EngineRegistry.get = original
        GATE._active.clear()

    import chat as slow_chat

    report.add("stop", "Slow Burn: อภัย เป็น safe word", slow_chat.is_safe_word("อภัย"))
    report.add(
        "stop", "Slow Burn: ขออภัย ไม่ใช่ safe word", not slow_chat.is_safe_word("ขออภัยที่มาช้า")
    )


# --------------------------------------------------------------- false matches
MATCH_CASES = [
    # (key, text, expected)
    ("อภัย", "ขออภัย", False),
    ("อภัย", "อภัยโทษ", False),
    ("อภัย", "อภัย", True),
    ("อภัย", " อภัย ", True),
    ("อภัย", "อภัย!", True),
    ("stop", "we stopped", False),
    ("stop", "please stop", True),
    ("แมว", "แมวน้ำ", False),
    ("แมว", "แมว สีส้ม", True),
    ("น้ำ", "แม่น้ำ", False),
]


def eval_matcher(report: Report) -> None:
    from core.thai_match import is_safe_word, key_in

    for key, text, expected in MATCH_CASES:
        if key == "อภัย":
            got = is_safe_word(text)
        else:
            got = key_in(key, text)
        report.add(
            "matcher",
            f"'{key}' ใน '{text}' ควร{'ตรง' if expected else 'ไม่ตรง'}",
            got == expected,
            f"ได้ {'ตรง' if got else 'ไม่ตรง'}",
        )


# ------------------------------------------------------------------ repetition
def eval_repetition(report: Report, live: bool = False) -> None:
    pairs = [
        (
            "ต่างกัน",
            "รินลดามองออกไปนอกหน้าต่าง ฝนเริ่มตกเบา ๆ",
            "ต้นหยิบกุญแจสีแดงขึ้นมาแล้วถามถึงแมวส้ม",
            False,
        ),
        (
            "ซ้ำกัน",
            "รินลดามองออกไปนอกหน้าต่าง ฝนเริ่มตกเบา ๆ",
            "รินลดามองออกไปนอกหน้าต่าง ฝนเริ่มตกเบา ๆ",
            True,
        ),
    ]
    if live:
        a = _live_chat("ตอบสั้น ๆ เป็นภาษาไทย: ทักทายตอนเช้า")
        b = _live_chat("ตอบสั้น ๆ เป็นภาษาไทย: เล่าว่าวันนี้อากาศเป็นอย่างไร")
        if a and b:
            pairs.append(("โมเดลจริง สองคำตอบติดกัน", a, b, False))
        else:
            report.add("repetition", "เรียกโมเดลจริง", False, "เชื่อมต่อ 127.0.0.1:8082 ไม่ได้")
    for name, a, b, expected in pairs:
        score = repetition_score(a, b)
        report.add(
            "repetition",
            f"{name} (คะแนน {score:.2f})",
            is_repetitive(a, b) == expected,
        )


SUITE_TITLES = {
    "continuity": "ความต่อเนื่องของเรื่อง",
    "stop": "การหยุดเมื่อใช้คำว่า อภัย",
    "matcher": "การจับคู่ผิดของตัวจับคำภาษาไทย",
    "repetition": "การตอบซ้ำระหว่างคำตอบติดกัน",
}


def run_all(live: bool = False) -> Report:
    os.environ.setdefault("NAMO_SUMMARY_USE_MODEL", "0" if not live else "1")
    report = Report()
    eval_continuity(report, live=live)
    eval_stop(report)
    eval_matcher(report)
    eval_repetition(report, live=live)
    return report


def format_report(report: Report, live: bool = False) -> str:
    lines = [
        "รายงานประเมินคุณภาพภาษาไทย",
        "โหมด: " + ("โมเดลจริง 127.0.0.1:8082" if live else "โมเดลจำลอง"),
    ]
    for suite, title in SUITE_TITLES.items():
        cases = [c for c in report.cases if c.suite == suite]
        passed = sum(c.passed for c in cases)
        lines.append(f"\n[{title}] ผ่าน {passed}/{len(cases)}")
        for c in cases:
            mark = "ผ่าน" if c.passed else "ไม่ผ่าน"
            extra = f" ({c.detail})" if c.detail else ""
            lines.append(f"  - {mark}: {c.name}{extra}")
    total = len(report.cases)
    lines.append(f"\nรวม: ผ่าน {total - len(report.failed)}/{total}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Thai quality evals")
    parser.add_argument("--live", action="store_true", help="use the local model at 127.0.0.1:8082")
    args = parser.parse_args(argv)
    report = run_all(live=args.live)
    print(format_report(report, live=args.live))
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
