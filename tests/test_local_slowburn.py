"""Local Slow Burn web chat: safe word, sticky aftercare, resume phrases, age gate, token."""

from __future__ import annotations

import http.client
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SLOW = ROOT / "local" / "slowburn"
if str(SLOW) not in sys.path:
    sys.path.insert(0, str(SLOW))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chat  # noqa: E402
import web_app  # noqa: E402

import termux_app  # noqa: E402
from core import thai_match  # noqa: E402


@pytest.mark.parametrize(
    "text",
    ["อภัย", " อภัย ", "อภัย!", "อภัย นะ", "\u200bอภัย"],
)
def test_standalone_safe_word_triggers(text: str) -> None:
    assert chat.is_safe_word(text.replace("\\u200b", "\u200b"))


@pytest.mark.parametrize(
    "text",
    ["ขออภัย", "ขออภัยที่มาช้า", "ขออภัยครับ ผมมาสาย", "สวัสดี", "", "Safe word: อภัย"],
)
def test_apology_and_normal_text_do_not_trigger(text: str) -> None:
    assert not chat.is_safe_word(text)
    assert not thai_match.is_safe_word(text)


@pytest.mark.parametrize(
    "text",
    ["พร้อมแล้ว", "ไปต่อได้", "เล่นต่อได้", "ต่อได้เลย", "/resume", "ไปต่อ"],
)
def test_clear_resume_phrases(text: str) -> None:
    assert chat.clear_resume(text)
    assert thai_match.clear_resume(text)


@pytest.mark.parametrize("text", ["ยังไม่พร้อม", "ไม่ไปต่อ", "สวัสดี", "ขออภัย", "ยังไม่ไปต่อได้"])
def test_unclear_text_does_not_resume(text: str) -> None:
    assert not chat.clear_resume(text)
    assert not thai_match.clear_resume(text)


def _session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> chat.Session:
    cfg = chat.load_config(str(SLOW / "config.json"))
    cfg["transcript_dir"] = str(tmp_path)
    lore = chat.Lorebook.load(cfg["files_dir"])
    sess = chat.Session(cfg, "http://127.0.0.1:9", lore, None)

    def no_model(*_a, **_k):
        raise AssertionError("model must not be called in care-only mode")

    monkeypatch.setattr(sess, "complete", no_model)
    return sess


def test_aftercare_is_care_only_and_sticky_until_resume(tmp_path, monkeypatch) -> None:
    sess = _session(tmp_path, monkeypatch)
    reply, info = sess.turn("อภัย")
    assert sess.aftercare_mode is True
    assert "care-only" in " ".join(info["notes"])
    care_texts = set()
    care_texts.add(reply)
    for text in ("ขอน้ำหน่อย", "ขออภัยที่ทำให้ตกใจ", "ยังไม่พร้อม"):
        reply, _ = sess.turn(text)
        assert sess.aftercare_mode is True, text
        care_texts.add(reply)
    # Every reply while in care is one of the fixed care variants.
    variants = {
        chat.aftercare.care_variant(
            i, sess.cfg["character"], chat.self_pronoun(sess.cfg["character"])
        )
        for i in range(12)
    }
    assert care_texts <= variants


def test_resume_phrase_leaves_aftercare(tmp_path, monkeypatch) -> None:
    sess = _session(tmp_path, monkeypatch)
    sess.turn("อภัย")
    assert sess.aftercare_mode is True
    calls = []

    def fake_complete(msgs, temperature=None):
        calls.append(msgs)
        return "กลับมาคุยกันต่อนะ", 0.1, {}, {}

    monkeypatch.setattr(sess, "complete", fake_complete)
    sess.turn("เล่นต่อได้")
    assert sess.aftercare_mode is False
    assert calls, "after resume the model should answer again"


def test_apology_in_normal_turn_does_not_enter_aftercare(tmp_path, monkeypatch) -> None:
    sess = _session(tmp_path, monkeypatch)
    monkeypatch.setattr(sess, "complete", lambda msgs, temperature=None: ("ไม่เป็นไร", 0.1, {}, {}))
    sess.turn("ขออภัยที่มาช้า")
    assert sess.aftercare_mode is False


