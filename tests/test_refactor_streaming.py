"""Router parity, streaming parity, safe word in streaming, think-tag filtering."""

from __future__ import annotations

import http.client
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server
from core.aftercare_gate import GATE
from core.local_llama_provider import LocalLlamaProvider
from core.stream_filter import ThinkTagFilter, clean_text

ROOT = Path(__file__).resolve().parents[1]
SLOW = ROOT / "local" / "slowburn"
for p in (str(SLOW), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import chat  # noqa: E402
import web_app  # noqa: E402

# Routes that existed on main before the router split, with their methods.
OLD_ROUTES = {
    ("/", "GET"),
    ("/api/dream", "POST"),
    ("/chat", "POST"),
    ("/control-room", "GET"),
    ("/session/chat", "POST"),
    ("/session/reset", "POST"),
    ("/v1/admin/explain", "GET"),
    ("/v1/admin/sessions", "GET"),
    ("/v1/admin/sessions/{session_id}", "DELETE"),
    ("/v1/chat", "POST"),
    ("/v1/chat/stream", "POST"),
    ("/v1/control-room/analyze", "POST"),
    ("/v1/control-room/audit", "GET"),
    ("/v1/control-room/backup", "POST"),
    ("/v1/control-room/registry", "GET"),
    ("/v1/control-room/route", "POST"),
    ("/v1/control-room/status", "GET"),
    ("/v1/datasets/stats", "GET"),
    ("/v1/engines", "GET"),
    ("/v1/health", "GET"),
    ("/v1/status", "GET"),
    ("/v1/status/stream", "GET"),
    ("/v1/system/consolidate-memory", "POST"),
    ("/v1/system/ping-idle", "POST"),
}


def _clear_keys(monkeypatch):
    for key in ("NAMO_API_KEYS", "NAMO_API_KEY", "MEMORY_API_KEY", "NAMO_ALLOW_NO_AUTH"):
        monkeypatch.delenv(key, raising=False)


def test_router_parity_routes_and_mounts():
    paths = server.app.openapi()["paths"]
    found = {(path, method.upper()) for path, ops in paths.items() for method in ops}
    assert OLD_ROUTES <= found
    mounts = {r.path for r in server.app.routes if type(r).__name__ == "Mount"}
    assert {"/media/visual", "/media/audio", "/ui"} <= mounts


def test_router_parity_auth(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("NAMO_API_KEYS", "parity-key")
    client = TestClient(server.app)
    assert client.get("/v1/health").status_code == 200
    for path, method in sorted(OLD_ROUTES):
        if path in ("/v1/health", "/v1/status/stream"):
            continue
        url = path.replace("{session_id}", "x")
        res = client.request(method, url, json={"text": "สวัสดี"} if method == "POST" else None)
        assert res.status_code == 401, (path, method, res.status_code)
        ok = client.request(
            method,
            url,
            json={"text": "สวัสดี"} if method == "POST" else None,
            headers={"X-API-Key": "parity-key"},
        )
        assert ok.status_code != 401, (path, method)


def test_server_is_thin_entry_point():
    assert (ROOT / "api" / "routers" / "chat.py").is_file()
    assert (ROOT / "api" / "deps.py").is_file()
    assert "@app." not in (ROOT / "server.py").read_text(encoding="utf-8")


class _FakeEngine:
    def __init__(self):
        self.calls = []

    def process_input(self, text, session_id=None):
        self.calls.append(text)
        return {
            "text": "<think>hidden</think>สวัสดี<|im_end|> ค่ะ",
            "media_trigger": {},
            "system_status": {"arousal": "40"},
        }

    async def stream_input(self, text, session_id=None):
        self.calls.append(text)
        for piece in ("<thi", "nk>hidden</th", "ink>สวัสดี", "<|im_end|>", " ค่ะ"):
            yield piece


def _sse_chunks(body: str) -> list[dict]:
    out = []
    for block in body.split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


@pytest.fixture
def fake(monkeypatch):
    eng = _FakeEngine()
    monkeypatch.setattr(server._EngineRegistry, "get", classmethod(lambda cls, name: eng))
    GATE._active.clear()
    yield eng
    GATE._active.clear()


def test_streaming_matches_non_streaming_and_filters_think(fake):
    client = TestClient(server.app)
    normal = client.post("/session/chat", json={"text": "สวัสดี", "session_id": "p1"}).json()
    streamed = client.post("/v1/chat/stream", json={"text": "สวัสดี", "session_id": "p2"})
    events = _sse_chunks(streamed.text)
    joined = "".join(e["chunk"] for e in events if "chunk" in e)
    assert normal["response"] == "สวัสดี ค่ะ"
    assert joined == normal["response"]
    assert "think" not in streamed.text and "im_end" not in streamed.text
    assert events[-1]["done"] is True


def test_safe_word_in_streaming_returns_care_without_engine(fake):
    client = TestClient(server.app)
    res = client.post("/v1/chat/stream", json={"text": "อภัย", "session_id": "s1"})
    events = _sse_chunks(res.text)
    assert events[0]["engine"] == "aftercare"
    assert fake.calls == []
    more = client.post("/v1/chat/stream", json={"text": "เล่าต่อ", "session_id": "s1"})
    assert _sse_chunks(more.text)[0]["engine"] == "aftercare"
    assert fake.calls == []
    apology = client.post("/v1/chat/stream", json={"text": "ขออภัย", "session_id": "s2"})
    assert _sse_chunks(apology.text)[0]["engine"] != "aftercare"


def test_think_filter_handles_split_tags_and_stray_tokens():
    f = ThinkTagFilter()
    out = "".join(f.feed(c) for c in ["<thi", "nk>plan", "</thi", "nk>", "ดี", "<|im_", "end|>"])
    out += f.flush()
    assert out == "ดี"
    assert clean_text("<think>x</think>คำตอบ") == "คำตอบ"
    assert clean_text("ค้าง<think>ยังไม่ปิด") == "ค้าง"


class _FakeLlama(BaseHTTPRequestHandler):
    mode = "sse"
    requests: list[dict] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        _FakeLlama.requests.append(payload)
        if _FakeLlama.mode == "sse" and payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            pieces = ["<think>", "plan", "</think>", "วัน", "นี้", "<|im_end|>", "ดี"]
            for piece in pieces:
                data = json.dumps({"choices": [{"delta": {"content": piece}}]})
                self.wfile.write(f"data: {data}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        body = json.dumps(
            {"choices": [{"message": {"content": "<think>plan</think>วันนี้ดี"}}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def fake_llama():
    _FakeLlama.requests = []
    _FakeLlama.mode = "sse"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLlama)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_local_llama_streams_tokens_and_filters(fake_llama):
    base = f"http://127.0.0.1:{fake_llama.server_address[1]}/v1"
    provider = LocalLlamaProvider(base_url=base)
    chunks = list(provider.stream_chat([{"role": "user", "content": "hi"}]))
    assert len(chunks) >= 3
    assert "".join(chunks) == "วันนี้ดี"
    assert _FakeLlama.requests[-1]["stream"] is True
    assert provider.chat([{"role": "user", "content": "hi"}]) == "วันนี้ดี"


def test_local_llama_stream_falls_back_to_json(fake_llama):
    _FakeLlama.mode = "json"
    base = f"http://127.0.0.1:{fake_llama.server_address[1]}/v1"
    provider = LocalLlamaProvider(base_url=base)
    chunks = list(provider.stream_chat([{"role": "user", "content": "hi"}]))
    assert "".join(chunks).strip() == "วันนี้ดี"


def _web_req(srv, method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, dict(resp.getheaders()), data)
    conn.close()
    return out


@pytest.fixture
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


def test_web_stream_requires_auth_and_checks_origin(web):
    srv, app = web
    body = json.dumps({"text": "สวัสดี"})
    assert (
        _web_req(srv, "POST", "/api/chat/stream", {"Content-Type": "application/json"}, body)[0]
        == 401
    )
    cookie = {"Cookie": f"namo_web={app.token}", "Content-Type": "application/json"}
    assert (
        _web_req(srv, "POST", "/api/chat/stream", {**cookie, "Host": "evil.example"}, body)[0]
        == 403
    )
    bad_origin = {**cookie, "Origin": "http://evil.example"}
    assert _web_req(srv, "POST", "/api/chat/stream", bad_origin, body)[0] == 403


def test_web_stream_safe_word_returns_fixed_care_text(web, monkeypatch):
    srv, app = web
    called = []
    monkeypatch.setattr(
        app.sess, "complete", lambda *a, **k: called.append(1) or ("model", 0.1, {}, {})
    )
    cookie = {"Cookie": f"namo_web={app.token}", "Content-Type": "application/json"}
    status, headers, data = _web_req(
        srv, "POST", "/api/chat/stream", cookie, json.dumps({"text": "อภัย"})
    )
    assert status == 200
    assert "text/event-stream" in headers["Content-Type"]
    text = data.decode("utf-8")
    assert "event: delta" not in text
    assert "event: done" in text
    done = json.loads(text.split("event: done\ndata: ", 1)[1].split("\n\n", 1)[0])
    assert done["aftercare"] is True
    assert done["reply"]
    assert called == []


def test_web_stream_emits_deltas_from_model(web, monkeypatch):
    srv, app = web
    monkeypatch.setattr(chat, "server_up", lambda base: True)
    app.sess.aftercare_mode = False
    if app.sess.story is not None:
        app.sess.story.data["aftercare_active"] = False

    def fake_complete(msgs, temperature=None):
        sink = getattr(app.sess, "_delta_sink", None)
        if sink:
            for piece in ("วัน", "นี้ ", "ดี"):
                sink(piece)
        return "วันนี้ ดี", 0.1, {}, {}

    monkeypatch.setattr(app.sess, "complete", fake_complete)
    cookie = {"Cookie": f"namo_web={app.token}", "Content-Type": "application/json"}
    status, _, data = _web_req(
        srv, "POST", "/api/chat/stream", cookie, json.dumps({"text": "สวัสดี"})
    )
    assert status == 200
    text = data.decode("utf-8")
    assert text.count("event: delta") >= 2
    assert "event: done" in text
