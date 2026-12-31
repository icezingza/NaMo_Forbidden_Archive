#!/data/data/com.termux/files/usr/bin/bash
# start.sh [cli|serve] - เปิด llama-server (ถ้ายังไม่เปิด) แล้วเริ่ม NaMo Termux lite
#   cli   = คุยในหน้าต่าง Termux (ค่าเริ่มต้น)
#   serve = เปิดเว็บ/HTTP ที่ http://127.0.0.1:8765 (เฉพาะในเครื่อง)
# ตัวแปรที่ปรับได้:
#   MODEL       ไฟล์ .gguf (ค่าเริ่มต้น ~/namo/models/mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf)
#   LLAMA_PORT  พอร์ต llama-server (ค่าเริ่มต้น 8082)
#   APP_PORT    พอร์ตแอป (ค่าเริ่มต้น 8765)
#   CTX         context (ค่าเริ่มต้น 4096), THREADS (ค่าเริ่มต้น 6)
#   MODEL_SIZE  ขนาดไฟล์โมเดลที่สมบูรณ์ (ค่าเริ่มต้น 2497280544 สำหรับโมเดล 4B ข้างต้น; 0 = ไม่ตรวจ)
set -u
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
MODE="${1:-cli}"
RUN="$REPO/.termux-run"
mkdir -p "$RUN"

MODEL="${MODEL:-$HOME/namo/models/mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf}"
LLAMA_PORT="${LLAMA_PORT:-8082}"
APP_PORT="${APP_PORT:-8765}"
CTX="${CTX:-4096}"
THREADS="${THREADS:-6}"
MODEL_SIZE="${MODEL_SIZE:-2497280544}"
PY="$(command -v python || command -v python3)"

health() { curl -s --noproxy '*' --max-time 3 "http://127.0.0.1:$LLAMA_PORT/health" 2>/dev/null | grep -q '"ok"\|ok'; }

if health; then
  echo "llama-server เปิดอยู่แล้วที่ 127.0.0.1:$LLAMA_PORT (ใช้ตัวเดิม)"
else
  [ -f "$MODEL" ] || { echo "ไม่พบไฟล์โมเดล: $MODEL"; exit 1; }
  case "$(basename "$MODEL")" in
    *mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf)
      size=$(wc -c < "$MODEL" | tr -d ' ')
      if [ "$MODEL_SIZE" != "0" ] && [ "$size" != "$MODEL_SIZE" ]; then
        echo "ไฟล์โมเดลยังโหลดไม่เสร็จ ($size / $MODEL_SIZE ไบต์) รอให้โหลดเสร็จก่อน"
        exit 1
      fi ;;
  esac
  BIN="$(command -v llama-server || true)"
  [ -n "$BIN" ] || { echo "ไม่พบ llama-server: pkg install llama-cpp"; exit 1; }
  TEMPLATE=""
  for t in "$HOME/namo/namo-local-llm/templates/qwen3-nothink.jinja" "$REPO/scripts/termux/qwen3-nothink.jinja"; do
    [ -f "$t" ] && { TEMPLATE="$t"; break; }
  done
  EXTRA=()
  case "$(basename "$MODEL")" in
    *Qwen3*|*qwen3*) [ -n "$TEMPLATE" ] && EXTRA=(--chat-template-file "$TEMPLATE") ;;
  esac
  command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock
  LOG="$RUN/llama_$LLAMA_PORT.log"
  echo "model: $MODEL $(date)" > "$LOG"
  nohup "$BIN" -m "$MODEL" -c "$CTX" -t "$THREADS" --port "$LLAMA_PORT" --host 127.0.0.1 \
    --jinja --no-webui --alias namo-termux "${EXTRA[@]}" >> "$LOG" 2>&1 < /dev/null &
  echo $! > "$RUN/llama_$LLAMA_PORT.pid"
  echo "กำลังเปิด llama-server (pid $(cat "$RUN/llama_$LLAMA_PORT.pid")) ..."
  ready=0
  for _ in $(seq 1 240); do
    if health; then ready=1; break; fi
    if ! kill -0 "$(cat "$RUN/llama_$LLAMA_PORT.pid")" 2>/dev/null; then
      echo "llama-server หยุดทำงาน ดูบันทึก: $LOG"; tail -20 "$LOG"; exit 1
    fi
    sleep 1
  done
  [ "$ready" = 1 ] || { echo "llama-server ยังไม่พร้อมภายใน 240 วินาที ดู: $LOG"; exit 1; }
  echo "llama-server พร้อมที่ 127.0.0.1:$LLAMA_PORT"
fi

export NAMO_LLM_PROVIDER=local_llama
export NAMO_LOCAL_LLAMA_BASE_URL="${NAMO_LOCAL_LLAMA_BASE_URL:-http://127.0.0.1:$LLAMA_PORT/v1}"
export NAMO_LOCAL_LLAMA_TIMEOUT="${NAMO_LOCAL_LLAMA_TIMEOUT:-300}"
export NAMO_TERMUX_PORT="$APP_PORT"
export PYTHAINLP_OFFLINE=1
if [ -z "${NAMO_PYTHAINLP_VENDOR:-}" ] && [ -d "$HOME/namo/namo-local-llm/vendor" ]; then
  export NAMO_PYTHAINLP_VENDOR="$HOME/namo/namo-local-llm/vendor"
fi

cd "$REPO" || exit 1
case "$MODE" in
  serve)
    if [ -f "$RUN/app.pid" ] && kill -0 "$(cat "$RUN/app.pid")" 2>/dev/null; then
      echo "แอปเปิดอยู่แล้ว (pid $(cat "$RUN/app.pid")) ที่ http://127.0.0.1:$APP_PORT"
      exit 0
    fi
    nohup "$PY" termux_app.py --serve --host 127.0.0.1 --port "$APP_PORT" >> "$RUN/app.log" 2>&1 < /dev/null &
    echo $! > "$RUN/app.pid"
    sleep 2
    if kill -0 "$(cat "$RUN/app.pid")" 2>/dev/null; then
      echo "เปิดแล้ว: http://127.0.0.1:$APP_PORT  (บันทึก: $RUN/app.log)"
    else
      echo "แอปเริ่มไม่สำเร็จ ดู: $RUN/app.log"; tail -20 "$RUN/app.log"; exit 1
    fi ;;
  cli)
    exec "$PY" termux_app.py ;;
  *) echo "ใช้: bash scripts/termux/start.sh [cli|serve]"; exit 1 ;;
esac
