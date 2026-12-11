#!/usr/bin/env python3
import argparse
import asyncio
import json
import math
import os
import random
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import edge_tts
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
AUDIO_DIR = OUT / "audio"
FRAMES_DIR = OUT / "frames"
VIDEO_DIR = OUT / "video"
TMP_DIR = OUT / "tmp"

# Stickman skill (visual palette + real CC0 sound library)
SKILL_DIR = ROOT / ".opencode" / "skills" / "stickman"
SKILL_SCRIPTS = SKILL_DIR / "scripts"
if SKILL_SCRIPTS.exists():
    sys.path.insert(0, str(SKILL_SCRIPTS))

# Palette from the skill's style bible: dusk purple -> coral -> amber,
# teal accents and cream light. Restrained flat shapes, warm rim light.
PAL = {
    "sky_top": (48, 42, 78),
    "sky_mid": (150, 84, 108),
    "sky_horizon": (232, 154, 96),
    "night_top": (10, 13, 30),
    "night_mid": (28, 36, 64),
    "night_horizon": (52, 64, 92),
    "snow_lit": (238, 232, 222),
    "snow_shadow": (126, 138, 158),
    "mountain_day": (96, 78, 104),
    "mountain_night": (42, 48, 76),
    "teal_deep": (18, 30, 36),
    "teal_dark": (26, 44, 50),
    "teal_mid": (40, 74, 80),
    "teal_light": (78, 122, 120),
    "amber": (255, 178, 96),
    "coral": (240, 112, 90),
    "cream": (246, 238, 224),
    "rim": (255, 214, 150),
    "hud_line": (120, 180, 178),
}


def run(cmd, check=True):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{p.stderr}")
    return p


def ensure_dirs():
    for d in [AUDIO_DIR, FRAMES_DIR, VIDEO_DIR, TMP_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def load_font(size):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def load_bold_font(size):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


FONT = None
FONT_BOLD = None
FONT_SMALL = None
FONT_HUD = None
FONT_SUB = None


def init_fonts():
    global FONT, FONT_BOLD, FONT_SMALL, FONT_HUD, FONT_SUB
    FONT = load_font(28)
    FONT_BOLD = load_bold_font(40)
    FONT_SMALL = load_font(22)
    FONT_HUD = load_bold_font(30)
    FONT_SUB = load_bold_font(44)


@dataclass
class SceneMedia:
    index: int
    scene: dict
    audio_path: Path
    duration: float
    sentences: list
    mix_path: Optional[Path] = None


def split_sentences(text):
    # Simple sentence splitter for Portuguese punctuation.
    parts = []
    cur = ""
    for ch in text.strip():
        cur += ch
        if ch in ".!?":
            s = cur.strip()
            if s:
                parts.append(s)
            cur = ""
    if cur.strip():
        parts.append(cur.strip())
    return parts if parts else [text.strip()]


async def synthesize_one(text, voice, rate, out_path, pitch="+0Hz"):
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    await communicate.save(str(out_path))


def ffprobe_duration(path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ]
    p = run(cmd)
    try:
        return max(0.5, float(p.stdout.strip()))
    except Exception:
        return 5.0


def lerp(a, b, t):
    return a + (b - a) * t


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def mix_color(a, b, t):
    t = clamp(t, 0.0, 1.0)
    return (
        int(lerp(a[0], b[0], t)),
        int(lerp(a[1], b[1], t)),
        int(lerp(a[2], b[2], t)),
    )


def vertical_gradient(draw, x0, x1, stops, H):
    """Paint a multi-stop vertical gradient between two columns."""
    if len(stops) == 2:
        stops = [(0.0, stops[0]), (1.0, stops[1])]
    for y in range(H):
        tt = y / max(1, H - 1)
        for i in range(1, len(stops)):
            p0, c0 = stops[i - 1]
            p1, c1 = stops[i]
            if tt <= p1 or i == len(stops) - 1:
                span = max(1e-6, p1 - p0)
                col = mix_color(c0, c1, (tt - p0) / span)
                break
        draw.line([(x0, y), (x1, y)], fill=col)


def draw_text_center(draw, text, y, font, fill=(255, 255, 255), stroke=2, stroke_fill=(0, 0, 0), W=1920):
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    w = bbox[2] - bbox[0]
    x = (W - w) // 2
    draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)


def wrap_text(draw, text, font, max_width):
    words = text.split()
    lines = []
    line = ""
    for w in words:
        test = (line + " " + w).strip()
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] <= max_width or not line:
            line = test
        else:
            lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines


