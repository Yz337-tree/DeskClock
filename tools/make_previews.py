# -*- coding: utf-8 -*-
"""生成主题预览图：python tools/make_previews.py"""
from __future__ import annotations

import logging
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from clock_themes import render_clock  # noqa: E402
from core import default_config  # noqa: E402
from dc_gfx import font  # noqa: E402
from dc_meta import THEME_META, THEME_ORDER  # noqa: E402

logging.basicConfig(level=logging.ERROR)

# 让每个主题在总览中占据相近宽度，便于比较设计语言
SCALES = {
    "obsidian": 0.50, "minimal": 1.12, "glass": 0.87, "neon": 0.85, "editorial": 0.84,
    "cream": 0.87, "dawn": 1.10, "terminal": 0.84, "gold": 0.85,
    "frosted": 0.78, "aurora": 0.78, "cyber": 0.78, "ink": 0.78, "monitor": 0.78,
    "flip": 0.85, "dot": 0.80, "lcd": 0.80, "standby": 0.80,
    "classic": 0.90, "ring": 0.90, "retro": 0.90,
}


def dark_wallpaper(w: int, h: int) -> Image.Image:
    """模拟深色桌面壁纸，方便在预览里判断透明主题的真实观感。"""
    bg = Image.new("RGB", (w, h), "#0c0e14")
    glow = Image.new("RGB", (w, h), "#000000")
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-w * 0.25, -h * 0.4, w * 0.72, h * 1.15), fill=(36, 45, 68))
    gd.ellipse((w * 0.45, h * 0.15, w * 1.25, h * 1.4), fill=(48, 30, 44))
    glow = glow.filter(ImageFilter.GaussianBlur(max(20, w // 14)))
    bg = Image.blend(bg, glow, 0.55)
    return bg


def main() -> None:
    now = datetime(2026, 12, 15, 14, 48, 21)
    out = ROOT / "previews"
    out.mkdir(exist_ok=True)
    cells = []
    for tid in THEME_ORDER:
        c = default_config()
        c["theme"] = tid
        c["alpha"] = THEME_META[tid]["alpha"]
        t0 = time.perf_counter()
        res = render_clock(c, now, 2560, 1440, 1.0, task_count=3, hover=False, force_scale=SCALES[tid])
        ms = (time.perf_counter() - t0) * 1000
        pad = 36
        bg = dark_wallpaper(res.width + pad * 2, res.height + pad * 2)
        bg.paste(res.img, (pad, pad), res.img)
        bg.save(out / f"{tid}.png")
        cells.append((tid, res.img.copy()))
        print(f"{tid:10s} {res.width}x{res.height}  {ms:.0f} ms")
    cols, rows = 6, 4
    cw, ch = 580, 410
    sheet = Image.new("RGB", (cols * cw, rows * ch), "#0f1116")
    d = ImageDraw.Draw(sheet)
    for y in range(0, sheet.height, 4):
        k = y / sheet.height
        d.rectangle((0, y, sheet.width, y + 4), fill=(int(15 + 8 * k), int(17 + 9 * k), int(23 + 11 * k)), width=1)
    sd = ImageDraw.Draw(sheet)
    for i, (tid, im) in enumerate(cells):
        r, cidx = divmod(i, cols)
        x0, y0 = cidx * cw, r * ch
        sc = min(1.0, (cw - 50) / im.width, (ch - 100) / im.height)
        if sc < 1.0:
            im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))), Image.Resampling.LANCZOS)
        px = x0 + (cw - im.width) // 2
        py = y0 + 58 + (ch - 86 - im.height) // 2
        sheet.paste(im, (px, py), im)
        meta = THEME_META[tid]
        sd.text((x0 + 28, y0 + 22), f"{meta['name']}  ·  {meta['en']}", font=font("cnb", 20), fill=(235, 236, 240))
        sd.text((x0 + 28, y0 + ch - 26), meta["tag"], font=font("cn", 14), fill=(140, 145, 158))
        sd.line((x0 + 28, y0 + 50, x0 + cw - 28, y0 + 50), fill=(50, 54, 64), width=1)
    sheet.save(out / "themes_overview.png")
    print("sheet", sheet.size)


if __name__ == "__main__":
    main()
