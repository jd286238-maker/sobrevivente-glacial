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

# Stickman skill (scripts, colors, sounds, sticker character)
SKILL_DIR = ROOT / ".opencode" / "skills" / "stickman"
SKILL_SCRIPTS = SKILL_DIR / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

# Skill scripts (obrigatório)
from audio_kit import Mix  # noqa: E402
from common import ffmpeg as ffmpeg_bin  # noqa: E402

# Paleta da skill (style-bible): dusk purple -> coral -> amber, teal, cream, rim light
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
    "ink": (28, 26, 43),
    "white": (255, 255, 255),
}

W, H, FPS = 1920, 1080, 30


def run(cmd, check=True):
    cmd = [str(c) for c in cmd]
    # resolve ffmpeg/ffprobe via skill common when applicable
    if cmd and cmd[0] == "ffmpeg":
        cmd[0] = ffmpeg_bin()
    if cmd and cmd[0] == "ffprobe":
        ff = Path(ffmpeg_bin())
        probe = ff.with_name("ffprobe" + ff.suffix) if ff.suffix else ff.with_name("ffprobe")
        cmd[0] = str(probe) if probe.exists() else "ffprobe"
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{p.stderr}")
    return p


def ensure_dirs():
    for d in [AUDIO_DIR, FRAMES_DIR, VIDEO_DIR, TMP_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def load_font(size):
    for p in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def load_bold_font(size):
    for p in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


FONT = FONT_BOLD = FONT_SMALL = FONT_HUD = FONT_SUB = None


def init_fonts():
    global FONT, FONT_BOLD, FONT_SMALL, FONT_HUD, FONT_SUB
    FONT = load_font(28)
    FONT_BOLD = load_bold_font(40)
    FONT_SMALL = load_font(22)
    FONT_HUD = load_bold_font(30)
    FONT_SUB = load_bold_font(68)


@dataclass
class SceneMedia:
    index: int
    scene: dict
    audio_path: Path
    duration: float
    sentences: list
    audio_duration: float = 0.0
    mix_path: Optional[Path] = None
    voice_start: float = 0.0


def split_sentences(text):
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
    return parts if parts else [text.strip()]


async def synthesize_one(text, voice, rate, out_path, pitch="+0Hz"):
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    await communicate.save(str(out_path))


def ffprobe_duration(path):
    p = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)])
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
    return (int(lerp(a[0], b[0], t)), int(lerp(a[1], b[1], t)), int(lerp(a[2], b[2], t)))


def vertical_gradient(draw, x0, x1, stops, h):
    if len(stops) == 2:
        stops = [(0.0, stops[0]), (1.0, stops[1])]
    for y in range(h):
        tt = y / max(1, h - 1)
        col = stops[-1][1]
        for i in range(1, len(stops)):
            p0, c0 = stops[i - 1]
            p1, c1 = stops[i]
            if tt <= p1 or i == len(stops) - 1:
                span = max(1e-6, p1 - p0)
                col = mix_color(c0, c1, (tt - p0) / span)
                break
        draw.line([(x0, y), (x1, y)], fill=col)


def wrap_text(draw, text, font, max_width):
    words, lines, line = text.split(), [], ""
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


def draw_subtitle(draw, text, w, h):
    """Legenda branca grande com contorno preto grosso, direto na tela (sem caixa)."""
    if not text:
        return
    lines = wrap_text(draw, text, FONT_SUB, int(w * 0.84))
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] = lines[-1].rstrip(". ") + "..."
    line_h = draw.textbbox((0, 0), "Ag", font=FONT_SUB)[3] + 18
    block_h = line_h * len(lines)
    y = h - 38 - block_h
    for line in lines:
        bb = draw.textbbox((0, 0), line, font=FONT_SUB)
        lw = bb[2] - bb[0]
        x = (w - lw) // 2 - bb[0]
        ly = y - bb[1]
        # contorno grosso extra para leitura sem fundo
        draw.text((x, ly), line, font=FONT_SUB, fill=PAL["white"], stroke_width=12, stroke_fill=(0, 0, 0))
        y += line_h


def draw_hud(draw, scene, w):
    dia = scene["dia"]
    t_out = scene["temperatura_fora"]
    t_in = scene["temperatura_dentro"]
    pad = 16
    box_w, box_h = 420, 132
    x0 = 40
    y0 = 30
    # painel explicativo esquerdo (HUD) - sem "Cena X/30"
    draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + box_h], radius=14, fill=(10, 22, 42, 190), outline=(88, 128, 170, 200), width=3)
    draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + 44], radius=14, fill=(16, 34, 60, 220))
    draw.rectangle([x0, y0 + 30, x0 + box_w, y0 + 44], fill=(16, 34, 60, 220))
    draw.text((x0 + pad, y0 + 9), f"DIA {dia}  •  SOBREVIVÊNCIA", font=FONT_HUD, fill=PAL["amber"])
    draw.text((x0 + pad, y0 + 58), f"FORA: {t_out}°C", font=FONT_SMALL, fill=(160, 205, 255))
    draw.text((x0 + pad + 190, y0 + 58), f"DENTRO: {t_in:+d}°C", font=FONT_SMALL, fill=(255, 196, 140))

    def t_to_x(t):
        return x0 + pad + int((clamp(t, -60, 20) + 60) / 80 * (box_w - 2 * pad))

    bar_y = y0 + 96
    draw.rounded_rectangle([x0 + pad, bar_y, x0 + box_w - pad, bar_y + 12], radius=6, fill=(35, 45, 60))
    xo = t_to_x(t_out)
    xi = t_to_x(t_in)
    draw.rounded_rectangle([x0 + pad, bar_y, xo, bar_y + 12], radius=6, fill=(90, 150, 255))
    draw.ellipse([xo - 7, bar_y - 2, xo + 7, bar_y + 14], fill=(210, 235, 255), outline=(40, 60, 90))
    draw.ellipse([xi - 7, bar_y - 2, xi + 7, bar_y + 14], fill=PAL["amber"], outline=(90, 50, 20))
    draw.text((x0 + pad, bar_y + 16), "frio mortal", font=FONT_SMALL, fill=(150, 175, 195))
    draw.text((x0 + box_w - pad - 80, bar_y + 16), "abrigo", font=FONT_SMALL, fill=(150, 175, 195))


def draw_snow(draw, w, h, t, intensity=0.5, wind=0.2):
    rnd = random.Random(9001)
    n = int(40 + 180 * clamp(intensity, 0.0, 1.0))
    for i in range(n):
        x0 = rnd.uniform(0, w)
        y0 = rnd.uniform(0, h)
        sp = rnd.uniform(40, 140) * (0.6 + intensity)
        drift = rnd.uniform(-30, 30) + wind * 60
        y = (y0 + t * sp) % (h + 10) - 5
        x = (x0 + math.sin(t * 0.7 + i) * 18 + drift * t * 0.1) % w
        r = rnd.uniform(1.5, 3.8)
        a = int(120 + 90 * rnd.random())
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(235, 244, 255, a))


def draw_mountains_back(draw, w, h, color, base_y, peaks, seed=10):
    rnd = random.Random(seed)
    pts = [(0, h), (0, base_y)]
    step = w / max(1, len(peaks) - 1)
    for i, pk in enumerate(peaks):
        x = i * step + rnd.uniform(-20, 20)
        y = base_y - pk + rnd.uniform(-18, 18)
        pts.append((clamp(x, 0, w), clamp(y, 40, h - 100)))
    pts += [(w, base_y), (w, h)]
    draw.polygon(pts, fill=color)


