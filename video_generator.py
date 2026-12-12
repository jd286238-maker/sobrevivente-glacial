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
    FONT_SUB = load_bold_font(44)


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
    if not text:
        return
    lines = wrap_text(draw, text, FONT_SUB, int(w * 0.78))
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] = lines[-1].rstrip(". ") + "..."
    line_h = draw.textbbox((0, 0), "Ag", font=FONT_SUB)[3] + 10
    block_h = line_h * len(lines)
    y0 = h - 170 - block_h // 2
    max_line_w = max(draw.textbbox((0, 0), line, font=FONT_SUB)[2] - draw.textbbox((0, 0), line, font=FONT_SUB)[0] for line in lines)
    pad_x, pad_y = 36, 22
    box = [w // 2 - max_line_w // 2 - pad_x, y0 - pad_y, w // 2 + max_line_w // 2 + pad_x, y0 + block_h + pad_y]
    draw.rectangle(box, fill=(10, 16, 20, 210))
    draw.rectangle(box, outline=(*PAL["amber"], 230), width=2)
    y = y0
    for line in lines:
        bb = draw.textbbox((0, 0), line, font=FONT_SUB)
        lw = bb[2] - bb[0]
        draw.text(((w - lw) // 2, y), line, font=FONT_SUB, fill=(245, 245, 245), stroke_width=2, stroke_fill=(0, 0, 0))
        y += line_h


def draw_hud(draw, scene, w):
    dia = scene["dia"]
    t_out = scene["temperatura_fora"]
    t_in = scene["temperatura_dentro"]
    pad = 16
    box_w, box_h = 420, 132
    x0 = 40
    y0 = 30
    # painel explicativo esquerdo (HUD)
    draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + box_h], radius=14, fill=(14, 30, 36, 225), outline=(*PAL["hud_line"], 230), width=3)
    draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + 44], radius=14, fill=(20, 46, 52, 235))
    draw.rectangle([x0, y0 + 30, x0 + box_w, y0 + 44], fill=(20, 46, 52, 235))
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


def draw_snow_particles(draw, w, h, intensity, t, seed=0):
    rnd = random.Random(seed + int(t * 10))
    count = int(140 * intensity)
    for _ in range(count):
        x = rnd.randint(0, w - 1)
        y = rnd.randint(0, h - 1)
        r = rnd.choice([1, 1, 2, 2, 3])
        dx = int(10 * math.sin(t * 0.7 + y * 0.01))
        x = (x + dx) % w
        alpha = rnd.randint(110, 220)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(230, 240, 255, alpha))


