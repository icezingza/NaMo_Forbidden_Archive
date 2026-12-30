#!/data/data/com.termux/files/usr/bin/bash
# stop.sh [--llama] - ปิดแอป Termux lite ที่สคริปต์นี้เปิดไว้
#   --llama  ปิด llama-server ด้วย เฉพาะตัวที่ scripts/termux/start.sh เป็นคนเปิด
#            (ถ้า llama-server ถูกเปิดโดย ~/namo/start_server.sh จะไม่ถูกปิด)
set -u
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
RUN="$REPO/.termux-run"
LLAMA_PORT="${LLAMA_PORT:-8082}"

stop_pid() {
  local file="$1" name="$2"
  if [ -f "$file" ]; then
    local pid
    pid="$(cat "$file")"
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null
      echo "ปิด $name (pid $pid)"
    else
      echo "$name ไม่ได้ทำงานอยู่"
    fi
    rm -f "$file"
  else
    echo "ไม่พบ $name ที่เปิดโดยสคริปต์นี้"
  fi
}

stop_pid "$RUN/app.pid" "แอป Termux lite"
if [ "${1:-}" = "--llama" ]; then
  stop_pid "$RUN/llama_$LLAMA_PORT.pid" "llama-server"
else
  echo "คง llama-server ไว้ (ใส่ --llama ถ้าต้องการปิดตัวที่สคริปต์นี้เปิด)"
fi