def draw_ground(draw, w, h, ground_y, top_col, bot_col):
    draw.rectangle([0, ground_y, w, h], fill=bot_col)
    # neve no chão
    pts = [(0, h), (0, ground_y)]
    for i in range(0, w + 40, 40):
        yy = ground_y + math.sin(i * 0.03) * 10 - 10
        pts.append((i, yy))
    pts += [(w, h)]
    draw.polygon(pts, fill=top_col)
    # sombra gelo
    draw.rectangle([0, ground_y + 30, w, h], fill=(0, 0, 0, 25))


def draw_cliff_scene(draw, w, h, scene, t):
    # penhasco a -55C, céu tempestuoso
    stops = [(0.0, (18, 28, 58)), (0.45, (40, 60, 100)), (0.75, (80, 100, 130)), (1.0, (120, 135, 150))]
    vertical_gradient(draw, 0, w, stops, h)
    draw_mountains_back(draw, w, h, (60, 75, 105), int(h * 0.52), [180, 260, 200, 300, 220, 280, 190], seed=21)
    draw_mountains_back(draw, w, h, (90, 105, 130), int(h * 0.60), [120, 180, 140, 210, 150, 190, 130], seed=22)
    # penhasco à direita
    cliff = [(int(w*0.55), int(h*0.60)), (int(w*0.72), int(h*0.45)), (int(w*0.88), int(h*0.48)), (w, int(h*0.42)), (w,h), (int(w*0.55),h)]
    draw.polygon(cliff, fill=(95, 100, 115))
    draw.polygon([(int(w*0.55), int(h*0.60)), (int(w*0.72), int(h*0.45)), (int(w*0.88), int(h*0.48)), (int(w*0.90), int(h*0.56)), (int(w*0.72), int(h*0.62))], fill=(140, 150, 165))
    # abismo
    draw.polygon([(0,h),(0,int(h*0.82)),(int(w*0.55),int(h*0.60)),(int(w*0.55),h)], fill=(160, 175, 190))
    draw.rectangle([0,int(h*0.82),int(w*0.55),h], fill=(120, 140, 160))
    # neblina do abismo
    for i in range(6):
        yy = int(h*0.78) + i*18
        draw.rectangle([0, yy, int(w*0.58), yy+18], fill=(210, 225, 240, 35))
    draw_snow(draw, w, h, t, intensity=0.6, wind=0.6)


def draw_climb_scene(draw, w, h, scene, t):
    stops = [(0.0, (16, 26, 52)), (0.5, (55, 78, 120)), (1.0, (120, 140, 160))]
    vertical_gradient(draw, 0, w, stops, h)
    draw_mountains_back(draw, w, h, (55, 70, 100), int(h*0.50), [200, 280, 220, 320, 240, 260, 200], seed=31)
    # parede inclinada
    draw.polygon([(0,h),(0,int(h*0.85)),(int(w*0.35),int(h*0.62)),(int(w*0.65),int(h*0.48)),(w,int(h*0.40)),(w,h)], fill=(120, 132, 150))
    draw.polygon([(0,h),(0,int(h*0.92)),(int(w*0.35),int(h*0.72)),(int(w*0.65),int(h*0.58)),(w,int(h*0.52)),(w,h)], fill=(165, 180, 195))
    # corda
    draw.line([(int(w*0.52), int(h*0.18)), (int(w*0.50), int(h*0.78))], fill=(210, 190, 140), width=4)
    draw_snow(draw, w, h, t, intensity=0.35, wind=0.3)


def draw_rock_shelter_scene(draw, w, h, scene, t):
    stops = [(0.0, (10, 18, 40)), (0.45, (30, 45, 75)), (1.0, (70, 85, 110))]
    vertical_gradient(draw, 0, w, stops, h)
    draw_mountains_back(draw, w, h, (45, 58, 86), int(h*0.55), [160, 240, 180, 260, 200, 220, 170], seed=41)
    draw_ground(draw, w, h, int(h*0.78), (210, 225, 235), (150, 165, 180))
    # rocha abrigo
    draw.polygon([(int(w*0.18),int(h*0.80)),(int(w*0.20),int(h*0.56)),(int(w*0.36),int(h*0.46)),(int(w*0.52),int(h*0.52)),(int(w*0.56),int(h*0.80))], fill=(85, 82, 90))
    draw.polygon([(int(w*0.24),int(h*0.80)),(int(w*0.28),int(h*0.60)),(int(w*0.38),int(h*0.56)),(int(w*0.46),int(h*0.62)),(int(w*0.46),int(h*0.80))], fill=(35, 35, 45))
    # neve por cima
    draw.polygon([(int(w*0.20),int(h*0.56)),(int(w*0.36),int(h*0.46)),(int(w*0.52),int(h*0.52)),(int(w*0.46),int(h*0.54)),(int(w*0.36),int(h*0.50)),(int(w*0.26),int(h*0.58))], fill=(235, 242, 248))
    draw_snow(draw, w, h, t, intensity=0.35, wind=0.2)


def draw_igloo_scene(draw, w, h, scene, t):
    stops = [(0.0, (14, 24, 52)), (0.5, (45, 70, 115)), (1.0, (110, 130, 150))]
    vertical_gradient(draw, 0, w, stops, h)
    draw_mountains_back(draw, w, h, (70, 88, 120), int(h*0.52), [140, 200, 160, 240, 180, 210, 150], seed=51)
    draw_ground(draw, w, h, int(h*0.76), (220, 232, 242), (170, 185, 200))
    # iglu
    cx, cy = int(w*0.38), int(h*0.76)
    rw, rh = 210, 130
    draw.ellipse([cx-rw-6, cy-rh-6, cx+rw+6, cy+20], fill=(235, 242, 248))
    draw.ellipse([cx-rw, cy-rh, cx+rw, cy+16], fill=(200, 218, 232), outline=(170, 190, 210), width=3)
    # blocos
    for row in range(4):
        yy = cy - rh + 20 + row*35
        off = 20 if row%2 else 0
        for col in range(-3,4):
            xx = cx + col*70 + off
            draw.arc([xx-40, yy-18, xx+40, yy+18], 200, 340, fill=(160, 182, 205), width=2)
    # entrada túnel
    draw.ellipse([cx+rw-40, cy-50, cx+rw+60, cy+18], fill=(40, 55, 75))
    draw.ellipse([cx+rw-30, cy-44, cx+rw+50, cy+12], fill=(25, 35, 55))
    # brilho interno
    draw.ellipse([cx+rw-10, cy-30, cx+rw+30, cy+6], fill=(255, 180, 90, 120))
    draw_snow(draw, w, h, t, intensity=0.25, wind=0.15)