def draw_cave_scene(draw, w, h, scene, t):
    momento = scene.get("momento", "noite")
    nevasca = float(scene.get("nevasca", 0.5))
    fogo = float(scene.get("fogo", 0.0))

    # Fundo base 2D limpo (caverna) - sem blocos claros soltos
    draw.rectangle([0, 0, w, h], fill=PAL["teal_deep"])

    wall_dark = (16, 28, 34)
    wall_mid = PAL["teal_dark"]
    wall_light = PAL["teal_mid"]
    # teto
    draw.polygon([(0, 0), (w, 0), (w, int(h * 0.12)), (int(w * 0.72), int(h * 0.17)), (int(w * 0.35), int(h * 0.11)), (0, int(h * 0.24))], fill=wall_dark)
    # parede esquerda
    draw.polygon([(0, int(h * 0.24)), (int(w * 0.20), int(h * 0.16)), (int(w * 0.26), int(h * 0.74)), (0, h)], fill=(20, 34, 40))
    # chão da caverna
    draw.polygon([(0, h), (int(w * 0.26), int(h * 0.74)), (w, int(h * 0.74)), (w, h)], fill=(17, 29, 35))

    # Boca da caverna (abertura única) com céu/montanhas contidos dentro
    mouth_outer = [(int(w * 0.66), int(h * 0.22)), (int(w * 0.84), int(h * 0.11)), (int(w * 0.86), int(h * 0.74)), (int(w * 0.66), int(h * 0.74))]
    mouth_inner = [(int(w * 0.675), int(h * 0.26)), (int(w * 0.82), int(h * 0.16)), (int(w * 0.835), int(h * 0.72)), (int(w * 0.675), int(h * 0.72))]
    draw.polygon(mouth_outer, fill=(12, 20, 26))

    if momento == "dia":
        sky = [(0.0, (110, 126, 170)), (0.55, (170, 140, 150)), (1.0, (205, 166, 132))]
        mountain_col = (86, 78, 102)
        snow_col = (196, 204, 214)
        ground_col = (148, 158, 172)
    else:
        sky = [(0.0, PAL["night_top"]), (0.62, PAL["night_mid"]), (1.0, (74, 84, 112))]
        mountain_col = (52, 60, 92)
        snow_col = (120, 132, 152)
        ground_col = (74, 86, 108)

    top_y, bot_y = mouth_inner[0][1], mouth_inner[3][1]
    for y in range(top_y, bot_y + 1):
        tt = (y - top_y) / max(1, (bot_y - top_y))
        col = sky[-1][1]
        for i in range(1, len(sky)):
            p0, c0 = sky[i - 1]; p1, c1 = sky[i]
            if tt <= p1 or i == len(sky) - 1:
                span = max(1e-6, p1 - p0)
                col = mix_color(c0, c1, (tt - p0) / span)
                break
        trow = (y - top_y) / max(1, (bot_y - top_y))
        xl = int(lerp(mouth_inner[0][0], mouth_inner[3][0], trow))
        xr = int(lerp(mouth_inner[1][0], mouth_inner[2][0], trow))
        if xr > xl:
            draw.line([(xl, y), (xr, y)], fill=col)

    # montanhas/solo apenas dentro da abertura
    mbase_y = int(h * 0.72)
    mpts = [(int(w * 0.675), int(h * 0.60)), (int(w * 0.73), int(h * 0.42)), (int(w * 0.775), int(h * 0.53)),
            (int(w * 0.835), int(h * 0.46)), (int(w * 0.835), mbase_y), (int(w * 0.675), mbase_y)]
    draw.polygon(mpts, fill=mountain_col)
    draw.polygon([(int(w * 0.73), int(h * 0.42)), (int(w * 0.748), int(h * 0.48)), (int(w * 0.712), int(h * 0.48))], fill=snow_col)
    draw.rectangle([int(w * 0.675), int(h * 0.66), int(w * 0.835), mbase_y], fill=ground_col)
    # re-pintar estrutura para garantir clip limpo (2D)
    draw.polygon([(0, 0), (w, 0), (w, int(h * 0.12)), (int(w * 0.72), int(h * 0.17)), (int(w * 0.35), int(h * 0.11)), (0, int(h * 0.24))], fill=wall_dark)
    draw.polygon([(0, int(h * 0.24)), (int(w * 0.20), int(h * 0.16)), (int(w * 0.26), int(h * 0.74)), (0, h)], fill=(20, 34, 40))
    draw.polygon([(0, h), (int(w * 0.26), int(h * 0.74)), (w, int(h * 0.74)), (w, h)], fill=(17, 29, 35))
    draw.polygon(mouth_outer, fill=(12, 20, 26))
    for y in range(top_y, bot_y + 1):
        tt = (y - top_y) / max(1, (bot_y - top_y))
        col = sky[-1][1]
        for i in range(1, len(sky)):
            p0, c0 = sky[i - 1]; p1, c1 = sky[i]
            if tt <= p1 or i == len(sky) - 1:
                span = max(1e-6, p1 - p0)
                col = mix_color(c0, c1, (tt - p0) / span)
                break
        trow = (y - top_y) / max(1, (bot_y - top_y))
        xl = int(lerp(mouth_inner[0][0], mouth_inner[3][0], trow))
        xr = int(lerp(mouth_inner[1][0], mouth_inner[2][0], trow))
        if xr > xl:
            draw.line([(xl, y), (xr, y)], fill=col)
    draw.polygon(mpts, fill=mountain_col)
    draw.polygon([(int(w * 0.73), int(h * 0.42)), (int(w * 0.748), int(h * 0.48)), (int(w * 0.712), int(h * 0.48))], fill=snow_col)
    draw.rectangle([int(w * 0.675), int(h * 0.66), int(w * 0.835), mbase_y], fill=ground_col)
    draw.line([mouth_inner[0], mouth_inner[3]], fill=wall_light, width=5)
    draw.line([mouth_inner[0], mouth_inner[1]], fill=wall_light, width=4)

    # detalhes rochosos sutis
    rnd = random.Random(42)
    for i in range(12):
        rx = rnd.randint(30, int(w * 0.58))
        ry = rnd.randint(int(h * 0.16), int(h * 0.72))
        rw = rnd.randint(50, 160)
        rh = rnd.randint(18, 50)
        draw.ellipse([rx, ry, rx + rw, ry + rh], outline=wall_mid if i % 2 == 0 else wall_dark, width=2)

    # estalactites discretas
    for i in range(8):
        x = int(w * 0.10) + i * int(w * 0.06)
        length = 28 + (i % 3) * 18
        draw.polygon([(x, int(h * 0.16)), (x + 14, int(h * 0.16)), (x + 7, int(h * 0.16) + length)], fill=(24, 36, 48))

    # feixe de luz diurno
    if momento == "dia":
        shaft = [(int(w * 0.67), int(h * 0.26)), (int(w * 0.80), int(h * 0.18)),
                 (int(w * 0.52), int(h * 0.74)), (int(w * 0.36), int(h * 0.74))]
        draw.polygon(shaft, fill=(255, 186, 120, 24))

    # neve acumulada na entrada (suave, não branca pura)
    drift_col = (185, 196, 206) if momento == "dia" else (118, 130, 150)
    draw.polygon([(int(w * 0.58), int(h * 0.74)), (int(w * 0.68), int(h * 0.69)), (int(w * 0.80), int(h * 0.72)), (int(w * 0.72), int(h * 0.78))], fill=drift_col)

    # Brilho quente da fogueira (rim/warm light da skill)
    if fogo > 0.01:
        glow_r = int(220 + 120 * fogo)
        cx, cy = int(w * 0.38), int(h * 0.72)
        for r in range(glow_r, 0, -12):
            alpha = int(18 * fogo * (r / glow_r))
            draw.ellipse([cx - r, cy - int(r * 0.6), cx + r, cy + int(r * 0.6)], fill=(255, 140, 50, alpha))
        draw.ellipse([cx - 260, cy - 60, cx + 260, cy + 80], fill=(120, 70, 30, int(40 * fogo)))

    if nevasca > 0.05:
        draw.rectangle([int(w * 0.62), 0, w, h], fill=(210, 225, 240, int(70 * nevasca)))
        draw_snow_particles(draw, w, h, nevasca, t, seed=scene["id"] * 100)

    # Evolução do abrigo
    day = scene["dia"]
    if day >= 8:
        bx, by = int(w * 0.56), int(h * 0.62)
        for i in range(5):
            for j in range(2):
                draw.rectangle([bx + i * 28, by - j * 22, bx + i * 28 + 26, by - j * 22 + 20], fill=(60, 75, 90), outline=(30, 40, 50))
    if day >= 17:
        bx, by = int(w * 0.54), int(h * 0.58)
        for i in range(6):
            draw.rectangle([bx + i * 24, by, bx + i * 24 + 22, by + 22], fill=(70, 85, 100), outline=(35, 45, 55))
    if day >= 13:
        draw.rectangle([int(w * 0.50), int(h * 0.14), int(w * 0.53), int(h * 0.24)], fill=(25, 35, 45))

    # painel explicativo de cena (limpo, 2D)
    acao = scene.get("acao", "").upper()
    momento = scene.get("momento", "").upper()
    cenario = scene.get("cenario_titulo", "ERA GLACIAL: SOBREVIVÊNCIA")
    info = f"{cenario}  •  {acao}  •  {momento}  •  NEVE: {int(float(scene.get('nevasca',0))*100)}%  •  FOGO: {int(float(scene.get('fogo',0))*100)}%"
    # ajustar largura dinamicamente
    tw = draw.textbbox((0,0), info, font=FONT_SMALL)
    bw = min(w - 80, (tw[2]-tw[0]) + 32)
    box = [40, 176, 40 + bw, 214]
    draw.rounded_rectangle(box, radius=10, fill=(12, 26, 30, 185), outline=(90, 140, 140, 180), width=2)
    draw.text((56, 184), info, font=FONT_SMALL, fill=(210, 228, 224))


