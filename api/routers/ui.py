"""Static media, web UI and the control room page."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

router = APIRouter()
MOUNTS: list = []


MOUNTS.append(("/media/visual", StaticFiles(directory="Visual_Scenes", check_dir=False), "visual"))
MOUNTS.append(("/media/audio", StaticFiles(directory="Audio_Layers", check_dir=False), "audio"))
MOUNTS.append(("/ui", StaticFiles(directory="web", html=True, check_dir=False), "ui"))


@router.get("/control-room")
def get_control_room_page():
    return FileResponse("web/control_room.html")