def draw_hunt_scene(draw, w, h, scene, t):
    stops = [(0.0, (18, 30, 58)), (0.5, (60, 88, 130)), (1.0, (140, 155, 170))]
    vertical_gradient(draw, 0, w, stops, h)
    draw_mountains_back(draw, w, h, (75, 92, 125), int(h*0.52), [120, 180, 150, 220, 160, 200, 140], seed=61)
    draw_ground(draw, w, h, int(h*0.76), (225, 235, 245), (175, 190, 205))
    # arbustos enterrados
    for x in (200, 340, 1500, 1650):
        draw.ellipse([x-50, int(h*0.74)-30, x+50, int(h*0.74)+20], fill=(90, 105, 110))
        draw.ellipse([x-40, int(h*0.74)-22, x+40, int(h*0.74)+16], fill=(210, 225, 235))
    # lebre (alvo)
    hx, hy = int(w*0.72), int(h*0.73)
    hop = abs(math.sin(t*2))*8
    draw.ellipse([hx-22, hy-14-hop, hx+22, hy+10-hop], fill=(235, 240, 245), outline=(200,210,220))
    draw.ellipse([hx+10, hy-36-hop, hx+20, hy-10-hop], fill=(235,240,245), outline=(200,210,220))
    draw.ellipse([hx-20, hy-6-hop, hx-10, hy+2-hop], fill=(30,30,30))
    # pegadas
    for i in range(6):
        px = int(w*0.58) + i*28
        py = int(h*0.80) + (i%2)*10
        draw.ellipse([px-6,py-3,px+6,py+3], fill=(180,195,210))
    draw_snow(draw, w, h, t, intensity=0.2, wind=0.2)


def draw_avalanche_scene(draw, w, h, scene, t):
    stops = [(0.0, (30, 40, 60)), (0.5, (90, 105, 125)), (1.0, (150, 160, 175))]
    vertical_gradient(draw, 0, w, stops, h)
    draw_mountains_back(draw, w, h, (80, 90, 110), int(h*0.48), [200, 300, 240, 340, 260, 280, 220], seed=71)
    # massa de avalanche
    slide = (t * 120) % 300
    for i in range(8):
        yy = int(h*0.30) + i*70 + int(slide)
        xx = int(w*0.15) + i*60
        draw.ellipse([xx-220, yy-60, xx+420, yy+80], fill=(225, 235, 245, 180))
    draw_ground(draw, w, h, int(h*0.74), (215, 228, 238), (160, 175, 190))
    # nuvem de neve
    for i in range(10):
        nx = (i*220 + t*80) % (w+200) - 100
        ny = int(h*0.55) + (i%3)*40
        draw.ellipse([nx, ny, nx+260, ny+90], fill=(235, 242, 250, 120))
    draw_snow(draw, w, h, t, intensity=0.95, wind=1.0)


def draw_valley_scene(draw, w, h, scene, t):
    # nascer do sol no vale seguro
    stops = [(0.0, (40, 55, 110)), (0.35, (210, 120, 90)), (0.6, (250, 190, 120)), (1.0, (140, 170, 140))]
    vertical_gradient(draw, 0, w, stops, h)
    # sol
    sx, sy = int(w*0.62), int(h*0.42)
    for r in range(140, 0, -10):
        a = int(18 * (r/140))
        draw.ellipse([sx-r, sy-r, sx+r, sy+r], fill=(255, 220, 140, a))
    draw.ellipse([sx-36, sy-36, sx+36, sy+36], fill=(255, 235, 170))
    draw_mountains_back(draw, w, h, (90, 80, 110), int(h*0.50), [180, 260, 200, 320, 220, 260, 190], seed=81)
    draw_mountains_back(draw, w, h, (110, 120, 130), int(h*0.60), [120, 170, 130, 200, 150, 180, 130], seed=82)
    # vale com verde
    draw_ground(draw, w, h, int(h*0.74), (210, 225, 220), (140, 160, 140))
    draw.rectangle([0, int(h*0.80), w, h], fill=(95, 130, 90))
    for i in range(0, w, 90):
        hh2 = 40 + (i*7 % 30)
        draw.polygon([(i, int(h*0.80)), (i+25, int(h*0.80)-hh2), (i+50, int(h*0.80))], fill=(50, 95, 60))
    # arbustos
    for x in (120, 420, 980, 1350, 1700):
        draw.ellipse([x-60, int(h*0.78)-30, x+60, int(h*0.78)+20], fill=(70, 120, 70))
    draw_snow(draw, w, h, t, intensity=0.06, wind=0.05)


