"""Printable Jingchu persona cards and one A4 sheet of DICT_4X4_50 markers."""

import math
import sys
from pathlib import Path

import cv2
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktopcat.aruco_persona import DICTIONARY_ID, PERSONAS

OUT_DIR = ROOT / "output" / "aruco_cards"
CARD_W, CARD_H = 1080, 1500
MARKER_PX = 560
A4_W, A4_H = 2480, 3508
FILES = {0: "id0_cat.png", 1: "id1_crane.png", 2: "id2_porpoise.png", 3: "id3_chime.png"}
SEALS = {0: "猫", 1: "鹤", 2: "豚", 3: "钟"}

_FONT_CANDIDATES = (
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0, 1),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0, 0),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 1, 2),
    ("/Library/Fonts/Arial Unicode.ttf", 0, 0),
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0, 0),
)


def _font(size, bold=False):
    for path, regular, heavy in _FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size, index=heavy if bold else regular)
    return ImageFont.load_default()


def _rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))


def _mix(a, b, t):
    return tuple(round(a[i] * (1 - t) + b[i] * t) for i in range(3))


def _wrap(draw, text, font, max_width):
    lines, buf = [], ""
    for char in text:
        trial = buf + char
        if draw.textlength(trial, font=font) <= max_width:
            buf = trial
        else:
            if buf:
                lines.append(buf)
            buf = char
    if buf:
        lines.append(buf)
    return lines


def _marker_image(persona_id):
    dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
    marker = cv2.aruco.generateImageMarker(dictionary, persona_id, MARKER_PX, borderBits=1)
    return Image.fromarray(marker, mode="L").convert("RGB")


def _draw_motif(draw, persona_id, accent, secondary):
    left, top = 390, 196
    if persona_id == 0:
        draw.polygon([(left, top + 36), (left + 34, top), (left + 68, top + 36)], fill=secondary)
        draw.polygon([(left + 232, top + 36), (left + 266, top), (left + 300, top + 36)], fill=secondary)
        draw.ellipse((left + 108, top + 8, left + 192, top + 44), outline=accent, width=5)
    elif persona_id == 1:
        for step, height in enumerate((28, 46, 28)):
            x = left + 28 + step * 96
            draw.polygon([(x, top + 40), (x + 36, top + 40 - height), (x + 72, top + 40)], outline=accent, width=5)
    elif persona_id == 2:
        points = [(left + i, top + 22 + int(12 * math.sin(i / 22.0))) for i in range(0, 300, 6)]
        draw.line(points, fill=accent, width=5)
    else:
        for step in range(3):
            x = left + 78 + step * 52
            color = secondary if step == 1 else accent
            draw.rounded_rectangle((x, top, x + 26, top + 44), radius=6, fill=color)


