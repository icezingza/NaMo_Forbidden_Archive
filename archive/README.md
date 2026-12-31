# archive/

โมดูลในโฟลเดอร์นี้ไม่ได้ถูกลบ แต่ย้ายมาเก็บไว้ เพราะไม่มี route และไม่มีเทสต์ใดเรียกใช้
ตรวจโดยดู import, ค้นด้วย grep ทั้ง repo และรันชุดเทสต์ทั้งหมด

| ไฟล์ | ที่อยู่เดิม | เหตุผล |
| --- | --- | --- |
| `core/generative_brain.py` | `core/generative_brain.py` | ไม่มีไฟล์ใด import |
| `core/fusion_brain.py` | `core/fusion_brain.py` | ไม่มีไฟล์ใด import |
| `core/nre_anlrs_engine.py` | `core/nre_anlrs_engine.py` | ไม่มีไฟล์ใด import |
| `voice_chatbot.py` | `voice_chatbot.py` | ไม่มีไฟล์ใด import |
| `world_models/mesa_apurva_sim.py` | `world_models/mesa_apurva_sim.py` | ไม่มีไฟล์ใด import |

ถ้าต้องการใช้อีกครั้ง ให้ย้ายกลับที่เดิม โค้ดในนี้อาจ import โมดูลจากตำแหน่งเดิมของ repo

สิ่งที่ไม่ได้ย้ายเพราะยังมีผู้เรียกใช้หรือยังไม่แน่ใจ: `seraphina.py` (shim ของ `seraphina_ai_complete`), `emotion_fusion_engine/` (บริการแยกที่รันด้วย `python -m emotion_fusion_engine.app`), และ engine ที่ลงทะเบียนใน API (omega, rinlada, seraphina, dark, ultimate)
