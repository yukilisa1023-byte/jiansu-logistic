"""中文报关品名/材质 → 英文(离线词表,长词优先)。翻不出的保留原文并记日志。"""
import re

# 长词在前,避免「滑雪镜」先命中「滑雪眼镜镜片」
TERMS = [
    ("滑雪眼镜镜片", "Ski goggle lens"),
    ("磁性假睫毛", "Magnetic false eyelashes"),
    ("自粘绷带", "Self-adhesive bandage"),
    ("滑雪眼镜", "Ski goggles"),
    ("滑雪镜", "Ski goggles"),
    ("滑雪运动袜", "Knee-high ski socks"),
    ("滑雪袜", "Ski socks"),
    ("骑行头盔", "Cycling helmet"),
    ("自行车坐垫", "Bicycle saddle"),
    ("止鼾牙套", "Anti-snoring mouthpiece"),
    ("止鼾器", "Anti-snoring device"),
    ("防鼾器", "Anti-snoring device"),
    ("肌肉贴", "Muscle tape"),
    ("护腿板", "Shin guard"),
    ("护腿", "Leg sleeve"),
    ("护膝", "Knee support"),
    ("护肘", "Elbow support"),
    ("护肩", "Shoulder brace"),
    ("耳塞瓶", "Earplug bottle"),
    ("硅胶耳塞", "Silicone earplugs"),
    ("耳塞", "Earplugs"),
    ("假睫毛", "False eyelashes"),
    ("扭矩扳手", "Torque wrench"),
    ("牙刷", "Toothbrush"),
    ("头盔", "Helmet"),
    ("绷带", "Bandage"),
    ("手机", "Phone"),
    ("坐垫", "Saddle"),
]

MATERIALS = {
    "羊毛": "Wool", "聚酯纤维": "Polyester", "涤纶": "Polyester", "锦纶": "Nylon",
    "尼龙": "Nylon", "腈纶": "Acrylic", "氨纶": "Spandex", "棉": "Cotton",
    "硅胶": "Silicone", "橡胶": "Rubber", "海绵": "Sponge", "皮革": "Leather",
    "金属": "Metal", "钢": "Steel", "铝": "Aluminum", "纸": "Paper",
    "塑料": "Plastic", "泡沫": "Foam", "玻璃": "Glass", "木质": "Wood",
}


def to_en(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    out = s
    for cn, en in TERMS:
        out = out.replace(cn, en)
    return out if out != s else ""


def material_en(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    parts = [p.strip() for p in re.split(r"[，,、/;；|+＋]", s) if p.strip()]
    out = []
    for p in parts:
        out.append(MATERIALS.get(p, p))
    return "、".join(out)