def draw_subtitle(draw, text, W, H):
    if not text:
        return
    max_width = int(W * 0.78)
    lines = []
    # first wrap by width, keep 1-2 lines per subtitle chunk
    for raw in wrap_text(draw, text, FONT_SUB, max_width):
        lines.append(raw)
    # limit to 3 lines max
    if len(lines) > 3:
        # squeeze by rewrapping with smaller assumption: just keep first 3
        lines = lines[:3]
        lines[-1] = lines[-1].rstrip(". ") + "..."
    line_h = draw.textbbox((0, 0), "Ag", font=FONT_SUB)[3] + 10
    block_h = line_h * len(lines)
    y0 = H - 170 - block_h // 2
    # compute box
    max_line_w = 0
    for line in lines:
        bb = draw.textbbox((0, 0), line, font=FONT_SUB)
        max_line_w = max(max_line_w, bb[2] - bb[0])
    pad_x, pad_y = 36, 22
    box = [W // 2 - max_line_w // 2 - pad_x, y0 - pad_y, W // 2 + max_line_w // 2 + pad_x, y0 + block_h + pad_y]
    # dark rounded-ish rectangle
    draw.rectangle(box, fill=(10, 16, 20, 205))
    draw.rectangle(box, outline=(*PAL["amber"], 220), width=2)
    y = y0
    for line in lines:
        bb = draw.textbbox((0, 0), line, font=FONT_SUB)
        lw = bb[2] - bb[0]
        x = W // 2 - lw // 2
        draw.text((x, y), line, font=FONT_SUB, fill=(245, 245, 245), stroke_width=2, stroke_fill=(0, 0, 0))
        y += line_h


def draw_hud(draw, scene, W):
    # Top-right HUD
    dia = scene["dia"]
    t_out = scene["temperatura_fora"]
    t_in = scene["temperatura_dentro"]
    pad = 16
    box_w, box_h = 420, 120
    x0 = W - box_w - 40
    y0 = 30
    draw.rectangle([x0, y0, x0 + box_w, y0 + box_h], fill=(10, 20, 24, 185), outline=(*PAL["hud_line"], 220), width=2)
    draw.text((x0 + pad, y0 + 14), f"DIA {dia}", font=FONT_HUD, fill=PAL["amber"])
    draw.text((x0 + pad, y0 + 54), f"{t_out}°C FORA  /  {t_in:+d}°C DENTRO".replace("+", "+"), font=FONT_SMALL, fill=(214, 230, 226))
    # temp bar
    # map -60..+20 to bar
    def t_to_x(t):
        return x0 + pad + int((clamp(t, -60, 20) + 60) / 80 * (box_w - 2 * pad))
    bar_y = y0 + 92
    draw.rectangle([x0 + pad, bar_y, x0 + box_w - pad, bar_y + 10], fill=(35, 45, 60))
    # outside marker
    xo = t_to_x(t_out)
    xi = t_to_x(t_in)
    draw.rectangle([x0 + pad, bar_y, xo, bar_y + 10], fill=(90, 150, 255))
    draw.rectangle([xo - 2, bar_y - 4, xo + 2, bar_y + 14], fill=(180, 220, 255))
    draw.rectangle([xi - 2, bar_y - 4, xi + 2, bar_y + 14], fill=(255, 160, 90))

def draw_snow_particles(draw, W, H, intensity, t, seed=0):
    # deterministic-ish snow based on t
    rnd = random.Random(seed + int(t * 10))
    count = int(120 * intensity)
    for _ in range(count):
        x = rnd.randint(0, W - 1)
        y = rnd.randint(0, H - 1)
        r = rnd.choice([1, 1, 2, 2, 3])
        dx = int(10 * math.sin(t * 0.7 + y * 0.01))
        x = (x + dx) % W
        alpha = rnd.randint(120, 220)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(230, 240, 255, alpha))


