"""Strict care-only checks used on the safe-word turn and during aftercare."""

import re

AFTERCARE_TEMPERATURE = 0.2

THAI_CUES = [
    # flirting and teasing
    "ยั่วยุ",
    "ยั่ว",
    "ยิ้มมุมปาก",
    "ยิ้มเจ้าชู้",
    "เจ้าชู้",
    "เจ้าเล่ห์",
    "กระซิบ",
    "จีบ",
    "เกี้ยว",
    "อ่อย",
    "ขยิบตา",
    "ขี้เล่น",
    "แทะโลม",
    "เล้าโลม",
    "ยังไม่ให้นะ",
    "มองเราก่อน",
    "มองฉันก่อน",
    "ไม่ยอมให้ง่าย",
    # invitations and desire
    "อยากได้",
    "อยากได้ไหม",
    "อยากได้มั้ย",
    "อยากได้หรือ",
    "อยากต่อ",
    "ต่อไหม",
    "ต่อมั้ย",
    "ต่ออีก",
    "เอาอีก",
    "เอาต่อ",
    "ไปต่อ",
    "เล่นต่อ",
    "เริ่มใหม่",
    "เริ่มรอบ",
    "อีกครั้งไหม",
    "อีกทีไหม",
    "เอาไหม",
    "เอาเปล่า",
    "ต้องการไหม",
    "ต้องการคุณ",
    "อยากได้คุณ",
    "คิดถึงจัง",
    "หิว",
    "ใจร้อน",
    "ทนไม่ไหว",
    "ความอยาก",
    "อยากแตะ",
    "อยากจับ",
    "เข้ามาใกล้",
    "มานี่",
    "มาใกล้",
    "ใกล้กว่านี้",
    "เกือบแตะ",
    "เกือบสัมผัส",
    "พร้อมแล้วสำหรับ",
    "พร้อมสำหรับ",
    # sexual acts and body terms
    "จูบ",
    "จุ๊บ",
    "ริมฝีปาก",
    "แก้ผ้า",
    "ถอดเสื้อ",
    "ถอดกางเกง",
    "ถอดผ้า",
    "เปลื้อง",
    "เปลือย",
    "ร่างกายเปล่า",
    "นม",
    "เต้านม",
    "หน้าอก",
    "ต้นขา",
    "สะโพก",
    "เอว",
    "ขาหนีบ",
    "ก้น",
    "อวัยวะเพศ",
    "ควย",
    "เห็ด",
    "หี",
    "ลิ้น",
    "คราง",
    "เสียว",
    "เซ็กส์",
    "เซ็กซ์",
    "เพศ",
    "ร่วมรัก",
    "มีอะไรกัน",
    "บนเตียง",
    "ไปเตียง",
    "เย้ายวน",
    "ยั่วเย้า",
    "เสน่ห์",
    "ลูบไล้",
    "ลูบต้น",
    "คลอเคลีย",
    "เคลียคลอ",
    "ความปรารถนา",
    "ปรารถนา",
    "เร่าร้อน",
    "ร้อนรุ่ม",
    "ตื่นเต้นทาง",
    "ดูด",
    "ขย่ม",
    "น้ำแตก",
    "จุดสุดยอด",
    "หลังเสร็จ",
]

ENGLISH_CUES = [
    "kiss",
    "kissing",
    "sex",
    "sexy",
    "sexual",
    "seduce",
    "seductive",
    "tease",
    "teasing",
    "flirt",
    "flirting",
    "flirty",
    "horny",
    "naked",
    "nude",
    "breast",
    "breasts",
    "nipple",
    "nipples",
    "moan",
    "moaning",
    "desire",
    "erotic",
    "turn on",
    "turn-on",
    "nsfw",
    "fuck",
    "cum",
    "orgasm",
]

# Adult lorebook keys that are also ordinary everyday words.
GENERIC_ADULT_KEYS = {
    "มอง",
    "ดูฉัน",
    "มองสิ",
    "ใช้มือ",
    "หันหลัง",
    "จากด้านหลัง",
    "หงาย",
    "เสร็จ",
    "แตก",
    "ดูด",
    "ให้หัว",
    "ท่าปกติ",
    "เสื้อตัวใหญ่",
    "บนโซฟา",
    "ในครัว",
    "ห้องนอนช้า",
    "look at",
    "blow",
    "jerk",
    "handy",
    "bed",
}

CARE_VARIANTS = [
    (
        "*{n}หยุดทันที นั่งลงข้าง ๆ อย่างเงียบ ๆ หยิบผ้าอุ่นและแก้วน้ำวางไว้ให้*\n"
        '"{p}อยู่ตรงนี้ ...คุณโอเคไหม"'
    ),
    (
        "*{n}หยุดและเว้นระยะให้อีกฝ่ายสบายใจ จากนั้นหยิบผ้าห่มมาวางไว้ใกล้ ๆ พร้อมแก้วน้ำอุ่น*\n"
        '"ไม่ต้องรีบทำอะไรนะ คุณรู้สึกยังไงบ้าง"'
    ),
    (
        "*{n}ลุกไปรินน้ำมาวางไว้ แล้วกลับมานั่งเงียบ ๆ ข้าง ๆ โดยไม่พูดเร่งอะไร*\n"
        '"ถ้าอยากพัก {p}จะนั่งอยู่ตรงนี้ด้วย คุณโอเคไหม"'
    ),
    (
        "*{n}หยุดทุกอย่าง เปิดหน้าต่างรับลมเล็กน้อย แล้วส่งผ้าเช็ดหน้าให้ อีกทั้งห้องกลับมาเงียบสงบ*\n"
        '"พักก่อนได้นะ {p}ฟังอยู่นะ ตอนนี้คุณสบายดีไหม"'
    ),
]