def draw_fire(draw, w, h, t, intensity):
    if intensity <= 0.01:
        return
    cx = int(w * 0.38)
    base_y = int(h * 0.78)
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


def sticker_stickman(draw, w, h, scene, t):
    """Personagem estilo sticker (skill): corpo grosso, cabeça grande, contorno branco externo."""
    action = scene.get("acao", "sentado")
    fogo = float(scene.get("fogo", 0.0))
    momento = scene.get("momento", "noite")

    cx = int(w * 0.30)
    cy = int(h * 0.70)
    scale = 1.0
    bob = math.sin(t * 2.5) * 2
    leg_spread = 34
    arm_l = (-42, 26)
    arm_r = (42, 26)
    lean = 0
    head_r = 46
    body_h = 118
    look = 0

    if action == "caminhando":
        step = math.sin(t * 6) * 22
        leg_spread = 18 + abs(step) * 0.6
        arm_l = (-38 + step * 0.5, 24)
        arm_r = (38 - step * 0.5, 24)
        cx = int(w * 0.30 + math.sin(t * 0.8) * 40)
        bob = math.sin(t * 6) * 3
        look = 8
    elif action == "sentado":
        cy = int(h * 0.75)
        body_h = 100
        leg_spread = 42
        arm_l = (-40, 34)
        arm_r = (40, 34)
        bob = math.sin(t * 1.5) * 1.5
    elif action == "dormindo":
        cx = int(w * 0.28)
        cy = int(h * 0.80)
        # corpo deitado (sticker)
        def sl(x0, y0, x1, y1, col, width):
            draw.line([(x0, y0), (x1, y1)], fill=PAL["white"], width=width + 10, joint="curve")
            draw.line([(x0, y0), (x1, y1)], fill=col, width=width, joint="curve")
        sl(cx - 60, cy, cx + 55, cy - 12, PAL["cream"], 18)
        sl(cx + 55, cy - 12, cx + 100, cy - 18, PAL["cream"], 16)
        sl(cx + 55, cy - 12, cx + 95, cy + 8, PAL["cream"], 16)
        # cabeça grande
        hx, hy, hr = cx - 82, cy - 18, 34
        draw.ellipse([hx - hr - 6, hy - hr - 6, hx + hr + 6, hy + hr + 6], fill=PAL["white"])
        draw.ellipse([hx - hr, hy - hr, hx + hr, hy + hr], fill=PAL["cream"], outline=PAL["ink"], width=4)
        # olho fechado + boca dormindo
        draw.line([(hx + 8, hy - 4), (hx + 22, hy - 4)], fill=PAL["ink"], width=4)
        draw.arc([hx + 16, hy + 8, hx + 32, hy + 20], 0, 180, fill=PAL["ink"], width=3)
        # gorro
        draw.polygon([(hx - 30, hy - 16), (hx + 28, hy - 16), (hx - 2, hy - 58)], fill=PAL["amber"], outline=PAL["white"])
        draw.rectangle([hx - 32, hy - 16, hx + 30, hy - 4], fill=(255, 194, 120), outline=PAL["white"])
        draw.ellipse([hx - 6, hy - 66, hx + 14, hy - 46], fill=PAL["cream"], outline=PAL["white"])
        # cachecol
        draw.line([(hx + 30, hy + 8), (hx + 58, hy + 14)], fill=PAL["coral"], width=14)
        draw.line([(hx + 30, hy + 8), (hx + 58, hy + 14)], fill=(214, 88, 72), width=8)
        z_off = int((t * 20) % 30)
        draw.text((cx + 20, cy - 90 - z_off), "Zz", font=FONT_HUD, fill=(200, 220, 255))
        return
    elif action == "fogueira":
        cx = int(w * 0.30)
        cy = int(h * 0.75)
        body_h = 100
        arm_l = (10, 40)
        arm_r = (58, 28)
        leg_spread = 38
        bob = math.sin(t * 3) * 2
        look = 10
    elif action == "explorando":
        cx = int(w * 0.44 + math.sin(t * 0.7) * 30)
        arm_l = (-36, -10)
        arm_r = (52, -28)
        bob = math.sin(t * 2) * 2
        look = 12
    elif action == "olhando":
        cx = int(w * 0.48)
        arm_l = (-36, 24)
        arm_r = (36, 24)
        bob = math.sin(t * 1.8) * 1.5
        look = 14
    elif action == "observando":
        cx = int(w * 0.46)
        arm_l = (-18, -10)  # mão na testa
        arm_r = (36, 24)
        bob = math.sin(t * 1.5) * 1.5
        look = 14
    elif action == "construindo":
        cy = int(h * 0.75)
        body_h = 100
        arm_r = (58, 36 + math.sin(t * 4) * 8)
        arm_l = (-12, 30)
        leg_spread = 40
        bob = abs(math.sin(t * 4)) * 3
        look = 8
    elif action == "cozinhando":
        cx = int(w * 0.30)
        cy = int(h * 0.75)
        body_h = 100
        arm_r = (52, 20)
        arm_l = (-34, 30)
        leg_spread = 38
        bob = math.sin(t * 2) * 1.5
        look = 8
    elif action == "bebendo":
        cx = int(w * 0.32)
        arm_r = (16, -26)  # mão na boca
        arm_l = (-36, 26)
        bob = math.sin(t * 1.5) * 1.5
        look = 4
    elif action == "escutando":
        cx = int(w * 0.42)
        arm_l = (-10, -18)  # mão na orelha
        arm_r = (36, 24)
        lean = -4
        bob = math.sin(t * 1.2) * 1
        look = 16
    elif action == "desenhando":
        cx = int(w * 0.45)
        arm_r = (50, -8 + math.sin(t * 3) * 5)
        arm_l = (-20, 24)
        bob = math.sin(t * 2) * 1
        look = 10
    elif action == "defendendo":
        cx = int(w * 0.42)
        lean = 6
        arm_r = (62, -42)  # tocha erguida
        arm_l = (-40, 22)
        bob = math.sin(t * 5) * 2
        leg_spread = 40
        look = 18
    elif action == "saindo":
        progress = (math.sin(t * 0.8) + 1) / 2
        cx = int(w * 0.38 + progress * 120)
        step = math.sin(t * 5) * 20
        arm_l = (-38 + step * 0.4, 24)
        arm_r = (38 - step * 0.4, 24)
        bob = math.sin(t * 5) * 3
        leg_spread = 16 + abs(step) * 0.5
        look = 10

    head_cy = cy - body_h - head_r + bob
    neck_y = head_cy + head_r - 4
    hip_y = cy
    shoulder_y = neck_y + 22
    shoulder_x = cx + lean

    # sombra no chão
    draw.ellipse([cx - 70, cy + 40, cx + 70, cy + 66], fill=(0, 0, 0, 70))

    # helper: linha com contorno branco externo (efeito sticker da skill)
    def sline(x0, y0, x1, y1, color, width, outline_w=None):
        ow = width + 10 if outline_w is None else outline_w
        draw.line([(x0, y0), (x1, y1)], fill=PAL["white"], width=ow, joint="curve")
        draw.line([(x0, y0), (x1, y1)], fill=color, width=width, joint="curve")

    # pernas
    sline(cx, hip_y, cx - leg_spread, cy + 56, PAL["cream"], 18)
    sline(cx, hip_y, cx + leg_spread, cy + 56, PAL["cream"], 18)
    # botinhas
    for fx in (cx - leg_spread, cx + leg_spread):
        draw.rounded_rectangle([fx - 18, cy + 52, fx + 18, cy + 68], radius=8, fill=PAL["ink"], outline=PAL["white"], width=3)

    # corpo (torso grosso tipo sticker)
    torso_top = shoulder_y - 8
    torso_bot = hip_y + 8
    torso_w = 52
    draw.rounded_rectangle([shoulder_x - torso_w - 5, torso_top - 5, shoulder_x + torso_w + 5, torso_bot + 5],
                           radius=30, fill=PAL["white"])
    draw.rounded_rectangle([shoulder_x - torso_w, torso_top, shoulder_x + torso_w, torso_bot],
                           radius=26, fill=PAL["coral"], outline=PAL["ink"], width=4)
    # detalhe do casaco
    draw.line([(shoulder_x, torso_top + 18), (shoulder_x, torso_bot - 10)], fill=(210, 78, 72), width=4)

    # braços
    # braço esquerdo
    sline(shoulder_x - torso_w + 10, shoulder_y + 10, shoulder_x - torso_w + arm_l[0], shoulder_y + 52 + arm_l[1] * 0.3, PAL["coral"], 16)
    # mão esquerda
    lhx = shoulder_x - torso_w + arm_l[0]
    lhy = shoulder_y + 52 + arm_l[1] * 0.3
    draw.ellipse([lhx - 13, lhy - 13, lhx + 13, lhy + 13], fill=PAL["cream"], outline=PAL["white"], width=4)

    # braço direito
    sline(shoulder_x + torso_w - 10, shoulder_y + 10, shoulder_x + torso_w + arm_r[0], shoulder_y + 52 + arm_r[1] * 0.3, PAL["coral"], 16)
    rhx = shoulder_x + torso_w + arm_r[0]
    rhy = shoulder_y + 52 + arm_r[1] * 0.3
    draw.ellipse([rhx - 13, rhy - 13, rhx + 13, rhy + 13], fill=PAL["cream"], outline=PAL["white"], width=4)

    # tocha ao defender
    if action == "defendendo":
        draw.line([(rhx, rhy), (rhx + 8, rhy - 78)], fill=PAL["white"], width=16)
        draw.line([(rhx, rhy), (rhx + 8, rhy - 78)], fill=(90, 55, 25), width=8)
        flick = math.sin(t * 12) * 4
        draw.polygon([(rhx - 10 + flick, rhy - 78), (rhx + 8, rhy - 120), (rhx + 26 + flick, rhy - 78)], fill=(255, 150, 30), outline=PAL["white"])
        draw.polygon([(rhx - 3 + flick * 0.5, rhy - 80), (rhx + 8, rhy - 106), (rhx + 19 + flick * 0.5, rhy - 80)], fill=(255, 230, 120))

    # cachecol
    scarf_y = neck_y + 6
    draw.rounded_rectangle([shoulder_x - 26, scarf_y - 6, shoulder_x + 28, scarf_y + 14], radius=8, fill=(214, 88, 72), outline=PAL["white"], width=3)
    tail_wave = math.sin(t * 4) * 6
    sline(shoulder_x + 18, scarf_y + 6, shoulder_x + 44, scarf_y + 34 + tail_wave, (214, 88, 72), 10, outline_w=16)

    # cabeça grande (sticker)
    draw.ellipse([shoulder_x - head_r - 7, head_cy - head_r - 7, shoulder_x + head_r + 7, head_cy + head_r + 7], fill=PAL["white"])
    draw.ellipse([shoulder_x - head_r, head_cy - head_r, shoulder_x + head_r, head_cy + head_r], fill=PAL["cream"], outline=PAL["ink"], width=4)

    # rosto simples (estilo skill: olho/brilho/boca)
    ex = shoulder_x + 8 + look * 0.3
    ey = head_cy - 6
    draw.ellipse([ex - 7, ey - 9, ex + 7, ey + 9], fill=PAL["ink"])  # olho
    draw.ellipse([ex + 1, ey - 5, ex + 5, ey - 1], fill=PAL["white"])  # brilho
    # sobrancelha
    brow_y = ey - 20
    draw.arc([ex - 12, brow_y - 6, ex + 12, brow_y + 10], 200, 340, fill=PAL["ink"], width=3)
    # boca
    mx = shoulder_x + 10 + look * 0.2
    my = head_cy + 20
    if action in ("observando", "escutando", "defendendo"):
        draw.ellipse([mx - 8, my - 4, mx + 8, my + 10], fill=(120, 50, 50), outline=PAL["ink"], width=2)
    else:
        draw.arc([mx - 12, my - 8, mx + 12, my + 10], 20, 160, fill=PAL["ink"], width=3)

    # bochecha quente
    draw.ellipse([shoulder_x - 28, head_cy + 4, shoulder_x - 10, head_cy + 16], fill=(255, 170, 140, 90))

    # gorro laranja (marca do personagem)
    hat_base_y = head_cy - head_r + 16
    hat_cx = shoulder_x
    draw.polygon([(hat_cx - 38, hat_base_y), (hat_cx + 38, hat_base_y), (hat_cx + 2, hat_base_y - 62)], fill=PAL["amber"], outline=PAL["white"])
    draw.rectangle([hat_cx - 42, hat_base_y - 2, hat_cx + 42, hat_base_y + 14], fill=(255, 194, 120), outline=PAL["white"])
    draw.ellipse([hat_cx - 6, hat_base_y - 72, hat_cx + 14, hat_base_y - 52], fill=PAL["cream"], outline=PAL["white"])

    # rim light quente da fogueira (skill)
    if fogo > 0.05:
        rim = (*PAL["rim"], 220)
        draw.arc([shoulder_x - head_r, head_cy - head_r, shoulder_x + head_r, head_cy + head_r], -70, 70, fill=rim, width=3)
        draw.line([(shoulder_x + torso_w - 4, torso_top + 10), (shoulder_x + torso_w - 4, torso_bot - 10)], fill=(*PAL["rim"], 120), width=3)

    # vapor da respiração no frio
    if momento == "dia" and scene.get("temperatura_fora", -50) < -35 and action in ("caminhando", "olhando", "observando", "saindo", "escutando"):
        for i in range(3):
            age = (t * 2 + i * 0.5) % 1.5
            bx = shoulder_x + 34 + age * 26
            by = head_cy + 2 - age * 10
            br = 4 + age * 7
            alpha = int(120 * (1 - age / 1.5))
            draw.ellipse([bx - br, by - br, bx + br, by + br], fill=(220, 235, 255, alpha))


