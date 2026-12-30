# ใช้ NaMo Forbidden Archive บนมือถือ Android (Termux) — โปรไฟล์ Termux lite

โปรไฟล์นี้ทำให้แกนแชตของรีโปทำงานบนมือถือได้ โดยใช้โมเดลในเครื่องผ่าน `llama-server` (llama.cpp)
ไม่ต้องใช้ API key ของผู้ให้บริการคลาวด์ และไม่ต้องติดตั้ง FastAPI/pydantic (ซึ่งบน Termux ไม่มี wheel ของ `pydantic-core`)

## สิ่งที่ต้องมี

- Termux (แนะนำติดตั้งจาก F-Droid หรือ GitHub ของ Termux)
- ไฟล์โมเดล `.gguf` เช่น `~/namo/models/mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf`
- พื้นที่ว่างและ RAM พอสำหรับโมเดล 4B (ประมาณ 2.5 GB บนดิสก์)

## 1. ติดตั้ง

```bash
pkg update -y
pkg install -y git python llama-cpp curl
git clone -b termux-lite https://github.com/icezingza/NaMo_Forbidden_Archive.git ~/namo-archive
cd ~/namo-archive
bash scripts/termux/install.sh
```

`install.sh` รันซ้ำได้ จะติดตั้งเฉพาะแพ็กเกจที่ยังไม่มี และตรวจว่า `termux_app.py` เริ่มทำงานได้

ถ้าต้องการให้ตัดคำไทยด้วย pythainlp (ไม่บังคับ ถ้าไม่มีจะใช้วิธีตรวจขอบคำแบบสำรอง):

```bash
INSTALL_PYTHAINLP=1 bash scripts/termux/install.sh
```

ถ้ามีชุด Slow Burn อยู่ใน `~/namo/namo-local-llm/vendor` สคริปต์เริ่มงานจะใช้ pythainlp จากที่นั่นให้อัตโนมัติ

## 2. เริ่มใช้งาน

คุยในหน้าต่าง Termux:

```bash
cd ~/namo-archive
bash scripts/termux/start.sh cli
```

หรือเปิดเป็นเว็บในเครื่อง แล้วเปิดเบราว์เซอร์ที่ <http://127.0.0.1:8765>

```bash
cd ~/namo-archive
bash scripts/termux/start.sh serve
```

`start.sh` จะเปิด `llama-server` ที่ `127.0.0.1:8082` เฉพาะเมื่อยังไม่มีตัวที่เปิดอยู่ ถ้า Slow Burn เปิด llama-server ไว้แล้ว จะใช้ตัวเดิมร่วมกัน ไม่เปิดซ้ำ
ถ้าไฟล์โมเดล 4B ยังโหลดไม่ครบ (ขนาดไม่เท่ากับ 2,497,280,544 ไบต์) สคริปต์จะหยุดและแจ้ง ไม่เริ่มโหลดใหม่

ใช้โมเดลอื่น:

```bash
MODEL=/path/to/model.gguf MODEL_SIZE=0 bash scripts/termux/start.sh cli
```

## 3. หยุด

```bash
cd ~/namo-archive
bash scripts/termux/stop.sh           # ปิดเฉพาะแอป Termux lite
bash scripts/termux/stop.sh --llama   # ปิด llama-server ด้วย เฉพาะตัวที่ start.sh นี้เป็นคนเปิด
```

## 4. เรียกผ่าน HTTP (เฉพาะในเครื่อง)

```bash
curl -s http://127.0.0.1:8765/health
curl -s -X POST http://127.0.0.1:8765/chat -H 'Content-Type: application/json' \
  -d '{"message":"สวัสดี","session_id":"demo"}'
curl -s -X POST http://127.0.0.1:8765/session/reset -H 'Content-Type: application/json' \
  -d '{"session_id":"demo"}'
```

เซิร์ฟเวอร์เปิดเฉพาะ `127.0.0.1` ถ้าสั่ง host อื่น เช่น `0.0.0.0` จะปฏิเสธ เพราะ endpoint เหล่านี้ไม่มีการยืนยันตัวตน