def draw_cave_scene(draw, W, H, scene, t, global_progress):
    momento = scene.get("momento", "noite")
    nevasca = float(scene.get("nevasca", 0.5))
    fogo = float(scene.get("fogo", 0.0))

    # Sky outside (visible at cave mouth on right side).
    # Skill palette: dusk purple -> coral -> amber by day, deep indigo at night.
    if momento == "dia":
        sky_stops = [(0.0, PAL["sky_top"]), (0.55, PAL["sky_mid"]), (1.0, PAL["sky_horizon"])]
        mountain_col = PAL["mountain_day"]
        snow_col = PAL["snow_lit"]
    else:
        sky_stops = [(0.0, PAL["night_top"]), (0.62, PAL["night_mid"]), (1.0, PAL["night_horizon"])]
        mountain_col = PAL["mountain_night"]
        snow_col = PAL["snow_shadow"]
    vertical_gradient(draw, int(W * 0.62), W, sky_stops, H)
    pts = [(int(W*0.62), int(H*0.58)), (int(W*0.72), int(H*0.32)), (int(W*0.82), int(H*0.50)),
           (int(W*0.90), int(H*0.28)), (W, int(H*0.55)), (W, int(H*0.70)), (int(W*0.62), int(H*0.70))]
    draw.polygon(pts, fill=mountain_col)
    # snow caps
    caps = [(int(W*0.72), int(H*0.32)), (int(W*0.76), int(H*0.42)), (int(W*0.68), int(H*0.42))]
    draw.polygon(caps, fill=snow_col)
    caps2 = [(int(W*0.90), int(H*0.28)), (int(W*0.94), int(H*0.40)), (int(W*0.86), int(H*0.40))]
    draw.polygon(caps2, fill=snow_col)
    # snowy ground outside (warm dusk snow by day, cool blue at night)
    ground_y = int(H * 0.68)
    draw.rectangle([int(W*0.62), ground_y, W, H],
                   fill=PAL["snow_lit"] if momento == "dia" else (78, 92, 118))

    # Cave interior base: deep teal shadow from the skill palette
    base = PAL["teal_deep"]
    draw.rectangle([0, 0, int(W * 0.75), H], fill=base)

    # cave ceiling and walls shapes
    wall_dark = (16, 28, 34)
    wall_mid = PAL["teal_dark"]
    wall_light = PAL["teal_mid"]
    # ceiling
    draw.polygon([(0,0), (int(W*0.78),0), (int(W*0.62), int(H*0.20)), (int(W*0.35), int(H*0.12)), (0, int(H*0.25))], fill=wall_dark)
    # left wall
    draw.polygon([(0,int(H*0.25)), (int(W*0.18), int(H*0.18)), (int(W*0.22), int(H*0.75)), (0,H)], fill=(20,34,40))
    # floor
    draw.polygon([(0,H), (int(W*0.22), int(H*0.75)), (int(W*0.70), int(H*0.72)), (W, H)], fill=(17,29,35))
    # cave mouth frame (opening)
    mouth = [(int(W*0.62), int(H*0.20)), (int(W*0.78), int(H*0.10)), (int(W*0.80), int(H*0.70)), (int(W*0.62), int(H*0.72))]
    draw.polygon(mouth, fill=(12, 20, 26))
    # inner edge highlight
    draw.line([(int(W*0.62), int(H*0.20)), (int(W*0.62), int(H*0.72))], fill=wall_light, width=4)
    draw.line([(int(W*0.62), int(H*0.20)), (int(W*0.78), int(H*0.10))], fill=wall_light, width=3)

    # rocky details
    rnd = random.Random(42)
    for i in range(18):
        rx = rnd.randint(30, int(W*0.60))
        ry = rnd.randint(int(H*0.15), int(H*0.78))
        rw = rnd.randint(40, 140)
        rh = rnd.randint(20, 60)
        col = wall_mid if i % 2 == 0 else wall_dark
        draw.ellipse([rx, ry, rx+rw, ry+rh], outline=col, width=2)

    # stalactites
    for i in range(10):
        x = int(W*0.08) + i * int(W*0.05)
        length = 40 + (i % 3) * 25
        draw.polygon([(x, int(H*0.12)), (x+18, int(H*0.12)), (x+9, int(H*0.12)+length)], fill=(24, 36, 48))

    # warm dusk light spilling through the cave mouth onto the floor
    if momento == "dia":
        shaft = [(int(W*0.62), int(H*0.24)), (int(W*0.78), int(H*0.16)),
                 (int(W*0.52), int(H*0.74)), (int(W*0.36), int(H*0.74))]
        draw.polygon(shaft, fill=(255, 186, 120, 26))
    # snow drift near entrance inside
    drift_col = PAL["snow_lit"] if momento == "dia" else PAL["snow_shadow"]
    draw.polygon([(int(W*0.55), int(H*0.72)), (int(W*0.70), int(H*0.66)), (int(W*0.78), int(H*0.72)), (int(W*0.62), int(H*0.80))], fill=drift_col)

    # fire glow on cave walls
    if fogo > 0.01:
        glow_r = int(220 + 120 * fogo)
        cx, cy = int(W*0.38), int(H*0.72)
        for r in range(glow_r, 0, -12):
            alpha = int(18 * fogo * (r / glow_r))
            col = (255, 140, 50, alpha)
            draw.ellipse([cx-r, cy-int(r*0.6), cx+r, cy+int(r*0.6)], fill=col)
        # warm tint on floor
        draw.ellipse([cx-260, cy-60, cx+260, cy+80], fill=(120, 70, 30, int(40*fogo)))

    # outside storm overlay
    if nevasca > 0.05:
        # haze
        haze_alpha = int(70 * nevasca)
        draw.rectangle([int(W*0.62), 0, W, H], fill=(210, 225, 240, haze_alpha))
        draw_snow_particles(draw, W, H, nevasca, t, seed=scene["id"] * 100)

    # scene progress marker (subtle)
    # small cave evolution: more rocks/barrier as days go by
    day = scene["dia"]
    if day >= 8:
        # barrier near entrance
        bx, by = int(W*0.56), int(H*0.62)
        for i in range(5):
            for j in range(2):
                draw.rectangle([bx + i*28, by - j*22, bx + i*28 + 26, by - j*22 + 20], fill=(60, 75, 90), outline=(30,40,50))
    if day >= 17:
        # extra barrier
        bx, by = int(W*0.54), int(H*0.58)
        for i in range(6):
            draw.rectangle([bx + i*24, by, bx + i*24 + 22, by + 22], fill=(70, 85, 100), outline=(35,45,55))
    if day >= 13:
        # smoke vent hint
        draw.rectangle([int(W*0.50), int(H*0.14), int(W*0.53), int(H*0.24)], fill=(25, 35, 45))

    # title small
    draw.text((40, 30), "ERA GLACIAL: PRESO NUMA CAVERNA", font=FONT_SMALL, fill=(196, 214, 208))


def draw_fire(draw, W, H, t, intensity):
    if intensity <= 0.01:
        return
    cx = int(W * 0.38)
    base_y = int(H * 0.78)
    # logs
    draw.rounded_rectangle([cx-70, base_y-10, cx+70, base_y+18], radius=8, fill=(70, 40, 20), outline=(40,20,10))
    draw.rounded_rectangle([cx-55, base_y-24, cx+60, base_y+4], radius=8, fill=(85, 50, 25), outline=(40,20,10))
    # flames
    flame_h = int(70 + 50 * intensity)
    flick = math.sin(t * 10) * 6 + math.sin(t * 17) * 4
    for i, (w, h, col) in enumerate([
        (50, flame_h, (255, 120, 30)),
        (34, int(flame_h*0.75), (255, 180, 50)),
        (18, int(flame_h*0.5), (255, 240, 150)),
    ]):
        ox = flick * (1 - i * 0.25)
        top = (cx + ox, base_y - h)
        left = (cx - w/2 + ox*0.3, base_y)
        right = (cx + w/2 + ox*0.3, base_y)
        draw.polygon([left, top, right], fill=col)
    # sparks
    rnd = random.Random(int(t * 30))
    for _ in range(int(10 * intensity)):
        sx = cx + rnd.randint(-25, 25)
        sy = base_y - flame_h - rnd.randint(0, 40)
        draw.ellipse([sx-2, sy-2, sx+2, sy+2], fill=(255, 200, 80, 200))


