# -*- coding: utf-8 -*-
"""生成应用图标 assets/deskclock.ico：深色圆角底 + 极简表盘。"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

BASE_DIR = Path(__file__).resolve().parent.parent
OUT = BASE_DIR / "assets" / "deskclock.ico"


def draw_icon(size: int = 256) -> Image.Image:
    S = 4
    n = size * S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))

    # 背景渐变
    bg = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    px = bg.load()
    top = (44, 49, 62)
    bot = (14, 16, 21)
    for y in range(n):
        t = y / max(1, n - 1)
        c = tuple(int(round(top[i] + (bot[i] - top[i]) * t)) for i in range(3)) + (255,)
        for x in range(n):
            px[x, y] = c
    mask = Image.new("L", (n * 2, n * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, n * 2 - 1, n * 2 - 1), radius=int(n * 0.235) * 2, fill=255)
    mask = mask.resize((n, n), Image.Resampling.LANCZOS)
    img.paste(bg, (0, 0), mask)

    d = ImageDraw.Draw(img)
    pad = int(n * 0.045)
    d.rounded_rectangle((pad, pad, n - pad, n - pad), radius=int(n * 0.19), outline=(255, 255, 255, 26),
                        width=max(1, int(n * 0.008)))

    # 表盘圆环
    cx = cy = n / 2
    r = n * 0.295
    w = n * 0.062
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(232, 235, 242, 240), width=int(w))

    # 刻度（12/3/6/9）——极短圆点
    for ang in range(0, 360, 30):
        rad = math.radians(ang - 90)
        rr = r - w * 0.95
        px_, py_ = cx + math.cos(rad) * rr, cy + math.sin(rad) * rr
        dot_r = n * (0.014 if ang % 90 == 0 else 0.008)
        d.ellipse((px_ - dot_r, py_ - dot_r, px_ + dot_r, py_ + dot_r), fill=(232, 235, 242, 190 if ang % 90 == 0 else 110))

    def hand(angle_deg: float, length: float, width: float, color):
        rad = math.radians(angle_deg - 90)
        ex, ey = cx + math.cos(rad) * length, cy + math.sin(rad) * length
        # 圆头指针
        d.line((cx, cy, ex, ey), fill=color, width=int(width))
        cap = width / 2
        d.ellipse((cx - cap, cy - cap, cx + cap, cy + cap), fill=color)
        d.ellipse((ex - cap, ey - cap, ex + cap, ey + cap), fill=color)

    # 10:10 经典表针
    hand(305, r * 0.52, n * 0.056, (236, 239, 246, 255))   # 时针指向 10 点方向
    hand(60, r * 0.74, n * 0.044, (236, 239, 246, 255))    # 分针指向 2 点方向
    # 中心强调色圆点
    cr = n * 0.046
    d.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=(139, 147, 255, 255))
    cr2 = n * 0.020
    d.ellipse((cx - cr2, cy - cr2, cx + cr2, cy + cr2), fill=(20, 22, 30, 255))

    # 轻微高光
    glow = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((n * 0.10, -n * 0.18, n * 0.90, n * 0.55), fill=(255, 255, 255, 18))
    glow = glow.filter(ImageFilter.GaussianBlur(n * 0.06))
    img = Image.alpha_composite(img, glow)

    # 重新裁回圆角
    img.putalpha(mask)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    base = draw_icon(256)
    sizes = [256, 128, 64, 48, 32, 16]
    frames = [base] + [base.resize((s, s), Image.Resampling.LANCZOS) for s in sizes[1:]]
    frames[0].save(OUT, format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[1:])
    # 同步导出一张 PNG 方便预览
    base.save(OUT.with_suffix(".png"))
    print("saved", OUT, OUT.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