def draw_info_panel_scene(draw, w, h, scene, t):
    stops = [(0.0, (10, 22, 46)), (0.45, (18, 40, 78)), (1.0, (6, 14, 28))]
    vertical_gradient(draw, 0, w, stops, h)
    # grade sutil
    for x in range(0, w, 80):
        draw.line([(x,0),(x,h)], fill=(60, 110, 160, 20), width=1)
    for y in range(0, h, 80):
        draw.line([(0,y),(w,y)], fill=(60, 110, 160, 20), width=1)
    panel = scene.get("painel") or {}
    titulo = panel.get("titulo", "PAINEL")
    linhas = panel.get("linhas", [])
    # caixa painel
    pw, ph = int(w*0.72), int(h*0.52)
    px, py = (w-pw)//2, int(h*0.18)
    draw.rounded_rectangle([px, py, px+pw, py+ph], radius=22, fill=(12, 28, 52, 230), outline=(120, 190, 255), width=4)
    draw.rounded_rectangle([px, py, px+pw, py+86], radius=22, fill=(20, 50, 90, 240))
    draw.rectangle([px, py+60, px+pw, py+86], fill=(20, 50, 90, 240))
    # titulo
    tb = draw.textbbox((0,0), titulo, font=FONT_HUD)
    draw.text((px + (pw-(tb[2]-tb[0]))//2, py+26), titulo, font=FONT_HUD, fill=PAL["amber"])
    # linhas
    y = py + 130
    for i, ln in enumerate(linhas):
        bullet = f"• {ln}"
        draw.text((px+80, y), bullet, font=FONT_BOLD, fill=PAL["white"])
        y += 86
    # ícone simples
    draw.ellipse([px+pw-180, py+150, px+pw-60, py+270], outline=(120,200,255), width=5)
    draw.line([(px+pw-120, py+170),(px+pw-120, py+250)], fill=(120,200,255), width=4)
    draw.line([(px+pw-160, py+210),(px+pw-80, py+210)], fill=(120,200,255), width=4)
    draw_snow(draw, w, h, t, intensity=0.15, wind=0.1)


def draw_scene_environment(draw, w, h, scene, t):
    action = scene.get("acao", "penhasco")
    dia = int(scene.get("dia", 1))
    if action == "painel":
        draw_info_panel_scene(draw, w, h, scene, t)
    elif action in ("avalanche",):
        draw_avalanche_scene(draw, w, h, scene, t)
    elif action in ("cacando", "defendendo") and dia >= 16:
        draw_hunt_scene(draw, w, h, scene, t)
    elif action in ("construindo", "esculpindo") and 8 <= dia <= 15:
        draw_igloo_scene(draw, w, h, scene, t)
    elif action in ("descendo", "chegando") or dia >= 24:
        if dia >= 30 or action == "chegando":
            draw_valley_scene(draw, w, h, scene, t)
        else:
            draw_climb_scene(draw, w, h, scene, t)
    elif action in ("escalando",):
        draw_climb_scene(draw, w, h, scene, t)
    elif action in ("abrigo_rocha", "fogueira") or (1 <= dia <= 7):
        draw_rock_shelter_scene(draw, w, h, scene, t)
    elif action in ("penhasco", "observando"):
        draw_cliff_scene(draw, w, h, scene, t)
    else:
        draw_cliff_scene(draw, w, h, scene, t)


def draw_fire(draw, w, h, t, intensity, cx=None, base_y=None):
    if intensity <= 0.01:
        return
    if cx is None:
        cx = int(w * 0.30)
    if base_y is None:
        base_y = int(h * 0.82)
    draw.rounded_rectangle([cx - 70, base_y - 10, cx + 70, base_y + 18], radius=8, fill=(70, 40, 20), outline=(40, 20, 10))
    draw.rounded_rectangle([cx - 55, base_y - 24, cx + 60, base_y + 4], radius=8, fill=(85, 50, 25), outline=(40, 20, 10))
    flame_h = int(70 + 50 * intensity)
    flick = math.sin(t * 10) * 6 + math.sin(t * 17) * 4
    for i, (fw, fh, col) in enumerate([(50, flame_h, (255, 120, 30)), (34, int(flame_h * 0.75), (255, 180, 50)), (18, int(flame_h * 0.5), (255, 240, 150))]):
        ox = flick * (1 - i * 0.25)
        top = (cx + ox, base_y - fh)
        left = (cx - fw / 2 + ox * 0.3, base_y)
        right = (cx + fw / 2 + ox * 0.3, base_y)
        draw.polygon([left, top, right], fill=col)
    rnd = random.Random(int(t * 30))
    for _ in range(int(10 * intensity)):
        sx = cx + rnd.randint(-25, 25)
        sy = base_y - flame_h - rnd.randint(0, 40)
        draw.ellipse([sx - 2, sy - 2, sx + 2, sy + 2], fill=(255, 200, 80, 200))


COAT_COLORS = {
    0: (240, 112, 90),
    1: (222, 96, 74),
    2: (150, 96, 60),
    3: (110, 126, 148),
    4: (92, 72, 56),
}


def evolution_stage(dia):
    if dia <= 5:
        return 0
    if dia <= 11:
        return 1
    if dia <= 18:
        return 2
    if dia <= 24:
        return 3
    return 4


def sticker_stickman(draw, w, h, scene, t):
    """Personagem sticker alto e centralizado, com roupa/arma evoluindo por dia."""
    action = scene.get("acao", "sentado")
    fogo = float(scene.get("fogo", 0.0))
    momento = scene.get("momento", "noite")
    dia = int(scene.get("dia", 1))
    stage = evolution_stage(dia)
    coat = COAT_COLORS[stage]

    cx = int(w * 0.50)
    feet_y = int(h * 0.84)
    leg_len = 118
    cy = feet_y - leg_len
    body_h = 275
    head_r = 74
    torso_w = 70

    leg_spread = 34
    bob = math.sin(t * 2.5) * 2.5
    arm_l = (-84, 132)
    arm_r = (84, 132)
    lean = 0
    look = 0

    # desenhado deitado, centralizado
    if action == "dormindo":
        gy = int(h * 0.80)
        draw.ellipse([cx - 210, gy + 24, cx + 220, gy + 76], fill=(0, 0, 0, 96))

        def sl(x0, y0, x1, y1, col, wd):
            draw.line([(x0, y0), (x1, y1)], fill=PAL["white"], width=wd + 12, joint="curve")
            draw.line([(x0, y0), (x1, y1)], fill=col, width=wd, joint="curve")

        sl(cx - 120, gy, cx + 84, gy - 18, coat, 34)
        sl(cx + 74, gy - 14, cx + 176, gy - 24, PAL["cream"], 22)
        sl(cx + 74, gy - 14, cx + 170, gy + 8, PAL["cream"], 22)
        hx, hy, hr = cx - 170, gy - 24, 52
        draw.ellipse([hx - hr - 9, hy - hr - 9, hx + hr + 9, hy + hr + 9], fill=PAL["white"])
        draw.ellipse([hx - hr, hy - hr, hx + hr, hy + hr], fill=PAL["cream"], outline=PAL["ink"], width=4)
        draw.line([(hx + 10, hy - 4), (hx + 34, hy - 4)], fill=PAL["ink"], width=5)
        draw.arc([hx + 24, hy + 10, hx + 52, hy + 28], 0, 180, fill=PAL["ink"], width=4)
        draw.polygon([(hx - 40, hy - 24), (hx + 38, hy - 24), (hx - 2, hy - 88)], fill=PAL["amber"], outline=PAL["white"])
        draw.rectangle([hx - 44, hy - 24, hx + 42, hy - 8], fill=(255, 194, 120), outline=PAL["white"], width=4)
        draw.ellipse([hx - 8, hy - 98, hx + 18, hy - 72], fill=PAL["cream"], outline=PAL["white"])
        z = int((t * 22) % 34)
        draw.text((hx + 34, hy - 112 - z), "Zz", font=FONT_HUD, fill=(200, 220, 255))
        return

    # --- poses por ação (sempre centralizado) ---
    if action == "caminhando":
        step = math.sin(t * 6) * 24
        leg_spread = 22 + abs(step) * 0.5
        arm_l = (-84 - step * 0.5, 128)
        arm_r = (84 + step * 0.5, 128)
        bob = math.sin(t * 6) * 4
        look = 8
    elif action == "sentado":
        feet_y = int(h * 0.86)
        cy = feet_y - leg_len
        body_h = 238
        leg_spread = 54
        arm_l = (-60, 150)
        arm_r = (60, 150)
        bob = math.sin(t * 1.5) * 1.5
    elif action in ("fogueira", "abrigo_rocha"):
        body_h = 244
        arm_l = (-104, 54)  # mão esticada para a fogueira
        arm_r = (74, 118)
        leg_spread = 46
        bob = math.sin(t * 3) * 2
        look = -10
    elif action == "explorando":
        arm_l = (-72, 10)
        arm_r = (104, -34)
        bob = math.sin(t * 2) * 2
        look = 12
    elif action == "olhando":
        arm_l = (-78, 120)
        arm_r = (78, 120)
        bob = math.sin(t * 1.8) * 2
        look = 14
    elif action in ("observando", "penhasco"):
        arm_l = (-44, -8)  # mão na testa
        arm_r = (78, 118)
        bob = math.sin(t * 1.5) * 1.5
        look = 16
        lean = -2
    elif action in ("construindo", "esculpindo"):
        arm_l = (-30, 96)
        arm_r = (96, 48 + math.sin(t * 4) * 14)
        leg_spread = 44
        bob = abs(math.sin(t * 4)) * 4
        look = 8
    elif action == "cozinhando":
        body_h = 252
        arm_l = (-70, 120)
        arm_r = (96, 70)
        leg_spread = 44
        bob = math.sin(t * 2) * 2
        look = 6
    elif action == "bebendo":
        arm_l = (-78, 122)
        arm_r = (28, -6)  # mão na boca
        bob = math.sin(t * 1.5) * 1.5
        look = 4
    elif action == "escutando":
        arm_l = (-18, -16)  # mão na orelha
        arm_r = (78, 120)
        lean = -5
        bob = math.sin(t * 1.2) * 1.2
        look = 16
    elif action == "desenhando":
        arm_l = (-40, 110)
        arm_r = (100, 36 + math.sin(t * 3) * 8)
        bob = math.sin(t * 2) * 1.2
        look = 10
    elif action == "defendendo":
        lean = 6
        arm_l = (-84, 96)
        arm_r = (74, -150)  # arma erguida
        bob = math.sin(t * 5) * 2.5
        leg_spread = 44
        look = 18
    elif action == "saindo":
        step = math.sin(t * 5) * 22
        arm_l = (-84 - step * 0.4, 128)
        arm_r = (84 + step * 0.4, 128)
        bob = math.sin(t * 5) * 4
        leg_spread = 20 + abs(step) * 0.5
        look = 10
    elif action in ("escalando", "descendo"):
        step = math.sin(t * 3) * 18
        arm_l = (-92, 30 - step)
        arm_r = (92, -20 + step)
        leg_spread = 36
        bob = math.sin(t * 3) * 3
        lean = 6 if action == "descendo" else -4
        look = 8
    elif action == "cacando":
        lean = 10
        arm_l = (-50, 86)
        arm_r = (120, 10 + math.sin(t * 2.5) * 8)  # lança pronta
        leg_spread = 46
        bob = math.sin(t * 2) * 2
        look = 18
    elif action == "avalanche":
        lean = -12
        arm_l = (-110, 20)
        arm_r = (90, -40)
        leg_spread = 54
        bob = abs(math.sin(t * 6)) * 5
        look = -18
    elif action == "chegando":
        step = math.sin(t * 4) * 18
        arm_l = (-70, -20)
        arm_r = (90, -60)  # braço erguido vitória
        leg_spread = 28 + abs(step) * 0.4
        bob = math.sin(t * 4) * 3
        look = 6
    elif action == "painel":
        arm_l = (-70, 120)
        arm_r = (100, 60)
        bob = math.sin(t * 1.5) * 1.5
        look = 10

    shoulder_y = cy - body_h + bob
    shoulder_x = cx + lean
    head_cy = shoulder_y - head_r + 14
    sh_l = (shoulder_x - torso_w + 12, shoulder_y + 22)
    sh_r = (shoulder_x + torso_w - 12, shoulder_y + 22)
    hand_l = (shoulder_x + arm_l[0], shoulder_y + arm_l[1])
    hand_r = (shoulder_x + arm_r[0], shoulder_y + arm_r[1])

    def sline(x0, y0, x1, y1, color, width, outline_w=None):
        ow = width + 12 if outline_w is None else outline_w
        draw.line([(x0, y0), (x1, y1)], fill=PAL["white"], width=ow, joint="curve")
        draw.line([(x0, y0), (x1, y1)], fill=color, width=width, joint="curve")

    # sombra no chão (mais forte para destacar o sticker)
    shadow_w = int(140 + leg_spread * 1.5)
    draw.ellipse([cx - shadow_w, feet_y - 16, cx + shadow_w, feet_y + 40], fill=(0, 0, 0, 120))
    draw.ellipse([cx - int(shadow_w*0.6), feet_y - 6, cx + int(shadow_w*0.6), feet_y + 24], fill=(0, 0, 0, 70))

    # capa pesada (último estágio)
    if stage >= 4:
        draw.polygon([
            (shoulder_x - torso_w - 26, shoulder_y + 20),
            (shoulder_x - torso_w - 58, cy + 60),
            (cx, cy + 96),
            (shoulder_x + torso_w + 58, cy + 60),
            (shoulder_x + torso_w + 26, shoulder_y + 20),
        ], fill=(64, 50, 40), outline=PAL["white"])

    # mochila a partir do estágio 2 (atrás do torso)
    if stage >= 2:
        draw.rounded_rectangle([shoulder_x - torso_w - 36, shoulder_y + 44, shoulder_x - torso_w + 8, shoulder_y + 158],
                               radius=16, fill=(88, 66, 46), outline=PAL["white"], width=4)

    # pernas + botas
    sline(cx, cy, cx - leg_spread, feet_y, PAL["cream"], 22)
    sline(cx, cy, cx + leg_spread, feet_y, PAL["cream"], 22)
    for fx in (cx - leg_spread, cx + leg_spread):
        draw.rounded_rectangle([fx - 22, feet_y - 14, fx + 22, feet_y + 12], radius=9,
                               fill=PAL["ink"], outline=PAL["white"], width=4)

    # torso (casaco evolutivo)
    torso_top = shoulder_y - 4
    torso_bot = cy + 12
    draw.rounded_rectangle([shoulder_x - torso_w - 9, torso_top - 9, shoulder_x + torso_w + 9, torso_bot + 9],
                           radius=36, fill=PAL["white"])
    draw.rounded_rectangle([shoulder_x - torso_w, torso_top, shoulder_x + torso_w, torso_bot],
                           radius=30, fill=coat, outline=PAL["ink"], width=4)
    draw.line([(shoulder_x, torso_top + 26), (shoulder_x, torso_bot - 14)],
              fill=mix_color(coat, (0, 0, 0), 0.25), width=4)
    for i in range(3):
        by = torso_top + 56 + i * 48
        draw.ellipse([shoulder_x - 5, by - 5, shoulder_x + 5, by + 5], fill=(255, 214, 150), outline=PAL["ink"])

    # gola de pele a partir do estágio 1
    if stage >= 1:
        collar_col = PAL["cream"] if stage < 4 else (245, 240, 230)
        draw.rounded_rectangle([shoulder_x - torso_w - 16, shoulder_y - 14, shoulder_x + torso_w + 16, shoulder_y + 26],
                               radius=20, fill=collar_col, outline=PAL["white"], width=3)

    # ombreiras a partir do estágio 3
    if stage >= 3:
        for sx in (shoulder_x - torso_w - 10, shoulder_x + torso_w + 10):
            draw.ellipse([sx - 30, shoulder_y - 6, sx + 30, shoulder_y + 50],
                         fill=(122, 130, 142), outline=PAL["white"], width=4)

    # braços + mãos
    sline(*sh_l, *hand_l, coat, 20)
    draw.ellipse([hand_l[0] - 17, hand_l[1] - 17, hand_l[0] + 17, hand_l[1] + 17],
                 fill=PAL["cream"], outline=PAL["white"], width=5)
    sline(*sh_r, *hand_r, coat, 20)
    draw.ellipse([hand_r[0] - 17, hand_r[1] - 17, hand_r[0] + 17, hand_r[1] + 17],
                 fill=PAL["cream"], outline=PAL["white"], width=5)

    # punhos de pele
    if stage >= 2:
        for hx, hy in (hand_l, hand_r):
            draw.ellipse([hx - 22, hy - 22, hx + 22, hy + 22], outline=(240, 236, 226), width=8)

    # arma evolutiva na mão direita
    weapon = None
    if action == "defendendo":
        weapon = "torch"
    elif action in ("cacando", "descendo", "escalando", "avalanche"):
        weapon = "spear"
    elif action in ("construindo", "esculpindo") and 8 <= dia <= 15:
        weapon = "knife"
    elif stage >= 3:
        weapon = "axe"
    elif stage == 2:
        weapon = "spear"
    elif stage == 1:
        weapon = "knife"

    hx, hy = hand_r
    if weapon == "spear":
        top = hy - 300
        draw.line([(hx, hy + 50), (hx, top)], fill=PAL["white"], width=20)
        draw.line([(hx, hy + 50), (hx, top)], fill=(122, 86, 54), width=11)
        draw.polygon([(hx, top - 54), (hx + 24, top + 4), (hx, top + 26), (hx - 24, top + 4)],
                     fill=(206, 216, 226), outline=PAL["white"])
    elif weapon == "axe":
        top = hy - 250
        draw.line([(hx, hy + 40), (hx, top)], fill=PAL["white"], width=20)
        draw.line([(hx, hy + 40), (hx, top)], fill=(112, 80, 50), width=11)
        draw.polygon([(hx - 4, top - 10), (hx - 78, top + 20), (hx - 64, top + 92), (hx - 4, top + 60)],
                     fill=(176, 186, 198), outline=PAL["white"])
        draw.polygon([(hx - 4, top - 10), (hx - 44, top + 8), (hx - 36, top + 46), (hx - 4, top + 34)],
                     fill=(214, 224, 234))
    elif weapon == "knife":
        draw.polygon([(hx, hy), (hx, hy - 52), (hx + 20, hy - 52), (hx + 24, hy - 10)],
                     fill=(206, 216, 228), outline=PAL["white"])
        draw.line([(hx, hy), (hx, hy + 20)], fill=PAL["white"], width=16)
        draw.line([(hx, hy), (hx, hy + 20)], fill=(96, 64, 42), width=8)
    elif weapon == "torch":
        top = hy - 96
        draw.line([(hx, hy), (hx + 6, top)], fill=PAL["white"], width=18)
        draw.line([(hx, hy), (hx + 6, top)], fill=(90, 55, 25), width=9)
        flick = math.sin(t * 12) * 5
        draw.polygon([(hx - 20 + flick, top), (hx + 6, top - 54), (hx + 32 + flick, top)],
                     fill=(255, 150, 30), outline=PAL["white"])
        draw.polygon([(hx - 9 + flick * 0.5, top - 2), (hx + 6, top - 36), (hx + 21 + flick * 0.5, top - 2)],
                     fill=(255, 228, 120))

    # cachecol
    scarf_y = shoulder_y + 4
    draw.rounded_rectangle([shoulder_x - 34, scarf_y - 10, shoulder_x + 36, scarf_y + 20],
                           radius=11, fill=(214, 88, 72), outline=PAL["white"], width=4)
    tail_wave = math.sin(t * 4) * 7
    sline(shoulder_x + 22, scarf_y + 8, shoulder_x + 56, scarf_y + 44 + tail_wave,
          (214, 88, 72), 12, outline_w=20)

    # capuz (atrás da cabeça) a partir do estágio 2
    if stage >= 2:
        draw.ellipse([shoulder_x - head_r - 20, head_cy - head_r - 22, shoulder_x + head_r + 20, head_cy + head_r + 16],
                     outline=mix_color(coat, (0, 0, 0), 0.1), width=16)

    # cabeça grande (sticker)
    draw.ellipse([shoulder_x - head_r - 9, head_cy - head_r - 9, shoulder_x + head_r + 9, head_cy + head_r + 9],
                 fill=PAL["white"])
    draw.ellipse([shoulder_x - head_r, head_cy - head_r, shoulder_x + head_r, head_cy + head_r],
                 fill=PAL["cream"], outline=PAL["ink"], width=4)

    # rosto
    ex = shoulder_x + 10 + look * 0.3
    ey = head_cy - 6
    draw.ellipse([ex - 8, ey - 11, ex + 8, ey + 11], fill=PAL["ink"])
    draw.ellipse([ex + 1, ey - 6, ex + 5, ey - 2], fill=PAL["white"])
    brow_y = ey - 24
    draw.arc([ex - 14, brow_y - 6, ex + 14, brow_y + 12], 200, 340, fill=PAL["ink"], width=3)
    mx = shoulder_x + 12 + look * 0.2
    my = head_cy + 24
    if action in ("observando", "escutando", "defendendo"):
        draw.ellipse([mx - 9, my - 4, mx + 9, my + 12], fill=(120, 50, 50), outline=PAL["ink"], width=2)
    else:
        draw.arc([mx - 14, my - 8, mx + 14, my + 12], 20, 160, fill=PAL["ink"], width=3)
    draw.ellipse([shoulder_x - 34, head_cy + 6, shoulder_x - 12, head_cy + 20], fill=(255, 170, 140, 90))

    # gorro laranja (marca do personagem)
    hat_base_y = head_cy - head_r + 20
    hat_cx = shoulder_x
    draw.polygon([(hat_cx - 44, hat_base_y), (hat_cx + 44, hat_base_y), (hat_cx + 2, hat_base_y - 68)],
                 fill=PAL["amber"], outline=PAL["white"])
    draw.rectangle([hat_cx - 48, hat_base_y - 2, hat_cx + 48, hat_base_y + 18],
                   fill=(255, 194, 120), outline=PAL["white"], width=4)
    draw.ellipse([hat_cx - 7, hat_base_y - 82, hat_cx + 17, hat_base_y - 56],
                 fill=PAL["cream"], outline=PAL["white"])

    # rim light quente da fogueira
    if fogo > 0.05:
        rim = (*PAL["rim"], 220)
        draw.arc([shoulder_x - head_r, head_cy - head_r, shoulder_x + head_r, head_cy + head_r],
                 -70, 70, fill=rim, width=3)
        draw.line([(shoulder_x + torso_w - 6, torso_top + 12), (shoulder_x + torso_w - 6, torso_bot - 10)],
                  fill=(*PAL["rim"], 120), width=3)

    # vapor da respiração no frio
    if momento == "dia" and scene.get("temperatura_fora", -50) < -35 and action in ("caminhando", "olhando", "observando", "saindo", "escutando"):
        for i in range(3):
            age = (t * 2 + i * 0.5) % 1.5
            bx = shoulder_x + 42 + age * 30
            by = head_cy + 6 - age * 12
            br = 5 + age * 8
            alpha = int(120 * (1 - age / 1.5))
            draw.ellipse([bx - br, by - br, bx + br, by + br], fill=(220, 235, 255, alpha))


def draw_bear(draw, w, h, scene, t):
    """Urso em estilo sticker (contorno branco grosso) para combinar com o personagem."""
    if not scene.get("urso"):
        return
    action = scene.get("acao", "defendendo")
    bx = int(w * 0.76)
    by = int(h * 0.72)
    if action == "defendendo":
        lunge = max(0, math.sin(t * 2.0)) * 25
        bx -= int(lunge)
        roar = max(0, math.sin(t * 2.5))
    else:
        roar = 0.0

    body_col = (70, 55, 45)
    dark = (45, 35, 28)
    fur = (95, 75, 60)

    def sticker_poly(points, fill, outline=PAL["white"], width=6):
        draw.polygon(points, fill=fill, outline=outline)
        draw.line(points + [points[0]], fill=outline, width=width, joint="curve")

    def sticker_ellipse(box, fill, outline=PAL["white"], width=6):
        x0, y0, x1, y1 = box
        draw.ellipse([x0 - 5, y0 - 5, x1 + 5, y1 + 5], fill=outline)
        draw.ellipse(box, fill=fill, outline=dark, width=3)

    # sombra
    draw.ellipse([bx - 150, by + 58, bx + 170, by + 100], fill=(0, 0, 0, 75))

    # pernas traseiras
    sticker_ellipse([bx + 40, by - 10, bx + 95, by + 78], body_col)
    sticker_ellipse([bx - 35, by - 10, bx + 20, by + 78], body_col)
    # patas
    sticker_ellipse([bx + 34, by + 55, bx + 102, by + 90], dark)
    sticker_ellipse([bx - 42, by + 55, bx + 28, by + 90], dark)

    # corpo
    sticker_ellipse([bx - 96, by - 96, bx + 136, by + 44], body_col)
    sticker_ellipse([bx - 72, by - 78, bx + 112, by + 28], fur)

    # braços dianteiros
    arm_swing = math.sin(t * 3) * 8 if action == "defendendo" else 0
    sticker_ellipse([bx - 146, by - 36 + arm_swing * 0.5, bx - 92, by + 76 + arm_swing * 0.5], body_col)
    sticker_ellipse([bx - 106, by - 46 + arm_swing, bx - 52, by + 66 + arm_swing], body_col)
    paw_y = by + 62 + arm_swing
    sticker_ellipse([bx - 156, paw_y - 12, bx - 88, paw_y + 28], dark)
    for i in range(3):
        cx = bx - 144 + i * 15
        draw.line([(cx, paw_y + 20), (cx - 2, paw_y + 36)], fill=(240, 235, 220), width=4)

    # corcunda/pescoço
    sticker_ellipse([bx - 24, by - 122, bx + 86, by - 46], body_col)
    sticker_ellipse([bx - 126, by - 116, bx - 28, by - 30], body_col)

    # cabeça
    hx = bx - 126
    hy = by - 98
    sticker_ellipse([hx - 60, hy - 50, hx + 38, hy + 48], fur)
    sticker_ellipse([hx - 80, hy - 12, hx - 12, hy + 40], (120, 95, 75))
    # nariz
    draw.ellipse([hx - 82, hy + 2, hx - 58, hy + 22], fill=(30, 25, 20), outline=PAL["white"], width=3)
    # boca
    if roar > 0.3:
        draw.ellipse([hx - 74, hy + 22, hx - 38, hy + 44 + int(roar * 10)], fill=(80, 20, 20), outline=PAL["white"], width=3)
        for i in range(4):
            tx = hx - 70 + i * 8
            draw.polygon([(tx, hy + 22), (tx + 5, hy + 22), (tx + 2, hy + 31)], fill=(240, 235, 220))
    else:
        draw.line([(hx - 72, hy + 26), (hx - 44, hy + 28)], fill=(30, 20, 15), width=4)
    # olho
    draw.ellipse([hx - 28, hy - 20, hx - 6, hy + 2], fill=(255, 210, 60), outline=PAL["white"], width=3)
    draw.ellipse([hx - 20, hy - 14, hx - 10, hy - 4], fill=(20, 10, 5))
    # orelha
    sticker_ellipse([hx + 2, hy - 58, hx + 36, hy - 24], body_col)

    if action == "defendendo":
        draw.text((bx - 130, by - 176), "URSO-DE-CARA-CURTA!", font=FONT_SMALL, fill=(255, 120, 80), stroke_width=2, stroke_fill=(0, 0, 0))


def compose_frame(scene, t, scene_duration, total_scenes, sentence_text):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    draw_scene_environment(draw, W, H, scene, t)

    # fogo posicionado conforme cenário
    fogo = float(scene.get("fogo", 0.0))
    if fogo > 0.01:
        action = scene.get("acao", "")
        dia = int(scene.get("dia", 1))
        if action in ("abrigo_rocha", "fogueira") or (1 <= dia <= 7):
            draw_fire(draw, W, H, t, fogo, cx=int(W*0.42), base_y=int(H*0.80))
        elif 8 <= dia <= 15:
            draw_fire(draw, W, H, t, fogo, cx=int(W*0.68), base_y=int(H*0.80))
        else:
            draw_fire(draw, W, H, t, fogo, cx=int(W*0.32), base_y=int(H*0.82))

    # sem bloco branco à direita e sem texto de cena; personagem sticker alto
    if scene.get("acao") != "painel":
        sticker_stickman(draw, W, H, scene, t)
    draw_hud(draw, scene, W)
    draw_subtitle(draw, sentence_text, W, H)

    # vinheta suave
    vignette = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vignette, "RGBA")
    for i in range(120):
        alpha = int(0.30 * i)
        vd.rectangle([i, i, W - i, H - i], outline=(2, 8, 16, alpha))
    img = Image.alpha_composite(img, vignette)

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
    weights = [max(8, len(s)) for s in sentences]
    ssum = sum(weights)
    durs = [total_duration * (w / ssum) for w in weights]
    min_d = 1.2
    if len(durs) > 1:
        for i in range(len(durs)):
            if durs[i] < min_d:
                durs[i] = min_d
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
    """Limpa/aquece o mix da skill (sem chiado, nível calmo)."""
    af = (
        "afftdn=nr=10:nf=-45,"
        "highpass=f=55,lowpass=f=10000,"
        "loudnorm=I=-19:TP=-1.5:LRA=6"
    )
    run(["ffmpeg", "-y", "-i", str(src), "-af", af, "-ar", "44100", "-ac", "2", str(dst)])


def build_scene_mix(sm, use_sfx=True):
    """Mixa narração + sons CC0 da skill via scripts/audio_kit.py (Mix)."""
    scene = sm.scene
    idx = sm.index
    dur = float(sm.duration)
    fogo = clamp(float(scene.get("fogo", 0.0)), 0.0, 1.0)
    nevasca = clamp(float(scene.get("nevasca", 0.0)), 0.0, 1.0)
    action = scene.get("acao", "sentado")
    rnd = random.Random(idx * 13 + 5)

    voice_at = 0.5
    m = Mix(dur, seed=7 + idx)
    m.voice(str(sm.audio_path), at=voice_at, gain_db=-3.5)
    sm.voice_start = voice_at

    if use_sfx:
        # Ambiência: vento (nevasca) + tom de caverna + drone baixo
        action = scene.get("acao", "sentado")
        wind_lvl = 0.05 + 0.16 * nevasca
        if action in ("penhasco", "escalando", "descendo", "avalanche"):
            wind_lvl += 0.05
        m.wind_bed([(0, wind_lvl * 0.6), (1.2, wind_lvl), (max(1.3, dur - 1.2), wind_lvl), (dur, wind_lvl * 0.4)])
        m.room_bed([(0, 0.26 + 0.10 * fogo), (dur, 0.26 + 0.10 * fogo)])
        m.drone([(0, 0.06 + 0.05 * fogo), (dur, 0.05 + 0.05 * fogo)])

        # Fogo: estalos graves/baixos (sons da skill: impactsoft/cloth como textura)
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
                m.sfx("cloth1", rnd.uniform(0.6, max(0.7, dur - 1)), 0.72, 1900, 0.035 * fogo, rnd.uniform(-.2, .2), .2)

        # Passos (skill sfx footstep-*)
        if action in ("caminhando", "saindo", "escalando", "descendo", "cacando", "chegando", "explorando"):
            t = 0.7
            step_gap = 0.75 if action in ("escalando", "descendo") else 0.55
            while t < dur - 0.6:
                pan = -0.3 if int(t * 2) % 2 == 0 else 0.3
                m.step(t, pan=pan, g=0.07, surface="concrete")
                t += step_gap

        # Construção / fogueira / cozinhar: impactos reais da skill
        if action in ("construindo", "esculpindo", "abrigo_rocha"):
            t = 1.0
            while t < dur - 0.8:
                m.sfx("impactwood-medium-000", t, 0.55, 900, 0.10, rnd.uniform(-.3, .3), .3)
                t += rnd.uniform(1.2, 2.2)
        elif action in ("fogueira", "cozinhando"):
            t = 1.2
            while t < dur - 0.8:
                m.sfx("impactsoft-heavy-001", t, 0.5, 500, 0.07, rnd.uniform(-.2, .2), .25)
                t += rnd.uniform(1.8, 3.0)
        elif action == "bebendo":
            m.splash(min(dur * 0.55, max(0.6, dur - 2.0)), g=0.15)
        elif action == "dormindo":
            m.sigh(min(dur * 0.5, max(0.8, dur - 2.0)), g=0.10)

        # Avalanche / perigo
        if action == "avalanche":
            m.thunder(0.8, g=0.18, pan=0.0)
            m.sfx("impactsoft-heavy-000", 1.2, 0.35, 140, 0.28, -0.1, .4)
        if action in ("defendendo",) and scene.get("urso"):
            pass

        # Rangidos de gelo/caverna nas noites frias (skill sfx creak*)
        if scene.get("momento") == "noite" and nevasca > 0.5:
            for tc in (dur * 0.3, dur * 0.72):
                if tc < dur - 1:
                    m.sfx("creak2", tc, 0.58, 1500, 0.10, rnd.uniform(-.2, .2), .45)

        # Urso: passos pesados + rugido grave (skill sfx impact*/thunder/nb)
        if scene.get("urso"):
            m.sfx("impactsoft-heavy-000", max(1.0, dur * 0.2), 0.38, 170, 0.30, -0.25, .35)
            m.nb(max(1.2, dur * 0.35), 55, 340, 1.4, 0.2, 0.9, 0.12, -0.15)
            for th in (dur * 0.55, dur * 0.82):
                if th < dur - 0.9:
                    m.sfx("impactwood-heavy-001", th, 0.42, 650, 0.16, 0.25, .4)

        # Trovão distante em nevasca forte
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
    if not skip_audio and (not audio_path.exists() or audio_path.stat().st_size == 0):
        asyncio.run(synthesize_one(scene["narracao"], voice, rate, audio_path, pitch=pitch))
    if not audio_path.exists():
        raise FileNotFoundError(f"Áudio não encontrado para cena {idx}: {audio_path}. Gere o áudio (sem --skip-audio) primeiro.")
    audio_duration = ffprobe_duration(audio_path)
    duration_padded = max(audio_duration + 1.3, min_duration)
    sentences = split_sentences(scene["narracao"])
    return SceneMedia(index=idx, scene=scene, audio_path=audio_path, duration=duration_padded, sentences=sentences, audio_duration=audio_duration)


def render_scene_video(sm: SceneMedia, fps, total_scenes, keep_frames=False):
    scene = sm.scene
    idx = sm.index
    scene_dir = FRAMES_DIR / f"scene_{idx:02d}"
    if scene_dir.exists():
        for f in scene_dir.glob("frame_*.jpg"):
            f.unlink()
    scene_dir.mkdir(parents=True, exist_ok=True)

    sentences = sm.sentences
    # sincroniza legenda ao tempo real da fala (respeita delay do mix)
    voice_start = float(getattr(sm, "voice_start", 0.0) or 0.0)
    speech_window = min(sm.audio_duration, max(0.0, sm.duration - voice_start))
    sent_durs = allocate_sentence_durations(sentences, max(0.5, speech_window))
    total_frames = int(math.ceil(sm.duration * fps))

    for frame_i in range(total_frames):
        t = frame_i / fps
        speech_t = t - voice_start
        if 0 <= speech_t <= speech_window:
            sent_text = sentence_for_time(sentences, sent_durs, min(speech_t, max(0.0, speech_window - 0.01)))
        else:
            sent_text = ""  # sem fala = sem legenda fora de sincronia
        img = compose_frame(scene, t, sm.duration, total_scenes, sent_text)
        img.save(scene_dir / f"frame_{frame_i:05d}.jpg", quality=92)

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
        cmd += ["-af", f"apad=whole_dur={sm.duration:.3f}"]
    cmd += [
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-s", f"{W}x{H}",
        "-c:a", "aac", "-b:a", "192k",
        "-t", f"{sm.duration:.3f}",
        "-movflags", "+faststart",
        str(segment_path),
    ]
    run(cmd)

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
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(output_path)])
    return output_path


