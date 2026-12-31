"""ย้ายข้อมูลจากไฟล์ JSON เดิมเข้า SQLite (ทำครั้งเดียว เรียกซ้ำได้)

python scripts/migrate_sqlite.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.sqlite_store import db_path, get_store, migrate_json_files  # noqa: E402


def main() -> int:
    counts = migrate_json_files()
    store = get_store()
    print(f"ฐานข้อมูล: {db_path()}")
    print(f"FTS5: {'ใช้ได้' if store.fts_enabled else 'ใช้ไม่ได้ (ใช้ LIKE แทน)'}")
    if not counts:
        print("ย้ายข้อมูลไปแล้วก่อนหน้านี้ ไม่มีการเปลี่ยนแปลง")
        return 0
    for name, n in counts.items():
        print(f"  {name}: {n} รายการ")
    print("ไฟล์ต้นฉบับยังอยู่ และมีสำเนา .bak เก็บไว้ข้าง ๆ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
