#!/data/data/com.termux/files/usr/bin/bash
# install.sh - ติดตั้งโปรไฟล์ Termux lite ของ NaMo_Forbidden_Archive (รันซ้ำได้)
set -u
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO" || exit 1

echo "== โฟลเดอร์โปรเจกต์: $REPO"

if command -v pkg >/dev/null 2>&1; then
  echo "== ตรวจแพ็กเกจ Termux"
  need=()
  command -v python >/dev/null 2>&1 || need+=(python)
  command -v git >/dev/null 2>&1 || need+=(git)
  command -v llama-server >/dev/null 2>&1 || need+=(llama-cpp)
  command -v curl >/dev/null 2>&1 || need+=(curl)
  if [ "${#need[@]}" -gt 0 ]; then
    echo "== ติดตั้ง: ${need[*]}"
    pkg install -y "${need[@]}" || { echo "ติดตั้งแพ็กเกจไม่สำเร็จ"; exit 1; }
  else
    echo "== python, git, llama-server, curl มีครบแล้ว"
  fi
else
  echo "== ไม่พบคำสั่ง pkg (ไม่ได้รันใน Termux) ข้ามขั้นแพ็กเกจ"
  command -v python3 >/dev/null 2>&1 || { echo "ไม่พบ python3"; exit 1; }
fi

PY="$(command -v python || command -v python3)"
echo "== Python: $($PY --version 2>&1)"

# ไม่ต้องใช้ FastAPI/pydantic: termux_app.py ใช้เฉพาะไลบรารีมาตรฐาน
# ตัวเลือก: pythainlp สำหรับตัดคำไทย (ต้องมี tzdata บน Termux)
if [ "${INSTALL_PYTHAINLP:-0}" = "1" ]; then
  if "$PY" -c "import pythainlp" >/dev/null 2>&1; then
    echo "== pythainlp ติดตั้งแล้ว"
  else
    echo "== ติดตั้ง tzdata + pythainlp (ตัวเลือก)"
    "$PY" -m pip install tzdata pythainlp || echo "ติดตั้ง pythainlp ไม่สำเร็จ จะใช้วิธีสำรองแทน"
  fi
else
  echo "== ข้าม pythainlp (ตั้ง INSTALL_PYTHAINLP=1 ถ้าต้องการตัดคำไทยด้วย pythainlp)"
fi

mkdir -p "$REPO/.termux-run"
echo "== ตรวจการนำเข้าโมดูล"
"$PY" "$REPO/termux_app.py" --check || { echo "ตรวจสอบไม่ผ่าน"; exit 1; }
echo "== ติดตั้งเสร็จ เริ่มใช้งานด้วย: bash scripts/termux/start.sh"