## 5. ตัวแปรตั้งค่า

| ตัวแปร | ค่าเริ่มต้น | ความหมาย |
|---|---|---|
| `NAMO_LOCAL_LLAMA_BASE_URL` | `http://127.0.0.1:8082/v1` | ที่อยู่ llama-server |
| `NAMO_LOCAL_LLAMA_TIMEOUT` | `300` | เวลารอคำตอบ (วินาที) โมเดลบน CPU มือถือตอบช้า |
| `NAMO_TERMUX_PORT` | `8765` | พอร์ตแอป (ไม่ชนกับ 8081/8082) |
| `NAMO_CHARACTER_AGE` / `NAMO_USER_AGE` | `26` / `28` | อายุทั้งสองฝ่าย ต้องไม่ต่ำกว่า 20 ไม่อย่างนั้นโปรแกรมจะไม่เริ่ม |
| `NAMO_MIN_ADULT_AGE` | `20` | เกณฑ์อายุขั้นต่ำ ตั้งสูงขึ้นได้ (เช่น 21) แต่ตั้งต่ำกว่า 20 ไม่ได้ |
| `NAMO_TERMUX_LOREBOOK` | `1` | ตั้ง `0` เพื่อปิด lorebook |
| `NAMO_LLM_PROVIDER` | – | ตั้ง `local_llama` เพื่อให้ `server.py`/Omega ใช้ llama.cpp ในเครื่องแบบไม่ต้องมี key (ต้องติดตั้ง requirements ปกติ) |

## 6. กฎความปลอดภัยในโปรไฟล์นี้

- safe word กลางคือ **อภัย** จะทำงานเมื่อเป็นคำเดี่ยวเท่านั้น ไม่ทำงานเมื่ออยู่ในคำว่า "ขออภัย" หรือเมื่อประโยคแค่พูดถึงกฎ เช่น "Safe word: อภัย"
- เมื่อใช้ safe word ระบบหยุดฉากทันทีและตอบด้วยข้อความดูแล (aftercare) แบบคงที่ และจะอยู่ในโหมดดูแลต่อ จนกว่าจะพิมพ์ชัดเจนว่าพร้อม เช่น "พร้อมแล้ว" หรือ "ไปต่อได้"
- คำหยุดเดิมของรีโป (เช่น "หยุด", "พอแล้ว") ก็เข้าสู่ aftercare แบบเดียวกัน
- คำขอที่มีการบังคับ ผู้เยาว์ หรือความสัมพันธ์ในครอบครัวยังถูกปฏิเสธเหมือนเดิม
- คีย์ lorebook ภาษาไทยจับแบบขอบคำ (ใช้ pythainlp ถ้ามี) จึงไม่จับคำที่อยู่ข้างในคำอื่น

## 7. ข้อจำกัด

- โปรไฟล์นี้ใช้ `termux_app.py` ซึ่งเป็นเส้นทางแชตแบบเบา ไม่ได้เปิด `server.py` เต็มรูปแบบ (เว็บแดชบอร์ด, Telegram, Slack, control room) เพราะต้องใช้ pydantic ซึ่งติดตั้งบน Termux ได้ยาก
- การจับคำไทยแบบขอบคำใช้กับ lorebook ของโปรไฟล์นี้ ส่วน loader เดิมใน `core/roleplay/` ยังจับแบบ substring เหมือนเดิม
- ประวัติบทสนทนาเก็บในหน่วยความจำเท่านั้น ปิดแอปแล้วหาย
- ความเร็วขึ้นกับรุ่นมือถือและขนาดโมเดล

## 8. หมายเหตุด้านความปลอดภัยของรีโป

ประวัติ git ของรีโปนี้เคยมีไฟล์ `.env` ที่มีคีย์ API ควรเพิกถอนและออกคีย์ใหม่ที่ผู้ให้บริการแต่ละราย และควรตั้งรีโปเป็นส่วนตัว (private) ก่อนใช้งานจริง โปรไฟล์นี้ไม่ต้องใช้คีย์ใด ๆ