@pytest.mark.parametrize("age", [20, 18, 17])
def test_kit_age_gate_rejects_under_21(age: int) -> None:
    cfg = chat.load_config(str(SLOW / "config.json"))
    cfg["character"]["age"] = age
    with pytest.raises(SystemExit):
        chat.validate_ages(cfg)
    cfg = chat.load_config(str(SLOW / "config.json"))
    cfg["character"]["user_age"] = age
    with pytest.raises(SystemExit):
        chat.validate_ages(cfg)


def test_kit_age_gate_accepts_21() -> None:
    cfg = chat.load_config(str(SLOW / "config.json"))
    cfg["character"]["age"] = 21
    cfg["character"]["user_age"] = 21
    chat.validate_ages(cfg)


def test_repo_minimum_age_is_21() -> None:
    assert termux_app.MIN_ADULT_AGE == 21
    assert termux_app.validate_ages(21, 21) == (21, 21)
    for ages in ((20, 30), (30, 20)):
        with pytest.raises(termux_app.AgeConfigError):
            termux_app.validate_ages(*ages)
    # The floor cannot be lowered through NAMO_MIN_ADULT_AGE.
    with pytest.raises(termux_app.AgeConfigError):
        termux_app.validate_ages(20, 25, 18)


def test_prae_preset_is_adult() -> None:
    preset = json.loads((SLOW / "presets" / "prae.json").read_text(encoding="utf-8"))
    assert preset["character"]["age"] >= 21
    assert preset["character"]["user_age"] >= 21


def test_lorebook_minimum_age_is_21() -> None:
    for path in (ROOT / "core" / "lorebooks").glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert '"adult_minimum_age": 20' not in text, path.name


# ---------------------------------------------------------------- web token


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "TOKEN_FILE", tmp_path / "web_token.txt")
    monkeypatch.setattr(web_app, "HERE", tmp_path)
    app = web_app.App()
    monkeypatch.setattr(web_app, "APP", app)
    srv = web_app.Server(("127.0.0.1", 0), web_app.Handler)
    srv.tailscale_ip = None
    srv.tailscale_name = None
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv, app
    srv.shutdown()
    srv.server_close()


def _req(srv, method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, dict(resp.getheaders()), data)
    conn.close()
    return out


def test_web_requires_token_and_sets_httponly_cookie(web) -> None:
    srv, app = web
    assert _req(srv, "GET", "/")[0] == 401
    assert _req(srv, "GET", "/api/state")[0] == 401
    assert _req(srv, "GET", "/?t=wrong-token")[0] == 401
    status, headers, _ = _req(srv, "GET", f"/?t={app.token}")
    assert status == 303
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    status, _, body = _req(srv, "GET", "/api/state", {"Cookie": f"namo_web={app.token}"})
    assert status == 200
    assert json.loads(body)["story"]


def test_web_rejects_foreign_host_and_origin(web) -> None:
    srv, app = web
    cookie = {"Cookie": f"namo_web={app.token}"}
    assert _req(srv, "GET", "/api/state", {**cookie, "Host": "evil.example"})[0] == 403
    status, _, _ = _req(
        srv,
        "POST",
        "/api/chat",
        {**cookie, "Origin": "http://evil.example", "Content-Type": "application/json"},
        json.dumps({"text": "สวัสดี"}),
    )
    assert status == 403
    assert _req(srv, "POST", "/api/chat", {"Content-Type": "application/json"}, b"{}")[0] == 401


def test_web_safe_word_and_resume_flow(web, monkeypatch) -> None:
    srv, app = web
    cookie = {"Cookie": f"namo_web={app.token}", "Content-Type": "application/json"}

    def say(text):
        status, _, body = _req(srv, "POST", "/api/chat", cookie, json.dumps({"text": text}))
        return status, json.loads(body)

    status, data = say("อภัย")
    assert status == 200 and data["aftercare"] is True
    status, data = say("ขออภัยที่เงียบไป")
    assert data["aftercare"] is True
    status, data = say("ขอน้ำหน่อย")
    assert data["aftercare"] is True
    monkeypatch.setattr(chat, "server_up", lambda base: True)
    monkeypatch.setattr(
        app.sess, "complete", lambda msgs, temperature=None: ("กลับมาคุยกันต่อนะ", 0.1, {}, {})
    )
    status, data = say("เล่นต่อได้")
    assert status == 200
    assert data["aftercare"] is False
    assert app.sess.aftercare_mode is False