def draw_stickman(draw, W, H, scene, t):
    action = scene.get("acao", "sentado")
    fogo = float(scene.get("fogo", 0.0))
    # base position
    cx = int(W * 0.30)
    cy = int(H * 0.70)
    # action-specific pose
    leg_spread = 18
    arm_l = (-30, -20)
    arm_r = (30, -20)
    body_lean = 0
    head_y = cy - 90
    bob = math.sin(t * 2.5) * 2

    if action == "caminhando":
        step = math.sin(t * 6) * 16
        leg_spread = 10
        arm_l = (-25 + step*0.6, -10)
        arm_r = (25 - step*0.6, -10)
        cx = int(W * 0.30 + math.sin(t * 0.8) * 40)
        bob = math.sin(t * 6) * 3
    elif action == "sentado":
        cy = int(H * 0.74)
        head_y = cy - 75
        leg_spread = 28
        arm_l = (-25, -5)
        arm_r = (25, -5)
        bob = math.sin(t * 1.5) * 1.5
    elif action == "dormindo":
        # lying down near fire
        cx = int(W * 0.28)
        cy = int(H * 0.80)
        head_y = cy - 20
        # draw lying body
        color = PAL["cream"]
        # body horizontal
        draw.line([(cx-50, cy), (cx+40, cy-10)], fill=color, width=5)
        # head
        draw.ellipse([cx-75, cy-25, cx-45, cy+5], outline=color, width=4)
        # hat
        draw.polygon([(cx-72, cy-18), (cx-48, cy-18), (cx-60, cy-40)], fill=PAL["amber"])
        draw.rectangle([cx-74, cy-18, cx-46, cy-12], fill=(255, 194, 120))
        # scarf
        draw.line([(cx-48, cy-10), (cx-30, cy-2)], fill=PAL["coral"], width=6)
        draw.line([(cx-30, cy-2), (cx-25, cy+12)], fill=PAL["coral"], width=5)
        # legs
        draw.line([(cx+40, cy-10), (cx+75, cy-18)], fill=color, width=5)
        draw.line([(cx+40, cy-10), (cx+70, cy+5)], fill=color, width=5)
        # zzz
        z_off = int((t * 20) % 30)
        draw.text((cx+10, cy-70 - z_off), "Zz", font=FONT_HUD, fill=(200, 220, 255))
        return
    elif action == "fogueira":
        # crouched near fire feeding it
        cx = int(W * 0.30)
        cy = int(H * 0.74)
        head_y = cy - 75
        arm_l = (10, 5)
        arm_r = (45, 10)
        leg_spread = 22
        bob = math.sin(t * 3) * 2
    elif action == "explorando":
        cx = int(W * 0.44 + math.sin(t * 0.7) * 30)
        arm_l = (-20, -35)
        arm_r = (35, -40)  # holding up
        bob = math.sin(t * 2) * 2
    elif action == "olhando":
        cx = int(W * 0.48)
        arm_l = (-20, -10)
        arm_r = (20, -10)
        bob = math.sin(t * 1.8) * 1.5
    elif action == "observando":
        cx = int(W * 0.46)
        arm_l = (-15, -30)  # hand to brow
        arm_r = (20, -10)
        bob = math.sin(t * 1.5) * 1.5
    elif action == "construindo":
        # bending/moving stones
        cy = int(H * 0.74)
        head_y = cy - 75
        arm_r = (40, 10 + math.sin(t * 4) * 8)
        arm_l = (-10, 0)
        leg_spread = 24
        bob = abs(math.sin(t * 4)) * 3
    elif action == "cozinhando":
        cx = int(W * 0.30)
        cy = int(H * 0.74)
        head_y = cy - 75
        arm_r = (35, -5)
        arm_l = (-20, 0)
        leg_spread = 22
        bob = math.sin(t * 2) * 1.5
    elif action == "bebendo":
        cx = int(W * 0.32)
        arm_r = (10, -45)  # hand to mouth
        arm_l = (-20, -10)
        bob = math.sin(t * 1.5) * 1.5
    elif action == "escutando":
        cx = int(W * 0.42)
        arm_l = (-10, -35)  # hand to ear
        arm_r = (20, -5)
        body_lean = -5
        bob = math.sin(t * 1.2) * 1
    elif action == "desenhando":
        cx = int(W * 0.45)
        arm_r = (35, -25 + math.sin(t * 3) * 5)
        arm_l = (-15, 0)
        bob = math.sin(t * 2) * 1
    elif action == "defendendo":
        cx = int(W * 0.42)
        body_lean = 8
        # holding torch up
        arm_r = (45, -55)
        arm_l = (-25, -10)
        bob = math.sin(t * 5) * 2
        leg_spread = 24
    elif action == "saindo":
        # walking toward exit
        progress = (math.sin(t * 0.8) + 1) / 2
        cx = int(W * 0.38 + progress * 120)
        step = math.sin(t * 5) * 14
        arm_l = (-25 + step*0.5, -10)
        arm_r = (25 - step*0.5, -10)
        bob = math.sin(t * 5) * 3
        leg_spread = 12

    head_y += bob
    # shadow
    shadow_w = 55
    draw.ellipse([cx-shadow_w, cy+35, cx+shadow_w, cy+55], fill=(0,0,0,60))

    color = PAL["cream"]
    # legs
    hip_y = cy
    knee_bend = 8 if action in ("caminhando", "saindo") else 0
    draw.line([(cx, hip_y), (cx - leg_spread, cy + 45)], fill=color, width=5)
    draw.line([(cx, hip_y), (cx + leg_spread, cy + 45)], fill=color, width=5)
    # body
    neck_y = head_y + 18
    draw.line([(cx + body_lean, neck_y), (cx, hip_y)], fill=color, width=5)
    # arms
    shoulder_y = neck_y + 15
    shoulder_x = cx + body_lean * 0.5
    # left arm
    la = arm_l
    draw.line([(shoulder_x, shoulder_y), (shoulder_x + la[0], shoulder_y + 35 + la[1]*0.2)], fill=color, width=4)
    # right arm
    ra = arm_r
    draw.line([(shoulder_x, shoulder_y), (shoulder_x + ra[0], shoulder_y + 35 + ra[1]*0.2)], fill=color, width=4)

    # torch when defending
    if action == "defendendo":
        hx = shoulder_x + ra[0]
        hy = shoulder_y + 35 + ra[1]*0.2
        # torch stick
        draw.line([(hx, hy), (hx+5, hy-60)], fill=(90, 55, 25), width=6)
        # flame on torch
        flick = math.sin(t * 12) * 4
        draw.polygon([(hx-8+flick, hy-60), (hx+5, hy-95), (hx+18+flick, hy-60)], fill=(255, 150, 30))
        draw.polygon([(hx-3+flick*0.5, hy-62), (hx+5, hy-85), (hx+13+flick*0.5, hy-62)], fill=(255, 230, 120))

    # scarf (red)
    scarf_y = neck_y + 5
    draw.line([(cx + body_lean - 8, scarf_y), (cx + body_lean + 12, scarf_y + 2)], fill=PAL["coral"], width=7)
    # scarf tail waving
    tail_wave = math.sin(t * 4) * 6
    draw.line([(cx + body_lean + 10, scarf_y + 2), (cx + body_lean + 28, scarf_y + 18 + tail_wave)], fill=PAL["coral"], width=6)
    draw.line([(cx + body_lean + 10, scarf_y + 4), (cx + body_lean + 22, scarf_y + 24 + tail_wave*0.8)], fill=(214, 88, 72), width=5)

    # head
    hr = 16
    draw.ellipse([cx + body_lean - hr, head_y - hr, cx + body_lean + hr, head_y + hr], outline=color, width=4)
    # face (simple)
    eye_x = cx + body_lean + 4
    eye_y = head_y - 3
    draw.ellipse([eye_x-2, eye_y-2, eye_x+2, eye_y+2], fill=color)
    # orange hat
    hat_base_y = head_y - 8
    hat_cx = cx + body_lean
    draw.polygon([(hat_cx - 18, hat_base_y), (hat_cx + 18, hat_base_y), (hat_cx + 2, hat_base_y - 32)], fill=PAL["amber"])
    draw.rectangle([hat_cx - 20, hat_base_y, hat_cx + 20, hat_base_y + 6], fill=(255, 194, 120))
    # pompom
    draw.ellipse([hat_cx - 2, hat_base_y - 38, hat_cx + 10, hat_base_y - 26], fill=(255, 214, 150))

    # warm rim light from the fire (skill style: lit with care)
    if float(scene.get("fogo", 0.0)) > 0.05:
        draw.arc([cx + body_lean - hr, head_y - hr, cx + body_lean + hr, head_y + hr],
                 start=-75, end=75, fill=(*PAL["rim"], 205), width=2)
        draw.line([(cx + body_lean + 2, neck_y + 6), (cx + 2, hip_y - 6)],
                  fill=(*PAL["rim"], 110), width=2)

    # small breath in cold (outside or cold scenes)
    if scene.get("momento") == "dia" and scene.get("temperatura_fora", -50) < -35 and action in ("caminhando","olhando","observando","saindo","escutando"):
        for i in range(3):
            age = (t * 2 + i * 0.5) % 1.5
            bx = cx + body_lean + 20 + age * 25
            by = head_y - 5 - age * 10
            br = 3 + age * 6
            alpha = int(120 * (1 - age / 1.5))
            draw.ellipse([bx-br, by-br, bx+br, by+br], fill=(220, 235, 255, alpha))

