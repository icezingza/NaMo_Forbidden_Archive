"""Container entrypoint: make bind-mounted data folders writable, then drop root.

Docker creates a missing bind-mount source (for example ./data) as root, so the
non-root app user cannot write /app/data and startup fails. When the container
starts as root, this fixes ownership of the mounted data folders and then
re-executes the command as appuser. When it already runs as appuser it just
executes the command.
"""

from __future__ import annotations

import os
import pwd
import sys

DATA_DIRS = ("/app/data", "/app/state")


def _chown_tree(path: str, uid: int, gid: int) -> None:
    try:
        os.chown(path, uid, gid)
    except OSError:
        return
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            try:
                os.chown(os.path.join(root, name), uid, gid)
            except OSError:
                pass


def main() -> None:
    cmd = sys.argv[1:] or ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0"]
    if os.geteuid() == 0:
        user = pwd.getpwnam("appuser")
        for path in DATA_DIRS:
            if os.path.isdir(path):
                _chown_tree(path, user.pw_uid, user.pw_gid)
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
        os.environ["HOME"] = user.pw_dir
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