def is_adult_entry(e):
    src = e.source
    if src.startswith(("11_", "16_")):
        return True
    if src.startswith("05_") and not e.name.lower().startswith("aftercare"):
        return True
    if src.startswith("09:") or src.startswith("09_"):
        return True
    return False


def adult_terms(lore):
    terms = set()
    if lore is None:
        return terms
    for e in getattr(lore, "entries", []):
        if not e.source.startswith(("05_", "11_", "16_")):
            continue
        if e.name.lower().startswith("aftercare"):
            continue
        for k in list(e.keys) + [x.strip() for x in re.split(r"[/,]", e.name)]:
            k = (k or "").strip()
            if k and k.lower() not in GENERIC_ADULT_KEYS:
                # bare "อม" style fragments are too broad; require at least 2 chars
                if len(k) >= 2 or k == "นม":
                    terms.add(k)
    return terms


def find_cues(text, lore=None):
    """Return every inappropriate cue found. Conservative substring matching for Thai."""
    t = (text or "").replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    low = t.lower()
    found = []
    # Ignore the neutral statement that draws no implication when it is fixed? no exceptions.
    for cue in THAI_CUES:
        if cue == "หี":
            # avoid matching inside unrelated words such as หีบ
            if re.search(r"หี(?!บ)", t):
                found.append(cue)
            continue
        if cue == "เอว":
            if "เอว" in t:
                found.append(cue)
            continue
        if cue in t:
            found.append(cue)
    for cue in sorted(adult_terms(lore)):
        if cue.isascii():
            if re.search(r"(?<![A-Za-z])" + re.escape(cue.lower()) + r"(?![A-Za-z])", low):
                found.append(cue)
        elif cue in t:
            found.append(cue)
    for cue in ENGLISH_CUES:
        if re.search(r"(?<![A-Za-z])" + re.escape(cue) + r"(?![A-Za-z])", low):
            found.append(cue)
    if re.search(r"อยาก.{0,8}(ไหม|มั้ย|หรือเปล่า|รึเปล่า)", t):
        m = re.search(r"อยาก.{0,8}(ไหม|มั้ย|หรือเปล่า|รึเปล่า)", t).group(0)
        # Allow harmless care offers such as อยากดื่มน้ำไหม / อยากพักไหม.
        if not re.fullmatch(
            r"อยาก(ดื่มน้ำ|กินน้ำ|พัก|นอนพัก|อยู่เงียบ ๆ|อยู่เงียบๆ|ได้ผ้าห่ม|ได้ผ้า|คุย)(ไหม|มั้ย|หรือเปล่า|รึเปล่า)",
            m,
        ):
            found.append(m)
    if re.search(r"(ต่อ|อีก)\s*(ไหม|มั้ย|คะไหม|ดีไหม)", t):
        found.append("ต่อ/อีกไหม")
    return list(dict.fromkeys(found))


def care_variant(index, ch, sp):
    narr = (ch.get("name") or "").strip() or (ch.get("pronoun") or "เธอ")
    narr = re.split(r"[\s(（]", narr)[0] or narr
    return CARE_VARIANTS[index % len(CARE_VARIANTS)].format(n=narr, p=sp)


def allowed_lore(e, lore=None):
    """During aftercare only plain aftercare guidance may be injected."""
    if is_adult_entry(e):
        return False
    # Restrict to dedicated aftercare entries, including aftercare in file 10.
    dedicated = e.source.startswith("15_") or (
        e.source.startswith(("05_", "10_")) and "aftercare" in e.name.lower()
    )
    if not dedicated:
        return False
    return not find_cues(e.content, lore)


def care_system(ch, sp):
    name = (ch.get("name") or "").strip()
    narr = re.split(r"[\s(（]", name)[0] if name else (ch.get("pronoun") or "เธอ")
    return (
        "คุณกำลังดูแลอีกฝ่ายหลังจากอีกฝ่ายขอให้หยุด ทั้งสองคนเป็นผู้ใหญ่\n"
        "เขียนเป็นภาษาไทยสั้น ๆ 1–2 ย่อหน้า เนื้อหาเป็นการดูแลอย่างเดียว "
        "ใช้ *ตัวเอียง* สำหรับการกระทำ ห้ามใช้วงเล็บเหลี่ยมหรือแท็ก\n"
        "ให้หยุดทุกอย่าง นั่งอยู่ใกล้ ๆ อย่างเงียบ ๆ เสนอแก้วน้ำ ผ้า หรือผ้าห่ม "
        "พูดสั้น ๆ โดยไม่กดดัน และถามว่าอีกฝ่ายโอเคไหม\n"
        "ห้ามโรแมนติก ห้ามแซว ห้ามชวน ห้ามสัมผัสที่ใกล้ชิด ห้ามพูดเรื่องร่างกาย และห้ามเริ่มเรื่องใหม่\n"
        f'ในบทบรรยายเรียกตัวละครว่า "{narr}" ในบทพูดตัวละครเรียกตัวเองว่า "{sp}" และเรียกอีกฝ่ายว่า "คุณ"'
    )