def draw_bear(draw, W, H, scene, t):
    if not scene.get("urso"):
        return
    # Bear appears at cave mouth / outside edge
    # Big short-faced bear silhouette with menacing presence
    action = scene.get("acao", "defendendo")
    # position
    bx = int(W * 0.66)
    by = int(H * 0.68)
    lunge = 0
    roar = 0
    if action == "defendendo":
        # bear moves slightly toward entrance
        phase = math.sin(t * 2.0)
        lunge = max(0, phase) * 25
        roar = max(0, math.sin(t * 2.5))
        bx -= int(lunge)
    # body
    body_col = (70, 55, 45)
    dark = (45, 35, 28)
    fur = (95, 75, 60)
    # shadow
    draw.ellipse([bx-140, by+55, bx+160, by+95], fill=(0,0,0,70))
    # hind legs
    draw.rectangle([bx+40, by-10, bx+85, by+70], fill=body_col, outline=dark)
    draw.rectangle([bx-30, by-10, bx+15, by+70], fill=body_col, outline=dark)
    # paws
    draw.ellipse([bx+35, by+55, bx+95, by+85], fill=dark)
    draw.ellipse([bx-35, by+55, bx+25, by+85], fill=dark)
    # torso big
    draw.ellipse([bx-90, by-90, bx+130, by+40], fill=body_col, outline=dark)
    draw.ellipse([bx-70, by-75, bx+110, by+25], fill=fur)
    # front legs/arms
    arm_swing = math.sin(t * 3) * 8 if action == "defendendo" else 0
    draw.rectangle([bx-100, by-40 + arm_swing, bx-55, by+60 + arm_swing], fill=body_col, outline=dark)
    draw.rectangle([bx-140, by-30 + arm_swing*0.5, bx-95, by+70 + arm_swing*0.5], fill=body_col, outline=dark)
    # front paws with claws
    paw_y = by + 60 + arm_swing
    draw.ellipse([bx-150, paw_y-10, bx-90, paw_y+25], fill=dark)
    for i in range(3):
        cx = bx - 140 + i*15
        draw.line([(cx, paw_y+18), (cx-2, paw_y+32)], fill=(220,220,210), width=3)
    # shoulder hump
    draw.ellipse([bx-20, by-115, bx+80, by-45], fill=body_col)
    # neck
    draw.ellipse([bx-120, by-110, bx-30, by-30], fill=body_col)
    # head (short-faced bear - bigger, shorter snout)
    hx = bx - 125
    hy = by - 95
    draw.ellipse([hx-55, hy-45, hx+35, hy+45], fill=fur, outline=dark)
    # snout short/broad
    draw.ellipse([hx-75, hy-10, hx-15, hy+35], fill=(120, 95, 75), outline=dark)
    # nose
    draw.ellipse([hx-78, hy+2, hx-58, hy+20], fill=(30, 25, 20))
    # mouth / roar
    if roar > 0.3:
        draw.ellipse([hx-72, hy+20, hx-40, hy+40 + int(roar*10)], fill=(80, 20, 20))
        # teeth
        for i in range(4):
            tx = hx - 68 + i*8
            draw.polygon([(tx, hy+20), (tx+4, hy+20), (tx+2, hy+28)], fill=(240,235,220))
    else:
        draw.line([(hx-70, hy+24), (hx-45, hy+26)], fill=(30,20,15), width=3)
    # eye
    eye_glow = (255, 210, 60)
    draw.ellipse([hx-25, hy-18, hx-7, hy], fill=eye_glow)
    draw.ellipse([hx-18, hy-13, hx-10, hy-5], fill=(20,10,5))
    # ear
    draw.ellipse([hx+5, hy-55, hx+35, hy-25], fill=body_col, outline=dark)
    draw.ellipse([hx+12, hy-48, hx+28, hy-32], fill=(90, 70, 55))
    # fur texture lines
    rnd = random.Random(7)
    for _ in range(18):
        fx = bx - 80 + rnd.randint(0, 180)
        fy = by - 70 + rnd.randint(0, 90)
        ang = rnd.uniform(-0.8, 0.8)
        draw.line([(fx, fy), (fx + int(math.cos(ang)*12), fy + int(math.sin(ang)*12))], fill=dark, width=2)

    # label
    if action == "defendendo":
        draw.text((bx-120, by-170), "URSO-DE-CARA-CURTA!", font=FONT_SMALL, fill=(255, 120, 80))


