# การย้ายข้อมูลส่วนตัวออกจาก git และความปลอดภัยของ API

## ข้อมูลที่เอาออกจาก git

ไฟล์ต่อไปนี้ถูกเอาออกจากดัชนีของ git แล้ว แต่ยังอยู่ในเครื่องถ้าเคยมีอยู่ และถูกใส่ใน `.gitignore`:

- `chat_memory.json`, `chat_profile.json`, `memory_history.json`, `memory_protocol.json`, `namo_state.json`, `loadbord.json`
- `backups/`
- `learning_set/` (ยกเว้น `learning_set/README.md`)

ประวัติ git เดิมไม่ได้ถูกเขียนใหม่ ไฟล์เก่ายังอยู่ใน commit เก่า

## ที่เก็บข้อมูลใหม่

- ค่าเริ่มต้นคือโฟลเดอร์ `data/` ใน repo ซึ่ง git ไม่ติดตาม
- ตั้ง `NAMO_DATA_DIR` เพื่อชี้ไปโฟลเดอร์นอก repo ได้
- `learning_set` อ่านจาก `NAMO_LEARNING_SET_DIR` หรือ `<โฟลเดอร์ข้อมูล>/learning_set` หรือโฟลเดอร์ `learning_set` เดิมถ้ายังอยู่
- backup ไปที่ `<โฟลเดอร์ข้อมูล>/backups` หรือ `NAMO_BACKUP_DIR`

เมื่อโค้ดขอไฟล์ ถ้าโฟลเดอร์ข้อมูลยังไม่มีไฟล์นั้น แต่มีไฟล์เดิมอยู่ใน root ของ repo ระบบจะคัดลอกไฟล์เดิมเข้าโฟลเดอร์ข้อมูลหนึ่งครั้ง ข้อมูลเดิมจึงยังใช้ต่อได้

ถ้าต้องการย้ายเอง:

```
mkdir -p data/learning_set data/backups
cp -n chat_memory.json chat_profile.json memory_history.json memory_protocol.json namo_state.json loadbord.json data/ 2>/dev/null || true
cp -rn learning_set/. data/learning_set/ 2>/dev/null || true
cp -n backups/* data/backups/ 2>/dev/null || true
```

บน Windows PowerShell ให้ใช้ `Copy-Item` แทน `cp` และใช้ `;` แทนการต่อคำสั่ง

## API key

ทุก endpoint ต้องส่ง key ยกเว้น health check (`/health`, `/v1/health`) และไฟล์หน้าเว็บ `/ui` ซึ่งเป็นไฟล์ static หน้าเว็บจะส่ง `X-API-Key` เองเมื่อใส่ key

ส่ง key ด้วย header `X-API-Key: <key>` หรือ `Authorization: Bearer <key>`

- `NAMO_API_KEYS` รายการ key คั่นด้วยจุลภาค
- `NAMO_API_KEY` key เดี่ยว และเป็น key ที่บอท Telegram/Slack ใช้เรียก API
- `MEMORY_API_KEY` key ของ memory service ถ้าว่างจะใช้ key ของ API
- `NAMO_HOST` ที่อยู่ bind ค่าเริ่มต้น `127.0.0.1`
- ถ้าไม่มี key และ bind ไม่ใช่ loopback ระบบจะไม่ยอมเริ่มเสมอ ต้องตั้ง API key หรือ bind กับ loopback เท่านั้น
- ถ้าไม่มี key และ bind เป็น loopback จะเป็นโหมดพัฒนา ใช้ได้เฉพาะในเครื่อง

Docker publish พอร์ตไว้ที่ `127.0.0.1` เท่านั้น memory service ย้ายเป็น 8091 และ emotion เป็น 8092 เพื่อไม่ชน llama.cpp ที่ 8082 และเว็บแชตที่ 8787 API ยังใช้ 8000

## รันในเครื่องด้วยโมเดล local

```
export NAMO_LLM_PROVIDER=local_llama
export NAMO_LOCAL_LLAMA_BASE_URL=http://127.0.0.1:8082/v1
export NAMO_API_KEYS=ใส่คีย์ที่สร้างเอง
export NAMO_HOST=127.0.0.1
uvicorn server:app --host 127.0.0.1 --port 8000
```

เรียกด้วย:

```
curl -H "X-API-Key: ใส่คีย์ที่สร้างเอง" -H "Content-Type: application/json" -d '{"text":"สวัสดี"}' http://127.0.0.1:8000/session/chat
```

## Safe word และอายุ

คำว่า "อภัย" ที่เป็นคำเดี่ยวจะหยุดทุก engine ก่อนเลือก engine และเข้าสู่ aftercare คำว่า "ขออภัย" ไม่ทำให้หยุด คำขอหยุดอื่น เช่น "หยุด" "พอแล้ว" ยังใช้ได้ aftercare จะอยู่จนกว่าจะพิมพ์คำกลับเข้าฉากที่ชัดเจน เช่น "พร้อมแล้ว"

character card ที่ระบุอายุต่ำกว่า 21 จะถูกปฏิเสธ

## ตรวจ secret ก่อน commit

มี hook ของ gitleaks ใน `.pre-commit-config.yaml` เป็นตัวเลือก ไม่จำเป็นต่อการรันแอป ติดตั้งด้วย `pre-commit install`

repo ยังเป็น public ในขณะที่เปิด PR นี้ และประวัติ git เก่ายังมี key เก่า ต้องเปลี่ยน key เหล่านั้น ห้ามใส่ค่า key ลงในเอกสารหรือ commit