def draw_bear(draw, w, h, scene, t):
    """Urso em estilo sticker (contorno branco grosso) para combinar com o personagem."""
    if not scene.get("urso"):
        return
    action = scene.get("acao", "defendendo")
    bx = int(w * 0.66)
    by = int(h * 0.68)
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


def draw_title_card(draw, w, h, scene, total_scenes):
    prog = scene["id"] / total_scenes
    bar_w = 400
    bar_x = (w - bar_w) // 2
    bar_y = h - 40
    draw.rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + 6], fill=(34, 52, 56))
    draw.rectangle([bar_x, bar_y, bar_x + int(bar_w * prog), bar_y + 6], fill=PAL["amber"])
    label = f"Cena {scene['id']}/{total_scenes}"
    bbox = draw.textbbox((0, 0), label, font=FONT_SMALL)
    lw = bbox[2] - bbox[0]
    draw.text(((w - lw) // 2, bar_y - 28), label, font=FONT_SMALL, fill=(168, 188, 184))


def compose_frame(scene, t, scene_duration, total_scenes, sentence_text):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    draw_cave_scene(draw, W, H, scene, t)
    draw_fire(draw, W, H, t, float(scene.get("fogo", 0.0)))
    draw_bear(draw, W, H, scene, t)
    sticker_stickman(draw, W, H, scene, t)  # personagem sticker da skill
    draw_hud(draw, scene, W)
    draw_title_card(draw, W, H, scene, total_scenes)
    draw_subtitle(draw, sentence_text, W, H)

    # vinheta cinematográfica (teal/sombra, estilo skill)
    vignette = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vignette, "RGBA")
    for i in range(120):
        alpha = int(0.55 * i)
        vd.rectangle([i, i, W - i, H - i], outline=(3, 12, 16, alpha))
    vd.rectangle([0, 0, W, 80], fill=(3, 10, 14, 60))
    img = Image.alpha_composite(img, vignette)

    # granulação fina (style-bible: restrained)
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
        wind_lvl = 0.04 + 0.14 * nevasca
        m.wind_bed([(0, wind_lvl * 0.6), (1.2, wind_lvl), (max(1.3, dur - 1.2), wind_lvl), (dur, wind_lvl * 0.4)])
        m.room_bed([(0, 0.30 + 0.10 * fogo), (dur, 0.30 + 0.10 * fogo)])
        m.drone([(0, 0.07 + 0.05 * fogo), (dur, 0.05 + 0.05 * fogo)])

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
        if action in ("caminhando", "saindo"):
            t = 0.7
            while t < dur - 0.6:
                pan = -0.3 if int(t * 2) % 2 == 0 else 0.3
                m.step(t, pan=pan, g=0.075, surface="concrete")
                t += 0.55

        # Construção / fogueira / cozinhar: impactos reais da skill
        if action == "construindo":
            t = 1.0
            while t < dur - 0.8:
                m.sfx("impactwood-medium-000", t, 0.55, 900, 0.11, rnd.uniform(-.3, .3), .3)
                t += rnd.uniform(1.4, 2.4)
        elif action in ("fogueira", "cozinhando"):
            t = 1.2
            while t < dur - 0.8:
                m.sfx("impactsoft-heavy-001", t, 0.5, 500, 0.07, rnd.uniform(-.2, .2), .25)
                t += rnd.uniform(1.8, 3.0)
        elif action == "bebendo":
            m.splash(min(dur * 0.55, max(0.6, dur - 2.0)), g=0.15)
        elif action == "dormindo":
            m.sigh(min(dur * 0.5, max(0.8, dur - 2.0)), g=0.10)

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
