#!/usr/bin/env python3
import argparse
import asyncio
import json
import math
import os
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path

import edge_tts
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output_short"
AUDIO_DIR = OUT / "audio"
FRAMES_DIR = OUT / "frames"
VIDEO_DIR = OUT / "video"
TMP_DIR = OUT / "tmp"

W, H, FPS = 1080, 1920, 30

PAL = {
    "sky_top": (88, 120, 210),
    "sky_bot": (235, 190, 150),
    "court_red": (186, 72, 62),
    "court_dark": (140, 48, 44),
    "court_line": (245, 240, 232),
    "wall": (210, 205, 198),
    "wall_dark": (150, 145, 140),
    "ink": (28, 26, 34),
    "white": (255, 255, 255),
    "skin": (247, 224, 210),
    "hair": (245, 248, 255),
    "hair_shadow": (200, 210, 230),
    "eye_blue": (66, 150, 255),
    "eye_silver": (210, 225, 245),
    "jacket_red": (210, 45, 55),
    "jacket_red_dark": (150, 30, 38),
    "jacket_white": (245, 245, 245),
    "shadow": (0, 0, 0),
    "accent": (255, 210, 80),
    "speed": (180, 225, 255),
}


def run(cmd, check=True):
    p = subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{p.stderr}")
    return p


def ensure_dirs():
    for d in [AUDIO_DIR, FRAMES_DIR, VIDEO_DIR, TMP_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def load_font(size, bold=False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


FONT_SUB = None
FONT_SMALL = None
FONT_TITLE = None
FONT_BIG = None


def init_fonts():
    global FONT_SUB, FONT_SMALL, FONT_TITLE, FONT_BIG
    FONT_SUB = load_font(74, bold=True)
    FONT_SMALL = load_font(38, bold=True)
    FONT_TITLE = load_font(46, bold=True)
    FONT_BIG = load_font(96, bold=True)


def ffprobe_duration(path):
    p = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)])
    try:
        return max(0.2, float(p.stdout.strip()))
    except Exception:
        return 3.0


def lerp(a, b, t):
    return a + (b - a) * t


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def ease_out(t):
    t = clamp(t, 0.0, 1.0)
    return 1 - (1 - t) * (1 - t)


def wrap_text(draw, text, font, max_width):
    words = text.split()
    lines, line = [], ""
    for w in words:
        test = (line + " " + w).strip()
        bb = draw.textbbox((0, 0), test, font=font)
        if bb[2] - bb[0] <= max_width or not line:
            line = test
        else:
            lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines


def draw_subtitle(draw, text):
    if not text:
        return
    max_w = int(W * 0.90)
    lines = wrap_text(draw, text, FONT_SUB, max_w)
    if len(lines) > 4:
        lines = lines[:4]
        lines[-1] = lines[-1].rstrip(".!?, ") + "..."
    line_h = (draw.textbbox((0, 0), "Ag", font=FONT_SUB)[3] - draw.textbbox((0, 0), "Ag", font=FONT_SUB)[1]) + 18
    block_h = len(lines) * line_h
    y = int(H * 0.53) - block_h // 2
    for line in lines:
        bb = draw.textbbox((0, 0), line, font=FONT_SUB)
        x = (W - (bb[2] - bb[0])) // 2 - bb[0]
        yy = y - bb[1]
        # contorno grosso para legibilidade sem fundo (sem caixa preta)
        for dx in (-3, 0, 3):
            for dy in (-3, 0, 3):
                if dx == 0 and dy == 0:
                    continue
                draw.text((x + dx, yy + dy), line, font=FONT_SUB, fill=(0, 0, 0))
        draw.text((x, yy), line, font=FONT_SUB, fill=PAL["white"], stroke_width=8, stroke_fill=(0, 0, 0))
        y += line_h


def vertical_gradient(draw, top, bot):
    for y in range(H):
        t = y / max(1, H - 1)
        c = (int(lerp(top[0], bot[0], t)), int(lerp(top[1], bot[1], t)), int(lerp(top[2], bot[2], t)))
        draw.line([(0, y), (W, y)], fill=c)


def draw_speed_lines(draw, cx, cy, intensity=1.0, color=(255, 255, 255), seed=77):
    rnd = random.Random(seed)
    n = int(36 * intensity)
    for _ in range(n):
        ang = rnd.uniform(0, math.pi * 2)
        r1 = rnd.uniform(180, 420)
        r2 = r1 + rnd.uniform(180, 620)
        x1 = cx + math.cos(ang) * r1
        y1 = cy + math.sin(ang) * r1
        x2 = cx + math.cos(ang) * r2
        y2 = cy + math.sin(ang) * r2
        alpha = int(rnd.uniform(50, 140) * intensity)
        w = rnd.choice([2, 3, 4])
        draw.line([(x1, y1), (x2, y2)], fill=(*color, alpha), width=w)