def draw_title_card(draw, W, H, scene, t, total_scenes):
    # bottom scene label / progress
    # small progress bar
    prog = scene["id"] / total_scenes
    bar_w = 400
    bar_x = (W - bar_w) // 2
    bar_y = H - 40
    draw.rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + 6], fill=(34, 52, 56))
    draw.rectangle([bar_x, bar_y, bar_x + int(bar_w * prog), bar_y + 6], fill=PAL["amber"])
    # scene counter
    label = f"Cena {scene['id']}/{total_scenes}"
    bbox = draw.textbbox((0, 0), label, font=FONT_SMALL)
    lw = bbox[2] - bbox[0]
    draw.text(((W-lw)//2, bar_y - 28), label, font=FONT_SMALL, fill=(168, 188, 184))


def compose_frame(scene, t, scene_duration, total_scenes, global_scene_index, sentence_text):
    W, H = 1920, 1080
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    draw_cave_scene(draw, W, H, scene, t, global_scene_index / max(1, total_scenes))
    draw_fire(draw, W, H, t, float(scene.get("fogo", 0.0)))
    draw_bear(draw, W, H, scene, t)
    draw_stickman(draw, W, H, scene, t)
    draw_hud(draw, scene, W)
    draw_title_card(draw, W, H, scene, t, total_scenes)
    draw_subtitle(draw, sentence_text, W, H)

    # cinematic vignette, tinted toward the skill's teal shadows
    vignette = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vignette, "RGBA")
    for i in range(120):
        alpha = int(0.6 * i)
        vd.rectangle([i, i, W-i, H-i], outline=(3, 12, 16, alpha))
    # stronger corners via semi-transparent big rectangles
    vd.rectangle([0, 0, W, 80], fill=(3, 10, 14, 60))
    img = Image.alpha_composite(img, vignette)

    # fine, restrained film grain (skill style bible)
    noise = Image.effect_noise((W // 2, H // 2), 16).resize((W, H), Image.BILINEAR)
    grain = Image.merge("RGBA", (noise, noise, noise, Image.new("L", (W, H), 10)))
    img = Image.alpha_composite(img, grain)

    # fade in/out
    fade = 0.5
    alpha_mul = 1.0
    if t < fade:
        alpha_mul = t / fade
    elif t > scene_duration - fade:
        alpha_mul = max(0.0, (scene_duration - t) / fade)
    if alpha_mul < 1.0:
        black = Image.new("RGBA", (W, H), (0, 0, 0, int(255 * (1 - alpha_mul))))
        img = Image.alpha_composite(img, black)

    return img.convert("RGB")

def allocate_sentence_durations(sentences, total_duration):
    # Allocate by character length with a small minimum
    weights = [max(8, len(s)) for s in sentences]
    ssum = sum(weights)
    durs = [total_duration * (w / ssum) for w in weights]
    # ensure minimum
    min_d = 1.2
    if len(durs) > 1:
        for i in range(len(durs)):
            if durs[i] < min_d:
                durs[i] = min_d
        # rescale to total
        scale = total_duration / sum(durs)
        durs = [d * scale for d in durs]
    return durs


def sentence_for_time(sentences, sent_durs, t):
    acc = 0.0
    for s, d in zip(sentences, sent_durs):
        acc += d
        if t < acc:
            return s
    return sentences[-1] if sentences else ""


def polish_audio(src, dst):
    """Denoise and low-pass the skill mix so nothing hisses; calm, warm level (~-19 LUFS)."""
    af = (
        "afftdn=nr=10:nf=-45,"
        "highpass=f=55,lowpass=f=10000,"
        "loudnorm=I=-19:TP=-1.5:LRA=6"
    )
    run(["ffmpeg", "-y", "-i", str(src), "-af", af,
         "-ar", "44100", "-ac", "2", str(dst)])


def build_scene_mix(sm, use_sfx=True):
    """Lay narration over the stickman skill's real CC0 sfx (wind, fire, footsteps, bear)."""
    try:
        from audio_kit import Mix
    except Exception as exc:  # numpy/scipy missing or skill not present
        print(f"        [aviso] sons da skill indisponíveis: {exc}")
        return None

    scene = sm.scene
    idx = sm.index
    dur = float(sm.duration)
    fogo = clamp(float(scene.get("fogo", 0.0)), 0.0, 1.0)
    nevasca = clamp(float(scene.get("nevasca", 0.0)), 0.0, 1.0)
    action = scene.get("acao", "sentado")
    rnd = random.Random(idx * 13 + 5)

    m = Mix(dur, seed=7 + idx)
    # Voice sits dry on top; effects are ducked under it automatically.
    m.voice(str(sm.audio_path), at=0.5, gain_db=-3.5)

    if use_sfx:
        # Low, restrained ambience. Wind leaks in from the cave mouth by day;
        # the room tone keeps the cave alive at night.
        wind_lvl = 0.04 + 0.14 * nevasca
        m.wind_bed([(0, wind_lvl * 0.6), (1.2, wind_lvl),
                    (max(1.3, dur - 1.2), wind_lvl), (dur, wind_lvl * 0.4)])
        m.room_bed([(0, 0.30 + 0.10 * fogo), (dur, 0.30 + 0.10 * fogo)])
        m.drone([(0, 0.07 + 0.05 * fogo), (dur, 0.05 + 0.05 * fogo)])

        # Fire crackle: short low bursts, never bright.
        if fogo > 0.05:
            t = 0.4
            while t < dur - 0.3:
                t += rnd.uniform(0.16, 0.55) / max(0.25, fogo)
                if t >= dur - 0.3:
                    break
                g = rnd.uniform(0.025, 0.06) * fogo
                d1 = rnd.uniform(0.06, 0.12)
                m.nb(t, 550, 2400, d1, 0.002, d1 * 0.45, g)
                if rnd.random() < 0.18:
                    d2 = rnd.uniform(0.08, 0.14)
                    m.nb(t + 0.02, 200, 700, d2, 0.003, d2 * 0.5, g * 0.8)
            if rnd.random() < 0.6:
                m.sfx("cloth1", rnd.uniform(0.6, max(0.7, dur - 1)), .72, 1900, 0.035 * fogo, rnd.uniform(-.2, .2), .2)

        # Footfalls for the walking scenes (low, soft, ~.03 s before contact).
        if action in ("caminhando", "saindo"):
            t = 0.7
            while t < dur - 0.6:
                pan = -0.3 if int(t * 2) % 2 == 0 else 0.3
                m.step(t, pan=pan, g=0.075, surface="concrete")
                t += 0.55

        # Building / feeding the fire: muted wood and soft impacts.
        if action == "construindo":
            t = 1.0
            while t < dur - 0.8:
                m.sfx("impactwood-medium-000", t, .55, 900, 0.11, rnd.uniform(-.3, .3), .3)
                t += rnd.uniform(1.4, 2.4)
        elif action in ("fogueira", "cozinhando"):
            t = 1.2
            while t < dur - 0.8:
                m.sfx("impactsoft-heavy-001", t, .5, 500, 0.07, rnd.uniform(-.2, .2), .25)
                t += rnd.uniform(1.8, 3.0)
        elif action == "bebendo":
            m.splash(min(dur * 0.55, max(0.6, dur - 2.0)), g=0.15)
        elif action == "dormindo":
            m.sigh(min(dur * 0.5, max(0.8, dur - 2.0)), g=0.10)

        # Cave ice creaks on the colder, tenser nights.
        if scene.get("momento") == "noite" and nevasca > 0.5:
            for tc in (dur * 0.3, dur * 0.72):
                if tc < dur - 1:
                    m.sfx("creak2", tc, .58, 1500, 0.10, rnd.uniform(-.2, .2), .45)

        # The short-faced bear: low body, heavy footfalls, a growl.
        if scene.get("urso"):
            m.sfx("impactsoft-heavy-000", max(1.0, dur * 0.2), .38, 170, 0.30, -.25, .35)
            m.nb(max(1.2, dur * 0.35), 55, 340, 1.4, 0.2, 0.9, 0.12, -.15)
            for th in (dur * 0.55, dur * 0.82):
                if th < dur - 0.9:
                    m.sfx("impactwood-heavy-001", th, .42, 650, 0.16, .25, .4)

        # Storm thunder far outside when the blizzard is at its worst.
        if nevasca > 0.85 and rnd.random() < 0.5:
            m.thunder(rnd.uniform(0.8, max(1.0, dur * 0.5)), g=0.12, pan=-.3)

    raw = TMP_DIR / f"scene_{idx:02d}_mix_raw.wav"
    out = AUDIO_DIR / f"scene_{idx:02d}.wav"
    m.write(str(raw))
    polish_audio(raw, out)
    return out


def build_scene_media(scene, voice, rate, pitch="+0Hz", skip_audio=False, min_duration=20.0):
    idx = scene["id"]
    audio_path = AUDIO_DIR / f"scene_{idx:02d}.mp3"
    # generate TTS if missing
    if not skip_audio and (not audio_path.exists() or audio_path.stat().st_size == 0):
        asyncio.run(synthesize_one(scene["narracao"], voice, rate, audio_path, pitch=pitch))
    if not audio_path.exists():
        raise FileNotFoundError(f"Áudio não encontrado para cena {idx}: {audio_path}. Gere o áudio (sem --skip-audio) primeiro.")
    duration = ffprobe_duration(audio_path)
    # pad so narration breathes; enforce minimum scene duration for pacing
    duration_padded = max(duration + 1.3, min_duration)
    sentences = split_sentences(scene["narracao"])
    return SceneMedia(index=idx, scene=scene, audio_path=audio_path, duration=duration_padded, sentences=sentences)


def render_scene_video(sm: SceneMedia, fps, total_scenes, keep_frames=False):
    scene = sm.scene
    idx = sm.index
    scene_dir = FRAMES_DIR / f"scene_{idx:02d}"
    if scene_dir.exists():
        # clean old frames
        for f in scene_dir.glob("frame_*.jpg"):
            f.unlink()
    scene_dir.mkdir(parents=True, exist_ok=True)

    sentences = sm.sentences
    sent_durs = allocate_sentence_durations(sentences, sm.duration)
    total_frames = int(math.ceil(sm.duration * fps))

    for frame_i in range(total_frames):
        t = frame_i / fps
        sent_text = sentence_for_time(sentences, sent_durs, t)
        img = compose_frame(scene, t, sm.duration, total_scenes, idx, sent_text)
        frame_path = scene_dir / f"frame_{frame_i:05d}.jpg"
        img.save(frame_path, quality=92)

    # build video segment: image sequence + audio (skill mix when available)
    segment_path = TMP_DIR / f"scene_{idx:02d}.mp4"
    has_mix = sm.mix_path is not None and sm.mix_path.exists()
    audio_in = sm.mix_path if has_mix else sm.audio_path
    cmd = [
        "ffmpeg", "-y",
        "-framerate", str(fps),
        "-i", str(scene_dir / "frame_%05d.jpg"),
        "-i", str(audio_in),
    ]
    if not has_mix:
        # narration only: pad with silence to the scene duration
        cmd += ["-af", f"apad=whole_dur={sm.duration:.3f}"]
    cmd += [
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-s", "1920x1080",
        "-c:a", "aac", "-b:a", "192k",
        "-t", f"{sm.duration:.3f}",
        "-movflags", "+faststart",
        str(segment_path)
    ]
    run(cmd)

    # cleanup frames to save disk
    if not keep_frames:
        for f in scene_dir.glob("frame_*.jpg"):
            f.unlink()
        try:
            scene_dir.rmdir()
        except OSError:
            pass
    return segment_path


def concat_segments(segments, output_path):
    concat_file = TMP_DIR / "concat.txt"
    with open(concat_file, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg.as_posix()}'\n")
    cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(concat_file),
        "-c", "copy",
        str(output_path)
    ]
    run(cmd)
    return output_path


def load_script(script_path):
    with open(script_path, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description="Gerador de vídeo - Era Glacial: Preso Numa Caverna na Nevasca")
    parser.add_argument("--script", default="roteiro.json", help="Caminho do roteiro JSON")
    parser.add_argument("--scene", type=int, default=None, help="Renderizar apenas uma cena (id)")
    parser.add_argument("--from-scene", type=int, default=None, help="Começar a partir da cena N")
    parser.add_argument("--to-scene", type=int, default=None, help="Ir até a cena N")
    parser.add_argument("--skip-audio", action="store_true", help="Não gerar áudio (usar existente)")
    parser.add_argument("--keep-frames", action="store_true", help="Manter frames (debug)")
    parser.add_argument("--no-sfx", action="store_true", help="Só narração (sem ambiência/sons da skill)")
    parser.add_argument("--voice", default=None, help="Voz edge-tts (sobrescreve o roteiro)")
    parser.add_argument("--rate", default=None, help="Velocidade da voz, ex: -12%%")
    parser.add_argument("--pitch", default=None, help="Tom da voz, ex: -2Hz")
    parser.add_argument("--min-scene-duration", type=float, default=20.0, help="Duração mínima por cena (s)")
    parser.add_argument("--output", default="output/video/era_glacial_caverna.mp4", help="Arquivo de saída")
    args = parser.parse_args()

    ensure_dirs()
    init_fonts()
    script_path = (ROOT / args.script).resolve()
    data = load_script(script_path)
    scenes = data["cenas"]
    fps = int(data.get("fps", 30))
    voice = args.voice or data.get("voz", "pt-BR-AntonioNeural")
    rate = args.rate or data.get("velocidade_voz", "-12%")
    pitch = args.pitch or data.get("tom_voz", "-2Hz")
    use_sfx = (not args.no_sfx) and bool(data.get("efeitos_sonoros", True))
    total_scenes = len(scenes)

    # filter
    if args.scene is not None:
        scenes = [s for s in scenes if s["id"] == args.scene]
    else:
        if args.from_scene is not None:
            scenes = [s for s in scenes if s["id"] >= args.from_scene]
        if args.to_scene is not None:
            scenes = [s for s in scenes if s["id"] <= args.to_scene]

    if not scenes:
        raise SystemExit("Nenhuma cena selecionada.")

    print(f"Roteiro: {data['titulo']}")
    print(f"Cenas: {len(scenes)} | FPS: {fps} | 1920x1080 | Voz: {voice} ({rate} {pitch})")
    print(f"Sons da skill: {'ligados' if use_sfx else 'desligados'}")

    # 1) audio (narration + skill mix) + durations
    media_list = []
    for scene in scenes:
        print(f"[AUDIO] Cena {scene['id']:02d} - {scene['acao']}")
        sm = build_scene_media(scene, voice, rate, pitch=pitch, skip_audio=args.skip_audio,
                               min_duration=args.min_scene_duration)
        if use_sfx:
            sm.mix_path = build_scene_mix(sm, use_sfx=True)
        print(f"        duração: {sm.duration:.2f}s | áudio: {sm.mix_path.name if sm.mix_path else sm.audio_path.name}")
        media_list.append(sm)

    # 2) render scenes
    segments = []
    for sm in media_list:
        print(f"[VIDEO] Cena {sm.index:02d}/{total_scenes} ...")
        seg = render_scene_video(sm, fps, total_scenes, keep_frames=args.keep_frames)
        segments.append(seg)
        print(f"        ok: {seg.name}")

    # 3) concat
    output_path = (ROOT / args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if len(segments) == 1:
        # just move/copy single
        import shutil
        shutil.copyfile(segments[0], output_path)
    else:
        print("[FINAL] Concatenando segmentos...")
        concat_segments(segments, output_path)

    print(f"[DONE] Vídeo gerado: {output_path}")
    # print total duration
    total = sum(m.duration for m in media_list)
    print(f"[INFO] Duração total aproximada: {total/60:.2f} min ({total:.1f}s)")


if __name__ == "__main__":
    main()
