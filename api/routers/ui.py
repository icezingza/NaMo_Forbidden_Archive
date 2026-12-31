"""Static media, web UI and the control room page."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

router = APIRouter()
MOUNTS: list = []


# Resolve static folders from the repository root, not the working directory,
# so the UI still loads when uvicorn is started from another folder.
_REPO_ROOT = Path(__file__).resolve().parents[2]

MOUNTS.append(
    (
        "/media/visual",
        StaticFiles(directory=_REPO_ROOT / "Visual_Scenes", check_dir=False),
        "visual",
    )
)
MOUNTS.append(
    ("/media/audio", StaticFiles(directory=_REPO_ROOT / "Audio_Layers", check_dir=False), "audio")
)
MOUNTS.append(("/ui", StaticFiles(directory=_REPO_ROOT / "web", html=True, check_dir=False), "ui"))


@router.get("/control-room")
def get_control_room_page():
    return FileResponse(_REPO_ROOT / "web" / "control_room.html")


# ---------------------------------------------------------------------------
# 21+ age gate for the served web UI.
# ---------------------------------------------------------------------------
# web/index.html loads the built React bundle, which has no age gate. The server
# therefore refuses to serve the UI pages until the browser confirms 21+ and
# carries the confirmation cookie.
AGE_COOKIE = "namo_age_confirmed"

AGE_GATE_HTML = """<!doctype html>
<html lang="th">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>ยืนยันอายุ 21+</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0b0b12;color:#eee;font-family:system-ui,"Noto Sans Thai",sans-serif}
.card{max-width:420px;padding:32px;border-radius:16px;background:#16161f;text-align:center}
button{margin:8px;padding:10px 20px;border-radius:8px;border:0;font-size:16px;cursor:pointer}
#ok{background:#8b5cf6;color:#fff}#leave{background:#333;color:#eee}
</style>
</head>
<body>
<div class="card" id="card">
<h2>ยืนยันอายุก่อนเข้าใช้งาน</h2>
<p>เนื้อหานี้สำหรับผู้ที่มีอายุ 21 ปีขึ้นไปเท่านั้น</p>
<form method="post" action="/ui/age-confirm">
<input type="hidden" name="next" value="__NEXT__" />
<button id="ok" type="submit">ฉันอายุ 21 ปีขึ้นไป</button>
</form>
<button id="leave" type="button" onclick="document.getElementById('card').innerHTML=
'<h2>ขอบคุณที่แวะมา</h2><p>เนื้อหานี้สำหรับผู้ที่มีอายุ 21 ปีขึ้นไปเท่านั้น</p>'">ออกจากหน้านี้</button>
</div>
</body>
</html>
"""


def age_confirmed(request: Request) -> bool:
    return request.cookies.get(AGE_COOKIE) == "1"


def _safe_next(value: str | None) -> str:
    if value and value.startswith("/ui") and not value.startswith("//") and chr(92) not in value:
        return value
    return "/ui/"


def age_gate_response(request: Request) -> Response | None:
    """Gate HTML for UI pages without confirmation, else None."""
    path = request.url.path
    if not (path == "/ui" or path.startswith("/ui/")):
        return None
    if path in ("/ui/age-confirm",):
        return None
    last = path.rsplit("/", 1)[-1]
    is_page = path in ("/ui", "/ui/") or last.endswith(".html") or "." not in last
    if not is_page or age_confirmed(request):
        return None
    html = AGE_GATE_HTML.replace("__NEXT__", _safe_next(path))
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@router.post("/ui/age-confirm")
async def confirm_age(request: Request):
    form = await request.form()
    target = _safe_next(str(form.get("next") or "/ui/"))
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(AGE_COOKIE, "1", max_age=60 * 60 * 24 * 30, samesite="lax", path="/")
    return response