def render_card(persona_id):
    persona = PERSONAS[persona_id]
    theme = {key: _rgb(value) for key, value in persona["theme"].items()}
    accent, bg = theme["accent"], theme["bg"]
    header = _mix(bg, theme["ear"], 0.58)
    ink = _mix(accent, (12, 24, 22), 0.28)
    card = Image.new("RGB", (CARD_W, CARD_H), bg)
    draw = ImageDraw.Draw(card)
    draw.rectangle((0, 0, CARD_W, 268), fill=header)
    draw.rectangle((0, 268, CARD_W, 276), fill=accent)
    draw.rectangle((0, 276, CARD_W, 1156), fill=(255, 255, 255))
    draw.rectangle((0, 1156, CARD_W, 1164), fill=accent)
    draw.rectangle((0, 0, 16, CARD_H), fill=accent)

    seal_font = _font(52, bold=True)
    seal_box = (CARD_W - 164, 28, CARD_W - 44, 148)
    draw.ellipse(seal_box, fill=theme["paw"], outline=accent, width=6)
    seal_text = SEALS[persona_id]
    seal_glyph = draw.textbbox((0, 0), seal_text, font=seal_font)
    draw.text(
        (seal_box[0] + (120 - (seal_glyph[2] - seal_glyph[0])) / 2,
         seal_box[1] + (120 - (seal_glyph[3] - seal_glyph[1])) / 2 - 6),
        seal_text, font=seal_font, fill=(255, 251, 242),
    )

    badge_font = _font(28, bold=True)
    badge = persona["badge"]
    badge_w = draw.textlength(badge, font=badge_font)
    draw.rounded_rectangle((44, 36, 44 + badge_w + 36, 88), radius=26, fill=accent)
    draw.text((62, 46), badge, font=badge_font, fill=(255, 251, 242))

    name_font = _font(68, bold=True)
    name_box = draw.textbbox((0, 0), persona["name"], font=name_font)
    draw.text(((CARD_W - (name_box[2] - name_box[0])) / 2, 108), persona["name"], font=name_font, fill=ink)
    _draw_motif(draw, persona_id, accent, theme["paw"])

    marker = _marker_image(persona_id)
    card.paste(marker, ((CARD_W - MARKER_PX) // 2, 276 + (880 - MARKER_PX) // 2))

    footer = ImageDraw.Draw(card)
    body_font = _font(32, bold=True)
    meta_font = _font(26)
    hint_font = _font(24)
    lines = _wrap(footer, persona["greeting"], body_font, CARD_W - 120)
    y = 1196
    for line in lines[:2]:
        line_box = footer.textbbox((0, 0), line, font=body_font)
        footer.text(((CARD_W - (line_box[2] - line_box[0])) / 2, y), line, font=body_font, fill=ink)
        y += 48
    meta = f"ID {persona_id}   ·   {persona['slug']}   ·   DICT_4X4_50"
    meta_box = footer.textbbox((0, 0), meta, font=meta_font)
    footer.text(((CARD_W - (meta_box[2] - meta_box[0])) / 2, 1368), meta, font=meta_font, fill=accent)
    hint = "白框为识别安静区，请勿书写、涂色或裁进黑白码"
    hint_box = footer.textbbox((0, 0), hint, font=hint_font)
    footer.text(((CARD_W - (hint_box[2] - hint_box[0])) / 2, 1424), hint, font=hint_font, fill=_mix(accent, ink, 0.25))
    return card


def _crop_marks(draw, x, y, w, h, color=(45, 58, 54)):
    arm, gap = 36, 10
    for cx, cy, sx, sy in (
        (x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1),
    ):
        draw.line((cx - sx * gap, cy, cx - sx * (gap + arm), cy), fill=color, width=3)
        draw.line((cx, cy - sy * gap, cx, cy - sy * (gap + arm)), fill=color, width=3)


def render_sheet(cards):
    sheet = Image.new("RGB", (A4_W, A4_H), (255, 252, 246))
    draw = ImageDraw.Draw(sheet)
    accent = _rgb(PERSONAS[0]["theme"]["accent"])
    draw.rectangle((0, 0, A4_W, 18), fill=accent)
    title_font = _font(54, bold=True)
    sub_font = _font(28)
    title = "荆楚文创  ·  ArUco 一芯百壳换魂身份卡"
    title_box = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((A4_W - (title_box[2] - title_box[0])) / 2, 48), title, font=title_font, fill=accent)
    sub = "DICT_4X4_50    沿裁切线剪开    保留每张卡片中央白边"
    sub_box = draw.textbbox((0, 0), sub, font=sub_font)
    draw.text(((A4_W - (sub_box[2] - sub_box[0])) / 2, 122), sub, font=sub_font, fill=(70, 88, 82))

    gap_x, gap_y = 64, 36
    origin_x = (A4_W - CARD_W * 2 - gap_x) // 2
    origin_y = 214
    for index, persona_id in enumerate((0, 1, 2, 3)):
        col, row = index % 2, index // 2
        x = origin_x + col * (CARD_W + gap_x)
        y = origin_y + row * (CARD_H + gap_y)
        sheet.paste(cards[persona_id], (x, y))
        _crop_marks(draw, x, y, CARD_W, CARD_H)
    foot = "知途慧伴  ·  摄像头正对黑白码  ·  约 15–40 cm 可稳定换魂"
    foot_font = _font(26)
    foot_box = draw.textbbox((0, 0), foot, font=foot_font)
    draw.text(((A4_W - (foot_box[2] - foot_box[0])) / 2, A4_H - 78), foot, font=foot_font, fill=accent)
    return sheet


def _verify(path, expected_ids):
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
    detector = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())
    _corners, ids, _rejected = detector.detectMarkers(image)
    found = [] if ids is None else sorted(int(item) for item in ids.flatten())
    if found != sorted(expected_ids):
        raise RuntimeError(f"{path.name} detected {found}, expected {sorted(expected_ids)}")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cards = {persona_id: render_card(persona_id) for persona_id in PERSONAS}
    written = []
    for persona_id, name in FILES.items():
        path = OUT_DIR / name
        cards[persona_id].save(path, "PNG", dpi=(300, 300))
        _verify(path, [persona_id])
        written.append(path)
    sheet_path = OUT_DIR / "aruco_sheet_a4.png"
    render_sheet(cards).save(sheet_path, "PNG", dpi=(300, 300))
    _verify(sheet_path, [0, 1, 2, 3])
    written.append(sheet_path)
    for path in written:
        print(f"{path}  ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