def draw_court(draw, t, shake=0, mood="day"):
    if mood == "impact":
        vertical_gradient(draw, (70, 80, 110), (180, 120, 100))
    elif mood == "slowmo":
        vertical_gradient(draw, (95, 110, 170), (170, 190, 220))
    elif mood == "shock":
        vertical_gradient(draw, (55, 65, 100), (120, 105, 120))
    else:
        vertical_gradient(draw, PAL["sky_top"], PAL["sky_bot"])

    ox = int(math.sin(t * 45) * shake)
    oy = int(math.cos(t * 55) * shake * 0.5)

    wall_y = int(H * 0.56)
    draw.rectangle([0 + ox, 0 + oy, W + ox, wall_y + oy], fill=PAL["wall"])
    for yy in range(120, wall_y, 60):
        draw.line([(0, yy + oy), (W, yy + oy)], fill=(190, 185, 178), width=2)
        off = 40 if (yy // 60) % 2 == 0 else 0
        for xx in range(-40 + off, W + 80, 120):
            draw.line([(xx + ox, yy + oy), (xx + ox, yy + 60 + oy)], fill=(190, 185, 178), width=2)

    # faixa superior
    draw.rectangle([0 + ox, int(H * 0.16) + oy, W + ox, int(H * 0.23) + oy], fill=(70, 90, 140))
    draw.rectangle([0 + ox, int(H * 0.23) + oy, W + ox, int(H * 0.24) + oy], fill=(255, 255, 255, 60))
    # placa "ED. FISICA"
    txt = "EDUCAÇÃO FÍSICA"
    bb = draw.textbbox((0, 0), txt, font=FONT_SMALL)
    tw = bb[2] - bb[0]
    draw.text((W // 2 - tw // 2 + ox, int(H * 0.18) + oy), txt, font=FONT_SMALL, fill=(245, 245, 245))

    floor_top = wall_y
    draw.polygon([(-50 + ox, H + oy), (W + 50 + ox, H + oy), (W - 120 + ox, floor_top + oy), (120 + ox, floor_top + oy)], fill=PAL["court_red"])
    for i in range(12):
        yy = floor_top + int((H - floor_top) * (i / 12) ** 1.25)
        draw.line([(0, yy + oy), (W, yy + oy)], fill=PAL["court_dark"], width=2)
    draw.line([(W // 2 + ox, floor_top + oy), (W // 2 + ox, H + oy)], fill=PAL["court_line"], width=6)
    draw.line([(120 + ox, floor_top + oy), (W - 120 + ox, floor_top + oy)], fill=PAL["court_line"], width=6)
    draw.arc([W // 2 - 260 + ox, floor_top + 80 + oy, W // 2 + 260 + ox, floor_top + 600 + oy], 0, 180, fill=PAL["court_line"], width=5)
    draw.ellipse([W // 2 - 160 + ox, int(H * 0.72) + oy, W // 2 + 160 + ox, int(H * 0.88) + oy], outline=PAL["court_line"], width=5)

    hoop_y = int(H * 0.30) + oy
    hoop_x = W // 2 + ox
    draw.rectangle([hoop_x - 8, hoop_y, hoop_x + 8, hoop_y + 170], fill=(160, 160, 160))
    draw.rectangle([hoop_x - 90, hoop_y - 60, hoop_x + 90, hoop_y + 10], fill=(230, 230, 230), outline=(180, 180, 180))
    draw.rectangle([hoop_x - 45, hoop_y - 40, hoop_x + 45, hoop_y + 2], outline=(200, 60, 60), width=3)
    draw.ellipse([hoop_x - 55, hoop_y + 30, hoop_x + 55, hoop_y + 70], outline=(240, 90, 50), width=5)
    for i in range(-4, 5):
        draw.line([(hoop_x + i * 10, hoop_y + 50), (hoop_x + i * 6, hoop_y + 110)], fill=(240, 240, 240), width=2)

def draw_ball(draw, x, y, r, motion_blur=False, dx=0, dy=0, alpha=255):
    if motion_blur:
        for i in range(1, 7):
            a = int(70 - i * 10)
            bx = x - int(dx * i * 0.10)
            by = y - int(dy * i * 0.10)
            rr = int(r * (1 - i * 0.03))
            draw.ellipse([bx - rr, by - rr, bx + rr, by + rr], fill=(255, 140, 60, max(0, a)))
    draw.ellipse([x - r - 4, y - r - 2, x + r + 4, y + r + 10], fill=(0, 0, 0, 60))
    draw.ellipse([x - r, y - r, x + r, y + r], fill=(235, 110, 40), outline=(110, 45, 15), width=4)
    draw.arc([x - r, y - r, x + r, y + r], 20, 200, fill=(80, 35, 15), width=4)
    draw.arc([x - r, y - r, x + r, y + r], 200, 380, fill=(80, 35, 15), width=4)
    draw.line([(x - r + 4, y), (x + r - 4, y)], fill=(80, 35, 15), width=4)
    draw.line([(x, y - r + 4), (x, y + r - 4)], fill=(80, 35, 15), width=4)
    draw.ellipse([x - r // 2, y - r // 2, x - r // 6, y - r // 6], fill=(255, 200, 140, 150))


def draw_character(draw, cx, cy, t, pose="idle", silver_eyes=False, emotion="neutral", look_x=0, look_y=0, scale=1.0):
    """Protagonista oficial Fator Impossível (cartoon expressivo)."""
    def S(v):
        return int(v * scale)

    head_r = S(92)
    body_w = S(120)
    body_h = S(210)
    shoulder_y = cy + head_r * 2 + S(20)
    hip_y = shoulder_y + body_h
    leg_len = S(190)

    bob = math.sin(t * 4) * S(3)
    if pose in ("shock", "ready"):
        bob = math.sin(t * 6) * S(2)
    if pose == "slowmo_dodge":
        bob = 0

    sy = shoulder_y + bob
    hy = hip_y + bob
    head_cy = cy + head_r + bob

    shadow_w = S(170)
    feet_y = hy + leg_len
    draw.ellipse([cx - shadow_w, feet_y - S(10), cx + shadow_w, feet_y + S(40)], fill=(0, 0, 0, 70))

    lean = 0
    arm_l = (-S(120), S(130))
    arm_r = (S(120), S(130))
    leg_spread = S(55)

    if pose == "idle":
        lean = 0
    elif pose == "ready":
        lean = -S(10)
        arm_l = (-S(145), S(105))
        arm_r = (S(130), S(95))
        leg_spread = S(75)
    elif pose == "shock":
        lean = -S(5)
        arm_l = (-S(155), S(35))
        arm_r = (S(155), S(35))
        leg_spread = S(75)
    elif pose == "slowmo_dodge":
        lean = S(45)
        arm_l = (-S(160), S(130))
        arm_r = (S(50), S(165))
        leg_spread = S(90)
        head_cy += S(28)
        sy += S(32)
        hy += S(32)
    elif pose == "confident":
        arm_l = (-S(90), S(150))
        arm_r = (S(95), S(80))
        leg_spread = S(60)

    sx = cx + lean

    def limb(x0, y0, x1, y1, fill, w):
        draw.line([(x0, y0), (x1, y1)], fill=(0, 0, 0), width=w + S(10), joint="curve")
        draw.line([(x0, y0), (x1, y1)], fill=fill, width=w, joint="curve")

    # pernas
    knee_l = (sx - leg_spread + S(10), hy + leg_len * 0.55)
    knee_r = (sx + leg_spread - S(10), hy + leg_len * 0.55)
    foot_l = (sx - leg_spread - S(10), hy + leg_len)
    foot_r = (sx + leg_spread + S(20), hy + leg_len)
    if pose == "slowmo_dodge":
        knee_l = (sx - leg_spread - S(15), hy + leg_len * 0.58)
        foot_l = (sx - leg_spread - S(45), hy + leg_len)
        knee_r = (sx + leg_spread + S(30), hy + leg_len * 0.45)
        foot_r = (sx + leg_spread + S(55), hy + leg_len)

    limb(sx - S(25), hy, *knee_l, (55, 70, 110), S(26))
    limb(*knee_l, *foot_l, (55, 70, 110), S(24))
    limb(sx + S(25), hy, *knee_r, (55, 70, 110), S(26))
    limb(*knee_r, *foot_r, (55, 70, 110), S(24))

    for fx, fy in [foot_l, foot_r]:
        draw.rounded_rectangle([fx - S(42), fy - S(18), fx + S(42), fy + S(18)], radius=S(10), fill=(245, 245, 245), outline=(0, 0, 0), width=4)
        draw.line([(fx - S(20), fy - S(2)), (fx + S(25), fy - S(2))], fill=(210, 45, 55), width=4)

    # jaqueta college vermelha
    jacket = PAL["jacket_red"]
    jacket_d = PAL["jacket_red_dark"]
    draw.rounded_rectangle([sx - body_w - S(8), sy - S(10), sx + body_w + S(8), hy + S(10)], radius=S(40), fill=(0, 0, 0))
    draw.rounded_rectangle([sx - body_w, sy, sx + body_w, hy], radius=S(34), fill=jacket, outline=(0, 0, 0), width=5)

    stripe_y = sy + S(95)
    draw.rectangle([sx - body_w, stripe_y, sx + body_w, stripe_y + S(26)], fill=PAL["jacket_white"])
    draw.line([(sx - body_w, stripe_y), (sx + body_w, stripe_y)], fill=(0, 0, 0), width=3)
    draw.line([(sx - body_w, stripe_y + S(26)), (sx + body_w, stripe_y + S(26))], fill=(0, 0, 0), width=3)
    draw.line([(sx, sy + S(20)), (sx, hy - S(10))], fill=jacket_d, width=4)
    draw.polygon([(sx - S(30), sy + S(5)), (sx, sy + S(55)), (sx + S(30), sy + S(5))], fill=PAL["jacket_white"], outline=(0, 0, 0))
    draw.rounded_rectangle([sx - S(78), sy + S(140), sx - S(20), sy + S(185)], radius=S(8), outline=(120, 25, 30), width=3)
    draw.rounded_rectangle([sx + S(20), sy + S(140), sx + S(78), sy + S(185)], radius=S(8), outline=(120, 25, 30), width=3)

    # mangas brancas + mãos
    sh_l = (sx - body_w + S(18), sy + S(35))
    sh_r = (sx + body_w - S(18), sy + S(35))
    hand_l = (sx + arm_l[0], sy + arm_l[1])
    hand_r = (sx + arm_r[0], sy + arm_r[1])
    limb(*sh_l, *hand_l, PAL["jacket_white"], S(28))
    limb(*sh_r, *hand_r, PAL["jacket_white"], S(28))
    for hx, hyh in [hand_l, hand_r]:
        draw.ellipse([hx - S(28), hyh - S(28), hx + S(28), hyh + S(28)], fill=PAL["jacket_white"], outline=(0, 0, 0), width=4)
        draw.line([(hx - S(20), hyh - S(20)), (hx + S(20), hyh - S(20))], fill=jacket, width=5)
        draw.ellipse([hx - S(22), hyh - S(18), hx + S(22), hyh + S(26)], fill=PAL["skin"], outline=(0, 0, 0), width=4)

    # pescoço + cabeça
    neck_y = sy - S(10)
    draw.rectangle([sx - S(28), neck_y - S(25), sx + S(28), neck_y + S(30)], fill=PAL["skin"], outline=(0, 0, 0), width=3)
    draw.ellipse([sx - head_r - S(6), head_cy - head_r - S(6), sx + head_r + S(6), head_cy + head_r + S(6)], fill=(0, 0, 0))
    draw.ellipse([sx - head_r, head_cy - head_r, sx + head_r, head_cy + head_r], fill=PAL["skin"], outline=(0, 0, 0), width=4)

    # cabelo branco espetado (fica acima das sobrancelhas, nunca cobre os olhos)
    hair_base_y = head_cy - head_r + S(28)
    spikes = [
        [(sx - S(62), hair_base_y + S(10)), (sx - S(108), hair_base_y - S(85)), (sx - S(18), hair_base_y - S(4))],
        [(sx - S(34), hair_base_y - S(6)), (sx - S(50), hair_base_y - S(128)), (sx + S(14), hair_base_y - S(12))],
        [(sx - S(8), hair_base_y - S(14)), (sx + S(14), hair_base_y - S(142)), (sx + S(50), hair_base_y - S(6))],
        [(sx + S(24), hair_base_y - S(4)), (sx + S(82), hair_base_y - S(110)), (sx + S(80), hair_base_y + S(8))],
        [(sx + S(56), hair_base_y + S(8)), (sx + S(120), hair_base_y - S(72)), (sx + S(96), hair_base_y + S(22))],
    ]
    for sp in spikes:
        draw.polygon(sp, fill=PAL["hair"])
        draw.line(sp + [sp[0]], fill=(0, 0, 0), width=4, joint="curve")

    arc_pts = []
    for deg in range(180, 361, 12):
        r = math.radians(deg)
        arc_pts.append((sx + math.cos(r) * (head_r + S(2)), head_cy + math.sin(r) * (head_r + S(2))))
    inner_pts = [
        (sx + head_r - S(6), head_cy - S(10)),
        (sx + head_r - S(16), head_cy - S(58)),
        (sx + S(56), head_cy - S(76)),
        (sx + S(28), head_cy - S(60)),
        (sx + S(4), head_cy - S(80)),
        (sx - S(20), head_cy - S(60)),
        (sx - S(52), head_cy - S(76)),
        (sx - head_r + S(16), head_cy - S(58)),
        (sx - head_r + S(6), head_cy - S(10)),
    ]
    cap = arc_pts + inner_pts
    draw.polygon(cap, fill=PAL["hair"])
    draw.line(cap + [cap[0]], fill=(0, 0, 0), width=4, joint="curve")
    for mx in (-S(35), S(4), S(40)):
        draw.line([(sx + mx, head_cy - head_r + S(16)), (sx + mx + S(10), head_cy - head_r - S(26))], fill=PAL["hair_shadow"], width=3)

    # orelhas
    for ex in (-1, 1):
        ear_x = sx + ex * (head_r - S(2))
        ear_y = head_cy + S(5)
        draw.ellipse([ear_x - S(14), ear_y - S(18), ear_x + S(14), ear_y + S(18)], fill=PAL["skin"], outline=(0, 0, 0), width=3)

    # olhos
    eye_y = head_cy - S(5)
    eye_dx = S(34)
    pupil_col = PAL["eye_silver"] if silver_eyes else PAL["eye_blue"]
    pupil_dark = (140, 170, 200) if silver_eyes else (20, 70, 160)
    for side in (-1, 1):
        ex = sx + side * eye_dx + look_x
        ey = eye_y + look_y
        ew = S(22) + (S(5) if emotion == "shock" else 0)
        eh = S(28) + (S(7) if emotion == "shock" else 0)
        draw.ellipse([ex - ew - S(3), ey - eh - S(3), ex + ew + S(3), ey + eh + S(3)], fill=(0, 0, 0))
        draw.ellipse([ex - ew, ey - eh, ex + ew, ey + eh], fill=(255, 255, 255))
        ir = S(16) + (S(3) if emotion in ("shock", "focus") else 0)
        draw.ellipse([ex - ir, ey - ir + S(2), ex + ir, ey + ir + S(2)], fill=pupil_col, outline=pupil_dark, width=3)
        pr = S(8) + (S(2) if emotion == "shock" else 0)
        draw.ellipse([ex - pr, ey - pr + S(2), ex + pr, ey + pr + S(2)], fill=(10, 20, 30))
        draw.ellipse([ex - S(8), ey - S(10), ex - S(2), ey - S(4)], fill=(255, 255, 255))
        draw.ellipse([ex + S(3), ey + S(5), ex + S(7), ey + S(9)], fill=(255, 255, 255, 180))
        # brilho prateado extra
        if silver_eyes:
            draw.ellipse([ex - ir - S(6), ey - ir - S(4), ex + ir + S(6), ey + ir + S(8)], outline=(220, 240, 255, 160), width=2)

    # sobrancelhas
    brow_y = eye_y - S(40)
    for side in (-1, 1):
        bx = sx + side * eye_dx
        if emotion == "shock":
            draw.arc([bx - S(30), brow_y - S(18), bx + S(30), brow_y + S(18)], 200, 340, fill=(0, 0, 0), width=5)
        elif emotion == "focus":
            draw.line([(bx - S(26), brow_y + S(4)), (bx + S(26), brow_y + S(2))], fill=(0, 0, 0), width=5)
        elif emotion == "smirk":
            if side == -1:
                draw.line([(bx - S(26), brow_y + S(6)), (bx + S(26), brow_y - S(2))], fill=(0, 0, 0), width=5)
            else:
                draw.arc([bx - S(28), brow_y - S(10), bx + S(28), brow_y + S(18)], 200, 340, fill=(0, 0, 0), width=4)
        elif emotion == "serious":
            draw.line([(bx - S(24), brow_y + S(2)), (bx + S(24), brow_y + S(2))], fill=(0, 0, 0), width=5)
        else:
            draw.line([(bx - S(24), brow_y), (bx + S(24), brow_y - S(4))], fill=(0, 0, 0), width=5)

    # nariz e boca
    nose_y = head_cy + S(18)
    draw.line([(sx + S(2), eye_y + S(18)), (sx - S(6), nose_y + S(10))], fill=(120, 80, 70), width=3)
    draw.line([(sx - S(6), nose_y + S(10)), (sx + S(6), nose_y + S(12))], fill=(120, 80, 70), width=3)
    mouth_y = head_cy + S(48)
    if emotion == "shock":
        draw.ellipse([sx - S(18), mouth_y - S(8), sx + S(18), mouth_y + S(28)], fill=(90, 30, 40), outline=(0, 0, 0), width=3)
        draw.ellipse([sx - S(10), mouth_y + S(10), sx + S(10), mouth_y + S(24)], fill=(200, 80, 90))
    elif emotion == "smirk":
        draw.arc([sx - S(22), mouth_y - S(10), sx + S(22), mouth_y + S(18)], 10, 170, fill=(0, 0, 0), width=4)
    elif emotion == "serious":
        draw.line([(sx - S(20), mouth_y + S(4)), (sx + S(20), mouth_y + S(2))], fill=(0, 0, 0), width=4)
    elif emotion == "focus":
        draw.line([(sx - S(16), mouth_y + S(4)), (sx + S(16), mouth_y + S(4))], fill=(0, 0, 0), width=3)
    else:
        draw.arc([sx - S(20), mouth_y - S(10), sx + S(20), mouth_y + S(16)], 20, 160, fill=(0, 0, 0), width=4)

    return {"hand_r": hand_r, "hand_l": hand_l, "head": (sx, head_cy)}


def draw_cleitinho(draw, cx, cy, t, pose="idle", emotion="smirk", scale=1.0):
    """Adversário genérico (Cleitinho)."""
    def S(v): return int(v * scale)
    head_r = S(82)
    body_w = S(110)
    body_h = S(200)
    sy = cy + head_r * 2 + S(18)
    hy = sy + body_h
    leg_len = S(180)
    bob = math.sin(t * 4) * S(2)
    sy += bob; hy += bob; head_cy = cy + head_r + bob
    feet_y = hy + leg_len
    draw.ellipse([cx - S(150), feet_y - S(8), cx + S(150), feet_y + S(35)], fill=(0, 0, 0, 60))

    def limb(x0, y0, x1, y1, fill, w):
        draw.line([(x0, y0), (x1, y1)], fill=(0, 0, 0), width=w + S(10), joint="curve")
        draw.line([(x0, y0), (x1, y1)], fill=fill, width=w, joint="curve")

    leg_spread = S(60)
    knee_l = (cx - leg_spread, hy + leg_len * 0.55)
    foot_l = (cx - leg_spread - S(10), hy + leg_len)
    knee_r = (cx + leg_spread, hy + leg_len * 0.55)
    foot_r = (cx + leg_spread + S(10), hy + leg_len)
    if pose == "kick":
        knee_r = (cx + S(120), hy + S(50))
        foot_r = (cx + S(250), hy - S(40))
        knee_l = (cx - S(75), hy + leg_len * 0.55)
        foot_l = (cx - S(100), hy + leg_len)
    limb(cx - S(20), hy, *knee_l, (50, 60, 90), S(24))
    limb(*knee_l, *foot_l, (50, 60, 90), S(22))
    limb(cx + S(20), hy, *knee_r, (50, 60, 90), S(24))
    limb(*knee_r, *foot_r, (50, 60, 90), S(22))
    for fx, fy in [foot_l, foot_r]:
        draw.rounded_rectangle([fx - S(38), fy - S(16), fx + S(38), fy + S(16)], radius=S(10), fill=(60, 60, 65), outline=(0, 0, 0), width=3)

    draw.rounded_rectangle([cx - body_w, sy, cx + body_w, hy], radius=S(30), fill=(60, 140, 90), outline=(0, 0, 0), width=4)
    # numero
    num = "7"
    bb = draw.textbbox((0, 0), num, font=FONT_TITLE)
    draw.text((cx - (bb[2]-bb[0])//2, sy + S(60)), num, font=FONT_TITLE, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0,0,0))

    sh_l = (cx - body_w + S(15), sy + S(30))
    sh_r = (cx + body_w - S(15), sy + S(30))
    if pose == "kick":
        hand_l = (cx - S(170), sy + S(90))
        hand_r = (cx + S(120), sy - S(20))
    else:
        hand_l = (cx - S(130), sy + S(130))
        hand_r = (cx + S(130), sy + S(120))
    limb(*sh_l, *hand_l, (235, 200, 175), S(22))
    limb(*sh_r, *hand_r, (235, 200, 175), S(22))
    for hx, hyh in [hand_l, hand_r]:
        draw.ellipse([hx - S(20), hyh - S(16), hx + S(20), hyh + S(24)], fill=(235, 200, 175), outline=(0, 0, 0), width=3)

    draw.rectangle([cx - S(24), sy - S(30), cx + S(24), sy + S(20)], fill=(235, 200, 175), outline=(0, 0, 0), width=3)
    draw.ellipse([cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r], fill=(235, 200, 175), outline=(0, 0, 0), width=4)
    # cabelo castanho
    for sp in [[(cx - S(45), head_cy - head_r + S(20)), (cx - S(68), head_cy - head_r - S(32)), (cx - S(8), head_cy - head_r + S(10))],
               [(cx - S(12), head_cy - head_r + S(8)), (cx, head_cy - head_r - S(52)), (cx + S(36), head_cy - head_r + S(12))],
               [(cx + S(25), head_cy - head_r + S(15)), (cx + S(65), head_cy - head_r - S(28)), (cx + S(72), head_cy - head_r + S(22))]]:
        draw.polygon(sp, fill=(90, 55, 35))
        draw.line(sp + [sp[0]], fill=(0, 0, 0), width=3)
    cap = [(cx - head_r, head_cy - S(5)), (cx - head_r + S(2), head_cy - head_r // 2), (cx, head_cy - head_r - S(4)),
           (cx + head_r - S(2), head_cy - head_r // 2), (cx + head_r, head_cy - S(5)),
           (cx + head_r - S(5), head_cy - S(8)), (cx + head_r - S(10), head_cy - S(46)),
           (cx + S(30), head_cy - S(52)), (cx, head_cy - S(42)), (cx - S(28), head_cy - S(54)),
           (cx - head_r + S(10), head_cy - S(46)), (cx - head_r + S(5), head_cy - S(8))]
    draw.polygon(cap, fill=(90, 55, 35))
    draw.line(cap + [cap[0]], fill=(0, 0, 0), width=3)
    eye_y = head_cy - S(8)
    for side in (-1, 1):
        ex = cx + side * S(30)
        draw.ellipse([ex - S(12), eye_y - S(10), ex + S(12), eye_y + S(10)], fill=(255, 255, 255), outline=(0, 0, 0), width=2)
        draw.ellipse([ex - S(5) + side * S(2), eye_y - S(5), ex + S(5) + side * S(2), eye_y + S(5)], fill=(40, 25, 15))
    draw.line([(cx - S(55), eye_y - S(28)), (cx - S(10), eye_y - S(22))], fill=(0, 0, 0), width=4)
    draw.line([(cx + S(10), eye_y - S(22)), (cx + S(55), eye_y - S(28))], fill=(0, 0, 0), width=4)
    mouth_y = head_cy + S(40)
    if emotion == "shock":
        draw.ellipse([cx - S(18), mouth_y - S(5), cx + S(18), mouth_y + S(26)], fill=(90, 30, 40), outline=(0, 0, 0), width=3)
    else:
        draw.arc([cx - S(28), mouth_y - S(10), cx + S(28), mouth_y + S(24)], 10, 170, fill=(0, 0, 0), width=4)
    return {"foot_r": foot_r, "head": (cx, head_cy)}

def draw_crowd(draw, t, mood="normal"):
    base_y = int(H * 0.56)
    rnd = random.Random(33)
    for i in range(15):
        x = int(i * W / 14) + rnd.randint(-8, 8)
        h = rnd.randint(90, 160)
        w = rnd.randint(30, 55)
        col = (62, 68, 84) if mood != "shock" else (52, 56, 72)
        bob = int(math.sin(t * 8 + i) * 4) if mood == "shock" else 0
        # cabeça
        draw.ellipse([x - w // 2, base_y - h + bob, x + w // 2, base_y - h + w + bob], fill=col)
        # corpo
        draw.rounded_rectangle([x - w + 4, base_y - h + w - 8 + bob, x + w - 4, base_y + 10], radius=10, fill=col)
    if mood == "shock":
        marks = ["!", "?!", "!", "!!", "!?"]
        for i, m in enumerate(marks):
            x = 100 + i * 210
            y = base_y - 210 + int(math.sin(t * 7 + i) * 8)
            draw.text((x, y), m, font=FONT_TITLE, fill=(255, 230, 120), stroke_width=3, stroke_fill=(0, 0, 0))


def draw_impact_crack(draw, cx, cy, t):
    # rachadura/impacto na parede
    rnd = random.Random(9)
    for i in range(12):
        ang = rnd.uniform(0, math.pi * 2)
        length = rnd.uniform(40, 180)
        x2 = cx + math.cos(ang) * length
        y2 = cy + math.sin(ang) * length
        midx = cx + math.cos(ang) * length * 0.5 + rnd.uniform(-20, 20)
        midy = cy + math.sin(ang) * length * 0.5 + rnd.uniform(-20, 20)
        draw.line([(cx, cy), (midx, midy), (x2, y2)], fill=(80, 75, 70), width=4)
    draw.ellipse([cx - 45, cy - 35, cx + 45, cy + 35], fill=(120, 115, 110), outline=(70, 65, 60), width=4)
    # poeira
    for i in range(10):
        a = rnd.uniform(0, math.pi * 2)
        d = rnd.uniform(20, 120) * (0.5 + t * 0.2)
        px = cx + math.cos(a) * d
        py = cy + math.sin(a) * d
        r = rnd.uniform(4, 12)
        draw.ellipse([px - r, py - r, px + r, py + r], fill=(200, 195, 185, 140))


def draw_silver_flash(draw, alpha):
    if alpha <= 0:
        return
    overlay = Image.new("RGBA", (W, H), (200, 225, 255, int(clamp(alpha, 0, 120))))
    # applied by caller via composite; but we draw directly with alpha shapes
    draw.rectangle([0, 0, W, H], fill=(200, 225, 255, int(clamp(alpha, 0, 90))))


def compose_frame(scene, t, dur):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    action = scene.get("acao", "quadra")
    progress = clamp(t / max(0.001, dur), 0, 1)

    if action == "quadra":
        draw_court(draw, t, shake=0, mood="day")
        draw_crowd(draw, t, mood="normal")
        # protagonista entra/confiante
        draw_character(draw, int(W * 0.52), int(H * 0.34), t, pose="ready", emotion="serious", scale=0.95)
        # bola parada no meio
        draw_ball(draw, int(W * 0.52), int(H * 0.84), 38)

    elif action == "cleitinho_prepara":
        draw_court(draw, t, shake=0, mood="day")
        draw_crowd(draw, t, mood="normal")
        # protagonista ao fundo direita
        draw_character(draw, int(W * 0.68), int(H * 0.38), t, pose="ready", emotion="focus", look_x=-4, scale=0.75)
        # cleitinho em destaque preparando
        draw_cleitinho(draw, int(W * 0.38), int(H * 0.30), t, pose="idle", emotion="smirk", scale=1.05)
        # bola no pé
        draw_ball(draw, int(W * 0.56), int(H * 0.83), 44)
        # linhas de tensão
        if progress > 0.4:
            draw_speed_lines(draw, int(W * 0.56), int(H * 0.80), intensity=0.35, color=(255, 255, 200), seed=12)

    elif action == "chute":
        shake = 6 if progress > 0.25 else 0
        draw_court(draw, t, shake=shake, mood="impact")
        draw_crowd(draw, t, mood="normal")
        # cleitinho chutando
        draw_cleitinho(draw, int(W * 0.28), int(H * 0.32), t, pose="kick", emotion="smirk", scale=0.95)
        # protagonista no alvo
        draw_character(draw, int(W * 0.62), int(H * 0.34), t, pose="shock", emotion="shock", look_x=-10, scale=0.9)
        # bola voando supersônica em direção ao protagonista/centro
        p = clamp((progress - 0.15) / 0.75, 0, 1)
        p = ease_out(p)
        bx = int(lerp(W * 0.55, W * 0.58, p))
        by = int(lerp(H * 0.78, H * 0.46, p))
        br = int(lerp(42, 70, p))
        draw_ball(draw, bx, by, br, motion_blur=True, dx=60, dy=-220)
        draw_speed_lines(draw, bx, by, intensity=0.9, color=(255, 245, 200), seed=99)
        # texto de impacto
        if progress > 0.2:
            txt = "KABOOM!"
            bb = draw.textbbox((0, 0), txt, font=FONT_BIG)
            draw.text((W // 2 - (bb[2]-bb[0])//2, int(H*0.12)), txt, font=FONT_BIG, fill=(255, 220, 80), stroke_width=8, stroke_fill=(0,0,0))

    elif action == "olhos_prateados":
        draw_court(draw, t, shake=0, mood="slowmo")
        # close-up do protagonista
        draw_silver_flash(draw, 40 + 30 * math.sin(t * 3))
        draw_speed_lines(draw, int(W * 0.5), int(H * 0.45), intensity=0.25, color=(210, 235, 255), seed=55)
        # close grande
        draw_character(draw, int(W * 0.50), int(H * 0.28), t, pose="ready", silver_eyes=True, emotion="focus", look_x=-6, scale=1.55)
        # bola chegando em slowmo perto
        p = clamp(progress, 0, 1)
        bx = int(lerp(W * 0.15, W * 0.42, p))
        by = int(lerp(H * 0.30, H * 0.46, p))
        draw_ball(draw, bx, by, 55, motion_blur=True, dx=-120, dy=30)
        # label
        lbl = "INSTINTO SUPERIOR"
        bb = draw.textbbox((0, 0), lbl, font=FONT_TITLE)
        draw.text((W // 2 - (bb[2]-bb[0])//2, int(H*0.12)), lbl, font=FONT_TITLE, fill=(210, 235, 255), stroke_width=6, stroke_fill=(0,0,0))

    elif action == "desvio_lento":
        draw_court(draw, t, shake=0, mood="slowmo")
        draw_silver_flash(draw, 25)
        draw_speed_lines(draw, int(W * 0.55), int(H * 0.50), intensity=0.35, color=(220, 240, 255), seed=71)
        # protagonista desviando
        p = ease_out(clamp(progress / 0.8, 0, 1))
        cx = int(lerp(W * 0.52, W * 0.62, p))
        draw_character(draw, cx, int(H * 0.33), t, pose="slowmo_dodge", silver_eyes=True, emotion="focus", look_x=-12, scale=1.0)
        # bola passando muito perto do rosto
        bp = clamp(progress, 0, 1)
        bx = int(lerp(-80, W + 120, bp))
        by = int(lerp(H * 0.44, H * 0.42, bp))
        draw_ball(draw, bx, by, 60, motion_blur=True, dx=-260, dy=-10)
        # trilha
        for i in range(8):
            tt = clamp(bp - i*0.03, 0, 1)
            tx = int(lerp(-80, W + 120, tt))
            ty = int(lerp(H * 0.44, H * 0.42, tt))
            a = max(0, 80 - i*10)
            draw.ellipse([tx-10, ty-10, tx+10, ty+10], fill=(255, 160, 80, a))
        # texto
        txt = "MILÍMETROS..."
        bb = draw.textbbox((0, 0), txt, font=FONT_TITLE)
        draw.text((W // 2 - (bb[2]-bb[0])//2, int(H*0.82)), txt, font=FONT_TITLE, fill=(255, 255, 255), stroke_width=6, stroke_fill=(0,0,0))

    elif action == "impacto_fundo":
        shake = 10 * (1 - progress)
        draw_court(draw, t, shake=shake, mood="impact")
        draw_crowd(draw, t, mood="normal")
        # protagonista de pé na frente, calmo
        draw_character(draw, int(W * 0.52), int(H * 0.36), t, pose="ready", silver_eyes=True, emotion="serious", look_x=0, scale=0.9)
        # impacto na parede atrás
        impact_x, impact_y = int(W * 0.52), int(H * 0.36)
        if progress < 0.2:
            # bola chegando na parede
            bp = progress / 0.2
            bx = int(lerp(W*0.52, impact_x, bp))
            by = int(lerp(H*0.45, impact_y, bp))
            draw_ball(draw, bx, by, 50, motion_blur=True, dx=0, dy=-180)
        else:
            draw_impact_crack(draw, impact_x, impact_y, progress)
            # bola quicando no chão
            bp = clamp((progress - 0.2) / 0.8, 0, 1)
            bx = int(lerp(impact_x, W*0.25, bp))
            by = int(lerp(impact_y + 40, H*0.84, ease_out(bp)))
            draw_ball(draw, bx, by, 38)
        # ondas de impacto
        if 0.2 <= progress < 0.7:
            rp = (progress - 0.2) / 0.5
            rad = int(30 + rp * 220)
            alpha = int(180 * (1-rp))
            draw.ellipse([impact_x-rad, impact_y-rad*0.7, impact_x+rad, impact_y+rad*0.7], outline=(255, 230, 150, alpha), width=5)

    elif action == "choque_turma":
        draw_court(draw, t, shake=0, mood="shock")
        draw_crowd(draw, t, mood="shock")
        # cleitinho chocado
        draw_cleitinho(draw, int(W * 0.28), int(H * 0.36), t, pose="idle", emotion="shock", scale=0.85)
        # protagonista imóvel
        draw_character(draw, int(W * 0.66), int(H * 0.36), t, pose="idle", silver_eyes=True, emotion="serious", scale=0.9)
        # marcas de choque
        for i, (tx, ty, txt) in enumerate([(W*0.18, H*0.20, "???"), (W*0.72, H*0.18, "!!!"), (W*0.45, H*0.14, "COMO?!")]):
            yy = int(ty + math.sin(t*5+i)*6)
            draw.text((int(tx), yy), txt, font=FONT_TITLE, fill=(255, 235, 120), stroke_width=5, stroke_fill=(0,0,0))

    elif action == "close_final":
        draw_court(draw, t, shake=0, mood="day")
        # fade do brilho prateado
        silver = 1.0 - ease_out(clamp(progress / 0.6, 0, 1))
        if silver > 0.05:
            draw_silver_flash(draw, 50 * silver)
        draw_speed_lines(draw, int(W*0.5), int(H*0.45), intensity=0.15*(1-progress), color=(220,235,255), seed=88)
        # close final no protagonista
        draw_character(draw, int(W * 0.50), int(H * 0.28), t, pose="confident", silver_eyes=(silver > 0.3), emotion="serious", look_x=0, scale=1.6)
        # vinheta dramática
        vign = 120
        for i in range(vign):
            a = int(120 * (i / vign))
            draw.rectangle([0, i, W, i+1], fill=(0,0,0,a//3))
            draw.rectangle([0, H-i-1, W, H-i], fill=(0,0,0,a//2))

    else:
        draw_court(draw, t, shake=0, mood="day")
        draw_character(draw, int(W*0.5), int(H*0.34), t, pose="idle", emotion="neutral", scale=1.0)

    # legenda grande sincronizada no centro, sem caixa preta
    sub_text = scene.get("_current_subtitle", "")
    draw_subtitle(draw, sub_text)

    # fade in/out curto (evita piscar preto pesado entre cenas)
    fade = 0.20
    if t < fade:
        a = int(210 * (1 - t / fade))
        draw.rectangle([0, 0, W, H], fill=(0, 0, 0, a))
    elif t > dur - fade:
        a = int(210 * (1 - (dur - t) / fade))
        draw.rectangle([0, 0, W, H], fill=(0, 0, 0, a))

    return img.convert("RGB")


VOICE_OFFSET = 0.22


@dataclass
class SceneMedia:
    index: int
    scene: dict
    audio_path: Path
    audio_duration: float
    duration: float
    num_frames: int
    subtitles: list  # lista de (start_s, end_s, texto) em tempo do vídeo


def split_sentences_fallback(text, audio_dur):
    parts, cur = [], ""
    for ch in text.strip():
        cur += ch
        if ch in ".!?":
            s = cur.strip()
            if s:
                parts.append(s)
            cur = ""
    if cur.strip():
        parts.append(cur.strip())
    if not parts:
        parts = [text.strip()]
    weights = [max(5, len(p)) for p in parts]
    wsum = sum(weights)
    cues = []
    acc = 0.08
    avail = max(0.5, audio_dur - 0.15)
    for p, w in zip(parts, weights):
        span = avail * (w / wsum)
        cues.append((acc, acc + span, p))
        acc += span
    return cues


async def synthesize(text, voice, rate, out_path, pitch="+0Hz"):
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    raw_boundaries = []
    with open(out_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "SentenceBoundary":
                start = float(chunk.get("offset", 0)) / 10_000_000.0
                dur = float(chunk.get("duration", 0)) / 10_000_000.0
                raw_boundaries.append((chunk.get("text", "").strip(), start, start + dur))

    audio_dur = ffprobe_duration(out_path)
    cues = []
    for txt, st, en in raw_boundaries:
        en = max(st + 0.4, min(en + 0.08, audio_dur))
        cues.append((max(0.0, st - 0.05), en, txt))
    if not cues:
        cues = split_sentences_fallback(text, audio_dur)
    return cues


def build_subtitle_timeline(scene, cues, audio_dur):
    """Constrói janelas de legenda alinhadas às frases faladas (SentenceBoundary)."""
    leg = scene.get("legenda", [])
    if not isinstance(leg, list) or not leg:
        leg = [c[2] for c in cues]
    # junta frases curtas em pares para legendas de 2 linhas
    merged = []
    for item in leg:
        item = item.strip()
        if not item:
            continue
        merged.append(item)
    if len(merged) == 1 and cues:
        merged = [c[2] for c in cues]

    sub = []
    if cues and len(merged) % len(cues) == 0:
        k = len(merged) // len(cues)
        pos = 0
        for c_start, c_end, _ in cues:
            group = merged[pos:pos + k]
            pos += k
            span = max(0.2, c_end - c_start)
            for i, g in enumerate(group):
                st = c_start + span * (i / k)
                en = c_start + span * ((i + 1) / k) + 0.06
                sub.append((st + VOICE_OFFSET, en + VOICE_OFFSET, g))
    elif cues:
        speech_st = cues[0][0]
        speech_en = cues[-1][1]
        span = max(0.5, speech_en - speech_st)
        weights = [max(3, len(g)) for g in merged]
        wsum = sum(weights)
        acc = speech_st
        for g, w in zip(merged, weights):
            w_dur = span * (w / wsum)
            sub.append((acc + VOICE_OFFSET, acc + w_dur + VOICE_OFFSET + 0.04, g))
            acc += w_dur
    else:
        sub = [(VOICE_OFFSET, VOICE_OFFSET + audio_dur, g) for g in merged]

    return [(max(0.0, st), min(st + 20, en), txt) for st, en, txt in sub]


def subtitle_at(subtitles, t):
    for st, en, txt in subtitles:
        if st <= t < en:
            return txt
    return ""


def synthesize_cached(scene, voice, rate, pitch):
    idx = int(scene["id"])
    audio_path = AUDIO_DIR / f"scene_{idx:02d}.mp3"
    meta_path = AUDIO_DIR / f"scene_{idx:02d}.json"
    key = {"text": scene["narracao"], "voice": voice, "rate": rate, "pitch": pitch}

    cached = None
    if audio_path.exists() and audio_path.stat().st_size > 0 and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if all(meta.get(k) == v for k, v in key.items()) and meta.get("cues"):
                cached = meta["cues"]
        except Exception:
            cached = None

    if cached is None:
        cues = asyncio.run(synthesize(scene["narracao"], voice, rate, audio_path, pitch=pitch))
        meta = dict(key)
        meta["cues"] = cues
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        cues = [tuple(c) for c in cached]

    audio_dur = ffprobe_duration(audio_path)
    return audio_path, audio_dur, cues


def render_scene_video(sm: SceneMedia):
    scene = dict(sm.scene)
    idx = sm.index
    scene_dir = FRAMES_DIR / f"scene_{idx:02d}"
    if scene_dir.exists():
        for f in scene_dir.glob("frame_*.jpg"):
            f.unlink()
    scene_dir.mkdir(parents=True, exist_ok=True)

    total_frames = sm.num_frames
    dur = total_frames / FPS
    for frame_i in range(total_frames):
        t = frame_i / FPS
        scene["_current_subtitle"] = subtitle_at(sm.subtitles, t)
        img = compose_frame(scene, t, dur)
        img.save(scene_dir / f"frame_{frame_i:05d}.jpg", quality=92)

    segment_path = TMP_DIR / f"scene_{idx:02d}.mp4"
    delay_ms = int(round(VOICE_OFFSET * 1000))
    cmd = [
        "ffmpeg", "-y",
        "-framerate", str(FPS),
        "-i", str(scene_dir / "frame_%05d.jpg"),
        "-i", str(sm.audio_path),
        "-vf", f"scale={W}:{H},format=yuv420p",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-r", str(FPS),
        "-c:a", "aac",
        "-b:a", "192k",
        "-af", f"adelay={delay_ms}:all=1,apad",
        "-t", f"{dur:.4f}",
        "-frames:v", str(total_frames),
        "-movflags", "+faststart",
        str(segment_path),
    ]
    run(cmd)
    return segment_path


def concatenate(segments, out_path, target_duration=None):
    concat_file = TMP_DIR / "concat.txt"
    with open(concat_file, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg.resolve()}'\n")
    cmd = [
        "ffmpeg", "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_file),
        "-vf", f"fps={FPS},scale={W}:{H},format=yuv420p",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "44100",
        "-r", str(FPS),
    ]
    if target_duration:
        cmd += ["-t", f"{target_duration:.4f}"]
    cmd += ["-movflags", "+faststart", str(out_path)]
    run(cmd)


def parse_args():
    p = argparse.ArgumentParser(description="Gerador de Shorts verticais - Fator Impossível")
    p.add_argument("--roteiro", default=str(ROOT / "short_roteiro.json"))
    p.add_argument("--output", default=str(VIDEO_DIR / "short.mp4"))
    p.add_argument("--scene", type=int, default=None, help="Renderiza apenas uma cena (id)")
    p.add_argument("--voice", default=None)
    p.add_argument("--rate", default=None)
    p.add_argument("--pitch", default=None)
    p.add_argument("--keep-frames", action="store_true")
    p.add_argument("--duration", type=float, default=None, help="Duração total alvo em segundos (padrão do roteiro)")
    return p.parse_args()


def main():
    args = parse_args()
    init_fonts()
    ensure_dirs()

    roteiro = json.loads(Path(args.roteiro).read_text(encoding="utf-8"))
    if args.duration is None:
        args.duration = float(roteiro.get("duracao_alvo_segundos", 50.0))
    voice = args.voice or roteiro.get("voz", "pt-BR-AntonioNeural")
    rate = args.rate or roteiro.get("velocidade_voz", "+12%")
    pitch = args.pitch or roteiro.get("tom_voz", "+0Hz")
    cenas = roteiro.get("cenas", [])
    if args.scene is not None:
        cenas = [c for c in cenas if int(c["id"]) == args.scene]
        if not cenas:
            raise SystemExit(f"Cena {args.scene} não encontrada")

    print(f"Roteiro: {roteiro.get('titulo')}")
    print(f"Voz: {voice} rate={rate} pitch={pitch} cenas={len(cenas)}")

    # 1) Gera/carrega todos os áudios primeiro para fechar a duração exata do short
    pre = []
    for cena in cenas:
        print(f"[CENA {cena['id']}] sintetizando narração...")
        audio_path, audio_dur, cues = synthesize_cached(cena, voice, rate, pitch)
        sub = build_subtitle_timeline(cena, cues, audio_dur)
        pre.append((cena, audio_path, audio_dur, sub))
        print(f"  áudio={audio_dur:.2f}s | {len(sub)} trechos de legenda")

    min_tail = 0.45
    req_frames = [int(math.ceil((VOICE_OFFSET + audio_dur + min_tail) * FPS)) for _, _, audio_dur, _ in pre]

    if args.scene is not None or args.duration <= 0:
        frame_counts = req_frames
    else:
        target_frames = int(round(args.duration * FPS))
        total_req = sum(req_frames)
        if total_req > target_frames:
            # aumenta o alvo para nunca cortar fala (roteiro mais longo que 50s)
            print(f"AVISO: falas somam {total_req / FPS:.2f}s > alvo {args.duration:.2f}s; ajustando para não cortar.")
            target_frames = total_req
        extra = target_frames - total_req
        base_extra, rem = divmod(extra, len(req_frames))
        frame_counts = [r + base_extra for r in req_frames]
        for i in range(rem):
            frame_counts[i] += 1

    print(f"Total de frames: {sum(frame_counts)} -> {sum(frame_counts) / FPS:.3f}s")

    # 2) Renderiza e monta os segmentos
    segments = []
    total = 0.0
    for (cena, audio_path, audio_dur, sub), nf in zip(pre, frame_counts):
        dur = nf / FPS
        sm = SceneMedia(index=int(cena["id"]), scene=cena, audio_path=audio_path,
                        audio_duration=audio_dur, duration=dur, num_frames=nf, subtitles=sub)
        print(f"[CENA {cena['id']}] renderizando {dur:.2f}s ({nf} frames)...")
        seg = render_scene_video(sm)
        segments.append(seg)
        total += dur
        print(f"[CENA {cena['id']}] ok -> {seg.name}")

        # limpeza de frames para economizar espaço
        if not args.keep_frames:
            scene_dir = FRAMES_DIR / f"scene_{sm.index:02d}"
            for f in scene_dir.glob("frame_*.jpg"):
                f.unlink()

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if len(segments) == 1:
        import shutil
        shutil.copyfile(segments[0], out_path)
    else:
        print("Concatenando cenas...")
        concatenate(segments, out_path, target_duration=total)

    final_dur = ffprobe_duration(out_path)
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"CONCLUÍDO: {out_path} ({final_dur:.2f}s, {size_mb:.1f} MB, alvo={total:.2f}s)")


if __name__ == "__main__":
    main()