def load_script(script_path):
    with open(script_path, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description="Gerador de vídeo - Era Glacial (stickman sticker skill)")
    parser.add_argument("--script", default="roteiro.json")
    parser.add_argument("--scene", type=int, default=None)
    parser.add_argument("--from-scene", type=int, default=None)
    parser.add_argument("--to-scene", type=int, default=None)
    parser.add_argument("--skip-audio", action="store_true")
    parser.add_argument("--keep-frames", action="store_true")
    parser.add_argument("--no-sfx", action="store_true", help="Só narração (sem sons da skill)")
    parser.add_argument("--voice", default=None)
    parser.add_argument("--rate", default=None)
    parser.add_argument("--pitch", default=None)
    parser.add_argument("--min-scene-duration", type=float, default=20.0)
    parser.add_argument("--output", default="output/video/era_glacial_caverna.mp4")
    args = parser.parse_args()

    ensure_dirs()
    init_fonts()
    data = load_script((ROOT / args.script).resolve())
    scenes = data["cenas"]
    fps = FPS  # 30fps fixo (skill/entrega)
    voice = args.voice or data.get("voz", "pt-BR-AntonioNeural")
    rate = args.rate or data.get("velocidade_voz", "-12%")
    pitch = args.pitch or data.get("tom_voz", "-2Hz")
    use_sfx = (not args.no_sfx) and bool(data.get("efeitos_sonoros", True))
    total_scenes = len(scenes)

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
    print(f"Cenas: {len(scenes)} | {W}x{H} | {fps}fps | Voz: {voice} ({rate} {pitch})")
    print(f"Skill: cores+sons+sticker via {SKILL_DIR}")

    media_list = []
    for scene in scenes:
        print(f"[AUDIO] Cena {scene['id']:02d} - {scene['acao']}")
        sm = build_scene_media(scene, voice, rate, pitch=pitch, skip_audio=args.skip_audio,
                               min_duration=args.min_scene_duration)
        if use_sfx:
            sm.mix_path = build_scene_mix(sm, use_sfx=True)
        print(f"        duração: {sm.duration:.2f}s | áudio: {sm.mix_path.name if sm.mix_path else sm.audio_path.name}")
        media_list.append(sm)

    segments = []
    for sm in media_list:
        print(f"[VIDEO] Cena {sm.index:02d}/{total_scenes} ...")
        seg = render_scene_video(sm, fps, total_scenes, keep_frames=args.keep_frames)
        segments.append(seg)
        print(f"        ok: {seg.name}")

    output_path = (ROOT / args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if len(segments) == 1:
        import shutil
        shutil.copyfile(segments[0], output_path)
    else:
        print("[FINAL] Concatenando segmentos...")
        concat_segments(segments, output_path)

    total = sum(m.duration for m in media_list)
    print(f"[DONE] Vídeo gerado: {output_path}")
    print(f"[INFO] Duração total aproximada: {total/60:.2f} min ({total:.1f}s)")


if __name__ == "__main__":
    main()
