#!/usr/bin/env python3
"""Slow Burn web chat for the PC, opened from a phone browser over Tailscale.

Reuses Session, aftercare, lorebook and story saving from chat.py.
Listens only on 127.0.0.1 and the PC Tailscale IPv4 address.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import chat  # noqa: E402
from lorebook import DEFAULT_REVISED_DIR, Lorebook, parse_starters, set_revised_dir  # noqa: E402

PORT_DEFAULT = 8787
TOKEN_FILE = HERE / "web_token.txt"
HTML_FILE = HERE / "web_index.html"
COOKIE = "namo_web"
NEW_STORY = "เรื่องใหม่"
PRAE_STORY = "prae"
MAX_BODY = 32_000
NAME_RE = re.compile(r"^[\w\u0E00-\u0E7F-]{1,40}$")


def tailscale_exe():
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Tailscale"
        / "tailscale.exe",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    from shutil import which

    return which("tailscale")


def tailscale_ipv4():
    exe = tailscale_exe()
    if not exe:
        return None
    try:
        out = subprocess.check_output(
            [exe, "ip", "-4"], text=True, timeout=8, stderr=subprocess.DEVNULL
        )
    except Exception:
        return None
    for line in out.splitlines():
        ip = line.strip()
        if re.fullmatch(r"100\.\d{1,3}\.\d{1,3}\.\d{1,3}", ip):
            return ip
    return None


def tailscale_name():
    exe = tailscale_exe()
    if not exe:
        return None
    try:
        out = subprocess.check_output(
            [exe, "status", "--json"], text=True, timeout=8, stderr=subprocess.DEVNULL
        )
        data = json.loads(out)
    except Exception:
        return None
    self = data.get("Self") or {}
    dns = (self.get("DNSName") or "").strip().rstrip(".")
    return dns or None


def load_or_create_token():
    if TOKEN_FILE.is_file():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(token) >= 16:
            return token
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    return token


class App:
    def __init__(self):
        self.lock = threading.Lock()
        self.token = load_or_create_token()
        self.cfg_path = str(HERE / "config.json")
        self.story_name = NEW_STORY
        self.sess = None
        self.starters = []
        self.lore = None
        self.base = "http://127.0.0.1:8082"
        self.open_story(NEW_STORY, fresh=False)

    def _load_base_cfg(self):
        cfg = chat.load_config(self.cfg_path)
        host = str(cfg.get("server", {}).get("host") or "127.0.0.1")
        port = int(cfg.get("server", {}).get("port") or 8082)
        if host not in ("127.0.0.1", "localhost"):
            host = "127.0.0.1"
        self.base = f"http://{host}:{port}"
        return cfg

    def open_story(self, name, fresh=False, preset=None):
        if not NAME_RE.fullmatch(name):
            raise ValueError("ชื่อเรื่องไม่ถูกต้อง")
        cfg = self._load_base_cfg()
        story_dir = HERE / "stories" / name
        state = story_dir / "state.json"
        if fresh:
            # Start this story over, keeping the previous save beside it.
            if state.exists():
                stamp = time.strftime("%Y%m%d_%H%M%S")
                backup = story_dir / f"state.before-reset-{stamp}.json"
                state.replace(backup)
            chat._sqlite_story_delete(name)
            chat._sqlite_story_forget(name)
        use_preset = preset
        if (
            use_preset is None
            and (HERE / "presets" / f"{name}.json").is_file()
            and not state.exists()
            and chat._sqlite_story_get(name) is None
        ):
            use_preset = name
        story = chat.StoryState(name, preset=use_preset)
        cfg = story.apply_character(cfg)
        chat.validate_ages(cfg)
        set_revised_dir(cfg.get("revised_dir", DEFAULT_REVISED_DIR))
        self.lore = Lorebook.load(cfg["files_dir"])
        self.starters = parse_starters(cfg["files_dir"])
        self.sess = chat.Session(cfg, self.base, self.lore, story)
        self.story_name = name
        return self.snapshot()

    def messages(self):
        out = []
        for m in self.sess.history:
            role = "user" if m.get("role") == "user" else "assistant"
            out.append({"role": role, "text": m.get("content") or ""})
        return out

    def snapshot(self, extra=None):
        story = self.sess.story
        data = {
            "story": self.story_name,
            "resumed": bool(story.resumed) if story is not None else False,
            "turns": (
                int(story.data.get("turn_count", 0)) if story is not None else len(self.sess.log)
            ),
            "aftercare": bool(self.sess.aftercare_mode),
            "character": (self.sess.cfg.get("character") or {}).get("name") or "",
            "messages": self.messages(),
            "starters": [{"n": n, "title": title} for n, title, _ in self.starters],
            "server": chat.server_up(self.base),
        }
        if extra:
            data.update(extra)
        return data

    def turn(self, text):
        text = (text or "").strip()
        if not text:
            raise ValueError("ข้อความว่าง")
        if len(text) > 4000:
            raise ValueError("ข้อความยาวเกินไป")
        will_care = chat.is_safe_word(text) or (
            self.sess.aftercare_mode and not chat.clear_resume(text)
        )
        if not will_care and not chat.server_up(self.base):
            raise RuntimeError(
                "ยังไม่พบเซิร์ฟเวอร์โมเดลที่ 127.0.0.1:8082 กรุณาเปิด scripts/windows/start_web.bat ใหม่"
            )
        reply, info = self.sess.turn(text)
        lore = []
        for item in info.get("lore") or []:
            if isinstance(item, (list, tuple)) and item:
                lore.append(str(item[0]))
            else:
                lore.append(str(item))
        return self.snapshot(
            {
                "reply": reply,
                "safe": chat.is_safe_word(text),
                "notes": info.get("notes") or [],
                "lore": lore,
                "elapsed_s": info.get("elapsed_s"),
                "prompt_tok_s": info.get("prompt_tok_s"),
                "gen_tok_s": info.get("gen_tok_s"),
                "prompt_n": info.get("prompt_n"),
                "predicted_n": info.get("predicted_n"),
            }
        )

    def starter(self, n):
        for num, _title, body in self.starters:
            if num == int(n):
                return self.turn(body)
        raise ValueError("ไม่พบข้อความเริ่มนี้")

    def reset_current(self):
        return self.open_story(
            self.story_name,
            fresh=True,
            preset=(
                self.story_name
                if (HERE / "presets" / f"{self.story_name}.json").is_file()
                else None
            ),
        )


APP = None


def cookie_token(header):
    if not header:
        return ""
    for part in header.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == COOKIE:
            return urllib.parse.unquote(v.strip())
    return ""


class Handler(BaseHTTPRequestHandler):
    server_version = "NaMoWeb/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        msg = fmt % args
        msg = re.sub(r"([?&]t=)[^&\s]+", r"\1***", msg)
        sys.stderr.write(f"{self.address_string()} - {msg}\n")

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower().rstrip(".")
        allowed = {"127.0.0.1", "localhost"}
        ip = getattr(self.server, "tailscale_ip", None)
        name = getattr(self.server, "tailscale_name", None)
        if ip:
            allowed.add(ip.lower())
        if name:
            allowed.add(name.lower())
            allowed.add(name.split(".")[0].lower())
        return host in allowed

    def _authed(self):
        got = cookie_token(self.headers.get("Cookie"))
        return bool(got) and hmac.compare_digest(got, APP.token)

    def _send(self, code, body, content_type="text/plain; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if headers:
            for k, v in headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _deny(self):
        self._send(401, "ต้องเปิดลิงก์ที่มีรหัสเข้าใช้งานก่อน", "text/plain; charset=utf-8")

    def do_GET(self):
        if not self._host_ok():
            self._send(403, "ไม่อนุญาต")
            return
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/" and "t" in qs:
            given = (qs.get("t") or [""])[0]
            if given and hmac.compare_digest(given, APP.token):
                self._send(
                    303,
                    b"",
                    "text/plain; charset=utf-8",
                    [
                        ("Location", "/"),
                        (
                            "Set-Cookie",
                            f"{COOKIE}={urllib.parse.quote(APP.token)}; HttpOnly; SameSite=Lax; Path=/",
                        ),
                    ],
                )
                return
            self._deny()
            return
        if not self._authed():
            self._deny()
            return
        if parsed.path == "/":
            html = HTML_FILE.read_text(encoding="utf-8")
            self._send(200, html, "text/html; charset=utf-8")
            return
        if parsed.path == "/api/state":
            with APP.lock:
                self._json(200, APP.snapshot())
            return
        self._send(404, "ไม่พบหน้านี้")

    def do_POST(self):
        if not self._host_ok():
            self._send(403, "ไม่อนุญาต")
            return
        if not self._authed():
            self._deny()
            return
        origin = self.headers.get("Origin")
        if origin:
            host = self.headers.get("Host") or ""
            if urllib.parse.urlparse(origin).netloc.lower() != host.lower():
                self._send(403, "ไม่อนุญาต")
                return
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY:
            self._send(413, "ข้อมูลใหญ่เกินไป")
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            self._json(400, {"error": "ข้อมูลไม่ถูกต้อง"})
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/chat/stream":
            self._stream_chat(str(payload.get("text") or ""))
            return
        try:
            with APP.lock:
                if path == "/api/chat":
                    self._json(200, APP.turn(str(payload.get("text") or "")))
                    return
                if path == "/api/starter":
                    self._json(200, APP.starter(int(payload.get("n"))))
                    return
                if path == "/api/story":
                    action = str(payload.get("action") or "")
                    if action == "new":
                        self._json(200, APP.open_story(NEW_STORY, fresh=True))
                        return
                    if action == "prae":
                        self._json(200, APP.open_story(PRAE_STORY, fresh=False, preset="prae"))
                        return
                    if action == "reset":
                        self._json(200, APP.reset_current())
                        return
                    self._json(400, {"error": "ไม่รู้จักคำสั่ง"})
                    return
        except ValueError as e:
            self._json(400, {"error": str(e)})
            return
        except SystemExit as e:
            self._json(400, {"error": str(e)})
            return
        except Exception as e:
            self._json(500, {"error": str(e)})
            return
        self._send(404, "ไม่พบหน้านี้")

    def _sse(self, event, obj):
        data = json.dumps(obj, ensure_ascii=False)
        self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode())
        self.wfile.flush()

    def _stream_chat(self, text):
        """Stream the reply as it is generated (SSE), then send the final state.

        Auth, Host and Origin checks are done by do_POST before this runs.
        A standalone safe word returns the fixed care text and never calls the model.
        """
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in sys.path:
            sys.path.insert(0, root)
        from core.stream_filter import ThinkTagFilter

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        flt = ThinkTagFilter()

        def sink(delta):
            piece = flt.feed(delta)
            if piece:
                try:
                    self._sse("delta", {"text": piece})
                except OSError:
                    pass

        try:
            with APP.lock:
                sess = APP.sess
                care = chat.is_safe_word(text.strip()) or (
                    sess.aftercare_mode and not chat.clear_resume(text.strip())
                )
                sess._delta_sink = None if care else sink
                try:
                    result = APP.turn(text)
                finally:
                    sess._delta_sink = None
            tail = flt.flush()
            if tail and not care:
                self._sse("delta", {"text": tail})
            result["streamed"] = not care
            self._sse("done", result)
        except (ValueError, SystemExit) as e:
            self._sse("error", {"error": str(e), "status": 400})
        except Exception as e:
            self._sse("error", {"error": str(e), "status": 500})
        self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(host, port, ip, name):
    httpd = Server((host, port), Handler)
    httpd.tailscale_ip = ip
    httpd.tailscale_name = name
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd


def main():
    global APP
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT_DEFAULT)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--print-url", action="store_true")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

    APP = App()
    ip = tailscale_ipv4()
    name = tailscale_name()
    servers = [serve("127.0.0.1", args.port, ip, name)]
    bound = ["127.0.0.1"]
    if ip and ip != "127.0.0.1":
        try:
            servers.append(serve(ip, args.port, ip, name))
            bound.append(ip)
        except OSError as e:
            print(f"เปิดที่ Tailscale IP {ip} ไม่ได้: {e}")

    local = f"http://127.0.0.1:{args.port}/?t={APP.token}"
    print("Slow Burn เว็บแชท")
    print("ฟังที่: " + ", ".join(bound))
    print("เปิดบนคอม: " + local)
    if ip:
        host = name or ip
        print("เปิดบนมือถือ: " + f"http://{host}:{args.port}/?t={APP.token}")
        if name:
            print("หรือใช้ IP: " + f"http://{ip}:{args.port}/?t={APP.token}")
    else:
        print(
            "ยังไม่มี Tailscale IP จึงเปิดจากมือถือไม่ได้ หลังล็อกอิน Tailscale ให้เปิด scripts/windows/start_web.bat ใหม่"
        )
    print("รหัสเข้าใช้งานเก็บที่: " + str(TOKEN_FILE))
    sys.stdout.flush()

    if args.open:
        webbrowser.open(local)

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.shutdown()


if __name__ == "__main__":
    main()
