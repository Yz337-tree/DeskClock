# -*- coding: utf-8 -*-
"""DeskClock 主题渲染引擎：21 套风格，全部由 Pillow 抗锯齿绘制。

每个主题接收配置、当前时间、工作区与 DPI，返回一张 RGBA 图像和待办入口热区（右下角常驻小加号徽章 / 悬停展开胶囊）。
坐标先按"逻辑像素"设计，再统一乘以比例 s = dpi_scale * 字号比例 * 自适应缩放。
"""
from __future__ import annotations

import logging
import math
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from core import (
    day_of_year, days_in_year, day_progress, format_date, time_parts,
    MONTH_EN, MONTH_FULL_EN, WEEKDAY_FULL_EN,
)
from dc_gfx import (
    OVERRIDE_FONTS, clip_layer, composite_at, contrast_fg, digits_sample, draw_tracked, fit_digits_font,
    fit_font, fit_tracked_font,
    font, gradient_rgb, mask_layer, mix, outline_mask, rounded_glow, rounded_mask,
    paste_rounded, render_mixed_cjk, render_tabular, render_text, rgba, rgb, rounded_shadow, soft_glow, sparkle,
    tracked_width, wavy_line,
)
from dc_meta import theme_meta
from timers import format_left

# ===========================================================================
# 数字（前景）与背景（卡片/阴影/氛围光）的独立透明度
# ---------------------------------------------------------------------------
# 渲染前由 render_clock 按配置设置 _FG_MUL / _BG_MUL：
#   - 文字、前景装饰（paste_rounded / sparkle / wavy_line 等）乘 _FG_MUL；
#   - 卡片底板、阴影、辉光、氛围光乘 _BG_MUL（卡片用 _card_composite 整体缩放 alpha）。
# 现有主题在默认 100/100 时完全等价于旧渲染；调低数字透明度时数字向背景淡出，
# 调低背景透明度时卡片/光晕透出更多壁纸，互不牵连。
# ===========================================================================
_FG_MUL = 1.0
_BG_MUL = 1.0


def _mul_a(a, mul: float) -> float:
    try:
        return max(0.0, min(1.0, float(a) * mul))
    except Exception:
        return float(a)


def _text_stops(color: str, *, hi: float = 0.18, lo: float = 0.30) -> list:
    """r33：由纯色生成带立体感的竖向渐变色标（顶缘提亮 → 主体 → 底部压暗 → 最底一线反光）。

    不改变色相（只沿亮度走向微调），用于各主题主数字：比纯色多一点受光面与厚度。
    白/浅色系提亮向白靠拢、压暗向冷灰靠拢；深色系提亮向白、压暗向黑，均保色相。
    """
    try:
        r, g, b = rgb(color)
    except Exception:
        return []
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b

    def _tint(k: float, target: str) -> str:
        # k>0 向白提亮；k<0 向目标（黑或冷灰）压暗
        if k >= 0:
            rr, gg, bb = mix((r, g, b), target, k)
        else:
            rr, gg, bb = mix((r, g, b), target, -k)
        return "#%02X%02X%02X" % (rr, gg, bb)
    if lum >= 150:
        # 浅色 / 白字：顶缘更亮、底部带一点冷调阴影
        return [(0.0, _tint(hi * 0.9, "#FFFFFF")), (0.52, color), (0.86, _tint(-lo * 0.75, "#0A0C12")),
                (1.0, _tint(-lo * 0.42, "#0A0C12"))]
    # 深色字（浅底卡片）：顶缘略亮，底部加深，做浮雕般厚度
    return [(0.0, _tint(hi * 0.55, "#FFFFFF")), (0.55, color), (1.0, _tint(-lo * 0.55, "#000000"))]


_raw_render_text = render_text
_raw_draw_tracked = draw_tracked
_raw_paste_rounded = paste_rounded
_raw_rounded_shadow = rounded_shadow
_raw_rounded_glow = rounded_glow
_raw_soft_glow = soft_glow
_raw_sparkle = sparkle
_raw_wavy_line = wavy_line


def render_text(base, text, f, x, y, **kw):
    if _FG_MUL < 0.999:
        kw["alpha"] = _mul_a(kw.get("alpha", 1.0), _FG_MUL)
        sh = kw.get("shadow")
        if sh:
            kw["shadow"] = (sh[0], _mul_a(sh[1], _FG_MUL), sh[2], sh[3])
        gl = kw.get("glow")
        if gl:
            kw["glow"] = (gl[0], _mul_a(gl[1], _FG_MUL), gl[2])
    return _raw_render_text(base, text, f, x, y, **kw)


def draw_tracked(base, text, f, x, y, **kw):
    if _FG_MUL < 0.999:
        kw["alpha"] = _mul_a(kw.get("alpha", 1.0), _FG_MUL)
    return _raw_draw_tracked(base, text, f, x, y, **kw)


def paste_rounded(base, box, radius, color=None, grad=None, a=1.0, outline=None, outline_a=1.0,
                  outline_w=1, outline_grad=None):
    if _FG_MUL < 0.999:
        a = _mul_a(a, _FG_MUL)
        outline_a = _mul_a(outline_a, _FG_MUL)
    return _raw_paste_rounded(base, box, radius, color=color, grad=grad, a=a, outline=outline,
                              outline_a=outline_a, outline_w=outline_w, outline_grad=outline_grad)


def rounded_shadow(base, box, radius, blur, offset=(0, 6), color="#000000", a=0.5):
    if _BG_MUL < 0.999:
        a = _mul_a(a, _BG_MUL)
    return _raw_rounded_shadow(base, box, radius, blur, offset, color, a)


def rounded_glow(base, box, radius, blur, color, a=0.5):
    if _BG_MUL < 0.999:
        a = _mul_a(a, _BG_MUL)
    return _raw_rounded_glow(base, box, radius, blur, color, a)


def soft_glow(base, center, size, color, a=0.5, falloff=1.0):
    if _BG_MUL < 0.999:
        a = _mul_a(a, _BG_MUL)
    return _raw_soft_glow(base, center, size, color, a, falloff)


def sparkle(base, cx, cy, r, color, a=1.0):
    if _FG_MUL < 0.999:
        a = _mul_a(a, _FG_MUL)
    return _raw_sparkle(base, cx, cy, r, color, a)


def wavy_line(base, x1, x2, y, amplitude, period, width, color, a=1.0, phase=0.0):
    if _FG_MUL < 0.999:
        a = _mul_a(a, _FG_MUL)
    return _raw_wavy_line(base, x1, x2, y, amplitude, period, width, color, a, phase)


def _bg_layer(layer: Image.Image) -> Image.Image:
    """按 _BG_MUL 缩放图层 alpha（用于卡片外框/描边等背景元素）。"""
    if _BG_MUL < 0.999:
        layer = layer.copy()
        layer.putalpha(layer.getchannel("A").point(lambda v: int(v * _BG_MUL + 0.5)))
    return layer


def _card_composite(base: Image.Image, card: Image.Image, x: int, y: int) -> None:
    """把背景卡片按 _BG_MUL 缩放整体 alpha 后合成到画布。"""
    composite_at(base, _bg_layer(card), x, y)


@dataclass
class RenderResult:
    img: Image.Image
    hotspot: tuple[int, int, int, int]
    anchor: str
    width: int
    height: int
    scale: float
    zones: dict = field(default_factory=dict)
    # 翻页动画帧的“局部更新块”：[(x0, y0, x1, y1, rgba), ...]（图内坐标，互不重叠）。
    # 专注大屏据此只重贴翻动牌所在的小块，不必每帧整块刷新时钟位图。
    flip_patches: list = field(default_factory=list)


def _scale(design_w: float, design_h: float, work_w: float, work_h: float, ui: float,
           size_pct: int, force_scale: Optional[float]) -> float:
    if force_scale is not None:
        return float(force_scale)
    k = max(0.3, min(1.4, float(size_pct) / 100.0))
    avail_w = (work_w / ui) * 0.94
    avail_h = (work_h / ui) * 0.86
    fit = min(1.0, avail_w / max(1.0, design_w), avail_h / max(1.0, design_h))
    return ui * k * fit


def _line(base: Image.Image, x1: float, y1: float, x2: float, y2: float, color: str,
          alpha: float = 1.0, width: int = 1) -> None:
    """抗锯齿直线：4 倍超采样 + 面积平均（BOX）下采样，指针与刻度边缘平滑不锯齿。

    粗线（时针/分针等）两端补半圆，端点圆润而不是被斜切出尖角。
    """
    lw = max(1, int(round(width)))
    pad = lw + 2
    x0 = int(math.floor(min(x1, x2))) - pad
    y0 = int(math.floor(min(y1, y2))) - pad
    w = int(math.ceil(abs(x2 - x1))) + pad * 2 + 2
    h = int(math.ceil(abs(y2 - y1))) + pad * 2 + 2
    if w <= 0 or h <= 0:
        return
    ss = 4
    mask = Image.new("L", (w * ss, h * ss), 0)
    d = ImageDraw.Draw(mask)
    ax, ay = (x1 - x0) * ss, (y1 - y0) * ss
    bx, by = (x2 - x0) * ss, (y2 - y0) * ss
    d.line([(ax, ay), (bx, by)], fill=255, width=lw * ss)
    if lw >= 2:
        r = lw * ss / 2.0
        for px, py in ((ax, ay), (bx, by)):
            d.ellipse((px - r, py - r, px + r, py + r), fill=255)
    mask = mask.resize((w, h), Image.Resampling.BOX)
    if _FG_MUL < 0.999:
        alpha = _mul_a(alpha, _FG_MUL)
    composite_at(base, mask_layer(mask, color, alpha), x0, y0)


def _circle(base: Image.Image, cx: float, cy: float, r: float, fill: Optional[str] = None, fill_a: float = 1.0,
            outline: Optional[str] = None, outline_a: float = 1.0, outline_w: float = 1.0) -> None:
    """抗锯齿实心 / 描边圆（3 倍超采样），前景元素随 _FG_MUL 缩放透明度。"""
    r = max(0.5, float(r))
    ow = max(1.0, float(outline_w))
    size = max(4, int(math.ceil((r + ow + 2.0) * 2.0)))
    # 大圆（表盘 / 表圈）用 2× 超采样即可得到平滑边缘：4× 的内存与 LANCZOS 耗时是 2× 的 4 倍，
    # 而 2× 配合 LANCZOS 在 100px 以上半径肉眼已无差别；小圆（秒点 / 轴心）保留 3× 更细腻。
    ss = 2 if r >= 48.0 else 3
    big = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    c = size * ss / 2.0
    R = r * ss
    box = (c - R, c - R, c + R, c + R)
    if fill is not None:
        d.ellipse(box, fill=rgba(fill, _mul_a(fill_a, _FG_MUL)))
    if outline is not None:
        d.ellipse(box, outline=rgba(outline, _mul_a(outline_a, _FG_MUL)), width=max(1, int(round(ow * ss))))
    layer = big.resize((size, size), Image.Resampling.LANCZOS)
    composite_at(base, layer, int(round(cx - size / 2.0)), int(round(cy - size / 2.0)))


def _polygon(base: Image.Image, pts: list[tuple[float, float]], color: str, alpha: float = 1.0) -> None:
    """抗锯齿实心多边形（4 倍超采样后面积平均下采样），用于表盘时标、菱形与装饰纹样。"""
    if not pts or len(pts) < 3:
        return
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    pad = 2
    x0 = int(math.floor(min(xs))) - pad
    y0 = int(math.floor(min(ys))) - pad
    w = int(math.ceil(max(xs))) - x0 + pad + 1
    h = int(math.ceil(max(ys))) - y0 + pad + 1
    if w <= 0 or h <= 0:
        return
    ss = 4
    mask = Image.new("L", (w * ss, h * ss), 0)
    local = [((x - x0) * ss, (y - y0) * ss) for x, y in pts]
    ImageDraw.Draw(mask).polygon(local, fill=255)
    mask = mask.resize((w, h), Image.Resampling.BOX)
    if _FG_MUL < 0.999:
        alpha = _mul_a(alpha, _FG_MUL)
    composite_at(base, mask_layer(mask, color, alpha), x0, y0)


def _polyline(base: Image.Image, pts: list[tuple[float, float]], color: str, alpha: float = 1.0,
              width: int = 1) -> None:
    """抗锯齿折线（4 倍超采样），用于勾选标记、折线装饰等。"""
    if not pts:
        return
    lw = max(1, int(round(width)))
    pad = lw + 3
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0 = int(math.floor(min(xs))) - pad
    y0 = int(math.floor(min(ys))) - pad
    w = int(math.ceil(max(xs) - min(xs))) + pad * 2 + 2
    h = int(math.ceil(max(ys) - min(ys))) + pad * 2 + 2
    if w <= 0 or h <= 0:
        return
    ss = 4
    mask = Image.new("L", (w * ss, h * ss), 0)
    d = ImageDraw.Draw(mask)
    local = [((x - x0) * ss, (y - y0) * ss) for x, y in pts]
    d.line(local, fill=255, width=lw * ss, joint="curve")
    r = lw * ss / 2.0
    for px, py in (local[0], local[-1]):
        d.ellipse((px - r, py - r, px + r, py + r), fill=255)
    mask = mask.resize((w, h), Image.Resampling.BOX)
    if _FG_MUL < 0.999:
        alpha = _mul_a(alpha, _FG_MUL)
    composite_at(base, mask_layer(mask, color, alpha), x0, y0)


def _arc_stroke(base: Image.Image, cx: float, cy: float, r: float, start_deg: float, end_deg: float,
                color: str, alpha: float = 1.0, width: float = 2.0, round_caps: bool = True) -> None:
    """抗锯齿圆弧（3 倍超采样，LANCZOS 风格平滑）：0° 指向 12 点、顺时针，用于表盘高光与圆环进度。"""
    w = max(1.0, float(width))
    if end_deg < start_deg:
        end_deg += 360.0
    span = min(360.0, end_deg - start_deg)
    if span <= 0.05:
        return
    pad = w + 2.0
    size = int(math.ceil((r + pad) * 2.0))
    if size <= 2:
        return
    ss = 3
    big = Image.new("L", (size * ss, size * ss), 0)
    d = ImageDraw.Draw(big)
    c = size * ss / 2.0
    R = r * ss
    box = (c - R, c - R, c + R, c + R)
    if span >= 359.9:
        d.ellipse(box, outline=255, width=max(1, int(round(w * ss))))
    else:
        # PIL 的 arc 角度从 3 点方向起算；我们的 0° 在 12 点，所以整体减 90°
        d.arc(box, start_deg - 90.0, end_deg - 90.0, fill=255, width=max(1, int(round(w * ss))))
        if round_caps:
            rr = w * ss / 2.0
            for ang in (start_deg, end_deg):
                rad_ = math.radians(ang - 90.0)
                px, py = c + R * math.cos(rad_), c + R * math.sin(rad_)
                d.ellipse((px - rr, py - rr, px + rr, py + rr), fill=255)
    mask = big.resize((size, size), Image.Resampling.LANCZOS)
    if _FG_MUL < 0.999:
        alpha = _mul_a(alpha, _FG_MUL)
    composite_at(base, mask_layer(mask, color, alpha), int(round(cx - size / 2.0)), int(round(cy - size / 2.0)))


def _card_gloss(card: Image.Image, rad: int, *, top_a: float = 0.07, top_h: float = 0.46,
                bottom_shade: float = 0.0, bottom_h: float = 0.40, tint: str = "#FFFFFF",
                bottom_tint: str = "#000000") -> None:
    """卡片内表面质感：顶部柔光（玻璃/金属高光）+ 底部压暗（体积感），均按圆角裁切，不溢出圆角。"""
    bw, bh = card.size
    if bw < 4 or bh < 4:
        return
    layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    if top_a > 0.0005:
        _raw_soft_glow(layer, (bw * 0.5, bh * 0.01), (bw * 1.06, bh * top_h), tint, top_a, 1.9)
    if bottom_shade > 0.0005:
        _raw_soft_glow(layer, (bw * 0.5, bh * 1.01), (bw * 1.06, bh * bottom_h), bottom_tint, bottom_shade, 1.8)
    clip_layer(card, layer, (0, 0, bw, bh), int(rad))


def _inner_stroke(card: Image.Image, rad: int, s: float, color: str = "#FFFFFF", a: float = 0.12,
                  w: float = 1.2, inset: float = 1.0) -> None:
    """圆角内描边（压在卡片内容之上，模拟玻璃倒角），按 _BG_MUL 通过调用方整体缩放。"""
    bw, bh = card.size
    if bw < 8 or bh < 8:
        return
    ins = max(1.0, float(inset))
    m = Image.new("L", (bw, bh), 0)
    r_ = max(1, int(round(rad - ins)))
    ImageDraw.Draw(m).rounded_rectangle((ins, ins, bw - 1 - ins, bh - 1 - ins), radius=r_, outline=255,
                                        width=max(1, int(round(w * s))))
    card.alpha_composite(mask_layer(m, color, a))


def _card_top_gloss(base: Image.Image, box: tuple, rad: float, color: str = "#FFFFFF", a: float = 0.10,
                    h_ratio: float = 0.36, power: float = 1.6, from_bottom: bool = False) -> None:
    """画在画布上的卡片受光 / 内阴影渐变带（顶部高光默认，from_bottom=True 为底部压暗）。

    渐变带按整张卡片的圆角遮罩裁切（不会溢出圆角）；alpha 随 _BG_MUL 缩放，属于背景层。
    """
    if a <= 0.0005:
        return
    try:
        x, y, w, h = [int(round(v)) for v in box]
    except Exception:
        return
    if w < 4 or h < 4:
        return
    hh = max(2, min(h, int(round(h * h_ratio))))
    r = max(0, min(int(rad), w // 2, h // 2))
    ramp = Image.linear_gradient("L").resize((1, hh))  # 顶部 0 -> 底部 255
    if from_bottom:
        lut = [int(round(255 * ((i / 255.0) ** power))) for i in range(256)]
        band = rounded_mask(w, h, r).crop((0, h - hh, w, h))
        ty = y + h - hh
    else:
        lut = [int(round(255 * (((255 - i) / 255.0) ** power))) for i in range(256)]
        band = rounded_mask(w, h, r).crop((0, 0, w, hh))
        ty = y
    ramp = ramp.point(lut).resize((w, hh), Image.Resampling.BILINEAR)
    ramp = ImageChops.multiply(ramp, band)
    composite_at(base, mask_layer(ramp, color, _mul_a(a, _BG_MUL)), x, ty)


_DISK_SHADE_CACHE: dict = {}


def _disk_shade(base: Image.Image, cx: float, cy: float, r: float, color: str, a: float = 0.2,
                offset: tuple = (0.0, 0.0), size_k: float = 1.0, falloff: float = 1.0) -> None:
    """把一团柔光裁进圆盘（表盘玻璃高光 / 边缘暗角）：圆外不溢出，圆边同样抗锯齿。"""
    r = max(1.0, float(r))
    a = _mul_a(a, _FG_MUL)
    if a <= 0.0005:
        return
    size = int(math.ceil(r * 2.0)) + 2
    # 表盘每帧按秒重绘，径向柔光层只与圆盘尺寸/参数有关（与指针位置无关）：缓存裁好圆角的图层，
    # 每帧只做一次 alpha_composite，经典 / 复古表盘秒刷新耗时降回可接受范围。
    key = (size, int(round(size_k * 1000)), color, int(round(a * 1000)), int(round(falloff * 100)),
           int(round(offset[0])), int(round(offset[1])))
    cached = _DISK_SHADE_CACHE.get(key)
    if cached is None:
        layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        w_ = max(2, int(round(size * size_k)))
        _raw_soft_glow(layer, (size / 2.0 + offset[0], size / 2.0 + offset[1]), (w_, w_), color, a,
                       falloff)
        m = rounded_mask(size, size, size // 2)
        layer.putalpha(ImageChops.multiply(layer.getchannel("A"), m))
        bbox = layer.getbbox()
        if bbox is None:
            return
        cached = (layer.crop(bbox), bbox[0], bbox[1])
        if len(_DISK_SHADE_CACHE) >= 24:
            _DISK_SHADE_CACHE.pop(next(iter(_DISK_SHADE_CACHE)))
        _DISK_SHADE_CACHE[key] = cached
    cropped, bx_, by_ = cached
    ox = int(round(cx - size / 2.0))
    oy = int(round(cy - size / 2.0))
    composite_at(base, cropped, ox + bx_, oy + by_)


_CJK_FONT_KEYS = {"cn", "cnl", "cnb", "song", "kai", "fen", "zhongs"}


def _has_cjk(text: str) -> bool:
    return any("\u3400" <= ch <= "\u9fff" for ch in text)


# 日期字体选项 -> (中文字体, 拉丁字体)。保证任何选项下中文日期都不会出现方框。
_DATE_FONT_MAP = {
    "sans": ("cn", "sans"),
    "song": ("song", "song"),
    "kai": ("kai", "kai"),
    "serif": ("song", "serif"),
    "mono": ("song", "mono"),
}


def date_font_key(c: dict, default_key: str, text: str) -> str:
    """按 date_font 配置解析日期字体；auto 或未知值回退到主题默认字体。"""
    choice = c.get("date_font") or "auto"
    if choice == "auto" or choice not in _DATE_FONT_MAP:
        return default_key
    cjk_key, latin_key = _DATE_FONT_MAP[choice]
    return cjk_key if _has_cjk(text) else latin_key


def date_scale(c: dict) -> float:
    """日期大小倍率（0.7 – 1.6）。"""
    try:
        return max(0.7, min(1.6, float(c.get("date_size", 100)) / 100.0))
    except (TypeError, ValueError):
        return 1.0


def _is_cjk_key(key: str) -> bool:
    return key in _CJK_FONT_KEYS


def _fit_date_font(key: str, text: str, target: float, max_w: float, tracking_ratio: float = 0.0) -> tuple:
    """日期排版：在不超过 max_w 的前提下取最接近目标字号的大小，返回 (font, size, tracking)。"""
    size = max(6, int(round(target)))
    while size > 6:
        f = font(key, size)
        tr = size * tracking_ratio
        if tracked_width(f, text, tr) <= max_w:
            return f, float(size), tr
        size = max(6, int(size * 0.94))
    f = font(key, 6)
    return f, 6.0, 6 * tracking_ratio


def _date_x(align, default: str, x0: float, x1: float, width: float) -> float:
    """返回日期块左边缘坐标；align 为 auto 时使用主题默认对齐。"""
    mode = align if align in ("left", "center", "right") else default
    if mode == "right":
        return x1 - width
    if mode == "center":
        return x0 + (x1 - x0 - width) / 2.0
    return x0


# 渲染期收集的可点击热区（图像像素坐标）；render_clock 每帧清空并写入 RenderResult.zones
_ZONES: dict[str, Optional[tuple[float, float, float, float]]] = {}
# 有定时胶囊时把右下角「待办」入口挪到左下角，避免和日期行上的胶囊 / 齿轮抢位置
_TODO_AT_LEFT = False

# 本帧待办入口“悬停小胶囊”的外接矩形（图像像素坐标）。定时胶囊带据此避让：
# 用悬停外框（而不是随鼠标变化的热区）做避让，保证鼠标移到待办入口上时胶囊大小与位置完全不动。
_TODO_SLOT = None

# 本帧待办入口锚点覆盖 (右缘 x, 中心 y)：翻页主题把常驻小加号徽章放在日期文字右侧、垂直居中，
# 由 _flip_draw_frame 画完日期后设置、出帧即清；None 时沿用右下角默认锚点。
_TODO_ANCHOR: Optional[tuple] = None

# 倒计时“原位替换”显示：非 None 时，所有主题的时间数字区显示剩余时长（而非当前时间）。
# render_clock 里设置、用完即清；_clock_time_parts 据此返回 MM:SS / H:MM:SS 片段。
_CD_LEFT: Optional[float] = None
_CD_LABEL: str = ""


def _clock_time_parts(now, c: dict) -> dict[str, str]:
    """主题统一取时间片段；倒计时原位显示时返回剩余时长，而不是当前时间。"""
    if _CD_LEFT is None:
        return time_parts(now, bool(c.get("use_24h", True)))
    tot = max(0, int(round(float(_CD_LEFT))))
    h, m, s = tot // 3600, (tot // 60) % 60, tot % 60
    if bool(c.get("show_seconds")):
        hh = f"{h:02d}" if h < 100 else str(h)
        return {"hh": hh, "mm": f"{m:02d}", "ss": f"{s:02d}",
                "hm": f"{hh}:{m:02d}", "hms": f"{hh}:{m:02d}:{s:02d}", "meridiem": ""}
    # 两组（无秒）：把 分钟:秒 填入第一 / 第二组，观感即 MM:SS
    mm_txt = f"{m:02d}" if m < 100 else str(m)
    return {"hh": mm_txt, "mm": f"{s:02d}", "ss": "",
            "hm": f"{mm_txt}:{s:02d}", "hms": f"{mm_txt}:{s:02d}", "meridiem": ""}


def _zone_time(x: float, y: float, w: float, h: float) -> None:
    if w > 0 and h > 0:
        _ZONES["time"] = (float(x), float(y), float(w), float(h))


def _date_str(c: dict, day) -> str:
    """按当前配置格式化日期（含自定义模板、星期开关与农历）。"""
    return format_date(day, c.get("date_format", "cn"), bool(c.get("show_lunar")),
                       bool(c.get("show_weekday", True)), c.get("date_template") or "")


def _date_alpha(c: dict, base: float) -> float:
    """日期最终不透明度 = 主题/自定义基准 × date_alpha 百分比（30%–100%）。"""
    a = 0.96 if c.get("date_color") else base
    try:
        k = max(0.3, min(1.0, float(c.get("date_alpha", 100)) / 100.0))
    except (TypeError, ValueError):
        k = 1.0
    return max(0.06, min(1.0, a * k))


# ---------------------------------------------------------------------------
# 日期底衬胶囊的主题外观表（r27）：与 _CHIP_STYLES 同一思路——每套皮肤按自己的材质
# 语言画日期背后那一层半透明底衬，而不是全主题统一的白纱 / 黑纱。
# 字段：
#   shape / rad      pill（全圆角）/ rect（小圆角方牌，rad 为设计半径 ×s）
#   fill / fill_a    底色与不透明度；grad 为竖向渐变色标（优先于 fill）；fill=None 只画描边
#   outline / outline_a / outline_w   描边颜色（支持 @accent）/ 不透明度 / 线宽（设计 px）
#   glass_tint      0..1：把底色 / 渐变色标按该比例向主题强调色晕染（r33，与定时胶囊同一清透语言）
#   gloss            True 或 (不透明度, 高度比, 指数)：顶部受光高光 + 底部厚度内阴影
#   shadow / glow    (颜色, 不透明度, 模糊半径设计值[, 下移量设计值])
#   pad_x / pad_y    文字左右 / 上下留白（设计 px ×s）：决定底衬外扩尺寸与待办徽章避让间距
# r33：底衬整体下调底色不透明度（fill_a ≤ 0.88），深色底一律向主题强调色轻微晕染，不再是死黑/实灰；
# 有高光的底衬统一“顶缘高光 + 底部内阴影”，做出玻璃片的厚度与清透感。仍保持半透明（≤ 0.92）。
# ---------------------------------------------------------------------------
_DATE_PILL_STYLES = {
    # 墨影：烟色玻璃薄纱（白底向主题紫蓝晕染）+ 极细白边 + 顶光/底影
    "obsidian": {"shape": "pill", "fill": "#FFFFFF", "fill_a": 0.12, "glass_tint": 0.22, "outline": "#FFFFFF",
                 "outline_a": 0.22, "outline_w": 1.0, "gloss": (0.22, 0.46, 1.8),
                 "shadow": ("#000000", 0.10, 5.0, 2.0), "pad_x": 12.0, "pad_y": 4.5},
    # 留白：透明底 + 一圈极细强调色描边，保持“只有字与细线”的气质
    "minimal": {"shape": "pill", "fill": "#FFFFFF", "fill_a": 0.06, "glass_tint": 0.12, "outline": "@accent",
                "outline_a": 0.58, "outline_w": 1.0, "pad_x": 13.0, "pad_y": 4.5},
    # 凝光：强调色淡底玻璃胶囊 + 顶部高光
    "glass": {"shape": "pill", "fill": "@accent", "fill_a": 0.18, "outline": "@accent",
              "outline_a": 0.50, "outline_w": 1.2, "gloss": (0.26, 0.46, 1.8),
              "shadow": ("#000000", 0.20, 6.0, 2.0), "pad_x": 12.0, "pad_y": 4.5},
    # 霓虹：半透 HUD 小牌（底色向霓虹青晕染）+ 霓虹描边与辉光
    "neon": {"shape": "rect", "rad": 4.0, "fill": "#06121A", "fill_a": 0.48, "glass_tint": 0.26,
             "outline": "@accent", "outline_a": 0.74, "outline_w": 1.2, "glow": ("@accent", 0.20, 6.0),
             "gloss": (0.20, 0.44, 1.8), "pad_x": 12.0, "pad_y": 4.5},
    # 纸刊：米白纸签 + 墨色细框，像从版面上裁下的一小条纸
    "editorial": {"shape": "rect", "rad": 3.0, "fill": "#F2EDE3", "fill_a": 0.80, "outline": "#1F1B16",
                  "outline_a": 0.46, "outline_w": 1.0, "shadow": ("#3A2A18", 0.16, 4.0, 2.0),
                  "pad_x": 12.0, "pad_y": 4.5},
    # 奶油：暖白圆润胶囊（底色向奶油橘轻微晕染）+ 白描边 + 柔和暖影
    "cream": {"shape": "pill", "fill": "#FFFFFF", "fill_a": 0.54, "glass_tint": 0.16, "outline": "#FFFFFF",
              "outline_a": 0.90, "outline_w": 1.2, "gloss": (0.30, 0.46, 1.8),
              "shadow": ("#B5653F", 0.20, 5.0, 2.5), "pad_x": 12.0, "pad_y": 4.5},
    # 晨曦：暖色暗玻璃（向珊瑚强调色晕染）+ 珊瑚描边与柔光
    "dawn": {"shape": "pill", "fill": "#2A1216", "fill_a": 0.40, "glass_tint": 0.28, "outline": "@accent",
             "outline_a": 0.60, "outline_w": 1.2, "glow": ("@accent", 0.18, 7.0), "gloss": (0.22, 0.44, 1.8),
             "pad_x": 12.0, "pad_y": 4.5},
    # 终端：磷光命令行块（向磷光绿晕染）+ 磷光描边
    "terminal": {"shape": "rect", "rad": 2.0, "fill": "#04140A", "fill_a": 0.50, "glass_tint": 0.24,
                 "outline": "@accent", "outline_a": 0.58, "outline_w": 1.1, "glow": ("@accent", 0.16, 5.0),
                 "gloss": (0.18, 0.42, 1.8), "pad_x": 12.0, "pad_y": 4.5},
    # 鎏金：半透黑漆底（向金色晕染）+ 金线细框
    "gold": {"shape": "rect", "rad": 3.0, "fill": "#12100C", "fill_a": 0.58, "glass_tint": 0.26,
             "outline": "@accent", "outline_a": 0.74, "outline_w": 1.1, "gloss": (0.26, 0.44, 1.8),
             "shadow": ("#000000", 0.28, 6.0, 3.0), "pad_x": 12.0, "pad_y": 4.5},
    # 霜玻：浅色磨砂玻璃胶囊（白底向冷蓝轻染 + 白边 + 深蓝字）
    "frosted": {"shape": "pill", "fill": "#FFFFFF", "fill_a": 0.50, "glass_tint": 0.14, "outline": "#FFFFFF",
                "outline_a": 0.92, "outline_w": 1.2, "gloss": (0.34, 0.46, 1.8),
                "shadow": ("#2C4A6E", 0.18, 6.0, 3.0), "pad_x": 12.0, "pad_y": 4.5},
    # 极光：深青玻璃（向极光青晕染）+ 极光青描边与辉光
    "aurora": {"shape": "pill", "fill": "#0A2230", "fill_a": 0.46, "glass_tint": 0.26, "outline": "@accent",
               "outline_a": 0.60, "outline_w": 1.2, "glow": ("@accent", 0.20, 7.0), "gloss": (0.22, 0.44, 1.8),
               "pad_x": 12.0, "pad_y": 4.5},
    # 赛博：半透暗紫方牌（向霓虹粉晕染）+ 霓虹粉描边与辉光
    "cyber": {"shape": "rect", "rad": 4.0, "fill": "#12071F", "fill_a": 0.54, "glass_tint": 0.26,
              "outline": "@accent", "outline_a": 0.84, "outline_w": 1.2, "glow": ("@accent", 0.26, 7.0),
              "gloss": (0.22, 0.44, 1.8), "pad_x": 12.0, "pad_y": 4.5},
    # 水墨：半透宣纸小签 + 墨色细框
    "ink": {"shape": "rect", "rad": 4.0, "fill": "#F3F1EA", "fill_a": 0.80, "glass_tint": 0.06,
            "outline": "#1C2523", "outline_a": 0.52, "outline_w": 1.0, "shadow": ("#3A3A30", 0.15, 5.0, 3.0),
            "pad_x": 12.0, "pad_y": 4.5},
    # 仪表：半透深色读数块（向仪表青晕染）+ 仪表青描边
    "monitor": {"shape": "rect", "rad": 3.0, "fill": "#0A1620", "fill_a": 0.52, "glass_tint": 0.24,
                "outline": "@accent", "outline_a": 0.58, "outline_w": 1.1, "glow": ("@accent", 0.16, 5.0),
                "gloss": (0.20, 0.44, 1.8), "pad_x": 12.0, "pad_y": 4.5},
    # 翻页：半透明深色玻璃片（向暖金轻染，与翻页牌同一语言）
    "flip": {"shape": "rect", "rad": 6.0, "fill": "#1A1C21", "fill_a": 0.56, "glass_tint": 0.18,
             "outline": "#FFFFFF", "outline_a": 0.24, "outline_w": 1.0, "gloss": (0.24, 0.44, 1.8),
             "shadow": ("#000000", 0.24, 6.0, 3.0), "pad_x": 12.0, "pad_y": 4.5},
    # 点阵：半透平黑小牌（向点缀红轻染）+ 极淡白边
    "dot": {"shape": "rect", "rad": 5.0, "fill": "#0A0A0A", "fill_a": 0.58, "glass_tint": 0.16,
            "outline": "#FFFFFF", "outline_a": 0.18, "outline_w": 1.0, "gloss": (0.18, 0.42, 1.8),
            "pad_x": 12.0, "pad_y": 4.5},
    # 掌机：屏幕内的深绿反色小格（在橄榄绿屏上像一块浅墨色窗口）
    "lcd": {"shape": "rect", "rad": 3.0, "fill": "#0F380F", "fill_a": 0.18, "glass_tint": 0.10,
            "outline": "#0F380F", "outline_a": 0.55, "outline_w": 1.0, "pad_x": 10.0, "pad_y": 4.0},
    # 夜航：深蓝玻璃（向橙金晕染）+ 橙金描边与柔光
    "standby": {"shape": "pill", "fill": "#061428", "fill_a": 0.44, "glass_tint": 0.22, "outline": "@accent",
                "outline_a": 0.58, "outline_w": 1.2, "glow": ("@accent", 0.16, 6.0), "gloss": (0.22, 0.44, 1.8),
                "pad_x": 11.0, "pad_y": 4.0},
    # 经典圆盘：与黄铜表圈呼应的半透深色底（向金属金晕染）+ 金属强调色描边
    "classic": {"shape": "pill", "fill": "#14161B", "fill_a": 0.64, "glass_tint": 0.24, "outline": "@accent",
                "outline_a": 0.76, "outline_w": 1.2, "gloss": (0.26, 0.44, 1.8),
                "shadow": ("#000000", 0.30, 7.0, 3.0), "pad_x": 12.0, "pad_y": 4.5},
    # 极简圆环：透明底 + 一圈细强调色描边
    "ring": {"shape": "pill", "fill": "#FFFFFF", "fill_a": 0.08, "glass_tint": 0.12, "outline": "@accent",
             "outline_a": 0.72, "outline_w": 1.2, "pad_x": 12.0, "pad_y": 4.5},
    # 复古圆盘：半透米色珐琅釉面胶囊（上亮下暖渐变 + 顶部高光 + 暖棕描边），与定时胶囊同一材质
    "retro": {"shape": "pill", "grad": [(0.0, "#FBF2DC"), (0.5, "#F2E6CA"), (1.0, "#E6D5B0")],
              "fill_a": 0.88, "outline": "#5A4632", "outline_a": 0.62, "outline_w": 1.0,
              "gloss": (0.32, 0.44, 1.8), "shadow": ("#3A2A18", 0.26, 8.0, 3.0),
              "pad_x": 15.0, "pad_y": 7.0},
}


def _date_pill_style(c: dict) -> dict:
    """当前主题的日期底衬样式；未知主题回退到墨影。"""
    return _DATE_PILL_STYLES.get(c.get("theme") or "obsidian") or _DATE_PILL_STYLES["obsidian"]


def _date_pill_pad(c: dict, s: float) -> tuple[float, float]:
    """日期底衬相对文字的外扩留白（像素）：(左右 pad_x, 上下 pad_y)。是否绘制由调用方按开关判断。"""
    st = _date_pill_style(c)
    return float(st.get("pad_x", 12.0)) * s, float(st.get("pad_y", 4.5)) * s


def _date_pill_pad_x(c: dict, s: float) -> float:
    """底衬开启时日期墨迹右缘到胶囊外缘的横向留白（像素）；未开底衬返回 0。"""
    if not c.get("date_pill"):
        return 0.0
    return float(_date_pill_style(c).get("pad_x", 12.0)) * s


def theme_date_pill_palette(theme_id: str, accent: Optional[str] = None) -> dict:
    """设置面板预览用：把某主题的日期底衬样式解析成具体颜色（@accent → 主题强调色）。

    返回 {"shape", "rad", "fill", "grad", "fill_a", "outline", "outline_a", "outline_w",
          "gloss", "shadow", "glow"}；与 _date_pill 的绘制完全同一份样式表，
    r33 起底色 / 渐变与时钟一样按 glass_tint 向主题强调色晕染，预览与时钟画面观感一致。
    """
    st = _DATE_PILL_STYLES.get(theme_id) or _DATE_PILL_STYLES["obsidian"]
    if not accent:
        try:
            accent = theme_meta(theme_id or "obsidian").get("accent", "#FFFFFF")
        except Exception:
            accent = "#FFFFFF"
    acc = accent
    tk = float(st.get("glass_tint", 0.0) or 0.0)
    grad = st.get("grad")
    fill = _chip_color(st.get("fill"), acc) if st.get("fill") else None
    if fill:
        fill = _glass_tinted(fill, acc, tk)
    if grad:
        grad = [(p, _glass_tinted(_chip_color(c_, acc), acc, tk)) for p, c_ in grad]
    outline = _chip_color(st.get("outline"), acc) if st.get("outline") else None
    gl = st.get("gloss")
    gloss = (0.20, 0.45, 1.8) if gl is True else (tuple(float(v) for v in gl) if gl else None)
    return {"shape": st.get("shape", "pill"), "rad": float(st.get("rad", 4.0)),
            "fill": fill, "grad": list(grad) if grad else None, "fill_a": float(st.get("fill_a", 0.10)),
            "outline": outline, "outline_a": float(st.get("outline_a", 0.2)),
            "outline_w": float(st.get("outline_w", 1.0)),
            "gloss": gloss,
            "shadow": tuple(st["shadow"]) if st.get("shadow") else None,
            "glow": tuple(st["glow"]) if st.get("glow") else None}


def _date_pill(img: Image.Image, c: dict, x: float, y: float, w: float, f, s: float,
               dark: Optional[bool] = None) -> None:
    """日期底衬胶囊（date_pill 开启时绘制在日期文字后面）。(x, y) 为文字左端 / 垂直中心。

    r27：外观按主题取 _DATE_PILL_STYLES（各皮肤用自己的材质：深色玻璃 / 纸签 / 珐琅釉面…）；
    dark 仅为旧调用兼容保留——仅当主题不在样式表里时按深浅兜底。
    """
    if not c.get("date_pill") or w <= 0:
        return
    st = _DATE_PILL_STYLES.get(c.get("theme") or "obsidian")
    if st is None:
        st = _DATE_PILL_STYLES["obsidian"] if (dark is None or dark) else _DATE_PILL_STYLES["frosted"]
    try:
        asc, desc = f.getmetrics()
        th = float(asc + desc)
    except Exception:
        th = float(getattr(f, "size", 18))
    accent = c.get("accent_color")
    if not accent:
        try:
            accent = theme_meta(c.get("theme") or "obsidian").get("accent", "#FFFFFF")
        except Exception:
            accent = "#FFFFFF"
    pad_x, pad_y = float(st.get("pad_x", 12.0)) * s, float(st.get("pad_y", 4.5)) * s
    bx, by = x - pad_x, y - th / 2.0 - pad_y
    bw, bh = w + pad_x * 2.0, th + pad_y * 2.0
    if st.get("shape", "pill") == "pill":
        r = bh / 2.0
    else:
        r = max(2.0, min(bh / 2.0, float(st.get("rad", 4.0)) * s))
    box = (bx, by, bw, bh)
    shadow = st.get("shadow")
    if shadow:
        rounded_shadow(img, box, r, float(shadow[2]) * s,
                       (0, float(shadow[3]) * s if len(shadow) > 3 else 0.0),
                       _chip_color(shadow[0], accent), float(shadow[1]))
    glow = st.get("glow")
    if glow:
        rounded_glow(img, box, r, float(glow[2]) * s, _chip_color(glow[0], accent), float(glow[1]))
    outline = _chip_color(st.get("outline"), accent, "") if st.get("outline") else None
    outline_a = float(st.get("outline_a", 0.0)) if outline else 0.0
    ow = max(1, int(round(float(st.get("outline_w", 1.0)) * s)))
    grad = st.get("grad")
    fill = st.get("fill")
    fill_a = float(st.get("fill_a", 1.0))
    # r33：底色 / 渐变色标按 glass_tint 向主题强调色晕染，得到带主题色的清透玻璃片而不是死黑 / 实灰
    tint_k = float(st.get("glass_tint", 0.0) or 0.0)
    if grad:
        stops = [(p, _glass_tinted(_chip_color(c_, accent), accent, tint_k)) for p, c_ in grad]
        g = gradient_rgb(max(2, int(round(bw))), max(2, int(round(bh))), stops, "v")
        paste_rounded(img, box, r, grad=g, a=fill_a, outline=outline, outline_a=outline_a, outline_w=ow)
    elif fill:
        paste_rounded(img, box, r, _glass_tinted(_chip_color(fill, accent), accent, tint_k), a=fill_a,
                      outline=outline, outline_a=outline_a, outline_w=ow)
    elif outline:
        # 透明底细线胶囊：只用描边，内部透出壁纸
        paste_rounded(img, box, r, "#000000", a=0.0, outline=outline, outline_a=outline_a, outline_w=ow)
    gloss = st.get("gloss")
    if gloss:
        ga, gh, gp = (gloss if isinstance(gloss, (tuple, list)) else (0.20, 0.45, 1.8))
        gbox = (int(round(bx)) + 1, int(round(by)) + 1, max(2, int(round(bw)) - 2),
                max(2, int(round(bh)) - 2))
        _card_top_gloss(img, gbox, r, "#FFFFFF", float(ga), float(gh), float(gp))
        # 底部内阴影压出玻璃厚度，中段保持通透（与定时胶囊同一手法；只随 bg_alpha）
        _card_top_gloss(img, gbox, r, "#000000", float(ga) * 0.56, float(gh) * 0.82,
                        float(gp), from_bottom=True)


def _outlined_tracked(base, text: str, f, x: float, y: float, *, color: str, alpha: float = 1.0,
                      tracking: float = 0.0, outline: str = "#3A2816", outline_w: float = 1.15) -> float:
    """带细描边的字距文本（左对齐 / 垂直居中，与 draw_tracked 同一套定位）。

    r27：复古圆盘关闭日期底衬时，日期用象牙白字 + 暖棕细描边，深浅壁纸上都保持清晰；
    描边宽度随比例缩放（至少 1px），alpha 乘 _FG_MUL（跟随数字透明度滑杆）。
    """
    if not text:
        return 0.0
    alpha = _mul_a(alpha, _FG_MUL)
    total = tracked_width(f, text, tracking)
    try:
        _, rt, _, rb = f.getbbox("Ag中文")
    except Exception:
        rt, rb = 0.0, 0.0
    y0 = y - (rt + rb) / 2.0
    ow = max(1, int(round(outline_w)))
    pad = ow + 4
    lw = max(1, int(math.ceil(total)) + pad * 2)
    lh = max(1, int(math.ceil(rb - rt)) + pad * 2 + 8)
    layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cur = pad
    for ch in text:
        if ch != " ":
            d.text((cur, pad - rt), ch, font=f, fill=rgba(color, 1.0),
                   stroke_width=ow, stroke_fill=rgba(outline, 1.0))
        cur += f.getlength(ch) + tracking
    if alpha < 0.999:
        layer.putalpha(layer.getchannel("A").point(lambda v: int(v * alpha)))
    composite_at(base, layer, int(round(x - pad)), int(round(y0 + rt - pad)))
    return total


def _note_date(c: dict, x: float, y: float, w: float, f, s: float) -> None:
    """登记日期点击热区：覆盖整行字高与底衬胶囊，方便鼠标点击打开日历。"""
    try:
        asc, desc = f.getmetrics()
        h = float(asc + desc) + 12.0 * s
    except Exception:
        h = float(getattr(f, "size", 18)) * 1.4 + 12.0 * s
    _ZONES["date"] = (float(x) - 14.0 * s, float(y) - h / 2.0, float(w) + 28.0 * s, h)


# ---------------------------------------------------------------------------
# 定时 / 闹钟小图标：画在日期正下方；倒计时胶囊内实时显示剩余时间
# ---------------------------------------------------------------------------
def _timer_glyph_clock(img: Image.Image, cx: float, cy: float, r: float, color: str, a: float) -> None:
    """迷你表盘：圆 + 12 点刻度 + 时针 + 分针（倒计时用），超采样抗锯齿更精致。"""
    ow = max(0.7, r * 0.24)
    _circle(img, cx, cy, r, outline=color, outline_a=a, outline_w=ow)
    lw = max(1, int(round(r * 0.26)))
    # 12 点方向的刻度点，让表盘更易识别
    _circle(img, cx, cy - r * 0.76, max(1.0, r * 0.16), fill=color, fill_a=a)
    # 时针（短、竖直偏上）与分针（长、向右下）
    _line(img, cx, cy, cx, cy - r * 0.58, color, a, lw)
    _line(img, cx, cy, cx + r * 0.50, cy + r * 0.30, color, a, lw)
    # 中心轴点
    _circle(img, cx, cy, max(1.0, r * 0.14), fill=color, fill_a=a)


def _timer_glyph_bell(img: Image.Image, cx: float, cy: float, r: float, color: str, a: float) -> None:
    """迷你铃铛：顶钮 + 钟身 + 底沿 + 双脚 + 铃锤（闹钟用），3 倍超采样抗锯齿。"""
    size = int(math.ceil(r * 2 + 6))
    big = Image.new("RGBA", (size * 3, size * 3), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    c = size * 3 / 2.0
    R = r * 3
    lw = max(2, int(round(r * 0.72)))
    col = rgba(color, a)
    d.arc((c - R, c - R * 0.78, c + R, c + R * 0.78), 196, 344, fill=col, width=lw)
    d.line((c - R, c + R * 0.02, c + R, c + R * 0.02), fill=col, width=lw)
    d.line((c - R, c + R * 0.02, c - R * 1.14, c + R * 0.42), fill=col, width=lw)
    d.line((c + R, c + R * 0.02, c + R * 1.14, c + R * 0.42), fill=col, width=lw)
    # 顶部提钮
    d.ellipse((c - lw * 1.1, c - R * 0.82 - lw * 1.6, c + lw * 1.1, c - R * 0.82 + lw * 1.6), fill=col)
    # 铃锤
    d.ellipse((c - lw * 0.9, c + R * 0.28 - lw * 0.9, c + lw * 0.9, c + R * 0.28 + lw * 0.9), fill=col)
    layer = big.resize((size, size), Image.Resampling.LANCZOS)
    composite_at(img, layer, int(round(cx - size / 2.0)), int(round(cy - size / 2.0)))


_CHIP_BASE_H = 25.0      # 胶囊基准高度（设计 px，乘以比例 s 与缩放系数）
# r26：圆皮日期与表盘之间的“安全间隙”（设计 px）：表壳外缘（1.05R）与日期底衬/文字
# 之间至少留这么多，保证任何日期字号 / 字体 / 底衬下都不压到表盘。
_ROUND_DATE_GAP = 26.0
# 圆皮主题集合（classic / ring / retro）：定时胶囊统一以表盘水平中心（画布中心）居中对齐。
_ROUND_THEMES = ("classic", "ring", "retro")


def _round_date_metrics(c: dict, show_date: bool, ds: float) -> tuple[float, float]:
    """圆皮日期块的几何预算（设计单位，乘以 s 即像素）→ (文字行高 th, 底衬上下留白 pad_y)。

    行高按「字号 22×ds × 最大行高比 1.364」保守估算：任何 date_font 下都不会低估，
    date_size 越大日期块越高、画布随之增高——日期整体落在表盘之外，不再与表盘重叠。
    """
    th = 22.0 * ds * 1.364
    if c.get("date_pill"):
        # r27：底衬上下留白跟随主题样式表（复古珐琅胶囊 7、其余 4.5）；未开开关时不再预留
        pad_y = float(_date_pill_style(c).get("pad_y", 4.5))
    else:
        pad_y = 0.0
    return th, pad_y


def _round_theme_is_light(c: dict) -> bool:
    """圆皮是否为浅色盘面（复古圆盘）：日期默认深棕文字，开底衬时用米色珐琅胶囊。"""
    return (c.get("theme") or "") == "retro"


def _round_date_block(c: dict, show_date: bool, ds: float, face: float, pad: float,
                      reserve_chips: bool = True) -> float:
    """圆皮画布底部日期块高度（设计 px）：表壳外缘 → 间隙 → 日期/底衬 → 下留白 [+ 胶囊带]。

    画布总高 = pad + face + 本值（show_date=False 时只留 20 设计 px 底边距）。
    """
    if not show_date:
        return 20.0
    th, pad_y = _round_date_metrics(c, True, ds)
    R = face / 2.0
    block = R * 0.05 + _ROUND_DATE_GAP + 2.0 * pad_y + th + 12.0
    if reserve_chips:
        block += _round_chip_height_d(c) + 12.0
    return block


def _round_chip_height_d(c: dict) -> float:
    """圆皮胶囊高度（设计单位）：25 × 「提醒胶囊大小」滑杆系数（与 _timer_chip_specs 一致）。"""
    try:
        badge_scale = max(0.7, min(1.6, float(c.get("timer_badge_size", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        badge_scale = 1.0
    return _CHIP_BASE_H * badge_scale


def _round_date_center_y(c: dict, face: float, pad: float, ds: float, s: float) -> float:
    """圆皮日期行的垂直中心 y（像素）：表壳外缘 1.05R 之下隔 _ROUND_DATE_GAP 落日期文字中心。"""
    th, pad_y = _round_date_metrics(c, True, ds)
    R = face / 2.0
    top = pad + face + R * 0.05 + _ROUND_DATE_GAP
    return (top + pad_y + th / 2.0) * s


def _chip_base_h(s: float, k: float = 1.0) -> float:
    """胶囊在 shrink=1 时的基准高度（像素）：25px@1.0，比旧版 21 更饱满、图标与字号更清晰。"""
    return max(14.0, _CHIP_BASE_H * float(s) * float(k))


def _timer_chip_specs(cfg: dict, meta: dict, s: float, briefs: tuple, shrink: float = 1.0):
    """计算一枚定时胶囊行的排版规格（尺寸、宽度、颜色），返回 (params, specs, total) 或 None。

    shrink < 1 时整体等比缩小（时钟很窄、整行装不下时使用），保证胶囊保持单行、不换行堆叠。
    外观（配色 / 形状 / 字体 / 落位方式）按主题取 _CHIP_STYLES，见 _chip_style。
    尺寸比例：高度 25s、字号 = 高度 × 0.60、图标半径 = 高度 × 0.25、左右内边距 8.5s、字距 5s，
    放大后数字与铃铛/表盘图标都更清楚，胶囊仍保持紧凑比例（约 3.2:1）。
    """
    accent = cfg.get("accent_color") or meta["accent"]
    style = _chip_style(cfg)
    try:
        kfg = max(0.3, min(1.0, float(cfg.get("fg_alpha", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        kfg = 1.0
    try:
        badge_scale = max(0.7, min(1.6, float(cfg.get("timer_badge_size", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        badge_scale = 1.0
    try:
        badge_alpha = max(0.3, min(1.0, float(cfg.get("timer_badge_alpha", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        badge_alpha = 1.0
    try:
        text_alpha = max(0.3, min(1.0, float(cfg.get("timer_badge_text_alpha", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        text_alpha = 1.0
    # 胶囊底透明度只作用于胶囊本体（底、描边、高光、阴影）；
    # 文字 / 图标透明度 = 数字不透明度 × 胶囊文字不透明度，互不牵连。
    kfg *= text_alpha
    k = max(0.55, min(1.0, float(shrink or 1.0))) * badge_scale
    ch = _chip_base_h(s, k)
    fs = max(8, int(round(ch * 0.60)))
    pad_x, gap_t, gap_c = 8.5 * s * k, 5.0 * s * k, 7.0 * s * k
    gr = max(2.8, ch * 0.25)
    font_override = style.get("font")
    specs = []
    for item in tuple(briefs or ())[:3]:
        kind, text, paused = item[:3]
        tid = str(item[3]) if len(item) > 3 and item[3] else ""
        text = str(text or "").strip()
        if not text:
            continue
        fkey = "cnb" if _has_cjk(text) else (font_override or "monob")
        f = font(fkey, fs)
        specs.append((str(kind), text, bool(paused), tid, f,
                      pad_x * 2 + gr * 2 + gap_t + f.getlength(text)))
    if not specs:
        return None
    total = sum(w for *_, w in specs) + gap_c * max(0, len(specs) - 1)
    params = {
        "ch": ch, "pad_x": pad_x, "gap_t": gap_t, "gap_c": gap_c, "gr": gr,
        "accent": accent, "fg": contrast_fg(accent), "kfg": kfg, "cap_a": badge_alpha, "style": style,
    }
    return params, specs, total


# ---------------------------------------------------------------------------
# 定时胶囊的主题外观表：每套皮肤用自己的材质语言画这一行小胶囊（不再全部同款实底）。
# 字段：
#   shape  pill（全圆角）/ rect（小圆角方牌，rad 为设计半径，乘以 s）
#   fill / fill_a        底色与不透明度（fill=None 表示透明、只画描边）
#   grad                 竖向渐变色标（优先于 fill，如复古珐琅、翻页牌）
#   outline / outline_a / outline_w   描边颜色 / 透明度 / 线宽（设计 px，乘以 s）
#   fg                   文字颜色；"@accent" 表示跟随主题强调色
#   glyph                图标颜色（缺省同 fg）
#   font                 数字字体覆盖（缺省 monob；中文仍用 cnb）
#   glow / shadow        (颜色, 不透明度, 模糊半径设计值[, 下移量设计值])
#   gloss                顶部玻璃高光；seam 翻页牌中缝（True 或 0..1 的中缝深浅）
#   place                落位：row=日期同行右侧/左侧、under=日期正下方留白、strip=画布底部追加带
# r24：整体降低底色不透明度，让壁纸透进来（真实通透）；翻页牌改半透明玻璃翻页片并移到日期正下方。
# ---------------------------------------------------------------------------
_CHIP_STYLES = {
    # 墨影：深色玻璃小牌 + 极细白边，和墨影卡片同一质感（带强调色晕染的烟色玻璃）
    "obsidian": {"shape": "rect", "rad": 7.0, "grad": [(0.0, "#363B4A"), (0.5, "#222631"), (1.0, "#14161D")],
                 "fill_a": 0.46, "glass_tint": 0.24, "outline": "#FFFFFF", "outline_a": 0.20, "outline_w": 1.0,
                 "fg": "#ECECEF", "glyph": "@accent", "gloss": True,
                 "shadow": ("#000000", 0.26, 8.0, 4.0), "place": "strip"},
    # 留白：极细描边、透明底，只留一圈强调色细线与同色文字
    "minimal": {"shape": "pill", "fill": None, "outline": "@accent", "outline_a": 0.82, "outline_w": 1.2,
                "fg": "@accent", "place": "row"},
    # 凝光：半透明玻璃胶囊（与主题里的秒数小窗同款：强调色淡底 + 强调色描边 + 顶部高光）
    "glass": {"shape": "pill", "fill": "@accent", "fill_a": 0.20, "outline": "@accent", "outline_a": 0.58,
              "outline_w": 1.3, "fg": "@accent", "gloss": True, "place": "row"},
    # 霓虹：半透 HUD 小牌 + 霓虹描边与辉光
    "neon": {"shape": "rect", "rad": 4.0, "fill": "#0A1A24", "fill_a": 0.48, "glass_tint": 0.30, "outline": "@accent",
             "outline_a": 0.88, "outline_w": 1.3, "fg": "@accent", "glow": ("@accent", 0.24, 7.0),
             "gloss": True, "place": "row"},
    # 纸刊：半透米白纸签 + 墨色细框 + 衬线数字，像杂志里的标签
    "editorial": {"shape": "rect", "rad": 3.0, "fill": "#F2EDE3", "fill_a": 0.74, "outline": "#1F1B16",
                  "outline_a": 0.50, "outline_w": 1.0, "fg": "#1F1B16", "glyph": "@accent",
                  "font": "serif", "shadow": ("#3A2A18", 0.16, 5.0, 2.0), "place": "row"},
    # 奶油：圆润糖果胶囊 + 白描边 + 柔和暖影，和星期徽章同一套
    "cream": {"shape": "pill", "fill": "@accent", "fill_a": 0.80, "outline": "#FFFFFF", "outline_a": 0.60,
              "outline_w": 1.2, "fg": "#FFFFFF", "glyph": "#FFFFFF", "gloss": True,
              "shadow": ("#B5653F", 0.20, 5.0, 2.5), "font": "semi", "place": "under"},
    # 晨曦：暖色暗玻璃 + 珊瑚描边与柔光
    "dawn": {"shape": "pill", "fill": "#2A1216", "fill_a": 0.36, "glass_tint": 0.36, "outline": "@accent", "outline_a": 0.62,
             "outline_w": 1.2, "fg": "#FFE9D8", "glyph": "@accent", "glow": ("@accent", 0.20, 8.0),
             "gloss": True, "place": "row"},
    # 终端：命令行输出块，直角小方框 + 磷光描边
    "terminal": {"shape": "rect", "rad": 2.0, "fill": "#04140A", "fill_a": 0.50, "glass_tint": 0.30, "outline": "@accent",
                 "outline_a": 0.60, "outline_w": 1.2, "fg": "@accent", "glow": ("@accent", 0.14, 6.0),
                 "place": "under"},
    # 鎏金：半透黑漆底 + 金线细框 + 金字
    "gold": {"shape": "rect", "rad": 3.0, "fill": "#12100C", "fill_a": 0.50, "glass_tint": 0.28, "outline": "@accent",
             "outline_a": 0.80, "outline_w": 1.2, "fg": "#F0D488", "glyph": "@accent", "gloss": True,
             "shadow": ("#000000", 0.26, 7.0, 3.0), "font": "serif", "place": "under"},
    # 霜玻：浅色磨砂玻璃胶囊（白底 + 深蓝字）
    "frosted": {"shape": "pill", "fill": "#FFFFFF", "fill_a": 0.42, "outline": "#FFFFFF", "outline_a": 0.90,
                "outline_w": 1.2, "fg": "#17324D", "glyph": "@accent", "gloss": True,
                "shadow": ("#2C4A6E", 0.16, 6.0, 3.0), "place": "row"},
    # 极光：深青玻璃 + 极光青描边与辉光
    "aurora": {"shape": "pill", "fill": "#0A2230", "fill_a": 0.40, "glass_tint": 0.36, "outline": "@accent", "outline_a": 0.62,
               "outline_w": 1.2, "fg": "@accent", "glow": ("@accent", 0.20, 8.0), "gloss": True,
               "place": "row"},
    # 赛博：半透暗紫方牌 + 霓虹粉描边与辉光
    "cyber": {"shape": "rect", "rad": 4.0, "fill": "#12071F", "fill_a": 0.46, "glass_tint": 0.30, "outline": "@accent",
              "outline_a": 0.90, "outline_w": 1.3, "fg": "@accent", "glow": ("@accent", 0.24, 8.0),
              "gloss": True, "place": "row"},
    # 水墨：半透宣纸小签 + 墨色细框 + 墨色衬线字
    "ink": {"shape": "rect", "rad": 4.0, "fill": "#F3F1EA", "fill_a": 0.74, "outline": "#1C2523",
            "outline_a": 0.58, "outline_w": 1.1, "fg": "#1C2523", "glyph": "@accent",
            "shadow": ("#3A3A30", 0.14, 6.0, 3.0), "font": "serif", "place": "row"},
    # 仪表：半透深色读数块 + 仪表青描边
    "monitor": {"shape": "rect", "rad": 3.0, "fill": "#0A1620", "fill_a": 0.48, "glass_tint": 0.30, "outline": "@accent",
                "outline_a": 0.64, "outline_w": 1.2, "fg": "@accent", "glow": ("@accent", 0.14, 6.0),
                "gloss": True, "place": "row"},
    # 翻页：半透明玻璃翻页片（上亮下暗的翻页渐变 + 极淡中缝 + 暖白数字），落在日期正下方
    "flip": {"shape": "rect", "rad": 6.0, "grad": [(0.0, "#454A55"), (0.47, "#30343D"), (0.5, "#22252B"),
                                                  (0.53, "#1B1D23"), (1.0, "#14161B")],
             "fill_a": 0.46, "glass_tint": 0.16, "outline": "#FFFFFF", "outline_a": 0.24, "outline_w": 1.0,
             "fg": "#F4F2EC", "glyph": "@accent", "gloss": True, "seam": 0.34,
             "shadow": ("#000000", 0.22, 7.0, 3.0), "font": "semi", "place": "under"},
    # 点阵：半透平黑小牌 + 强调红文字（呼应点阵红）
    "dot": {"shape": "rect", "rad": 5.0, "fill": "#121212", "fill_a": 0.52, "glass_tint": 0.20, "outline": "#FFFFFF",
            "outline_a": 0.18, "outline_w": 1.0, "fg": "@accent", "gloss": True, "place": "row"},
    # 掌机：反色 LCD 小格（深绿底 + 橄榄绿字）
    "lcd": {"shape": "rect", "rad": 3.0, "fill": "#0F380F", "fill_a": 0.62, "glass_tint": 0.10, "outline": "#0F380F",
            "outline_a": 0.90, "outline_w": 1.0, "fg": "#9BBC0F", "gloss": True, "place": "row"},
    # 夜航：深蓝玻璃 + 橙金描边
    "standby": {"shape": "pill", "fill": "#061428", "fill_a": 0.40, "glass_tint": 0.34, "outline": "@accent", "outline_a": 0.62,
                "outline_w": 1.2, "fg": "#FFFFFF", "glyph": "@accent", "glow": ("@accent", 0.14, 7.0),
                "gloss": True, "place": "row"},
    # 经典圆盘：黄铜表圈质感——半透深色底 + 金属强调色描边 + 暖白字
    "classic": {"shape": "pill", "fill": "#14161B", "fill_a": 0.48, "glass_tint": 0.26, "outline": "@accent", "outline_a": 0.80,
                "outline_w": 1.3, "fg": "#E8EAF0", "glyph": "@accent", "gloss": True,
                "shadow": ("#000000", 0.26, 8.0, 3.0), "place": "under"},
    # 极简圆环：与圆环同一语言——透明底 + 一圈细强调色描边
    "ring": {"shape": "pill", "fill": None, "outline": "@accent", "outline_a": 0.86, "outline_w": 1.3,
             "fg": "@accent", "place": "under"},
    # 复古圆盘：半透米色珐琅胶囊（与复古日期底衬同一渐变）+ 暖棕描边与文字
    "retro": {"shape": "pill", "grad": [(0.0, "#FBF2DC"), (0.5, "#F2E6CA"), (1.0, "#E6D5B0")],
              "fill_a": 0.78, "outline": "#5A4632", "outline_a": 0.60, "outline_w": 1.0,
              "fg": "#2B2118", "glyph": "@8A4B2D", "gloss": True,
              "shadow": ("#3A2A18", 0.20, 7.0, 3.0), "place": "under"},
}


def _glass_tinted(color: str, accent: str, k: float) -> str:
    """把胶囊底色按比例向主题强调色晕染，得到带主题色的清透玻璃底，而不是一味的死黑。"""
    if not color or k <= 0.001:
        return color
    r, g, b = mix(color, accent, max(0.0, min(1.0, k)))
    return "#%02X%02X%02X" % (r, g, b)


def _chip_style(cfg: dict) -> dict:
    """取当前主题的胶囊样式；未知主题回退到墨影（深色小牌）。"""
    tid = cfg.get("theme") or "obsidian"
    return _CHIP_STYLES.get(tid) or _CHIP_STYLES["obsidian"]


def _chip_color(value, accent: str, fallback: str = "#FFFFFF") -> str:
    """解析样式表里的颜色：'@accent' → 主题强调色，'@xxxxxx' → 该色，空值 → fallback。"""
    if not value:
        return fallback
    if value == "@accent":
        return accent
    if isinstance(value, str) and value.startswith("@") and len(value) == 7:
        return "#" + value[1:]
    return value


def _paint_timer_chip(img: Image.Image, st: dict, x: float, cy: float, cw: float, ch: float,
                      params: dict, kind: str, text: str, paused: bool, f, s: float) -> None:
    """按主题样式画一枚定时胶囊（底、描边、高光/中缝、图标、文字）。暂停项整体按 0.58 变淡。"""
    accent = params["accent"]
    k = 0.58 if paused else 1.0
    ka = _mul_a(k, params.get("cap_a", 1.0))
    kt = _mul_a(k, params["kfg"])
    tint_k = float(st.get("glass_tint", 0.0) or 0.0)
    box = (x, cy - ch / 2.0, cw, ch)
    if st.get("shape", "pill") == "pill":
        r = ch / 2.0
    else:
        r = max(2.0, min(ch / 2.0, float(st.get("rad", 4.0)) * s))
    shadow = st.get("shadow")
    if shadow:
        rounded_shadow(img, box, r, float(shadow[2]) * s, (0, float(shadow[3]) * s if len(shadow) > 3 else 0.0),
                       shadow[0], _mul_a(float(shadow[1]), ka))
    glow = st.get("glow")
    if glow:
        rounded_glow(img, box, r, float(glow[2]) * s, _chip_color(glow[0], accent), _mul_a(float(glow[1]), ka))
    outline = st.get("outline")
    outline = _chip_color(outline, accent, "") if outline else None
    outline_a = _mul_a(float(st.get("outline_a", 0.0)), ka) if outline else 0.0
    ow = max(1, int(round(float(st.get("outline_w", 1.0)) * s)))
    grad = st.get("grad")
    fill = st.get("fill")
    fill_a = _mul_a(float(st.get("fill_a", 1.0)), ka)
    if grad:
        stops = [(p, _glass_tinted(_chip_color(c_, accent), accent, tint_k)) for p, c_ in grad]
        g = gradient_rgb(max(2, int(round(cw))), max(2, int(round(ch))), stops, "v")
        paste_rounded(img, box, r, grad=g, a=fill_a, outline=outline, outline_a=outline_a, outline_w=ow)
    elif fill:
        paste_rounded(img, box, r, _glass_tinted(_chip_color(fill, accent), accent, tint_k), a=fill_a,
                      outline=outline, outline_a=outline_a, outline_w=ow)
    elif outline:
        # 透明底细线胶囊：只用描边，内部透出壁纸
        paste_rounded(img, box, r, "#000000", a=0.0, outline=outline, outline_a=outline_a, outline_w=ow)
    if st.get("gloss"):
        gbox = (int(round(x)) + 1, int(round(cy - ch / 2.0)) + 1,
                max(2, int(round(cw)) - 2), max(2, int(round(ch)) - 2))
        _card_top_gloss(img, gbox, r, "#FFFFFF", _mul_a(0.32, ka), 0.44, 1.8)
        # 底部内阴影压出玻璃厚度，中段保持通透
        _card_top_gloss(img, gbox, r, "#000000", _mul_a(0.12, ka), 0.34, 1.6, from_bottom=True)
    seam = st.get("seam")
    if seam:
        # 中缝：True 为旧版深缝；数值 0..1 表示弱化程度（翻页迷你牌用 0.34，只留一道很淡的折痕）
        k_seam = 1.0 if seam is True else max(0.0, min(1.0, float(seam)))
        seam_w = 1.4 if seam is True else 1.0
        _line(img, x + 3.0 * s, cy, x + cw - 3.0 * s, cy, "#000000", _mul_a(0.72 * k_seam, ka),
              max(1, int(round(seam_w * s))))
        _line(img, x + 3.0 * s, cy + 1.0 * s, x + cw - 3.0 * s, cy + 1.0 * s, "#FFFFFF",
              _mul_a(0.28 * k_seam, ka), max(1, int(round(1.0 * s))))
    fg = _chip_color(st.get("fg"), accent, params["fg"])
    gcol = _chip_color(st.get("glyph"), accent, fg)
    ca = _mul_a(0.98, kt)
    gx = x + params["pad_x"] + params["gr"]
    if kind == "alarm":
        _timer_glyph_bell(img, gx, cy, params["gr"], gcol, ca)
    else:
        _timer_glyph_clock(img, gx, cy, params["gr"], gcol, ca)
    render_text(img, text, f, x + params["pad_x"] + params["gr"] * 2 + params["gap_t"], cy,
                color=fg, alpha=ca, halign="left", valign="middle")


def _draw_timer_chips(img: Image.Image, cfg: dict, meta: dict, s: float,
                      date_zone: Optional[tuple], briefs: tuple,
                      todo_hotspot: Optional[tuple] = None,
                      shrink: float = 1.0,
                      below_y: Optional[float] = None,
                      x_min: Optional[float] = None,
                      x_max: Optional[float] = None,
                      center_x: Optional[float] = None) -> bool:
    """按当前皮肤样式绘制一行定时胶囊（倒计时 / 闹钟同一套主题材质，见 _CHIP_STYLES）。

    briefs: ((kind, text, paused, tid), ...)；每枚胶囊各自注册 timer:<tid> 热区，
    点击直接打开对应任务的设置。below_y 不为 None 时整行放在日期正下方：center_x 给定
    时以它为整行水平中心（圆皮统一用画布中心=表盘水平中心，不随日期对齐方式偏移），
    否则退回以日期热区水平中心对齐；均夹在画布内。below_y 为 None 时退回贴在日期左右
    两侧（x_min/x_max 限定可用区间，用于卡片主题把胶囊收进卡片内、避开右侧的进度/读数
    等元素）。放不下返回 False 由调用方缩小/减枚重试。没有任务时不画任何东西。
    """
    built = _timer_chip_specs(cfg, meta, s, briefs, shrink)
    if built is None:
        return False
    params, specs, total = built
    st = params.get("style") or _chip_style(cfg)
    W, H = img.size
    ch = params["ch"]
    margin_x, margin_y = 6.0 * s, 4.0 * s
    gap_date = 6.0 * s
    pad = 2.0 * s
    lo = margin_x if x_min is None else max(margin_x, float(x_min))
    hi = (W - margin_x) if x_max is None else min(W - margin_x, float(x_max))

    def _overlap(x0, y0, x1, y1, rect, m) -> bool:
        rx, ry, rw, rh = (float(v) for v in rect[:4])
        return x0 < rx + rw + m and x1 > rx - m and y0 < ry + rh + m and y1 > ry - m

    def _free(x: float, y: float) -> bool:
        if x < lo or x + total > hi:
            return False
        y0, y1 = y - ch / 2.0, y + ch / 2.0
        if y0 < margin_y or y1 > H - margin_y:
            return False
        # 避让范围取“悬停按钮的完整外框”而非当前热区：热区随鼠标在图标/胶囊间变化，
        # 若按热区避让，鼠标一靠近待办图标胶囊就会突然缩小重排。
        # 空矩形（隐藏待办入口时 hotspot=(0,0,0,0)）不参与避让。
        slot = _TODO_SLOT or todo_hotspot
        if slot and len(slot) >= 4 and float(slot[2]) > 0 and float(slot[3]) > 0 and _overlap(x, y0, x + total, y1, slot, pad):
            return False
        if date_zone and _overlap(x, y0, x + total, y1, date_zone, 1.0 * s):
            return False
        return True

    ax, ay = None, None
    if below_y is not None:
        # 日期正下方一条独立胶囊带：center_x 给定（圆皮=画布/表盘水平中心）时以它居中；
        # 否则优先以日期热区水平中心对齐（无日期热区时行居中）
        if total > hi - lo:
            return False
        if center_x is not None:
            center = float(center_x)
        elif date_zone:
            center = float(date_zone[0]) + float(date_zone[2]) / 2.0
        else:
            center = W / 2.0
        cx = max(lo, min(hi - total, center - total / 2.0))
        if not _free(cx, float(below_y)):
            return False
        ax, ay = cx, float(below_y)
    elif date_zone:
        dz_x, dz_y, dz_w, dz_h = (float(v) for v in date_zone[:4])
        mid = dz_y + dz_h / 2.0
        for cx in (dz_x + dz_w + gap_date, dz_x - total - gap_date):
            if _free(cx, mid):
                ax, ay = cx, mid
                break
    if ax is None:
        return False

    x = ax
    for kind, text, paused, tid, f, cw in specs:
        cy = ay
        _paint_timer_chip(img, st, x, cy, cw, ch, params, kind, text, paused, f, s)
        _ZONES["timer:" + tid if tid else "timer"] = (float(x), float(cy - ch / 2.0), float(cw), float(ch))
        x += cw + params["gap_c"]
    return True


def _chip_row_bounds(theme_id: str, s: float, W: int, H: int) -> tuple[float, float]:
    """卡片类主题把胶囊放在日期同行时允许的横向区间（像素坐标，避开右侧读数/进度/圆点等）。

    返回 (x_min, x_max)；未列出的主题默认占满整行（仅受画布边距约束）。
    """
    if theme_id == "glass":
        return (60.0 * s, 724.0 * s)
    if theme_id == "neon":
        return (46.0 * s, 786.0 * s)
    if theme_id == "editorial":
        return (52.0 * s, 650.0 * s)
    if theme_id == "dot":
        return (54.0 * s, 782.0 * s)
    if theme_id == "lcd":
        return (60.0 * s, 670.0 * s)
    if theme_id == "monitor":
        return (52.0 * s, 608.0 * s)
    if theme_id in ("frosted", "aurora", "cyber", "ink"):
        return (52.0 * s, 768.0 * s)
    if theme_id == "standby":
        return (56.0 * s, 620.0 * s)
    if theme_id == "dawn":
        return (48.0 * s, W - 48.0 * s)
    return (6.0 * s, W - 6.0 * s)


def _place_timer_chips_inplace(res: "RenderResult", cfg: dict, meta: dict, briefs: tuple,
                               dzone: tuple, place: str, slot: Optional[tuple]) -> bool:
    """把胶囊画进画面已有的留白里（不改变画布尺寸）：row=日期同行侧边，under=日期正下方。

    r26：圆形皮肤（classic / ring / retro）的 under 胶囊带统一以表盘水平中心（画布中心）
    居中对齐，不随日期对齐方式左右偏移；其余主题仍按日期热区水平中心对齐。
    """
    s = res.scale
    st = _chip_style(cfg)
    theme_id = cfg.get("theme") or "obsidian"
    center_x = (res.width / 2.0) if theme_id in _ROUND_THEMES else None
    for n in range(len(briefs), 0, -1):
        for shrink in (1.0, 0.88, 0.78, 0.68):
            built = _timer_chip_specs(cfg, meta, s, briefs[:n], shrink)
            if built is None:
                continue
            ch = float(built[0]["ch"])
            if place == "under":
                gap = 6.0 * s
                below_y = float(dzone[1]) + float(dzone[3]) + gap + ch / 2.0
                # 底边必须留在画布内（含底边距），否则改用追加带，绝不裁切胶囊
                if below_y + ch / 2.0 > res.height - 4.0 * s:
                    continue
                if _draw_timer_chips(res.img, cfg, meta, s, dzone, briefs[:n], slot,
                                     shrink=shrink, below_y=below_y, center_x=center_x):
                    return True
            else:
                x_min, x_max = _chip_row_bounds(theme_id, s, res.width, res.height)
                if _draw_timer_chips(res.img, cfg, meta, s, dzone, briefs[:n], slot,
                                     shrink=shrink, below_y=None, x_min=x_min, x_max=x_max):
                    return True
    return False


def _attach_timer_chips_inplace(res: "RenderResult", cfg: dict, meta: dict, briefs: tuple,
                               slot: Optional[tuple] = None) -> "RenderResult":
    """把定时胶囊带画进画面底部已有的留白里（不改变画布尺寸与构图）。

    倒计时替换显示用它：胶囊带只是“恢复原时钟”的入口，不应该把倒计时画面
    顶高一截——画布尺寸、圆盘大小、数字排版都保持旧版原样。
    底部留白放不下时直接放弃（不缩小画布），此时仍可双击表盘 / 空白恢复。
    slot 为待办入口悬停胶囊的外框（调用方在清理全局状态前取出传入），缺省退回当前
    热区；避让始终按外框计算，鼠标进出待办图标时胶囊带不会缩小重排。
    """
    if not briefs or res is None:
        return res
    dz = _ZONES.get("date")
    if not dz:
        return res
    slot = slot or _TODO_SLOT or res.hotspot
    place = _chip_style(cfg).get("place", "under")
    if place != "under":
        place = "under"
    try:
        _place_timer_chips_inplace(res, cfg, meta, briefs, dz, place, slot)
    except Exception:
        logging.debug("倒计时画面胶囊带绘制失败", exc_info=True)
    return res


def _attach_timer_chips(res: "RenderResult", cfg: dict, meta: dict, briefs: tuple) -> "RenderResult":
    """按主题落位绘制定时胶囊（日期下方 / 日期同行 / 画布底部追加带），并登记 timer:<id> 热区。

    优先就地画进主题自己的留白（圆皮：日期正下方、不改变画布高度；卡片主题：日期同行
    右侧或左侧、收在卡片里），留白不足时再回退到“画布底部追加一条独立胶囊带”。
    普通时钟与“倒计时替换显示”共用同一套胶囊：倒计时画面里同样保留这排胶囊，
    于是双击同一枚胶囊即可恢复原时钟。放不下时先等比缩小、仍放不下再减枚；
    全部失败则回退为不追加（画面保持原样）。
    """
    if not briefs or res is None:
        return res
    old_h = res.height
    dzone = _ZONES.get("date")
    st = _chip_style(cfg)
    place = st.get("place", "strip")
    try:
        if place != "strip" and dzone and _place_timer_chips_inplace(
                res, cfg, meta, briefs, dzone, place, _TODO_SLOT or res.hotspot):
            return res
        badge_scale = max(0.7, min(1.6, float(cfg.get("timer_badge_size", 100) or 100) / 100.0))
        ch = _chip_base_h(res.scale, badge_scale)
        # 上下各留 7s：底部留白要让窗口边缘的 alpha 羽化完全走完，不压到胶囊底边
        strip = int(math.ceil(ch + 14.0 * res.scale))
        ext = Image.new("RGBA", (res.width, old_h + strip), (0, 0, 0, 0))
        ext.alpha_composite(res.img, (0, 0))
        res.img = ext
        res.height = old_h + strip
        below_y = old_h + strip / 2.0
        placed = False
        for n in range(len(briefs), 0, -1):
            for shrink in (1.0, 0.88, 0.78, 0.68):
                if _draw_timer_chips(res.img, cfg, meta, res.scale, dzone, briefs[:n],
                                     _TODO_SLOT or res.hotspot, shrink=shrink, below_y=below_y):
                    placed = True
                    break
            if placed:
                break
        if not placed:
            res.img = res.img.crop((0, 0, res.width, old_h))
            res.height = old_h
    except Exception:
        if res.height != old_h:
            try:
                res.img = res.img.crop((0, 0, res.width, old_h))
            except Exception:
                pass
            res.height = old_h
        logging.debug("定时小图标绘制失败", exc_info=True)
    return res


def _draw_seq_tracked(base: Image.Image, parts: list, x: float, y: float, *,
                      tracking: float = 0.0, halign: str = "left", valign: str = "middle",
                      gap: float = 0.0) -> float:
    """把多段不同字体/颜色的文字按字距连排，避免拉丁字体渲染中文出现方框。

    parts: [(text, font_key, size_px, color, alpha), ...]
    """
    items = [(txt, font(fk, max(6, int(round(sz)))), fk, col, a) for txt, fk, sz, col, a in parts if txt]
    widths = [tracked_width(f, txt, tracking) for txt, f, _, _, _ in items]
    total = sum(widths) + gap * max(0, len(items) - 1)
    if halign == "center":
        cur = x - total / 2
    elif halign == "right":
        cur = x - total
    else:
        cur = x
    for (txt, f, fk, col, a), w in zip(items, widths):
        draw_tracked(base, txt, f, cur, y, color=col, alpha=a, tracking=tracking, halign="left", valign=valign,
                     ref=("Ag中文" if fk in _CJK_FONT_KEYS else "Ag"))
        cur += w + gap
    return total


def _fade_line(base: Image.Image, x: float, y: float, length: float, thickness: float,
               color: str, a1: float, a2: float, direction: str = "h") -> None:
    """透明度渐变的细线。"""
    w = max(1, int(round(length)))
    h = max(1, int(round(thickness)))
    if _FG_MUL < 0.999:
        a1, a2 = _mul_a(a1, _FG_MUL), _mul_a(a2, _FG_MUL)
    ramp = Image.new("L", (w, h), 0)
    px = ramp.load()
    for xx in range(w):
        t = xx / max(1, w - 1)
        v = int(round(255 * (a1 + (a2 - a1) * t)))
        for yy in range(h):
            px[xx, yy] = v
    layer = mask_layer(ramp, color)
    composite_at(base, layer, int(round(x)), int(round(y)))


def _todo_plus(base: Image.Image, cx: float, cy: float, arm: float, color: str, a: float,
               lw: float) -> None:
    """加号图标：4 倍超采样抗锯齿，横竖两线等长、四端圆帽，视觉居中。

    arm 为横/竖臂的半长（像素），lw 为线宽（像素）。加号是待办入口的固定标识：
    静止时画在常驻小徽章里，悬停时仍留在胶囊同一位置（原位展开，锚点不跳动）。
    """
    ss = 4
    box = max(8, int(math.ceil(arm * 2.0 + lw + 8.0)))
    big = Image.new("RGBA", (box * ss, box * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    c = box * ss / 2.0
    R = arm * ss
    w = max(2, int(round(lw * ss)))
    col = rgba(color, _mul_a(a, _FG_MUL))
    d.line((c - R, c, c + R, c), fill=col, width=w)
    d.line((c, c - R, c, c + R), fill=col, width=w)
    rr = w / 2.0
    for ex, ey in ((c - R, c), (c + R, c), (c, c - R), (c, c + R)):
        d.ellipse((ex - rr, ey - rr, ex + rr, ey + rr), fill=col)
    layer = big.resize((box, box), Image.Resampling.LANCZOS)
    composite_at(base, layer, int(round(cx - box / 2.0)), int(round(cy - box / 2.0)))


@lru_cache(maxsize=64)
def _todo_shape_mask(w: int, h: int, shape: str, rad: int) -> Image.Image:
    """待办徽章造型遮罩（4× 超采样 LANCZOS）：circle / rect / octagon / diamond。"""
    w, h = max(2, int(w)), max(2, int(h))
    ss = 4
    big = Image.new("L", (w * ss, h * ss), 0)
    d = ImageDraw.Draw(big)
    W, H = w * ss - 1, h * ss - 1
    if shape == "rect":
        rr = max(0, min(int(rad), w // 2, h // 2))
        d.rounded_rectangle((0, 0, W, H), radius=rr * ss, fill=255)
    elif shape == "octagon":
        c = min(W, H) * 0.30
        d.polygon([(c, 0), (W - c, 0), (W, c), (W, H - c), (W - c, H), (c, H), (0, H - c), (0, c)],
                  fill=255)
    elif shape == "diamond":
        d.polygon([(W / 2.0, 0), (W, H / 2.0), (W / 2.0, H), (0, H / 2.0)], fill=255)
    else:
        d.ellipse((0, 0, W, H), fill=255)
    return big.resize((w, h), Image.Resampling.LANCZOS)


def _todo_ring_mask(w: int, h: int, shape: str, rad: int, ow: int) -> Image.Image:
    """造型描边环遮罩：外轮廓形减去向内收 ow 像素的内形，环厚 ow 落在轮廓内侧。"""
    ow = max(1, int(round(ow)))
    outer = _todo_shape_mask(w, h, shape, rad)
    iw, ih = w - 2 * ow, h - 2 * ow
    canvas = Image.new("L", (w, h), 0)
    if iw > 1 and ih > 1:
        canvas.paste(_todo_shape_mask(iw, ih, shape, max(0, rad - ow)), (ow, ow))
    return ImageChops.subtract(outer, canvas)


def _todo_gloss(base: Image.Image, mask: Image.Image, x: int, y: int, w: int, h: int,
                a: float, h_ratio: float, power: float) -> None:
    """按造型遮罩裁切的顶部受光高光（alpha 随 _FG_MUL）。"""
    if a <= 0.0005:
        return
    hh = max(2, min(h, int(round(h * h_ratio))))
    ramp = Image.linear_gradient("L").resize((1, hh))
    lut = [int(round(255 * (((255 - i) / 255.0) ** power))) for i in range(256)]
    ramp = ramp.point(lut).resize((w, hh), Image.Resampling.BILINEAR)
    band = mask.crop((0, 0, w, hh))
    ramp = ImageChops.multiply(ramp, band)
    composite_at(base, mask_layer(ramp, "#FFFFFF", _mul_a(a, _FG_MUL)), x, y)


# ---------------------------------------------------------------------------
# 待办入口徽章 / 悬停胶囊的主题造型表（r34）：按各皮肤材质语言定制小圆造型与尺寸比例
#   默认（未列出的键）：shape=circle, rad=4.0, d_k=1.0, grad=0.0, outline=#FFFFFF / .34 / 1.0,
#   inner=None, gloss=None, shadow=(#000000,.28,4.0,1.6), glow=None, arm=0.21, lw=0.105,
#   idle_ring_a=0.66, idle_ring_w=1.15, hv_a=0.94, hv_fg=None, hv_body=None。
#   shape   circle / rect / octagon / diamond；rad 为 rect 圆角（设计 px ×l）
#   d_k     视觉直径比例（热区几何 D 不变，仅图案按主题略放大/收小）
#   grad    实底渐变幅度：顶缘向白提亮、底部向黑压暗（0 = 纯色）
#   inner   (颜色, 不透明度, 线宽, 内缩) 内圈细线；seam=True 翻页牌中缝
#   hv_*    悬停胶囊：底色不透明度 / 文字前景 / 渐变底色（复古珐琅等浅色材质）
# ---------------------------------------------------------------------------
_TODO_DEFAULT = {
    "shape": "circle", "rad": 4.0, "d_k": 1.0, "grad": 0.0, "fill_a": 0.97,
    "outline": "#FFFFFF", "outline_a": 0.34, "outline_w": 1.0, "inner": None, "seam": False,
    "gloss": None, "shadow": ("#000000", 0.28, 4.0, 1.6), "glow": None,
    "arm": 0.21, "lw": 0.105, "idle_ring_a": 0.66, "idle_ring_w": 1.15,
    "hv_a": 0.94, "hv_fg": None, "hv_body": None, "hv_glow": 0.22,
}
_TODO_STYLES = {
    # 墨影：烟色玻璃圆徽 + 白细边 + 顶部倒角高光
    "obsidian": dict(shape="circle", d_k=1.00, grad=0.16, outline="#FFFFFF", outline_a=0.34,
                     gloss=(0.30, 0.40, 1.9), shadow=("#000000", 0.30, 4.0, 1.6),
                     glow=("@accent", 0.22, 6.0)),
    # 留白：更小一圈的极简细环，无光泽无阴影，只留强调色
    "minimal": dict(shape="circle", d_k=0.90, grad=0.0, outline="@accent", outline_a=0.92,
                    outline_w=1.1, shadow=("#000000", 0.18, 3.0, 1.0)),
    # 凝光：强调色淡玻璃圆 + 白亮边 + 明显顶光
    "glass": dict(shape="circle", d_k=1.00, grad=0.22, outline="#FFFFFF", outline_a=0.55,
                  outline_w=1.1, gloss=(0.42, 0.42, 1.8), shadow=("#000000", 0.22, 5.0, 2.0),
                  glow=("@accent", 0.26, 7.0)),
    # 霓虹：HUD 圆角小方牌 + 霓虹描边 + 内细线 + 辉光
    "neon": dict(shape="rect", rad=5.0, d_k=0.98, grad=0.10, outline="@accent", outline_a=0.95,
                 outline_w=1.2, inner=("#FFFFFF", 0.20, 1.0, 2.6), gloss=(0.16, 0.40, 1.8),
                 shadow=("#000000", 0.26, 4.0, 1.5), glow=("@accent", 0.32, 7.0)),
    # 纸刊：方形小印章 + 墨色细框
    "editorial": dict(shape="rect", rad=2.0, d_k=0.92, grad=0.0, outline="#1F1B16", outline_a=0.55,
                      shadow=("#3A2A18", 0.22, 3.5, 1.5)),
    # 奶油：圆润糖果圆 + 白亮边 + 柔暖影 + 糖果高光
    "cream": dict(shape="circle", d_k=1.00, grad=0.18, outline="#FFFFFF", outline_a=0.72,
                  outline_w=1.2, gloss=(0.44, 0.45, 1.7), shadow=("#B5653F", 0.24, 5.0, 2.5)),
    # 晨曦：珊瑚玻璃圆 + 柔光
    "dawn": dict(shape="circle", d_k=1.00, grad=0.20, outline="#FFFFFF", outline_a=0.28,
                 gloss=(0.28, 0.42, 1.8), shadow=("#000000", 0.20, 5.0, 2.0),
                 glow=("@accent", 0.22, 6.0)),
    # 终端：磷光命令行小方块（近直角）+ 磷光描边 + 弱辉光
    "terminal": dict(shape="rect", rad=1.5, d_k=0.94, grad=0.0, outline="@accent", outline_a=0.95,
                     outline_w=1.2, shadow=("#000000", 0.30, 3.5, 1.2), glow=("@accent", 0.26, 6.0)),
    # 鎏金：黑漆方牌感 + 金线双框（外框 + 内细线）+ 柔顶光
    "gold": dict(shape="rect", rad=3.0, d_k=0.94, grad=0.18, outline="@accent", outline_a=0.95,
                 outline_w=1.1, inner=("@accent", 0.55, 1.0, 2.8), gloss=(0.22, 0.40, 1.8),
                 shadow=("#000000", 0.34, 4.0, 2.0)),
    # 霜玻：磨砂白亮边 + 强顶光圆
    "frosted": dict(shape="circle", d_k=1.00, grad=0.18, outline="#FFFFFF", outline_a=0.85,
                    outline_w=1.2, gloss=(0.48, 0.46, 1.7), shadow=("#2C4A6E", 0.20, 5.0, 2.5)),
    # 极光：青绿玻璃圆 + 亮边 + 辉光
    "aurora": dict(shape="circle", d_k=1.00, grad=0.20, outline="#FFFFFF", outline_a=0.30,
                   gloss=(0.30, 0.42, 1.8), shadow=("#000000", 0.20, 4.0, 2.0),
                   glow=("@accent", 0.22, 6.0)),
    # 赛博：切角八边形霓虹牌 + 强辉光
    "cyber": dict(shape="octagon", d_k=1.00, grad=0.14, outline="#FFFFFF", outline_a=0.35,
                  gloss=(0.20, 0.40, 1.8), shadow=("#000000", 0.30, 4.0, 1.5),
                  glow=("@accent", 0.24, 6.0)),
    # 水墨：圆角印泥方章 + 墨色边框
    "ink": dict(shape="rect", rad=5.0, d_k=0.94, grad=0.0, outline="#1C2523", outline_a=0.65,
                outline_w=1.1, shadow=("#3A3A30", 0.20, 4.0, 2.0)),
    # 仪表：读数方块 + 仪表青内线 + 轻辉光
    "monitor": dict(shape="rect", rad=3.0, d_k=0.94, grad=0.10, outline="#FFFFFF", outline_a=0.28,
                    inner=("@accent", 0.45, 1.0, 2.4), gloss=(0.16, 0.40, 1.8),
                    shadow=("#000000", 0.26, 4.0, 1.5), glow=("@accent", 0.22, 5.0)),
    # 翻页：翻页牌小方片（中缝 + 顶光）
    "flip": dict(shape="rect", rad=5.0, d_k=1.00, grad=0.18, outline="#FFFFFF", outline_a=0.30,
                 gloss=(0.26, 0.44, 1.8), shadow=("#000000", 0.26, 5.0, 2.5), seam=True),
    # 点阵：点阵小圆 + 白细内环
    "dot": dict(shape="circle", d_k=0.94, grad=0.10, outline="#FFFFFF", outline_a=0.22,
                inner=("#FFFFFF", 0.18, 1.0, 2.6), gloss=(0.14, 0.40, 1.8),
                shadow=("#000000", 0.24, 4.0, 1.5)),
    # 掌机：LCD 小方格 + 深绿硬边
    "lcd": dict(shape="rect", rad=2.0, d_k=0.94, grad=0.0, outline="#0F380F", outline_a=0.90,
                outline_w=1.1, shadow=("#000000", 0.25, 3.0, 1.0)),
    # 夜航：深蓝底晕 + 橙金亮边 + 柔光
    "standby": dict(shape="circle", d_k=1.00, grad=0.20, outline="#FFFFFF", outline_a=0.28,
                    gloss=(0.26, 0.42, 1.8), shadow=("#000000", 0.32, 5.0, 2.0),
                    glow=("@accent", 0.22, 6.0)),
    # 经典圆盘：黄铜表圈语言——金属亮边 + 暗刻内环 + 强顶光
    "classic": dict(shape="circle", d_k=1.00, grad=0.20, outline="@accent", outline_a=0.92,
                    outline_w=1.3, inner=("#000000", 0.36, 1.0, 2.4), gloss=(0.34, 0.42, 1.8),
                    shadow=("#000000", 0.34, 5.0, 2.5)),
    # 极简圆环：更小一圈、只留强调色细环与轻辉光
    "ring": dict(shape="circle", d_k=0.88, grad=0.06, outline="@accent", outline_a=0.95,
                 outline_w=1.3, shadow=("#000000", 0.14, 3.0, 1.0), glow=("@accent", 0.16, 5.0)),
    # 复古圆盘：朱砂圆徽 + 黄铜外圈 + 象牙内细环 + 珐琅光泽；悬停胶囊为米色珐琅底 + 暖棕字
    "retro": dict(shape="circle", d_k=1.00, grad=0.18, outline="#E6C98C", outline_a=0.85,
                  outline_w=1.2, inner=("#FCF4DF", 0.60, 1.0, 2.4), gloss=(0.30, 0.40, 1.7),
                  shadow=("#3A2A18", 0.32, 5.0, 2.5), glow=("#C9A46E", 0.16, 6.0),
                  hv_a=0.92, hv_fg="#2B2118", hv_outline="#5A4632", hv_outline_a=0.72,
                  hv_body=[(0.0, "#FBF2DC"), (0.5, "#F2E6CA"), (1.0, "#E6D5B0")], hv_glow=0.16),
}


def _todo_spec(theme: Optional[str]) -> dict:
    """取某主题的待办入口造型（未列出的主题用默认 + 墨影语言）。"""
    st = dict(_TODO_DEFAULT)
    extra = _TODO_STYLES.get(theme or "obsidian")
    if extra:
        st.update(extra)
    return st


def _todo_hover_radius(spec: dict, ph: float, l: float) -> float:
    """悬停胶囊圆角跟随徽章造型：圆 / 圆环用全圆角胶囊，方牌用主题小圆角，八边形 / 菱形用折中圆角。"""
    shape = spec.get("shape", "circle")
    if shape == "circle":
        return ph / 2.0
    if shape == "rect":
        return max(2.0 * l, min(ph / 2.0, float(spec.get("rad", 4.0)) * 1.5 * l))
    if shape == "octagon":
        return ph * 0.22
    return ph * 0.30


def _todo_badge(img: Image.Image, cx: float, cy: float, D: int, accent: str, l: float,
                solid: bool = True, theme: Optional[str] = None) -> None:
    """常驻小加号徽章（静止态）：按主题造型表定制形状、大小比例与材质。

    solid=True：强调色实底 + 对比色加号 + 主题描边/内线/顶光/投影（有待办时提醒）。
    solid=False：透明背景，只留一圈主题造型细描边 + 强调色加号（无待办时低调可见）。
    两态圆心 / 热区 D 不变；悬停时胶囊按同锚点原位展开。
    """
    st = _todo_spec(theme)
    n = max(10, int(round(D * float(st.get("d_k", 1.0)))))
    shape = st.get("shape", "circle")
    rad = max(1, int(round(float(st.get("rad", 4.0)) * l)))
    # r36：图案落点统一按 half-up 取整——奇数直径（如 ring n=19）时圆心到左上角的偏移
    # 不再随圆心坐标奇偶在 -9 / -10 间跳变（银行家舍入），徽章随日期移动后笔画位置恒定。
    x0, y0 = int(math.floor(cx - n / 2.0 + 0.5)), int(math.floor(cy - n / 2.0 + 0.5))
    box = (cx - n / 2.0, cy - n / 2.0, float(n), float(n))
    if shape == "circle":
        sr = n / 2.0
    elif shape == "rect":
        sr = float(rad)
    else:
        sr = n * 0.28
    mask = _todo_shape_mask(n, n, shape, rad)
    arm = n * float(st.get("arm", 0.21))
    lw = max(1.2 * l, n * float(st.get("lw", 0.105)))
    if solid:
        sh = st.get("shadow")
        if sh:
            rounded_shadow(img, box, sr, float(sh[2]) * l, (0, float(sh[3]) * l), sh[0], float(sh[1]))
        gl = st.get("glow")
        if gl:
            rounded_glow(img, (box[0] - 2 * l, box[1] - 2 * l, n + 4 * l, n + 4 * l), sr + 2 * l,
                         float(gl[2]) * l, _chip_color(gl[0], accent), float(gl[1]))
        body_a = _mul_a(float(st.get("fill_a", 0.97)), _FG_MUL)
        gk = float(st.get("grad", 0.0) or 0.0)
        if gk > 0:
            top = "#%02X%02X%02X" % mix(accent, "#FFFFFF", gk)
            bot = "#%02X%02X%02X" % mix(accent, "#000000", gk * 0.85)
            g = gradient_rgb(n, n, [(0.0, top), (0.46, accent), (1.0, bot)], "v")
            composite_at(img, mask_layer(mask, grad=g, a=body_a), x0, y0)
        else:
            composite_at(img, mask_layer(mask, accent, body_a), x0, y0)
        ow = max(1, int(round(float(st.get("outline_w", 1.0)) * l)))
        ring = _todo_ring_mask(n, n, shape, rad, ow)
        composite_at(img, mask_layer(ring, _chip_color(st.get("outline", "#FFFFFF"), accent),
                                     _mul_a(float(st.get("outline_a", 0.34)), _FG_MUL)), x0, y0)
        inner = st.get("inner")
        if inner:
            ins = max(1, int(round(float(inner[3]) * l)))
            iw = max(1, int(round(float(inner[2]) * l)))
            iw_n = max(4, n - 2 * ins)
            iring = _todo_ring_mask(iw_n, iw_n, shape, max(1, rad - ins), iw)
            composite_at(img, mask_layer(iring, _chip_color(inner[0], accent),
                                         _mul_a(float(inner[1]), _FG_MUL)),
                         x0 + ins, y0 + ins)
        if st.get("seam"):
            sy = int(round(n / 2.0))
            band = mask.crop((0, max(0, sy - 1), n, min(n, sy + 1)))
            line = Image.new("L", (n, n), 0)
            line.paste(band, (0, max(0, sy - 1)))
            composite_at(img, mask_layer(line, "#000000", _mul_a(0.30, _FG_MUL)), x0, y0)
        gp = st.get("gloss")
        if gp:
            ga, gh, gw = gp if isinstance(gp, (tuple, list)) else (0.30, 0.40, 1.9)
            _todo_gloss(img, mask, x0, y0, n, n, float(ga), float(gh), float(gw))
        _todo_plus(img, cx, cy, arm, contrast_fg(accent), 1.0, lw)
        return
    # 无待办：透明底 + 主题造型细描边 + 强调色加号（带深色轻落影）
    rounded_glow(img, (box[0] - 2 * l, box[1] - 2 * l, n + 4 * l, n + 4 * l), sr + 2 * l,
                 4.5 * l, "#000000", 0.20)
    ow = max(1, int(round(float(st.get("idle_ring_w", 1.15)) * l)))
    ring = _todo_ring_mask(n, n, shape, rad, ow)
    ic = _chip_color(st.get("idle_color", "@accent"), accent)
    composite_at(img, mask_layer(ring, ic, _mul_a(float(st.get("idle_ring_a", 0.66)), _FG_MUL)),
                 x0, y0)
    _todo_plus(img, cx + 0.8 * l, cy + 1.1 * l, arm, "#000000", 0.30, lw)
    _todo_plus(img, cx, cy, arm, ic, 0.96, lw)


# ===========================================================================
# 待办入口“落位风格”表（r25 定型，r26 圆皮并入日期行）
# ---------------------------------------------------------------------------
# 徽章不再统一悬在画布右下角（旧版骑在卡片圆角 / 羽化边外侧，看着像“贴在外面”）；改为每个
# 主题按自身构图指定落位：
#   inside  收进卡片：放在卡片右下角圆角内侧（描边、内框、进度条、读数都让开），成为界面的一部分；
#   auto    无背板留白：保持画布右下留白处的独立小徽章（minimal，与强调短线右端对齐）；
#   date    与日期同行：徽章放在日期行最右端、与日期同高（neon / editorial / dawn / dot / lcd）；
#   flip    翻页：_flip_draw_frame 内置日期右侧锚点（r36 起居中时日期墨迹本身对齐画布中线，徽章为后缀）；
#   watch   圆形皮肤（classic / ring / retro）：_watch_date_row 把「日期墨迹 + 间距 + 徽章」整体
#           按 date_align 排版，徽章紧贴日期墨迹右侧、垂直居中（关闭日期时回落画布右下默认位）。
# 两态（r25）：徽章图形恒为加号，无待办时透明底 + accent 细描边圆环，有待办（或开启
# todo_entry_solid_always）时 accent 实底圆；两态位置 / 尺寸一致，悬停胶囊原地展开。
# 所有落位最终都夹在画布内、避开右边距 10l / 下边距 8l，绝不压日期墨迹与定时胶囊带。
# ===========================================================================
_TODO_LAYOUT = {
    # 卡片类（inside）：圆心 = 卡片右下角圆角内侧，右缘距卡右 16~18、下缘距卡底 15~18
    "obsidian": ("inside", 1441, 428),
    "glass": ("inside", 742, 306),
    "cream": ("inside", 742, 266),
    "terminal": ("inside", 806, 280),
    "gold": ("inside", 776, 276),
    "frosted": ("inside", 782, 324),
    "aurora": ("inside", 782, 324),
    "cyber": ("inside", 782, 324),
    "ink": ("inside", 782, 324),
    "monitor": ("inside", 782, 324),
    "standby": ("inside", 780, 318),
    # 日期行同高（date）：徽章紧贴日期文字右侧、与日期垂直居中（与翻页同一套锚点规则）
    "editorial": ("date", 0, 0),   # 底部“日期 … 第 N 天”之间留白，徽章跟在日期后面
    "dawn": ("date", 0, 0),
    "neon": ("date", 0, 0),       # 四角 L 角标 + 60 格秒谱把右下占满，改到日期行右端
    "dot": ("date", 0, 0),        # 60 点进度 + 读数占满底部，改到日期行右端
    "lcd": ("date", 0, 0),        # 电量格 + 百分比在右下，改到日期行右端
    # 无背板留白：保持右下留白处的独立小徽章（与强调短线右端对齐）
    "minimal": ("auto", 0, 0),
    # 翻页：_flip_draw_frame 内置日期右侧锚点（r36 起居中时日期墨迹本身对齐画布中线，徽章为后缀）
    "flip": ("flip", 0, 0),
    # 圆形皮肤：r36 起日期墨迹本身居中于表盘中线，徽章挂在日期墨迹右侧（anchor）
    "classic": ("watch", 0, 0),
    "ring": ("watch", 0, 0),
    "retro": ("watch", 0, 0),
}


def _todo_show_entry(c: dict) -> bool:
    """当前配置是否绘制待办入口（专注大屏 hide_todo_entry / 完全固定 fixed_mode 不画）。"""
    return not (c.get("hide_todo_entry") or c.get("fixed_mode"))


def _todo_can_date(c: dict, show_date: bool) -> bool:
    """待办入口是否跟随日期行排版（需显示日期 + 入口可见）。"""
    return bool(show_date) and _todo_show_entry(c)


def _todo_dims(s: float) -> tuple[float, int]:
    """待办徽章尺寸：返回 (l, D)，D = 22l（≥16），l 有 0.85 下限。"""
    l = max(0.85, float(s))
    return l, max(16, int(round(22.0 * l)))


def _tracked_ink_w(f, text: str, tracking: float) -> float:
    """字距排版文本的墨迹宽度（末字右缘 - 起点；去掉末字右侧 advance 留白）。"""
    dw = tracked_width(f, text, tracking)
    try:
        _, _, rr, _ = f.getbbox(text[-1])
        ink_r = float(rr)
    except Exception:
        ink_r = f.getlength(text[-1])
    try:
        adv_last = float(f.getlength(text[-1]))
    except Exception:
        adv_last = ink_r
    return dw - adv_last + ink_r


def _set_todo_anchor(x: float, cy: float, s: float, W: int) -> None:
    """把本帧待办徽章锚到 (徽章左缘 x, 垂直中心 cy)（图像像素），夹在画布内留 10l 右边距。"""
    global _TODO_ANCHOR
    l, D = _todo_dims(s)
    edge = max(4.0 * l, float(W) - 10.0 * l - D)
    _TODO_ANCHOR = (max(0.0, min(float(x), edge)), float(cy))


def _set_todo_anchor_center(cx: float, cy: float, s: float, W: int) -> None:
    """按“徽章圆心 (cx, cy)”设定锚点（inside 落位用）。"""
    l, D = _todo_dims(s)
    _set_todo_anchor(float(cx) - D / 2.0, cy, s, W)


def _todo_date_anchor(dx: float, ink_w: float, cy: float, c: dict, s: float, W: int,
                      pad_vis: float = 0.0) -> None:
    """日期行右侧锚点：徽章左缘 = 日期墨迹右缘 + 底衬留白（开启时按主题 pad_x）+ pad_vis + 间距 8l。"""
    if not _todo_show_entry(c):
        return
    l, _D = _todo_dims(s)
    _set_todo_anchor(dx + ink_w + _date_pill_pad_x(c, s) + pad_vis + 8.0 * l, cy, s, W)


def _todo_date_reserve(c: dict, s: float, pad_vis: float = 0.0) -> tuple[bool, float]:
    """日期行排版前为右侧徽章预留的宽度：返回 (show_entry, 预留像素)；无入口时为 (False, 0)。

    r27：开启日期底衬时自动加上底衬外扩的横向留白（_date_pill_pad_x），徽章贴胶囊外缘而非压住底衬。
    """
    if not _todo_show_entry(c):
        return False, 0.0
    l, D = _todo_dims(s)
    return True, _date_pill_pad_x(c, s) + pad_vis + 8.0 * l + D


def _todo_place_inside(c: dict, s: float, W: int, cx_d: float, cy_d: float) -> None:
    """卡片类主题：徽章收进卡片右下角圆角内侧（设计坐标 × s）。"""
    if not _todo_show_entry(c):
        return
    _set_todo_anchor_center(cx_d * s, cy_d * s, s, W)


def _todo_place_right(c: dict, s: float, W: int, right_x: float, cy: float) -> None:
    """把徽章放在日期行最右端（右缘对齐 right_x，图像像素），与日期行同高。"""
    if not _todo_show_entry(c):
        return
    l, D = _todo_dims(s)
    _set_todo_anchor(float(right_x) - D, float(cy), s, W)
    """把徽章放在日期行最右端（右缘对齐 right_x，图像像素），与日期行同高。"""
    if not _todo_show_entry(c):
        return
    l, D = _todo_dims(s)
    _set_todo_anchor(float(right_x) - D, float(cy), s, W)


def _todo_geometry(count: int, l: float, W: int, H: int, anchor: Optional[tuple] = None,
                   expand: Optional[str] = None) -> dict:
    """待办入口几何：常驻小加号徽章 + 悬停展开胶囊（均为图像像素坐标）。

    静止态：右下角一枚小圆徽章（直径 D = 22l，距右边/下边各 10l，避开窗口最外 6l 的
    羽化带与卡片右下圆角，亮暗主题都清晰可见），即热区为徽章外框（D×D 正方形）。
    anchor=(x, cy) 时改用指定锚点（图像坐标：徽章左缘 x、垂直中心 cy；徽章整体画在锚点
    右侧），翻页主题据此把徽章紧贴日期文字右侧并夹在画布内；expand 为 "right"（胶囊向右
    展开、标签在加号右侧）或 "left"（向左展开、仍以徽章左缘为锚）；None 时自动选择：
    右侧放得下就向右（不盖住日期），否则向左。
    悬停态：以徽章为锚点展开一条与徽章等高（ph = D）的胶囊「待办 · N ＋」：
    向左时胶囊右端与徽章右缘对齐（px + pw = bx + D），向右时左端与徽章左缘对齐
    （px = bx），加号仍画在徽章圆心——静止 → 悬停只有胶囊“长出来”，按钮锚点零位移。
    徽章外框完整落在悬停胶囊外框内。
    """
    f = font("cnb", max(9, int(12.5 * l + 0.5)))
    label = "待办" if count <= 0 else f"待办 · {min(count, 99)}{'+' if count > 99 else ''}"
    tw = f.getlength(label)
    D = max(16, int(round(22 * l)))
    mr, mb = int(round(10 * l)), int(round(10 * l))
    gap_t, pad_l = 5.0 * l, 10.0 * l
    ph = D
    pw = int(round(D + gap_t + tw + pad_l))
    if anchor is not None:
        # 指定锚点（日期右侧对齐）：徽章左缘贴 anchor[0]、垂直中心贴 anchor[1]；夹在画布内留出 4l 羽化边
        edge = max(4.0 * l, W - 4.0 * l)
        bx = int(round(float(anchor[0])))
        bx = max(0, min(int(round(edge)) - D, bx))
        by = int(round(float(anchor[1]) - D / 2.0))
        by = max(0, min(H - D, by))
        if expand in ("left", "right"):
            side = expand
        else:
            # 右侧放得下就向右展开（日期右侧的留白比压住日期更好），否则向左；
            # 两边都不够时选余地更大的一侧（至少保证胶囊留在画布内）。
            r_room = (W - 3.0 * l) - bx
            l_room = (bx + D) - 3.0 * l
            if r_room >= pw:
                side = "right"
            elif l_room >= pw:
                side = "left"
            else:
                side = "right" if r_room >= l_room else "left"
    else:
        bx = mr if _TODO_AT_LEFT else W - mr - D
        bx = max(0, bx)
        by = max(0, H - mb - D)
        side = "right" if _TODO_AT_LEFT else "left"
    # 悬停胶囊：与徽章对齐的那一端不动，向另一侧展开
    px = bx if side == "right" else bx + D - pw
    px = max(0, px)
    py = by
    cx, cy = bx + D / 2.0, by + D / 2.0
    # 静止感应区：就是常驻徽章的正方形外框，完整落在悬停胶囊外框内
    hs = D
    return {"label": label, "f": f, "tw": tw, "pad_l": pad_l, "gap_t": gap_t,
            "D": D, "mr": mr, "mb": mb, "pw": pw, "ph": ph, "px": px, "py": py,
            "bx": bx, "by": by, "cx": cx, "cy": cy, "hs": hs, "hx": bx, "hy": by, "side": side}


@lru_cache(maxsize=64)
def _edge_fade_mask(w: int, h: int, d: int) -> Image.Image:
    """窗口四边的 alpha 衰减遮罩：距边 0 → 0，距边 ≥ d → 255，中间 smoothstep 过渡。

    卡片投影 / 辉光按高斯模糊扩散，远超画布到卡片之间的留边，在窗口边界处被硬切成一条
    半透明暗带（亮色壁纸上尤其明显的一圈“黑边”）。用它把最外 d 像素平滑淡出到全透明，
    投影自然收尾而不是被窗口裁断。仅影响贴边的背影，不触碰离边 ≥ d 的内容。
    """
    d = max(1, min(int(d), min(w, h) // 4))
    lut = []
    for i in range(d + 2):
        t = min(1.0, i / float(d))
        lut.append(int(round(255.0 * (t * t * (3.0 - 2.0 * t)))))
    hx = [lut[min(x, w - 1 - x, d)] for x in range(w)]
    rows = []
    for y in range(h):
        dy = min(y, h - 1 - y)
        if dy >= d:
            rows.append(bytes(hx))
        else:
            lim = lut[dy]
            rows.append(bytes(v if v < lim else lim for v in hx))
    return Image.frombytes("L", (w, h), b"".join(rows))


def _soften_window_edges(img: Image.Image, s: float) -> None:
    """把画布四边最外 ~6px（随比例缩放）的 alpha 平滑淡出到 0，消除投影被窗口裁断的硬边。"""
    try:
        w, h = img.size
        if w < 16 or h < 16:
            return
        d = int(round(6.0 * max(0.5, float(s or 1.0))))
        d = max(3, d)
        if d > min(w, h) // 4:
            d = min(w, h) // 4
        m = _edge_fade_mask(w, h, d)
        a = ImageChops.multiply(img.getchannel("A"), m)
        img.putalpha(a)
    except Exception:
        logging.debug("窗口边缘羽化失败", exc_info=True)


def overlay_hidden_entry(img: Image.Image, cfg: dict, meta: dict, count: int, hover: bool,
                         ui_scale: float) -> tuple[int, int, int, int]:
    """待办入口：常驻一枚小圆加号徽章，鼠标移上去原地展开为「＋ 待办 · N」胶囊。

    r25 起徽章两态：
      · 有待办（count > 0）或开启「始终实色」时：accent 实底圆 + 对比色加号（醒目提醒有待办）；
      · 无待办（count == 0）：背景透明，只留一圈 accent 细描边圆环 + 加号（不再抢眼但入口始终可见）。
    图形恒为加号，两态圆心 / 尺寸一致；悬停时以徽章为锚点展开同高胶囊，加号留在原处不动。
    两段式热区：未悬停是徽章自身的正方形（面积远小于胶囊）；悬停后扩大到整枚胶囊，保证稳定点击。
    hide_todo_entry（专注大屏）/ fixed_mode（完全固定）等纯展示场景不画入口、不登记避让槽位。
    _TODO_SLOT 始终登记悬停胶囊外框，定时胶囊带据此避让，鼠标进出入口时不会重排。
    """
    global _TODO_SLOT, _TODO_ANCHOR
    if cfg.get("hide_todo_entry") or cfg.get("fixed_mode"):
        # 专注大屏 / 完全固定（整窗不响应鼠标）等纯展示场景：不画待办入口、不登记避让槽位
        _TODO_SLOT = None
        _TODO_ANCHOR = None
        return (0, 0, 0, 0)
    W, H = img.size
    l = max(0.85, ui_scale)
    accent = cfg.get("accent_color") or meta["accent"]
    anchor = _TODO_ANCHOR
    _TODO_ANCHOR = None
    g = _todo_geometry(count, l, W, H, anchor=anchor)
    px, py, pw, ph = g["px"], g["py"], g["pw"], g["ph"]
    bx, by, D = g["bx"], g["by"], g["D"]
    cx, cy = g["cx"], g["cy"]
    # 悬停胶囊的完整外框：定时胶囊带始终按它避让，鼠标进出入口时胶囊不会跟着重排
    _TODO_SLOT = (float(px), float(py), float(pw), float(ph))
    theme_id = cfg.get("theme")
    spec = _todo_spec(theme_id)
    # 图案直径与加号尺寸按主题造型比例（热区 D 不变）；静止 / 悬停两态使用同一组参数，保证原位展开零位移
    n_b = max(10, int(round(D * float(spec.get("d_k", 1.0)))))
    arm_b = n_b * float(spec.get("arm", 0.21))
    lw_b = max(1.2 * l, n_b * float(spec.get("lw", 0.105)))
    if not hover:
        # 静止态：有待办 → 主题实底造型（提醒有待办任务）；无待办 → 透明底 + 细描边（仅留加号提示）
        solid = bool(count > 0 or cfg.get("todo_entry_solid_always"))
        _todo_badge(img, cx, cy, D, accent, l, solid=solid, theme=theme_id)
        return (max(0, bx), max(0, by), D, D)
    hv_r = _todo_hover_radius(spec, ph, l)
    body = spec.get("hv_body")
    fg = spec.get("hv_fg") or contrast_fg(accent)
    if body:
        body_col = None
        body_stops = [(float(pp), _chip_color(cc, accent)) for pp, cc in body]
    else:
        body_col = accent
        body_stops = None
    rounded_glow(img, (px - 2 * l, py - 2 * l, pw + 4 * l, ph + 4 * l), hv_r + 2 * l,
                 6 * l, accent, float(spec.get("hv_glow", 0.22)))
    rounded_shadow(img, (px, py, pw, ph), hv_r, 5 * l, (0, 2 * l), "#000000", 0.32)
    # 胶囊底：主题强调色实底（复古等浅色材质用珐琅渐变）+ 主题描边 + 顶部高光带（玻璃语感）
    out_c = _chip_color(spec.get("hv_outline", "#FFFFFF"), accent)
    paste_rounded(img, (px, py, pw, ph), hv_r,
                  grad=(gradient_rgb(max(2, int(round(pw))), max(2, int(round(ph))), body_stops, "v")
                        if body_stops else None),
                  color=None if body_stops else body_col,
                  a=float(spec.get("hv_a", 0.94)),
                  outline=out_c, outline_a=float(spec.get("hv_outline_a", 0.40)),
                  outline_w=max(1, int(round(1.0 * l))))
    # 顶部高光，强化“可点击”的玻璃质感（更细更淡，不与小胶囊抢比例）
    _fade_line(img, px + D * 0.30, py + 2.2 * l, pw - D * 0.60, max(1, int(round(1.0 * l))),
               "#FFFFFF", 0.0, 0.30 if body_stops else 0.42)
    # 加号固定在徽章圆心（胶囊的圆端中心），文字在其内侧展开
    _todo_plus(img, cx, cy, arm_b, fg, 1.0, lw_b)
    if g.get("side") == "right":
        tx, halign = bx + D + g["gap_t"], "left"
    else:
        tx, halign = bx - g["gap_t"], "right"
    render_text(img, g["label"], g["f"], tx, cy, color=fg, halign=halign, valign="middle")
    # 悬停后热区覆盖胶囊完整区域，保证可点击
    return (max(0, px), max(0, py), pw, ph)


def _finish(img, hotspot, meta, s) -> RenderResult:
    return RenderResult(img=img, hotspot=hotspot, anchor=meta["anchor"], width=img.width, height=img.height, scale=s)


# ===========================================================================
# 1. 墨影 OBSIDIAN —— 三联巨幕，呼应原桌面
# ===========================================================================
def _theme_obsidian(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    n = 3 if show_sec else 2
    gap, pad, pad_top = 27.0, 24.0, 22.0
    tile_h = 430.0
    tile_w = 462.0 if n == 3 else 540.0
    total_w = n * tile_w + (n - 1) * gap
    ds = date_scale(c)
    date_block = (24 + 30 * ds + 22) if show_date else 20.0
    DW, DH = total_w + 2 * pad, pad_top + tile_h + date_block
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    text_hex = c["text_color"] or "#ECECEF"
    accent = c["accent_color"] or meta["accent"]
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "semi"
    pairs = [parts["hh"], parts["mm"]] + ([parts["ss"]] if show_sec else [])
    x0 = (W - total_w * s) / 2.0
    y0 = pad_top * s
    tw, th, rad = tile_w * s, tile_h * s, 26 * s

    for i, txt in enumerate(pairs):
        tx = x0 + i * (tile_w + gap) * s
        box = (tx, y0, tw, th)
        if card_on:
            # 双层投影：贴近卡片的一层收紧勾边、下方一层大范围扩散，卡片从壁纸上“浮”起来
            rounded_shadow(img, box, rad, 10 * s, (0, 5 * s), "#000000", 0.24)
            rounded_shadow(img, box, rad, 26 * s, (0, 14 * s), "#000000", 0.34)
            # 烟色玻璃牌：底色降到 0.88（可调 bg_alpha 继续变透），保留深色渐变保证数字对比度
            g = gradient_rgb(int(tw), int(th), [(0.0, "#31353F"), (0.42, "#1D2027"), (1.0, "#121419")], "v")
            _raw_paste_rounded(img, box, rad, grad=g, a=_mul_a(0.84, _BG_MUL), outline="#FFFFFF",
                               outline_a=_mul_a(0.10, _BG_MUL),
                               outline_w=max(1, int(round(1.3 * s))), outline_grad=None)
            # 顶部倒角高光 + 底部内阴影：玻璃质感
            _card_top_gloss(img, box, rad, "#FFFFFF", 0.14, 0.30, 1.9)
            _card_top_gloss(img, box, rad, "#000000", 0.24, 0.28, 1.6, from_bottom=True)
            _card_top_gloss(img, box, rad, "#FFFFFF", 0.16, 0.09, 2.4)
        cx, cy = tx + tw / 2, y0 + th / 2 - 2 * s
        f, _ = fit_digits_font(key, "HH", 372 * s, max_w=tw - 58 * s, max_h=th * 0.75)
        # 卡片内数字：先画一层极淡的暗色内投影（数字像“刻”在面板里），再叠亮色/渐变数字
        if c["text_color"]:
            render_text(img, txt, f, cx, cy, color=text_hex, halign="center", valign="middle", ref="0123456789",
                        shadow=(None if card_on else ("#000000", 0.55, 10 * s, (0, 5 * s))))
        else:
            if card_on:
                render_text(img, txt, f, cx, cy, color="#000000", alpha=0.30, halign="center", valign="middle",
                            ref="0123456789")
            stops = [(0.0, "#FFFFFF"), (0.46, "#F2F3F6"), (0.54, "#E4E6EB"), (0.62, "#D3D6DE"), (1.0, "#C2C6CF")]
            render_text(img, txt, f, cx, cy - 1.2 * s, stops=stops, grad_dir="v", halign="center", valign="middle",
                        ref="0123456789",
                        shadow=(None if card_on else ("#000000", 0.55, 10 * s, (0, 5 * s))))
        if parts["meridiem"] and i == n - 1:
            draw_tracked(img, parts["meridiem"], font("bold", int(round(14 * s))), tx + tw - 26 * s, y0 + 28 * s,
                         color=accent, alpha=0.95, tracking=2.2 * s, halign="right", valign="middle")

    _zone_time(x0, y0, total_w * s, th)
    if show_date:
        dkey = date_font_key(c, "cnl", date_s)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.76)
        band = 30 * ds
        dy = y0 + th + 24 * s + band * s / 2
        df, dsz, dtr = _fit_date_font(dkey, date_s, 21 * s * ds, max_w=total_w * s * 0.82, tracking_ratio=0.075)
        dw = tracked_width(df, date_s, dtr)
        area_x0, area_x1 = x0, x0 + total_w * s
        dx = _date_x(c.get("date_align"), "center", area_x0, area_x1, dw)
        _date_pill(img, c, dx, dy, dw, df, s)
        _note_date(c, dx, dy, dw, df, s)
        draw_tracked(img, date_s, df, dx, dy, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")
        # 仅当日期居中时绘制两侧装饰线与圆点，避免左/右对齐时装饰错位
        if abs((dx + dw / 2) - (area_x0 + area_x1) / 2) < 0.75 * s:
            line_y = dy
            line_len = 44 * s
            gapx = 20 * s
            lx2 = dx - gapx
            lx1 = lx2 - line_len
            if lx1 > area_x0 - 1:
                _line(img, lx1, line_y, lx2, line_y, text_hex, 0.30, max(1, int(round(1 * s))))
                r1, r2 = area_x1 - (lx1 - area_x0), area_x1 - (lx2 - area_x0)
                _line(img, r2, line_y, r1, line_y, text_hex, 0.30, max(1, int(round(1 * s))))
                dot = max(2.0, 2.3 * s)
                paste_rounded(img, (lx1 - dot - 5 * s, line_y - dot, dot * 2, dot * 2), dot * 2, accent, a=0.9)
                paste_rounded(img, (r1 + 5 * s, line_y - dot, dot * 2, dot * 2), dot * 2, accent, a=0.9)

    _todo_place_inside(c, s, W, 1441, 428)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 2. 留白 MINIMAL —— 超大细体，透明无背板
# ===========================================================================
def _theme_minimal(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    main_key = OVERRIDE_FONTS.get(c["font"]) or "light"
    ds = date_scale(c)
    dkey_min = date_font_key(c, "cnl", date_s)
    pad_l, pad_r, pad_top, pad_bottom = 34.0, 34.0, 26.0, 24.0

    # 以逻辑单位 1 预排版，得到设计尺寸
    f_u, _ = fit_digits_font(main_key, "HH:MM", 196)
    t_w = f_u.getlength(digits_sample(main_key, "HH:MM", 196))
    _, tt, _, tb = f_u.getbbox("0123456789")
    t_h = float(tb - tt)
    sec_col = show_sec or bool(parts["meridiem"])
    col_w = 0.0
    col_gap = 14.0
    if sec_col:
        if show_sec:
            fs = font(main_key, 56)
            col_w = max(col_w, fs.getlength("88"))
            lf = font("cnb", 12)
            lab = parts["meridiem"] or "秒"
            col_w = max(col_w, tracked_width(lf, lab, 2.0))
        else:
            fm = font(main_key, 48)
            col_w = max(col_w, fm.getlength(parts["meridiem"]))
        if not show_sec:
            col_w = max(col_w, 8.0)
    block_w = t_w + ((col_gap + col_w) if sec_col else 0.0)
    date_h = 0.0
    d_w = 0.0
    if show_date:
        df_u, dsz_u, dtr_u = fit_tracked_font(dkey_min, date_s, 22 * ds, 960, 0.09)
        d_w = tracked_width(df_u, date_s, dtr_u)
        ref_u = "2026年12月15日 星期二" if _is_cjk_key(dkey_min) else "2026.12.15 TUE"
        _, dt, _, db = df_u.getbbox(ref_u)
        date_h = float(db - dt)
    content_w = max(block_w, d_w if show_date else 0.0)
    # 有待办入口时：徽章紧贴日期墨迹右侧、与日期同一水平行（底衬胶囊左右各宽 12s，间距算上它），
    # 日期 + 徽章作为一个整体参与对齐（默认右对齐 = 日期右缘让出徽章宽度，整体仍贴右）；
    # 画布宽只在“日期+徽章”超出主时间块时按需右扩。
    todo_show = _todo_can_date(c, show_date)
    todo_gap_pad = 6.0
    todo_res_d = _todo_date_reserve(c, 1.0, todo_gap_pad)[1] if todo_show else 0.0
    if todo_show:
        content_w = max(content_w, d_w + todo_res_d)
    DW = pad_l + content_w + pad_r
    date_gap, line_gap, line_h = 20.0, 17.0, 3.0
    if show_date:
        DH = pad_top + t_h + date_gap + date_h + line_gap + line_h + pad_bottom
    else:
        DH = pad_top + t_h + line_gap + line_h + pad_bottom
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    text_hex = c["text_color"] or "#F4F3EF"
    accent = c["accent_color"] or meta["accent"]
    x_right = W - pad_r * s
    top = pad_top * s
    block_right = x_right - ((col_gap + col_w) * s if sec_col else 0.0)
    f_main, _ = fit_digits_font(main_key, "HH:MM", 196 * s)
    mn_stops = None if c["text_color"] else _text_stops(text_hex, hi=0.12, lo=0.10)
    render_text(img, parts["hm"], f_main, block_right, top, color=text_hex, stops=mn_stops, grad_dir="v",
                halign="right", valign="top",
                ref="0123456789", shadow=("#000000", 0.42, 9 * s, (0, 4 * s)))

    if sec_col:
        if show_sec:
            fs, _ = fit_digits_font(main_key, "HH", 56 * s)
            render_text(img, parts["ss"], fs, x_right, top + 9 * s, color=accent, halign="right", valign="top",
                        ref="0123456789", shadow=("#000000", 0.36, 6 * s, (0, 3 * s)))
            lab = parts["meridiem"] or "秒"
            lf = font("cnb", int(round(12 * s)))
            draw_tracked(img, lab, lf, x_right, top + 9 * s + 54 * s + 14 * s, color=text_hex, alpha=0.55,
                         tracking=2 * s, halign="right", valign="middle")
        else:
            fm, _ = fit_font(main_key, parts["meridiem"], 48 * s)
            render_text(img, parts["meridiem"], fm, x_right, top + 8 * s, color=accent, halign="right", valign="top",
                        ref="0123456789", shadow=("#000000", 0.30, 4 * s, (0, 2 * s)))

    _zone_time(block_right - t_w * s, top, block_w * s, t_h * s)
    content_x0 = x_right - content_w * s
    todo_res_s = _todo_date_reserve(c, s, todo_gap_pad)[1] if todo_show else 0.0
    date_right = x_right - todo_res_s
    todo_cy = None
    if show_date:
        dcy = top + t_h * s + date_gap * s + date_h * s / 2
        df, dsz, dtr = fit_tracked_font(dkey_min, date_s, 22 * s * ds, max_w=max(40.0, date_right - content_x0),
                                        tracking_ratio=0.09)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "right", content_x0, date_right, dw)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.80)
        _date_pill(img, c, dx, dcy, dw, df, s)
        _note_date(c, dx, dcy, dw, df, s)
        # 日期在暖色阴影上更清晰
        draw_tracked(img, date_s, df, dx + 1.5 * s, dcy + 2.5 * s, color="#000000", alpha=0.28 * dalpha, tracking=dtr,
                     halign="left", valign="middle")
        draw_tracked(img, date_s, df, dx, dcy, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")
        if todo_show:
            _todo_date_anchor(dx, _tracked_ink_w(df, date_s, dtr), dcy, c, s, W, todo_gap_pad * s)
        todo_cy = dcy
        line_top = top + (t_h + date_gap + date_h + line_gap) * s
    else:
        line_top = top + (t_h + line_gap) * s
    lw = 46 * s
    # 强调短线跟随日期一起对齐（默认居右，与原设计一致）；有待办入口时右缘与日期右缘对齐
    line_x = _date_x(c.get("date_align"), "right", content_x0, date_right, lw) if show_date else (x_right - lw)
    # 强调短线：细线带渐隐尾迹，与日期右对齐、收束画面
    _fade_line(img, line_x, line_top + line_h * s / 2 - max(1.0, line_h * s / 2), lw, max(1, int(round(line_h * s))),
               accent, 0.95, 0.35)
    paste_rounded(img, (line_x, line_top, line_h * s * 1.6, line_h * s), line_h * s / 2, accent, a=0.95)

    # 无日期（或入口被隐藏 / 固定模式）且仍有日期行时，不再画徽章；完全无日期则留在右下留白
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 3. 凝光 GLASS —— 毛玻璃卡片 + 流光进度
# ===========================================================================
def _theme_glass(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 784.0, 340.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    text_hex = c["text_color"] or "#F3F5FF"
    accent = c["accent_color"] or meta["accent"]
    accent2 = "#FF8FD8" if not c["accent_color"] else accent
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "bold"
    box = (14 * s, 10 * s, 756 * s, 320 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 30 * s

    if card_on:
        rounded_shadow(img, box, rad, 28 * s, (0, 14 * s), "#000000", 0.40)
        rounded_glow(img, (bx + 4 * s, by + 6 * s, bw - 8 * s, bh - 10 * s), rad, 16 * s, accent, 0.26)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#242C44"), (0.45, "#151A2A"), (1.0, "#0C0F1A")], "d")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        # 右上角光晕 + 左侧强调辉光
        glow = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        soft_glow(glow, (bw * 0.86, bh * 0.08), (bw * 0.72, bh * 0.95), accent, 0.36, 1.9)
        soft_glow(glow, (bw * 0.10, bh * 1.02), (bw * 0.55, bh * 0.7), "#5E7BFF", 0.22, 2.0)
        clip_layer(card, glow, (0, 0, bw, bh), int(rad))
        # 顶部高光细线
        hl = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        hl_mask = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(hl_mask).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255, width=max(2, int(2 * s)))
        hl.alpha_composite(mask_layer(hl_mask, "#FFFFFF", 0.16))
        card.alpha_composite(hl)
        _card_gloss(card, int(rad), top_a=0.20, top_h=0.34, bottom_shade=0.28, bottom_h=0.34)
        _inner_stroke(card, int(rad), s, "#FFFFFF", 0.20, 1.3, 2.0)
        # 渐变描边（强调色 → 透明白）
        og = gradient_rgb(bw, bh, [(0.0, accent), (0.45, "#8FA8FF"), (1.0, "#FFFFFF")], "d")
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255, width=max(2, int(2 * s)))
        ol = og.convert("RGBA")
        ol.putalpha(om.point(lambda v: int(v * 0.50)))
        card.alpha_composite(ol)
        _card_composite(img, card, bx, by)
    else:
        soft_glow(img, (W * 0.5, H * 0.55), (W * 0.95, H * 0.95), accent, 0.22, 1.8)

    # 顶栏
    left = 46 * s
    top = 38 * s
    if card_on:
        px, py = bx + left, by + top
        right_x = bx + bw - 46 * s
    else:
        px, py = 46 * s, 38 * s
        right_x = W - 46 * s
    dot = 3.6 * s
    paste_rounded(img, (px, py - dot, dot * 2, dot * 2), dot * 2, accent, a=0.98)
    wd_en = WEEKDAY_FULL_EN[now.weekday()]
    wd_cn = "星期" + "一二三四五六日"[now.weekday()]
    label_parts = []
    if parts["meridiem"]:
        label_parts.append((f"{parts['meridiem']}  ·  ", "bold", 13.5 * s, accent, 0.95))
    label_parts += [(f"{wd_en}  /  ", "bold", 13.5 * s, text_hex, 0.88), (wd_cn, "cnb", 15.0 * s, text_hex, 0.88)]
    _draw_seq_tracked(img, label_parts, px + 16 * s, py, tracking=2.6 * s, halign="left")
    draw_tracked(img, f"DAY {day_of_year(now.date()):03d}", font("monob", int(round(12.5 * s))), right_x, py,
                 color=text_hex, alpha=0.42, tracking=1.6 * s, halign="right", valign="middle")

    # 大时间
    t_top = py + 34 * s
    t_x = px - 3 * s
    max_time_w = (right_x - t_x) - 128 * s
    f_main, _ = fit_digits_font(key, "HH:MM", 154 * s, max_w=max_time_w, max_h=146 * s)
    adv = f_main.getlength(digits_sample(key, "HH:MM", 154 * s))
    g_stops = None if c["text_color"] else _text_stops(text_hex, hi=0.22, lo=0.26)
    t_ink = render_text(img, parts["hm"], f_main, t_x, t_top, color=text_hex, stops=g_stops, grad_dir="v",
                        halign="left", valign="top",
                        ref="0123456789", glow=(accent, 0.16, 16 * s), shadow=("#000000", 0.35, 8 * s, (0, 5 * s)))
    t_bottom = t_ink[3]
    t_right = t_ink[2]

    if show_sec:
        chip_w, chip_h = 76 * s, 58 * s
        chip_x = min(t_right + 22 * s, right_x - chip_w)
        chip_y = t_bottom - chip_h - 4 * s
        paste_rounded(img, (chip_x, chip_y, chip_w, chip_h), 18 * s, accent, a=0.16,
                      outline=accent, outline_a=0.45, outline_w=max(1, int(1.4 * s)))
        fsec, _ = fit_digits_font(key, "HH", 38 * s, max_w=chip_w - 14 * s, max_h=34 * s)
        # 秒 chip：内高光 + 细描边，玻璃小窗质感
        _card_top_gloss(img, (chip_x + 1, chip_y + 1, chip_w - 2, chip_h - 2), 18 * s, "#FFFFFF", 0.16, 0.42, 1.8)
        render_text(img, parts["ss"], fsec, chip_x + chip_w / 2, chip_y + chip_h / 2, color=accent,
                    halign="center", valign="middle", ref="0123456789")
        draw_tracked(img, "SEC", font("bold", int(round(10 * s))), chip_x + chip_w / 2,
                     chip_y + chip_h + 17 * s, color=text_hex, alpha=0.42, tracking=2.6 * s,
                     halign="center", valign="middle")

    # 日期 + 进度条
    zx1, zy1 = t_right, t_bottom
    if show_sec:
        zx1, zy1 = max(zx1, chip_x + chip_w), max(zy1, chip_y + chip_h)
    _zone_time(t_x, t_top, zx1 - t_x, zy1 - t_top)
    if show_date:
        dcy = (by + 238 * s) if card_on else (t_bottom + 36 * s)
        ds = date_scale(c)
        dkey = date_font_key(c, "cn", date_s)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.86)
        df, dsz, dtr = _fit_date_font(dkey, date_s, 19 * s * ds, max_w=(right_x - px), tracking_ratio=0.03)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, right_x, dw)
        _date_pill(img, c, dx, dcy, dw, df, s)
        _note_date(c, dx, dcy, dw, df, s)
        draw_tracked(img, date_s, df, dx, dcy, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
        bar_y = dcy + 40 * s
    else:
        bar_y = t_bottom + 58 * s
    progress = (now.second / 60.0) if show_sec else day_progress(now)
    progress = max(0.0, min(1.0, progress))
    track_x, track_w, track_h = px, (right_x - px), 4.0 * s
    past_end = (bar_y + 8 * s) > H - 12 * s
    if not past_end:
        paste_rounded(img, (track_x, bar_y, track_w, track_h), track_h / 2, "#FFFFFF", a=0.12)
        fw = max(track_h, track_w * progress) if progress > 0.01 else 0
        if fw > 0:
            fg = gradient_rgb(max(2, int(fw)), max(2, int(track_h)), [(0.0, accent), (1.0, accent2)], "h")
            paste_rounded(img, (track_x, bar_y, fw, track_h), track_h / 2, grad=fg, a=1.0)
            kr = 5 * s
            rounded_shadow(img, (track_x + fw - kr, bar_y + track_h / 2 - kr, kr * 2, kr * 2), kr, 5 * s, (0, 0), accent, 0.6)
            paste_rounded(img, (track_x + fw - kr, bar_y + track_h / 2 - kr, kr * 2, kr * 2), kr, accent, a=1.0,
                          outline="#FFFFFF", outline_a=0.75, outline_w=max(1, int(1.2 * s)))

    # 待办入口：收进卡片右下圆角内侧（进度条下方留白处），不压日期/进度条
    _todo_place_inside(c, s, W, 742, 306)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 4. 霓虹 NEON —— 赛博辉光 + 64 格秒谱
# ===========================================================================
def _theme_neon(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 832.0, 344.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    accent2 = "#FF4FD8" if not c["accent_color"] else accent
    text_hex = c["text_color"] or "#E9FFFB"
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "monob"
    box = (16 * s, 12 * s, 800 * s, 314 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 18 * s

    if card_on:
        rounded_glow(img, (bx + 2 * s, by + 2 * s, bw - 4 * s, bh - 4 * s), rad, 18 * s, accent, 0.26)
        rounded_shadow(img, box, rad, 20 * s, (0, 10 * s), "#000000", 0.46)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#0C1824"), (0.55, "#070D14"), (1.0, "#04070C")], "v")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        soft_glow(card, (bw * 0.16, bh * 0.2), (bw * 0.62, bh * 0.85), accent, 0.12, 2.0)
        soft_glow(card, (bw * 0.92, bh * 0.95), (bw * 0.5, bh * 0.7), accent2, 0.10, 2.0)
        _card_gloss(card, int(rad), top_a=0.12, top_h=0.30, bottom_shade=0.26, bottom_h=0.30, tint="#CFFFF8")
        _inner_stroke(card, int(rad), s, "#FFFFFF", 0.12, 1.0, 1.6)
        # 网格线
        grid = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        for gy in range(int(22 * s), bh, max(4, int(22 * s))):
            gd.line([(0, gy), (bw, gy)], fill=rgba(accent, 0.045), width=1)
        for gx in range(int(40 * s), bw, max(8, int(48 * s))):
            gd.line([(gx, 0), (gx, bh)], fill=rgba(accent, 0.035), width=1)
        grid.putalpha(ImageChops.multiply(grid.getchannel("A"), rounded_mask(bw, bh, int(rad))))
        card.alpha_composite(grid)
        # 角标 L 形
        cd = ImageDraw.Draw(card)
        cl = 18 * s
        for ox, oy, sx_, sy_ in [(0, 0, 1, 1), (bw, 0, -1, 1), (0, bh, 1, -1), (bw, bh, -1, -1)]:
            cd.line([(ox + sx_ * 14 * s, oy + sy_ * 14 * s), (ox + sx_ * (14 * s + cl), oy + sy_ * 14 * s)],
                    fill=rgba(accent, 0.9), width=max(2, int(2 * s)))
            cd.line([(ox + sx_ * 14 * s, oy + sy_ * 14 * s), (ox + sx_ * 14 * s, oy + sy_ * (14 * s + cl))],
                    fill=rgba(accent, 0.9), width=max(2, int(2 * s)))
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255, width=max(2, int(1.6 * s)))
        ol = Image.new("RGBA", (bw, bh), rgba(accent, 0.75))
        ol.putalpha(om.point(lambda v: int(v * 0.75)))
        card.alpha_composite(ol)
        _card_composite(img, card, bx, by)
        ix0, iy0 = bx, by
    else:
        ix0, iy0 = 16 * s, 12 * s

    # 顶栏
    px = ix0 + 30 * s
    py = iy0 + 28 * s
    right_x = ix0 + (bw - 30 * s if card_on else 800 * s - 30 * s)
    for k, col in enumerate(["#FF5F8F", "#FFD166", accent]):
        cx = px + 5 * s + k * 16 * s
        paste_rounded(img, (cx - 4.5 * s, py - 4.5 * s, 9 * s, 9 * s), 4.5 * s, col, a=0.95)
    draw_tracked(img, "DESK//CLOCK", font("monob", int(round(13 * s))), px + 48 * s, py, color=accent, alpha=0.95,
                 tracking=2.6 * s, halign="left", valign="middle")
    tail = "ONLINE"
    if parts["meridiem"]:
        tail = f"{parts['meridiem']} · {tail}"
    tw_tail = draw_tracked(img, tail, font("monob", int(round(11.5 * s))), right_x - 12 * s, py, color=text_hex, alpha=0.45,
                           tracking=1.8 * s, halign="right", valign="middle")
    paste_rounded(img, (right_x - 5.5 * s, py - 3.4 * s, 6.8 * s, 6.8 * s), 3.4 * s, accent, a=0.95)

    # 主时间：时 分 用高亮，冒号用强调色，秒用强调色
    t_top = py + 34 * s
    t_x = px - 3 * s
    sec_w_reserve = 96 * s if show_sec else 0.0
    max_w = (right_x - t_x) - sec_w_reserve
    f_main, _ = fit_digits_font(key, "HH:MM", 150 * s, max_w=max_w, max_h=116 * s)
    rl, rt, rr, rb = f_main.getbbox("0123456789")
    line_w = 0.0
    # 用与数字等高的参考定位
    base_y = t_top - rt
    segs = [(parts["hh"], "#EFFFFB", True), (":", accent, True), (parts["mm"], "#EFFFFB", True)]
    cursor = float(t_x)
    for txt, col, bright in segs:
        if bright:
            ox, oy = int(round(cursor)), int(round(base_y))
            # 局部辉光 + 实色文字
            l, t_, r_, b_ = f_main.getbbox(txt)
            big = int(math.ceil(13 * s * 3 + 4))
            mw_, mh_ = max(1, r_ - l) + 2 * big, max(1, b_ - t_) + 2 * big
            mask = Image.new("L", (mw_, mh_), 0)
            ImageDraw.Draw(mask).text((big - l, big - t_), txt, font=f_main, fill=255)
            gm = mask.filter(ImageFilter.GaussianBlur(max(0.5, 11 * s)))
            composite_at(img, mask_layer(gm, accent, _mul_a(0.52, _FG_MUL)), ox + l - big, oy + t_ - big)
            ImageDraw.Draw(img).text((ox, oy), txt, font=f_main, fill=rgba(col, _mul_a(1.0, _FG_MUL)))
        else:
            ImageDraw.Draw(img).text((cursor, base_y), txt, font=f_main, fill=rgba(col, _mul_a(0.85, _FG_MUL)))
        cursor += f_main.getlength(txt)
    t_right = cursor
    t_bottom = base_y + rb

    if show_sec:
        fsec, _ = fit_digits_font(key, "HH", 60 * s, max_h=52 * s)
        sx_ = min(t_right + 16 * s, right_x - 72 * s)
        render_text(img, parts["ss"], fsec, sx_, base_y + 28 * s, color=accent, halign="left", valign="top",
                    ref="0123456789", glow=(accent, 0.5, 10 * s), shadow=None)
        draw_tracked(img, "SEC", font("monob", int(round(11 * s))), sx_ + 2 * s, base_y + 28 * s + 66 * s + 8 * s,
                     color=text_hex, alpha=0.42, tracking=2.4 * s, halign="left", valign="middle")
        _zone_time(t_x, base_y + rt, (sx_ + 72 * s) - t_x, rb - rt)
    else:
        _zone_time(t_x, base_y + rt, t_right - t_x, rb - rt)

    # 日期行（含中文时改用中文字体，避免等宽字体缺字）
    bottom_y = iy0 + (bh - 24 * s if card_on else 292 * s)
    d_top = bottom_y - 82 * s
    if show_date:
        ds = date_scale(c)
        dkey_n = date_font_key(c, "cnb" if _has_cjk(date_s) else "monob", date_s)
        dbase_n = 15.5 * s if _is_cjk_key(dkey_n) else 17.5 * s
        pfx_f = font("monob", int(round(17.5 * s)))
        pfx_w = tracked_width(pfx_f, "> ", 0.0)
        avail_w = right_x - px
        # 待办入口放到日期行最右端（与日期同高、右缘对齐 right_x）；预留徽章宽度，日期在
        # 剩余区间内按 date_align 排版，不压右侧读数/进度
        todo_show_n = _todo_show_entry(c)
        pfx_w = tracked_width(pfx_f, "> ", 0.04)
        todo_res_n = _todo_date_reserve(c, s, 2.0)[1] if todo_show_n else 0.0
        avail_right_n = right_x - todo_res_n
        df, dsz, dtr = _fit_date_font(dkey_n, date_s, dbase_n * ds,
                                      max_w=max(40.0, avail_right_n - px - pfx_w - 3 * s),
                                      tracking_ratio=0.04)
        dw = tracked_width(df, date_s, dtr)
        bx = _date_x(c.get("date_align"), "left", px, avail_right_n, pfx_w + dw)
        _date_pill(img, c, bx, d_top, pfx_w + dw, df, s)
        _note_date(c, bx, d_top, pfx_w + dw, df, s)
        draw_tracked(img, "> ", pfx_f, bx, d_top, color=accent, alpha=0.95, tracking=dtr, halign="left", valign="middle")
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.84)
        draw_tracked(img, date_s, df, bx + pfx_w, d_top, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")
        if todo_show_n:
            _todo_place_right(c, s, W, right_x, d_top)

    # 64 格秒谱
    bars_x = px
    bars_y = bottom_y - 12 * s
    n_bars = 60
    step = 7.1 * s
    bar_w = 4.2 * s
    active_n = int(round((now.second + now.microsecond / 1e6) if show_sec else day_progress(now) * 60))
    active_n = max(0, min(n_bars, active_n))
    for i in range(n_bars):
        col = accent if i < active_n else text_hex
        a = 0.92 if i < active_n else 0.16
        if i == active_n - 1:
            a = 1.0
            rounded_glow(img, (bars_x + i * step, bars_y - 5 * s, bar_w, 14 * s), 2 * s, 4 * s, accent, 0.55)
        paste_rounded(img, (bars_x + i * step, bars_y - 5 * s, bar_w, 10 * s), bar_w / 2, col, a=a)
    bars_end = bars_x + (n_bars - 1) * step + bar_w
    label = f"{now.second:02d}/60" if show_sec else f"{int(day_progress(now) * 100):02d}%"
    if bars_end + 80 * s < right_x:
        draw_tracked(img, label, font("monob", int(round(11.5 * s))), right_x, bars_y, color=text_hex, alpha=0.45,
                     tracking=1.5 * s, halign="right", valign="middle")

    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 5. 纸刊 EDITORIAL —— 衬线铅字，杂志封面感
# ===========================================================================
def _theme_editorial(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 848.0, 370.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "serif"
    ink = c["text_color"] or ("#1F1B16" if card_on else "#F2EDE3")
    paper = "#F2EDE3"
    box = (14 * s, 10 * s, 820 * s, 340 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]

    if card_on:
        rounded_shadow(img, box, 5 * s, 20 * s, (0, 10 * s), "#000000", 0.34)
        # 半透描图纸：纸面 alpha 0.90，透出一点壁纸色彩；纸张 + 轻微颗粒
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        baseg = Image.new("RGB", (bw, bh), rgb(paper))
        noise = Image.effect_noise((max(2, bw // 3), max(2, bh // 3)), 26).resize((bw, bh), Image.Resampling.BILINEAR)
        grain = Image.merge("RGB", (noise, noise, noise))
        paper_img = Image.blend(baseg, grain, 0.035)
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(5 * s)), a=0.86, grad=paper_img), (0, 0))
        # 边缘压暗
        edge = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        soft_glow(edge, (bw * 0.5, bh * 1.1), (bw * 1.3, bh * 0.7), "#6B5B45", 0.10, 2.0)
        clip_layer(card, edge, (0, 0, bw, bh), int(5 * s))
        # 纸面受光：顶部微亮 + 底部略暗，配合细内框做出印刷纸张的厚度
        _card_gloss(card, int(5 * s), top_a=0.30, top_h=0.22, bottom_shade=0.12, bottom_h=0.18, tint="#FFFDF8",
                    bottom_tint="#6B5B45")
        _inner_stroke(card, int(5 * s), s, "#6B5B45", 0.22, 1.0, 7.0)
        _card_composite(img, card, bx, by)
        ix, iy = bx, by
        ink_a = 1.0
    else:
        ix, iy = 14 * s, 10 * s
        ink_a = 0.96

    px = ix + 38 * s
    right_x = ix + bw - 38 * s
    rule_a = 0.55 if card_on else 0.5
    muted = "#6F6556" if card_on else "#D8CFC0"

    # 刊头
    mast_y = iy + 28 * s
    draw_tracked(img, "THE DAILY CLOCK", font("serifb", int(round(13 * s))), px, mast_y, color=ink, alpha=0.92,
                 tracking=3.2 * s, halign="left", valign="middle")
    roman = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"][now.month - 1]
    draw_tracked(img, f"VOL. {roman}  ·  {now.year}", font("serif", int(round(11.5 * s))), right_x, mast_y, color=ink,
                 alpha=0.62, tracking=2.2 * s, halign="right", valign="middle")
    _line(img, px, iy + 52 * s, right_x, iy + 52 * s, ink, rule_a * 0.7, max(1, int(round(1.2 * s))))
    _line(img, px, iy + 55.5 * s, right_x, iy + 55.5 * s, ink, rule_a * 0.28, max(1, int(round(0.8 * s))))

    # 主时间
    t_top = iy + 66 * s
    t_x = px - 4 * s
    col_w = 168 * s
    sec_room = 62 * s if show_sec else 0.0
    f_main, _ = fit_digits_font(key, "HH:MM", 176 * s, max_w=(right_x - col_w - t_x - sec_room), max_h=132 * s)
    ed_stops = None if c["text_color"] else _text_stops(ink, hi=0.10, lo=0.26)
    t_ink = render_text(img, parts["hm"], f_main, t_x, t_top, color=ink, stops=ed_stops, grad_dir="v",
                        alpha=ink_a, halign="left", valign="top",
                        ref="0123456789", shadow=None if card_on else ("#000000", 0.35, 8 * s, (0, 4 * s)))
    if show_sec:
        fs, _ = fit_digits_font("serifi", "HH", 42 * s, max_w=54 * s, max_h=34 * s)
        sx_ = t_ink[2] + 14 * s
        render_text(img, parts["ss"], fs, sx_, t_top + 8 * s, color=accent, halign="left", valign="top")
        _line(img, sx_ + 1 * s, t_top + 8 * s + 38 * s + 8 * s, sx_ + 36 * s, t_top + 8 * s + 38 * s + 8 * s, accent, 0.8,
              max(1, int(1.2 * s)))
        draw_tracked(img, "SEC", font("serif", int(round(9.5 * s))), sx_ + 18.5 * s, t_top + 8 * s + 38 * s + 21 * s,
                     color=ink, alpha=0.55, tracking=2.4 * s, halign="center", valign="middle")
    _zone_time(t_x, t_top, (t_ink[2] - t_x) + (sec_room if show_sec else 0.0), t_ink[3] - t_top)

    # 右栏：日期块
    rx = right_x
    d_top = iy + 64 * s
    fday, _ = fit_digits_font("serifi", "HH", 82 * s, max_w=col_w, max_h=64 * s)
    render_text(img, f"{now.day:02d}", fday, rx, d_top, color=accent, halign="right", valign="top",
                ref="0123456789", shadow=None if card_on else ("#000000", 0.3, 6 * s, (0, 3 * s)))
    draw_tracked(img, MONTH_FULL_EN[now.month - 1], font("serif", int(round(12.5 * s))), rx, d_top + 78 * s,
                 color=ink, alpha=0.85, tracking=3.2 * s, halign="right", valign="middle")
    draw_tracked(img, WEEKDAY_FULL_EN[now.weekday()], font("serifb", int(round(11 * s))), rx, d_top + 101 * s,
                 color=accent, alpha=0.95, tracking=2.8 * s, halign="right", valign="middle")
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("serifb", int(round(12 * s))), rx, d_top + 124 * s,
                     color=ink, alpha=0.55, tracking=2.6 * s, halign="right", valign="middle")

    # 底部
    _line(img, px, iy + 276 * s, right_x, iy + 276 * s, ink, rule_a * 0.75, max(1, int(round(1.2 * s))))
    b_mid = iy + 299 * s
    day_label = f"第 {day_of_year(now.date())} 天 / {days_in_year(now.date())}"
    day_f = font("song", int(round(13.5 * s)))
    day_w = tracked_width(day_f, day_label, 1.2 * s)
    day_x = right_x - day_w
    draw_tracked(img, day_label, day_f, right_x, b_mid, color=ink, alpha=0.52, tracking=1.2 * s, halign="right",
                 valign="middle")
    if show_date:
        ds = date_scale(c)
        dkey = date_font_key(c, "serif" if not _has_cjk(date_s) else "song", date_s)
        dcol = c["date_color"] or ink
        dalpha = _date_alpha(c, 0.88)
        # 待办入口：日期行最右端（“第 N 天 / 365”左侧），预留徽章宽度，日期在余下区间排版
        todo_show_e = _todo_show_entry(c)
        todo_res_e = _todo_date_reserve(c, s, 2.0)[1] if todo_show_e else 0.0
        avail_right = day_x - 16 * s - todo_res_e
        df, dsz, dtr = _fit_date_font(dkey, date_s, 18 * s * ds, max_w=max(40.0, avail_right - px),
                                      tracking_ratio=0.035)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, avail_right, dw)
        _date_pill(img, c, dx, b_mid, dw, df, s)
        _note_date(c, dx, b_mid, dw, df, s)
        draw_tracked(img, date_s, df, dx, b_mid, color=dcol, alpha=dalpha, tracking=dtr, halign="left",
                     valign="middle")
        if todo_show_e:
            # r27：徽章右缘对齐“第 N 天”左侧 16s（此前错放在 avail_right，右对齐日期会与徽章重叠）
            _todo_place_right(c, s, W, day_x - 16 * s, b_mid)

    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 6. 奶油 CREAM —— 暖奶油底 + 软萌手账
# ===========================================================================
def _theme_cream(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 792.0, 306.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "bold"
    brown = c["text_color"] or ("#4B3528" if card_on else "#FFF3E4")
    box = (14 * s, 10 * s, 764 * s, 282 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 34 * s

    if card_on:
        rounded_shadow(img, box, rad, 22 * s, (0, 12 * s), "#7A4A32", 0.28)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#FFF6EC"), (0.5, "#FFEADB"), (1.0, "#FFDFCC")], "d")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        # 柔和色块
        soft_glow(card, (bw * 0.93, bh * 0.9), (bw * 0.55, bh * 0.95), "#FFC58F", 0.40, 1.5)
        soft_glow(card, (bw * 0.08, bh * 0.95), (bw * 0.42, bh * 0.65), "#FFD9A0", 0.26, 1.7)
        # 波点纹理
        dots = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        dd = ImageDraw.Draw(dots)
        step = 26 * s
        for yy in range(int(14 * s), bh, int(step)):
            for xx in range(int(16 * s), bw, int(step)):
                ox = (int(xx / step) % 2) * step / 2
                dd.ellipse((xx + ox - 1.4 * s, yy - 1.4 * s, xx + ox + 1.4 * s, yy + 1.4 * s), fill=rgba("#E7A77E", 0.22))
        dots.putalpha(ImageChops.multiply(dots.getchannel("A"), rounded_mask(bw, bh, int(rad)).point(lambda v: int(v * 0.55))))
        card.alpha_composite(dots)
        # 白色高光描边
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255, width=max(2, int(2.2 * s)))
        ol = Image.new("RGBA", (bw, bh), rgba("#FFFFFF", 0.0))
        ol.putalpha(om.point(lambda v: int(v * 0.72)))
        card.alpha_composite(ol)
        _card_gloss(card, int(rad), top_a=0.38, top_h=0.30, bottom_shade=0.12, bottom_h=0.26, tint="#FFFFFF",
                    bottom_tint="#E39A6E")
        _inner_stroke(card, int(rad), s, "#FFFFFF", 0.44, 1.5, 2.4)
        _card_composite(img, card, bx, by)
        ix, iy = bx, by
    else:
        ix, iy = 14 * s, 10 * s

    px = ix + 34 * s
    right_x = ix + (bw - 34 * s if card_on else bw - 34 * s)
    py = iy + 36 * s
    wd_cn = "星期" + "一二三四五六日"[now.weekday()]
    # 星期徽章
    bf = font("cnb", int(round(16 * s)))
    bw_ = int(round(bf.getlength(wd_cn) + 30 * s))
    bh_ = int(round(31 * s))
    rounded_shadow(img, (px, py - bh_ / 2 + 1.5 * s, bw_, bh_), bh_ / 2, 5 * s, (0, 2.5 * s), "#B5653F", 0.30)
    paste_rounded(img, (px, py - bh_ / 2, bw_, bh_), bh_ / 2, accent, a=1.0, outline="#FFFFFF", outline_a=0.35,
                  outline_w=max(1, int(round(1.0 * s))))
    _card_top_gloss(img, (px + 1, py - bh_ / 2 + 1, bw_ - 2, bh_ - 2), bh_ / 2, "#FFFFFF", 0.22, 0.45, 1.8)
    render_text(img, wd_cn, bf, px + bw_ / 2, py, color="#FFFFFF", halign="center", valign="middle", ref="星期")
    draw_tracked(img, f"{WEEKDAY_FULL_EN[now.weekday()]}  ·  {MONTH_EN[now.month - 1]} {now.day:02d}",
                 font("bold", int(round(11.5 * s))), px + bw_ + 14 * s, py, color=brown, alpha=0.62,
                 tracking=2.2 * s, halign="left", valign="middle")
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("bold", int(round(13 * s))), right_x, py, color=accent, alpha=0.95,
                     tracking=2.4 * s, halign="right", valign="middle")

    # 大时间
    t_top = py + 34 * s
    f_main, _ = fit_digits_font(key, "HH:MM", 150 * s, max_w=(right_x - px - 100 * s), max_h=118 * s)
    cr_stops = None if c["text_color"] else _text_stops(brown, hi=0.16, lo=0.30)
    t_ink = render_text(img, parts["hm"], f_main, px - 3 * s, t_top, color=brown, stops=cr_stops, grad_dir="v",
                        halign="left", valign="top",
                        ref="0123456789", shadow=("#B97852", 0.20, 8 * s, (0, 5 * s)) if card_on else ("#000000", 0.35, 8 * s, (0, 4 * s)))
    t_right, t_bottom = t_ink[2], t_ink[3]
    if show_sec:
        fs, _ = fit_digits_font(key, "HH", 46 * s, max_w=58 * s, max_h=36 * s)
        sx_ = min(t_right + 16 * s, right_x - 64 * s)
        render_text(img, parts["ss"], fs, sx_, t_bottom, color=accent, halign="left", valign="bottom",
                    ref="0123456789", shadow=("#B97852", 0.18, 4 * s, (0, 2 * s)))
    _zone_time(px - 3 * s, t_top, (t_right - (px - 3 * s)) + (64 * s if show_sec else 0.0), t_bottom - t_top)

    # 手绘波浪线
    wavy_y = t_bottom + 17 * s
    wavy_line(img, px + 2 * s, min(t_right, right_x - 4 * s), wavy_y, 3.0 * s, 22 * s, max(2, int(round(2.4 * s))),
              accent, 0.62, phase=0.4)

    # 底部：日期 + 糖果圆点
    dot_cols = ["#F0805A", "#F6B352", "#FFD166", "#9ED9C5", "#B7A6F0"]
    dots_left = right_x - 5 * s - (len(dot_cols) - 1) * 16 * s - 5 * s
    avail_right = dots_left - 12 * s
    if show_date:
        dcy = wavy_y + 25 * s
        ds = date_scale(c)
        dkey = date_font_key(c, "cn", date_s)
        dcol = c["date_color"] or brown
        dalpha = _date_alpha(c, 0.78)
        df, dsz, dtr = _fit_date_font(dkey, date_s, 18 * s * ds, max_w=max(40.0, avail_right - px), tracking_ratio=0.04)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, avail_right, dw)
        _date_pill(img, c, dx, dcy, dw, df, s)
        _note_date(c, dx, dcy, dw, df, s)
        draw_tracked(img, date_s, df, dx, dcy, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
    for i, col in enumerate(dot_cols):
        cx = right_x - 5 * s - (len(dot_cols) - 1 - i) * 16 * s
        cy = wavy_y + 25 * s
        paste_rounded(img, (cx - 4.5 * s, cy - 4.5 * s, 9 * s, 9 * s), 4.5 * s, col, a=0.88)
        # 糖果圆点：左上一点高光，像糖珠
        paste_rounded(img, (cx - 2.8 * s, cy - 3.0 * s, 3.4 * s, 3.0 * s), 1.5 * s, "#FFFFFF", a=0.42)
    # 右上角小星星
    sgx, sgy = ix + (bw - 42 * s), iy + 34 * s
    sparkle(img, sgx, sgy, 9 * s, "#F6B352", 0.8)
    sparkle(img, sgx - 20 * s, sgy + 15 * s, 4.5 * s, accent, 0.7)
    sparkle(img, sgx + 6 * s, sgy + 25 * s, 3.5 * s, "#FFD166", 0.9)

    # 待办入口：收进卡片右下圆角内侧（糖果圆点下方留白），不压日期与糖果点
    _todo_place_inside(c, s, W, 742, 266)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 7. 晨曦 DAWN —— 珊瑚到金的渐变光晕
# ===========================================================================
def _theme_dawn(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    key = OVERRIDE_FONTS.get(c["font"]) or "light"
    ds = date_scale(c)
    dkey_d = date_font_key(c, "cnl", date_s)

    # 预排版求尺寸
    pad_l, pad_r, pad_top, pad_bottom = 48.0, 48.0, 34.0, (56.0 if show_date else 28.0)
    f_u, _ = fit_digits_font(key, "HH:MM", 190, max_w=600)
    t_w = f_u.getlength(digits_sample(key, "HH:MM", 190))
    _, tt, _, tb = f_u.getbbox("0123456789")
    t_h = float(tb - tt)
    sec_col = show_sec or bool(parts["meridiem"])
    sec_w = 0.0
    if sec_col:
        if show_sec:
            fs = font("semi", 56)
            sec_w = max(fs.getlength("88"), 20.0)
        else:
            sec_w = 44.0
    block_w = t_w + ((20.0 + sec_w) if sec_col else 0.0)
    d_w = 0.0
    if show_date:
        df_u, _, dtr_u = fit_tracked_font(dkey_d, date_s, 21 * ds, 760, 0.075)
        d_w = tracked_width(df_u, date_s, dtr_u)
    # 待办入口：紧贴日期右侧同行排版（日期+徽章整体左对齐 / 按 date_align）；画布宽按需让出徽章宽度
    todo_show_d = show_date and _todo_show_entry(c)
    todo_res_dawn = _todo_date_reserve(c, 1.0, 2.0)[1] if todo_show_d else 0.0  # 设计单位（≈ D + 10）
    d_w_total = d_w + todo_res_dawn if todo_show_d else d_w
    content_w = max(block_w, d_w_total)
    DW = pad_l + content_w + pad_r
    rule_gap, date_gap, date_h = 24.0, 16.0, 27.0 * ds
    if show_date:
        DH = pad_top + t_h + rule_gap + date_gap + date_h + pad_bottom
    else:
        DH = pad_top + t_h + rule_gap + pad_bottom + 8
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    cream = c["text_color"] or "#FFE9D8"
    # 氛围光：日出暖晕（完整落在画布内，避免硬边）
    soft_glow(img, (W * 0.43, H * 0.50), (W * 0.84, H * 0.96), "#FF7A4D", 0.40, 1.25)
    soft_glow(img, (W * 0.58, H * 0.48), (W * 0.70, H * 0.90), "#FF4F8B", 0.24, 1.35)
    soft_glow(img, (W * 0.52, H * 0.28), (W * 0.52, H * 0.52), "#FFD27A", 0.20, 1.4)
    # 地平线光带：一条极淡的水平暖光，让数字像浮在日出光晕之上
    _fade_line(img, 0, H * 0.66, W, max(2, int(3 * s)), "#FFB37A", 0.10, 0.10)
    _fade_line(img, W * 0.08, H * 0.66, W * 0.84, max(1, int(1.2 * s)), "#FFE3B0", 0.18, 0.18)

    px, py = pad_l * s, pad_top * s
    # 顶部小标
    _fade_line(img, px, py, 30 * s, max(2, int(2 * s)), accent, 0.95, 0.15)
    _draw_seq_tracked(img, [("SUNRISE  ·  ", "bold", 12.5 * s, cream, 0.72), ("晨曦", "cnb", 13.5 * s, cream, 0.80)],
                      px + 40 * s, py, tracking=3.0 * s, halign="left")
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("bold", int(round(13 * s))), W - pad_r * s, py, color=accent, alpha=0.95,
                     tracking=3.0 * s, halign="right", valign="middle")

    # 主时间（渐变 / 自定色）
    t_top = py + 34 * s
    max_w = (W - pad_r * s) - px - ((20 + sec_w) * s if sec_col else 0.0)
    f_main, _ = fit_digits_font(key, "HH:MM", 190 * s, max_w=max_w)
    if c["text_color"]:
        t_ink = render_text(img, parts["hm"], f_main, px - 4 * s, t_top, color=cream, halign="left", valign="top",
                            ref="0123456789", shadow=("#000000", 0.38, 12 * s, (0, 6 * s)),
                            glow=(accent, 0.26, 18 * s))
    else:
        stops = [(0.0, "#FFE2B0"), (0.42, "#FFB07A"), (0.78, "#FF7E86"), (1.0, "#FF6C9C")]
        t_ink = render_text(img, parts["hm"], f_main, px - 4 * s, t_top, stops=stops, grad_dir="v",
                            halign="left", valign="top", ref="0123456789",
                            shadow=("#1A0508", 0.50, 12 * s, (0, 6 * s)), glow=("#FF7E5F", 0.35, 20 * s))
    t_right, t_bottom = t_ink[2], t_ink[3]
    sx_ = t_right + 20 * s
    if show_sec:
        fs, _ = fit_digits_font("semi", "HH", 56 * s, max_w=sec_w * s)
        render_text(img, parts["ss"], fs, sx_, t_top + 8 * s, color=accent, halign="left", valign="top",
                    ref="0123456789", shadow=("#1A0508", 0.4, 6 * s, (0, 3 * s)), glow=(accent, 0.25, 12 * s))
        draw_tracked(img, "SEC", font("bold", int(round(11 * s))), sx_ + 2 * s, t_top + 8 * s + 58 * s + 12 * s,
                     color=cream, alpha=0.52, tracking=2.8 * s, halign="left", valign="middle")
    elif parts["meridiem"]:
        fm, _ = fit_font("semi", parts["meridiem"], 44 * s)
        render_text(img, parts["meridiem"], fm, sx_, t_top + 8 * s, color=accent, halign="left", valign="top",
                    shadow=("#1A0508", 0.4, 6 * s, (0, 3 * s)))
    _zone_time(px - 4 * s, t_top, (t_right - (px - 4 * s)) + (((20.0 + sec_w) * s) if sec_col else 0.0),
               t_bottom - t_top)

    # 底线 + 日期
    rule_y = t_bottom + 24 * s
    _fade_line(img, px, rule_y, 104 * s, max(2, int(round(2 * s))), accent, 0.95, 0.0)
    paste_rounded(img, (px - 3 * s, rule_y - 1.2 * s, 6 * s, 2.4 * s), 1.2 * s, "#FFE3B0", a=0.9)
    if show_date:
        dcy = rule_y + date_gap * s + date_h * s / 2
        todo_res_s = todo_res_dawn * s if todo_show_d else 0.0
        date_max_w = max(40.0, (DW - pad_l - pad_r) * s - todo_res_s)
        df, dsz, dtr = fit_tracked_font(dkey_d, date_s, 21 * s * ds, max_w=date_max_w, tracking_ratio=0.075)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, px + content_w * s - todo_res_s, dw)
        dcol = c["date_color"] or cream
        dalpha = _date_alpha(c, 0.86)
        _date_pill(img, c, dx, dcy, dw, df, s)
        _note_date(c, dx, dcy, dw, df, s)
        draw_tracked(img, date_s, df, dx, dcy + 2 * s, color="#14070A", alpha=0.4 * dalpha, tracking=dtr, halign="left", valign="middle")
        draw_tracked(img, date_s, df, dx, dcy, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
        if todo_show_d:
            _todo_date_anchor(dx, _tracked_ink_w(df, date_s, dtr), dcy, c, s, W, 2.0 * s)


    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 8. 终端 TERMINAL —— 磷光绿命令行
# ===========================================================================
def _theme_terminal(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 856.0, 334.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    text_hex = c["text_color"] or "#CFFFE0"
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "monob"
    box = (16 * s, 12 * s, 824 * s, 298 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 14 * s

    if card_on:
        rounded_glow(img, (bx + 2 * s, by + 2 * s, bw - 4 * s, bh - 4 * s), rad, 18 * s, accent, 0.22)
        rounded_shadow(img, box, rad, 20 * s, (0, 10 * s), "#000000", 0.46)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#0A1A10"), (0.5, "#050C08"), (1.0, "#030705")], "v")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        # 扫描线 + 顶部微光
        fx = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        fd = ImageDraw.Draw(fx)
        step = max(3, int(4 * s))
        for yy in range(0, bh, step):
            fd.line([(0, yy), (bw, yy)], fill=rgba("#FFFFFF", 0.022), width=1)
        fx.putalpha(ImageChops.multiply(fx.getchannel("A"), rounded_mask(bw, bh, int(rad))))
        card.alpha_composite(fx)
        soft_glow(card, (bw * 0.18, bh * 0.36), (bw * 0.65, bh * 0.9), accent, 0.075, 2.0)
        # 玻璃 CRT 屏：顶部冷光反射 + 四角暗角 + 内描边
        _card_gloss(card, int(rad), top_a=0.11, top_h=0.34, bottom_shade=0.30, bottom_h=0.32, tint="#BFFFE0")
        _inner_stroke(card, int(rad), s, accent, 0.14, 1.1, 2.4)
        _card_composite(img, card, bx, by)
        # 边框
        rounded_glow(img, (bx, by, bw, bh), rad, 1 * s, accent, 0.0)
        om = rounded_mask(bw, bh, int(rad))
        ol = Image.new("RGBA", (bw, bh), rgba(accent, 0.55))
        im_ = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(im_).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255, width=max(2, int(1.5 * s)))
        ol.putalpha(ImageChops.multiply(im_, rounded_mask(bw, bh, int(rad))))
        composite_at(img, _bg_layer(ol), bx, by)
        ix, iy = bx, by
    else:
        ix, iy = 16 * s, 12 * s

    px = ix + 26 * s
    py = iy + 22 * s
    right_x = ix + bw - 26 * s
    # 标题栏
    for k, col in enumerate(["#FF5F57", "#FEBC2E", "#28C840"]):
        cx = px + 5 * s + k * 17 * s
        paste_rounded(img, (cx - 5 * s, py - 5 * s, 10 * s, 10 * s), 5 * s, col, a=0.95)
    draw_tracked(img, "deskclock — bash — 80×24", font("mono", int(round(12.5 * s))), (ix + bw / 2), py,
                 color=text_hex, alpha=0.45, tracking=0.8 * s, halign="center", valign="middle")
    draw_tracked(img, "—  ×", font("mono", int(round(13 * s))), right_x, py, color=text_hex, alpha=0.40,
                 tracking=1 * s, halign="right", valign="middle")
    if card_on:
        _line(img, bx, by + 44 * s, bx + bw, by + 44 * s, accent, 0.22, max(1, int(1.2 * s)))

    # 命令行
    cy1 = iy + 62 * s
    cmd_sz = max(11, int(round(15.5 * s)))
    fcmd = font("mono", cmd_sz)
    cur = px
    segs = [("user@desktop", accent, 0.95), (":", text_hex, 0.5), ("~", "#8FD3FF" if not c["accent_color"] else accent, 0.9),
            ("$ ", text_hex, 0.65), ("date '+%H:%M:%S'" if show_sec else "date '+%H:%M'", text_hex, 0.72)]
    if not c["use_24h"]:
        segs[-1] = ("date '+%I:%M %p'" if show_sec else "date '+%I %p'", text_hex, 0.72)
    for txt, col, a in segs:
        ImageDraw.Draw(img).text((cur, cy1), txt, font=fcmd, fill=rgba(col, _mul_a(a, _FG_MUL)))
        cur += fcmd.getlength(txt)

    # 大时间 [HH:MM:SS]
    t_top = cy1 + 34 * s
    full = "[" + parts["hm"] + (":" + parts["ss"] if show_sec else "") + "]"
    max_w = (right_x - px) - (62 * s if parts["meridiem"] else 0.0)
    f_main, fsz = fit_digits_font(key, "[HH:MM:SS]" if show_sec else "[HH:MM]", 142 * s, max_w=max_w, max_h=102 * s)
    rl, rt, rr, rb = f_main.getbbox("0123456789")
    base_y = t_top - rt
    cursor = float(px - 2 * s)
    bright = "#E6FFEE" if not c["text_color"] else text_hex
    segs2 = [("[", text_hex, 0.55), (parts["hh"], bright, 1.0), (":", accent, 1.0), (parts["mm"], bright, 1.0)]
    if show_sec:
        segs2 += [(":", accent, 0.8), (parts["ss"], bright, 1.0)]
    segs2 += [("]", text_hex, 0.55)]
    for txt, col, a in segs2:
        if a >= 0.99:
            ox, oy = int(round(cursor)), int(round(base_y))
            l, t_, r_, b_ = f_main.getbbox(txt)
            big = int(math.ceil(14 * s * 3 + 4))
            mw_, mh_ = max(1, r_ - l) + 2 * big, max(1, b_ - t_) + 2 * big
            mask = Image.new("L", (mw_, mh_), 0)
            ImageDraw.Draw(mask).text((big - l, big - t_), txt, font=f_main, fill=255)
            gm = mask.filter(ImageFilter.GaussianBlur(max(0.5, 12 * s)))
            composite_at(img, mask_layer(gm, accent, _mul_a(0.42, _FG_MUL)), ox + l - big, oy + t_ - big)
            ImageDraw.Draw(img).text((ox, oy), txt, font=f_main, fill=rgba(col, _mul_a(1.0, _FG_MUL)))
        else:
            ImageDraw.Draw(img).text((cursor, base_y), txt, font=f_main, fill=rgba(col, _mul_a(a, _FG_MUL)))
        cursor += f_main.getlength(txt)
    t_bottom = base_y + rb
    if parts["meridiem"]:
        fm, _ = fit_font(key, parts["meridiem"], 38 * s, max_h=30 * s)
        render_text(img, parts["meridiem"], fm, cursor + 14 * s, t_bottom, color=accent, halign="left", valign="bottom",
                    ref="0123456789", glow=(accent, 0.35, 8 * s))
        cursor += 14 * s + fm.getlength(parts["meridiem"])
    else:
        # 光标方块：偶数秒常亮，奇数秒变暗
        cw_, ch_ = 10 * s, (rb - rt) * 0.74
        on = (now.second % 2 == 0)
        cx_ = min(cursor + 8 * s, right_x - cw_)
        paste_rounded(img, (cx_, t_bottom - ch_, cw_, ch_), 1.5 * s, accent, a=0.92 if on else 0.28)
        if on:
            rounded_glow(img, (cx_, t_bottom - ch_, cw_, ch_), 2 * s, 6 * s, accent, 0.4)

    _zone_time(px - 2 * s, t_top, max(1.0, cursor - (px - 2 * s)), t_bottom - t_top)

    # 底部行（先算出右侧进度表宽度，日期不会与它重叠）
    b_top = iy + (bh - 58 * s if card_on else bh - 44 * s)
    pct = day_progress(now)
    filled = int(round(pct * 10))
    meter = "[" + "#" * filled + "-" * (10 - filled) + f"] {int(pct * 100):02d}%"
    fm_m = font("monob", int(round(13 * s)))
    mw_m = fm_m.getlength(meter)
    mx = right_x - mw_m
    if show_date:
        ds = date_scale(c)
        pfx_f = font("monob", int(round(16 * s)))
        pfx_w = tracked_width(pfx_f, "> ", 0.6 * s)
        dkey_t = date_font_key(c, "cnb" if _has_cjk(date_s) else "monob", date_s)
        dbase_t = 14.5 * s if _is_cjk_key(dkey_t) else 16.5 * s
        avail_right = mx - 16 * s
        df, dsz, dtr = _fit_date_font(dkey_t, date_s, dbase_t * ds, max_w=max(40.0, avail_right - px - pfx_w),
                                      tracking_ratio=0.025)
        dw = tracked_width(df, date_s, dtr)
        bx = _date_x(c.get("date_align"), "left", px, avail_right, pfx_w + dw)
        _date_pill(img, c, bx, b_top, pfx_w + dw, df, s)
        _note_date(c, bx, b_top, pfx_w + dw, df, s)
        draw_tracked(img, "> ", pfx_f, bx, b_top, color=accent, alpha=0.92, tracking=0.6 * s, halign="left",
                     valign="middle")
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.86)
        draw_tracked(img, date_s, df, bx + pfx_w, b_top, color=dcol, alpha=dalpha, tracking=dtr, halign="left",
                     valign="middle")
    # 进度条 [#-------] 63%
    # 分段着色
    cur = mx
    for i, ch in enumerate(meter):
        col = accent if (1 <= i <= 10 and i <= filled) else text_hex
        a = 0.92 if (1 <= i <= 10 and i <= filled) else (0.34 if ch in "-[]" else 0.7)
        ImageDraw.Draw(img).text((cur, b_top), ch, font=fm_m, fill=rgba(col, _mul_a(a, _FG_MUL)), anchor="lm")
        cur += fm_m.getlength(ch)

    # 待办入口：收进终端卡片右下圆角内侧（进度表下方留白），不压日期/进度表/边框
    _todo_place_inside(c, s, W, 804, 280)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 9. 鎏金 GOLD —— 黑金衬线典藏
# ===========================================================================
def _theme_gold(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 832.0, 334.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    gold = "#D9B45B" if not c["accent_color"] else accent
    gold_soft = "#E3C98F" if not c["accent_color"] else accent
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "serif"
    box = (14 * s, 10 * s, 804 * s, 302 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 8 * s

    if card_on:
        rounded_shadow(img, box, rad, 24 * s, (0, 12 * s), "#000000", 0.46)
        rounded_glow(img, (bx + 4 * s, by + 4 * s, bw - 8 * s, bh - 8 * s), rad, 18 * s, gold, 0.16)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#201B14"), (0.45, "#12100C"), (1.0, "#0A0907")], "d")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        # 中心柔光 + 四角压暗
        soft_glow(card, (bw * 0.5, bh * 0.42), (bw * 0.85, bh * 0.95), "#C9963F", 0.15, 1.8)
        soft_glow(card, (bw * 0.0, bh * 1.0), (bw * 0.5, bh * 0.8), "#000000", 0.35, 1.8)
        # 细颗粒羊皮纸感
        noise = Image.effect_noise((max(2, bw // 4), max(2, bh // 4)), 14).resize((bw, bh), Image.Resampling.BILINEAR)
        grain = Image.merge("RGBA", (noise, noise, noise, Image.new("L", (bw, bh), 10)))
        grain.putalpha(ImageChops.multiply(grain.getchannel("A"), rounded_mask(bw, bh, int(rad))))
        card.alpha_composite(grain)
        # 漆面质感：顶部暖金反光带 + 底部暗角
        _card_gloss(card, int(rad), top_a=0.15, top_h=0.30, bottom_shade=0.32, bottom_h=0.30, tint="#F6E2B0")
        _card_composite(img, card, bx, by)
        # 外框 + 内框
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255, width=max(2, int(1.6 * s)))
        ol = Image.new("RGBA", (bw, bh), rgba(gold, 0.6))
        ol.putalpha(om.point(lambda v: int(v * 0.6)))
        composite_at(img, _bg_layer(ol), bx, by)
        inset = 9 * s
        iw_, ih_ = int(round(bw - 2 * inset)), int(round(bh - 2 * inset))
        im_ = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(im_).rounded_rectangle((inset, inset, bw - inset - 1, bh - inset - 1), radius=max(1, int(4 * s)),
                                              outline=255, width=max(1, int(1.0 * s)))
        il = Image.new("RGBA", (bw, bh), rgba(gold, 0.32))
        il.putalpha(im_.point(lambda v: int(v * 0.32)))
        composite_at(img, _bg_layer(il), bx, by)
        # 内框顶部一道更亮的金线，模拟金属倒角受光
        hl_ = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(hl_).rounded_rectangle((inset, inset, bw - inset - 1, bh - inset - 1),
                                              radius=max(1, int(4 * s)), outline=255,
                                              width=max(1, int(round(1.0 * s))))
        # 只保留上半部分：逐行衰减
        grad_ = Image.linear_gradient("L").resize((bw, bh))
        hl_ = ImageChops.multiply(hl_, grad_.point(lambda v: int(255 - v)))
        composite_at(img, mask_layer(hl_, "#FFF3CF", _mul_a(0.42, _BG_MUL)), bx, by)
        # 四角小菱形
        for cx_, cy_ in [(inset, inset), (bw - inset, inset), (inset, bh - inset), (bw - inset, bh - inset)]:
            dsz = 3.6 * s
            pts = [(bx + cx_, by + cy_ - dsz), (bx + cx_ + dsz, by + cy_), (bx + cx_, by + cy_ + dsz), (bx + cx_ - dsz, by + cy_)]
            ImageDraw.Draw(img).polygon(pts, fill=rgba(gold, 0.85))
        ix, iy = bx, by
    else:
        soft_glow(img, (W * 0.5, H * 0.55), (W * 0.9, H * 0.9), "#C9963F", 0.16, 1.8)
        ix, iy = 14 * s, 10 * s

    cx_mid = ix + bw / 2
    # 顶部纹章
    hy_ = iy + 34 * s
    ttl = "TEMPUS  ·  AURUM"
    tf = font("bold", int(round(11.5 * s)))
    tw_ = draw_tracked(img, ttl, tf, cx_mid, hy_, color=gold_soft, alpha=0.78, tracking=5.0 * s, halign="center", valign="middle")
    _fade_line(img, cx_mid - tw_ / 2 - 76 * s, hy_, 60 * s, max(1, int(1.2 * s)), gold, 0.0, 0.65)
    _fade_line(img, cx_mid + tw_ / 2 + 16 * s, hy_, 60 * s, max(1, int(1.2 * s)), gold, 0.65, 0.0)
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("serifb", int(round(12 * s))), ix + bw - 34 * s, hy_, color=gold_soft,
                     alpha=0.8, tracking=2.6 * s, halign="right", valign="middle")

    # 大时间
    t_top = iy + 60 * s
    max_w = bw - 190 * s
    f_main, _ = fit_digits_font(key, "HH:MM", 170 * s, max_w=max_w, max_h=118 * s)
    if c["text_color"]:
        t_ink = render_text(img, parts["hm"], f_main, cx_mid, t_top, color=c["text_color"], halign="center", valign="top",
                            ref="0123456789", shadow=("#000000", 0.55, 10 * s, (0, 5 * s)), glow=(gold, 0.20, 18 * s))
    else:
        stops = [(0.0, "#FCF1C8"), (0.45, "#E8C36C"), (0.8, "#D2A24A"), (1.0, "#F3DA97")]
        t_ink = render_text(img, parts["hm"], f_main, cx_mid, t_top, stops=stops, grad_dir="v", halign="center",
                            valign="top", ref="0123456789", shadow=("#000000", 0.58, 10 * s, (0, 5 * s)),
                            glow=(gold, 0.26, 18 * s))
    t_bottom = t_ink[3]
    if show_sec:
        fs, _ = fit_digits_font("serifi", "HH", 44 * s, max_w=54 * s, max_h=34 * s)
        sx_ = t_ink[2] + 16 * s
        render_text(img, parts["ss"], fs, sx_, t_bottom, color=gold_soft, halign="left", valign="bottom",
                    ref="0123456789", shadow=("#000000", 0.45, 6 * s, (0, 3 * s)))
    _zone_time(t_ink[0], t_ink[1], (t_ink[2] - t_ink[0]) + (60 * s if show_sec else 0.0), t_ink[3] - t_ink[1])

    # 分隔线 + 菱形
    div_y = t_bottom + 22 * s
    half = 240 * s
    _fade_line(img, cx_mid - half, div_y, half - 16 * s, max(1, int(1.2 * s)), gold, 0.0, 0.72)
    _fade_line(img, cx_mid + 16 * s, div_y, half - 16 * s, max(1, int(1.2 * s)), gold, 0.72, 0.0)
    dsz = 4.6 * s
    ImageDraw.Draw(img).polygon([(cx_mid, div_y - dsz), (cx_mid + dsz, div_y), (cx_mid, div_y + dsz), (cx_mid - dsz, div_y)],
                                fill=rgba(gold, 0.95))
    for off in (-10 * s, 10 * s):
        paste_rounded(img, (cx_mid + off - 1.6 * s, div_y - 1.6 * s, 3.2 * s, 3.2 * s), 1.6 * s, gold, a=0.7)

    if show_date:
        dcy = div_y + 18 * s + 12 * s
        ds = date_scale(c)
        dkey = date_font_key(c, "serif" if not _has_cjk(date_s) else "song", date_s)
        dcol = c["date_color"] or gold_soft
        dalpha = _date_alpha(c, 0.86)
        ax0, ax1 = ix + 70 * s, ix + bw - 70 * s
        df, dsz, dtr = _fit_date_font(dkey, date_s, 19 * s * ds, max_w=max(40.0, ax1 - ax0), tracking_ratio=0.11)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "center", ax0, ax1, dw)
        _date_pill(img, c, dx, dcy, dw, df, s)
        _note_date(c, dx, dcy, dw, df, s)
        draw_tracked(img, date_s, df, dx, dcy, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")

    # 待办入口：收进金框卡片右下圆角内侧（内框/菱形以内），不压日期与分隔线
    _todo_place_inside(c, s, W, 774, 274)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)



# ===========================================================================
# 14–18. 现代扩展主题：霜玻 / 极光 / 赛博 / 水墨 / 仪表
# ===========================================================================
_MODERN_STYLES = {
    "frosted": {
        "card": [(0.0, "#F8FCFF"), (0.5, "#DCEBF8"), (1.0, "#BFD7EB")],
        "text": "#17324D", "accent": "#4C8DFF", "radius": 30, "font": "light",
    },
    "aurora": {
        "card": [(0.0, "#0C2B3E"), (0.45, "#081B2F"), (1.0, "#050F1C")],
        "text": "#E8FFFA", "accent": "#64F5C8", "radius": 26, "font": "bold",
    },
    "cyber": {
        "card": [(0.0, "#1A0B30"), (0.5, "#0F0722"), (1.0, "#080417")],
        "text": "#F5E9FF", "accent": "#FF4FD8", "radius": 18, "font": "bold",
    },
    "ink": {
        "card": [(0.0, "#FBF9F3"), (0.5, "#F1EEE5"), (1.0, "#E7E2D6")],
        "text": "#1C2523", "accent": "#2F4F4F", "radius": 10, "font": "serif",
    },
    "monitor": {
        "card": [(0.0, "#142430"), (0.5, "#0C1822"), (1.0, "#081018")],
        "text": "#E6F6FA", "accent": "#66D9EF", "radius": 20, "font": "mono",
    },
}


def _theme_modern(theme_id: str, now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    st = _MODERN_STYLES[theme_id]
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 820.0, 360.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    accent = c["accent_color"] or meta["accent"] or st["accent"]
    text_hex = c["text_color"] or st["text"]
    rad = st["radius"] * s
    card_on = c["card"] != "off"
    font_key = OVERRIDE_FONTS.get(c["font"]) or st["font"]

    # 四周对称留边（左/右 10、上/下 8）：旧版右缘 820、下缘 360 正好贴死画布，卡片右下圆角与
    # 外投影被窗口边界直接切掉，在亮色壁纸上呈现生硬的直角暗边。
    box = (10 * s, 8 * s, 800 * s, 344 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    if card_on:
        rounded_shadow(img, box, rad, (20 if theme_id not in ("ink", "frosted") else 14) * s,
                       (0, 9 * s), "#000000", 0.38 if text_hex != "#1C2523" else 0.20)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, st["card"], "d")
        # r24 通透度：霜玻 0.78（磨砂玻璃）/ 水墨 0.86（宣纸）/ 极光·赛博·仪表 0.84（深色玻璃）
        # r33：统一到 0.84（浅色霜玻 0.78），与全主题卡片清透度同一调性
        alpha = 0.78 if theme_id == "frosted" else (0.86 if theme_id == "ink" else 0.84)
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=alpha, grad=g))
        # 风格化装饰
        light_card = text_hex == "#1C2523"
        if theme_id == "frosted":
            gl = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            soft_glow(gl, (bw * 0.85, bh * 0.05), (bw * 0.7, bh * 0.9), "#FFFFFF", 0.48, 2.0)
            soft_glow(gl, (bw * 0.08, bh * 0.92), (bw * 0.6, bh * 0.7), accent, 0.22, 1.8)
            clip_layer(card, gl, (0, 0, bw, bh), int(rad))
            # 磨砂玻璃：顶部斜向高光 + 冷色底边反光
            _card_gloss(card, int(rad), top_a=0.42, top_h=0.26, bottom_shade=0.10, bottom_h=0.30, tint="#FFFFFF",
                        bottom_tint="#7FB2E6")
        elif theme_id == "aurora":
            gl = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            soft_glow(gl, (bw * 0.18, bh * 0.18), (bw * 0.8, bh * 0.75), "#27E8C0", 0.34, 2.1)
            soft_glow(gl, (bw * 0.78, bh * 0.12), (bw * 0.6, bh * 0.6), "#8A8BFF", 0.30, 1.7)
            clip_layer(card, gl, (0, 0, bw, bh), int(rad))
            for i in range(3):
                pts = [(bx + 40 * s + i * 22 * s, by + 90 * s + i * 38 * s),
                       (bx + 300 * s + i * 40 * s, by + 34 * s + i * 26 * s),
                       (bx + 680 * s, by + 120 * s + i * 30 * s)]
                _polyline(img, pts, "#8A8BFF" if i % 2 else accent, 0.16, max(1, int(2.2 * s)))
            _card_gloss(card, int(rad), top_a=0.10, top_h=0.32, bottom_shade=0.24, bottom_h=0.32, tint="#9FFFF0")
        elif theme_id == "cyber":
            grid = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            gd = ImageDraw.Draw(grid)
            for gx in range(0, bw, int(42 * s)):
                gd.line([(gx, 0), (gx, bh)], fill=rgba(accent, 0.055), width=1)
            for gy in range(0, bh, int(42 * s)):
                gd.line([(0, gy), (bw, gy)], fill=rgba("#4FF8FF", 0.045), width=1)
            clip_layer(card, grid, (0, 0, bw, bh), int(rad))
            # 霓虹扫描线：隔行极淡，增强电子屏气质
            scan = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            sd_ = ImageDraw.Draw(scan)
            for yy_ in range(0, bh, max(3, int(3 * s))):
                sd_.line([(0, yy_), (bw, yy_)], fill=rgba("#FFFFFF", 0.018), width=1)
            clip_layer(card, scan, (0, 0, bw, bh), int(rad))
            rounded_glow(img, (bx + 2 * s, by + 2 * s, bw - 4 * s, bh - 4 * s), rad, 12 * s, accent, 0.26)
            _card_gloss(card, int(rad), top_a=0.12, top_h=0.30, bottom_shade=0.32, bottom_h=0.30, tint="#FF8FE8")
        elif theme_id == "ink":
            wash = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            wd = ImageDraw.Draw(wash)
            for i, (cx, cy, rr) in enumerate(((0.12, 0.72, 0.30), (0.82, 0.18, 0.22), (0.55, 0.92, 0.18))):
                wd.ellipse((int((cx - rr) * bw), int((cy - rr * 0.6) * bh),
                            int((cx + rr) * bw), int((cy + rr * 0.6) * bh)), fill=rgba("#9AA79F", 0.055))
            clip_layer(card, wash, (0, 0, bw, bh), int(rad))
            # 宣纸纹理：细颗粒 + 顶部微亮、底部泛黄
            noise = Image.effect_noise((max(2, bw // 4), max(2, bh // 4)), 12).resize((bw, bh), Image.Resampling.BILINEAR)
            grain = Image.merge("RGBA", (noise, noise, noise, Image.new("L", (bw, bh), 8)))
            grain.putalpha(ImageChops.multiply(grain.getchannel("A"), rounded_mask(bw, bh, int(rad))))
            card.alpha_composite(grain)
            _card_gloss(card, int(rad), top_a=0.32, top_h=0.28, bottom_shade=0.10, bottom_h=0.26, tint="#FFFFFF",
                        bottom_tint="#B9AD96")
        elif theme_id == "monitor":
            gl = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            soft_glow(gl, (bw * 0.9, bh * 0.12), (bw * 0.55, bh * 0.8), accent, 0.18, 2.0)
            clip_layer(card, gl, (0, 0, bw, bh), int(rad))
            # 仪表盘扫描线 + 顶部冷光
            scan = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            sd_ = ImageDraw.Draw(scan)
            for yy_ in range(0, bh, max(3, int(3 * s))):
                sd_.line([(0, yy_), (bw, yy_)], fill=rgba(accent, 0.022), width=1)
            clip_layer(card, scan, (0, 0, bw, bh), int(rad))
            _card_gloss(card, int(rad), top_a=0.10, top_h=0.30, bottom_shade=0.30, bottom_h=0.30, tint="#A8F0FF")
        # 描边与高光：卡缘高光加强，玻璃厚度更明显
        hl = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(hl).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255,
                                             width=max(1, int(1.5 * s)))
        card.alpha_composite(mask_layer(hl, "#FFFFFF" if not light_card else "#6B766C", 0.26 if not light_card else 0.22))
        if theme_id in ("cyber", "monitor", "aurora") and not light_card:
            _inner_stroke(card, int(rad), s, accent, 0.20, 1.0, 2.0)
        elif theme_id == "frosted":
            _inner_stroke(card, int(rad), s, "#FFFFFF", 0.40, 1.4, 2.0)
        _card_composite(img, card, bx, by)
    else:
        soft_glow(img, (W * 0.5, H * 0.55), (W * 0.9, H * 0.9), accent, 0.20, 2.0)

    px = bx + 42 * s
    py = by + 40 * s
    right_x = bx + bw - 42 * s
    # 顶部小标
    wd = "星期" + "一二三四五六日"[now.weekday()]
    _draw_seq_tracked(img, [
        (f"{WEEKDAY_FULL_EN[now.weekday()]}  /  ", "monob", 12 * s, text_hex, 0.62),
        (wd, "cnb", 12.5 * s, text_hex, 0.62),
    ], px, py, tracking=2.0 * s, halign="left")
    draw_tracked(img, f"DAY {day_of_year(now.date()):03d}", font("monob", int(round(11.5 * s))), right_x, py,
                 color=accent, alpha=0.72, tracking=1.2 * s, halign="right")

    # 主时间
    t_top = py + 26 * s
    f_main, _ = fit_digits_font(font_key, "HH:MM", 156 * s,
                         max_w=(right_x - px) - (96 * s if show_sec else 0), max_h=142 * s)
    m_stops = None if c["text_color"] else _text_stops(text_hex, hi=0.20, lo=0.24 if text_hex != "#1C2523" else 0.34)
    ink = render_text(img, parts["hm"], f_main, px, t_top, color=text_hex, stops=m_stops, grad_dir="v",
                      halign="left", valign="top",
                      ref="0123456789", glow=(accent, 0.14, 14 * s) if text_hex != "#1C2523" else None,
                      shadow=("#000000", 0.18, 6 * s, (0, 3 * s)) if text_hex != "#1C2523" else None)
    t_bottom = ink[3]
    if show_sec:
        cw, ch = 74 * s, 56 * s
        cx = min(ink[2] + 20 * s, right_x - cw)
        cy = t_bottom - ch - 2 * s
        paste_rounded(img, (cx, cy, cw, ch), 16 * s, accent, a=0.16 if text_hex != "#1C2523" else 0.10,
                      outline=accent, outline_a=0.46, outline_w=max(1, int(1.2 * s)))
        fs, _ = fit_digits_font(font_key, "HH", 34 * s, max_w=cw - 12 * s, max_h=ch - 12 * s)
        render_text(img, parts["ss"], fs, cx + cw / 2, cy + ch / 2, color=accent, halign="center", valign="middle",
                    ref="0123456789")
        _zone_time(px, t_top, max(1.0, cx + cw - px), max(1.0, cy + ch - t_top))
    else:
        _zone_time(px, t_top, max(1.0, ink[2] - px), max(1.0, t_bottom - t_top))

    # 日期
    if show_date:
        ds = date_scale(c)
        dkey = date_font_key(c, "song" if theme_id == "ink" else ("cn" if text_hex == "#1C2523" else "cnl"), date_s)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.78)
        avail_right = right_x - (160 * s if theme_id == "monitor" else 0.0)
        df, dsz, dtr = _fit_date_font(dkey, date_s, 20 * s * ds, max_w=max(40.0, avail_right - px), tracking_ratio=0.08)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, avail_right, dw)
        ddy = by + bh - 78 * s
        _date_pill(img, c, dx, ddy, dw, df, s)
        _note_date(c, dx, ddy, dw, df, s)
        draw_tracked(img, date_s, df, dx, ddy, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")

    # 进度 / 装饰条
    prog = day_progress(now)
    bar_y = by + bh - 36 * s
    _fade_line(img, px, bar_y, (right_x - px) - 34 * s, max(1, int(2.4 * s)), accent, 0.10, 0.28)
    paste_rounded(img, (px, bar_y - 1.2 * s, max(4 * s, ((right_x - px) - 34 * s) * prog), 2.4 * s),
                  1.2 * s, accent, a=0.95)

    # 仪表主题：CPU / 内存轻量指示
    if theme_id == "monitor":
        try:
            import psutil
            cpu = int(psutil.cpu_percent(interval=None))
            mem = int(psutil.virtual_memory().percent)
        except Exception:
            cpu = mem = 0
        for i, (label, val) in enumerate((("CPU", cpu), ("MEM", mem))):
            mx = right_x - 148 * s + i * 76 * s
            my = by + bh - 78 * s
            self_text = f"{label} {val:02d}%"
            render_text(img, self_text, font("monob", int(round(11 * s))), mx, my, color=accent, alpha=0.85,
                        ref="0123456789")
            paste_rounded(img, (mx, my + 18 * s, 68 * s, 3 * s), 1.5 * s, accent, a=0.14)
            paste_rounded(img, (mx, my + 18 * s, max(3 * s, 68 * s * val / 100.0), 3 * s), 1.5 * s, accent, a=0.9)

    # 待办入口：收进卡片右下圆角内侧（进度线下方留白；仪表主题在 CPU/MEM 读数右侧），不压日期/进度
    _todo_place_inside(c, s, W, 782, 326)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


def _theme_frosted(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None):
    return _theme_modern("frosted", now, c, meta, work_w, work_h, ui, count, hover, force_scale)


def _theme_aurora(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None):
    return _theme_modern("aurora", now, c, meta, work_w, work_h, ui, count, hover, force_scale)


def _theme_cyber(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None):
    return _theme_modern("cyber", now, c, meta, work_w, work_h, ui, count, hover, force_scale)


def _theme_ink(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None):
    return _theme_modern("ink", now, c, meta, work_w, work_h, ui, count, hover, force_scale)


def _theme_monitor(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None):
    return _theme_modern("monitor", now, c, meta, work_w, work_h, ui, count, hover, force_scale)



# ===========================================================================
# 15. 翻页 FLIP —— 经典翻页牌，铰链中缝，数字变化时带翻页动效
# ===========================================================================
def _flip_card(txt, bw, bh, rad, s, key, text_hex, card_on):
    """单张翻页牌素材（背景层 + 数字层已合成，带 LRU 缓存，只读使用）。

    背景层按 _BG_MUL 缩放、数字层按 _FG_MUL 缩放，保证背景与数字透明度仍可独立调节；
    数字用等宽格子排版（render_tabular），每张牌的两个数字位置固定、字距一致，
    数字变化时不会左右晃动。缓存只保留合成后的整张牌，翻页动画每帧直接复用。
    """
    return _flip_card_cached(
        str(txt), int(bw), int(bh), round(float(rad), 2), round(float(s), 3), str(key),
        text_hex, bool(card_on), round(_FG_MUL, 3), round(_BG_MUL, 3),
    )


# 翻页牌内两位数字之间的呼吸间隙（逻辑像素）：固定格宽 + 固定间隙，牌内字距受控
_FLIP_DIGIT_GAP = 6.0


@lru_cache(maxsize=32)
def _flip_font_metrics(key, bw, bh, s):
    """按“最宽数字的真实墨迹宽度 + 固定间隙”计算翻页牌字号与格宽。

    不用字符步进宽度（advance）而用墨迹宽度，能让数字在牌内更饱满、字距更紧凑；
    两格总宽不超过牌内可用宽度，必要时等比缩小字号。返回 (font, cell_w)。
    """
    target = 208 * s
    f, _ = fit_font(key, "0", target, max_h=bh * 0.62, ref="0123456789")
    avail = max(24.0, bw - 56 * s)
    gap = _FLIP_DIGIT_GAP * s

    def tight_w(ch):
        bb = f.getmask(ch, mode="L").getbbox()
        return float(bb[2] - bb[0]) if bb else float(f.getlength(ch))

    max_ink = max(tight_w(ch) for ch in "0123456789")
    if 2 * (max_ink + gap) > avail:
        scale = avail / (2 * (max_ink + gap))
        size = max(6, int(round(f.size * scale * 0.992)))
        f = font(key, size)
        max_ink = max(tight_w(ch) for ch in "0123456789")
    return f, max_ink + gap


@lru_cache(maxsize=24)
def _flip_card_cached(txt, bw, bh, rad, s, key, text_hex, card_on, fg_mul, bg_mul):
    bg = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    if card_on:
        # 烟色玻璃翻页牌：先按整片牌面绘制材质（高光/暗角/描边只改颜色），再给整块牌统一一个
        # 恒定 alpha（0.90×bg_alpha，默认约 211）：牌面像一片平板玻璃透出壁纸，同时上下半片
        # alpha 处处一致——翻页动画的翻折片替换粘贴时不会出现明暗/透明断层。
        g = gradient_rgb(bw, bh, [(0.0, "#31333A"), (0.47, "#212328"), (0.5, "#191B20"),
                                  (0.52, "#14161B"), (1.0, "#0D0E12")], "v")
        bg.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=1.0, grad=g))
        # 顶部柔光 + 上缘倒角高光 + 底部内阴影：牌面像一块有厚度的哑光玻璃
        soft_glow(bg, (bw * 0.5, bh * 0.04), (bw * 0.9, bh * 0.45), "#FFFFFF", 0.10, 1.8)
        _card_gloss(bg, int(rad), top_a=0.14, top_h=0.22, bottom_shade=0.32, bottom_h=0.26)
        # 细描边
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255,
                                             width=max(1, int(1.2 * s)))
        bg.alpha_composite(mask_layer(om, "#FFFFFF", 0.17))
        plate_a = int(round(255.0 * _mul_a(0.90, _BG_MUL)))
        bg.putalpha(ImageChops.multiply(rounded_mask(bw, bh, int(rad)),
                                        Image.new("L", (bw, bh), plate_a)))
    cx, cy = bw / 2.0, bh / 2.0 - 2 * s
    f, cell_w = _flip_font_metrics(key, bw, bh, s)
    sh = None if card_on else ("#000000", 0.55, 10 * s, (0, 5 * s))
    if text_hex:
        render_tabular(bg, txt, f, cx, cy, color=text_hex, cell_w=cell_w, shadow=sh)
    else:
        stops = [(0.0, "#FDFCF8"), (0.55, "#F1EFE8"), (1.0, "#D8D4CA")]
        render_tabular(bg, txt, f, cx, cy, stops=stops, grad_dir="v", cell_w=cell_w, shadow=sh)
    return bg


# 翻页片“整体替换”用的 alpha 查表：>6 的像素视为不透明参与替换，其余保留原画面
_FLIP_KEEP_LUT = [0 if v <= 6 else 255 for v in range(256)]


def _flip_paste_replace(dst, src, xy):
    """把翻页片以“整体替换”方式盖到画面上：片内 alpha>0 的像素连同其 alpha 一起覆盖，
    透明处保留原画面。不能直接用 alpha_composite —— 卡片背景与数字本身是半透明的
    （背景/数字透明度分开设置），两层半透明叠加会互相透出，旧数字就会在新数字上留下残影。"""
    mask = src.getchannel("A").point(_FLIP_KEEP_LUT)
    dst.paste(src, xy, mask)


@lru_cache(maxsize=16)
def _flip_gradient_ramp(bw: int, hh: int) -> Image.Image:
    """翻页片压暗用的垂直渐变（顶部 0 → 底部 255），按牌尺寸缓存，避免每帧重复生成。"""
    return Image.linear_gradient("L").resize((int(bw), int(hh)))


def _flip_dim_leaf(leaf, dim, toward_bottom=True):
    """翻页片按垂直渐变压暗：一端保持原亮度、靠近中缝的一端更暗，与卡片底色自然衔接。"""
    bw, hh = leaf.size
    if hh < 2 or dim <= 0.001:
        return leaf
    ramp = _flip_gradient_ramp(bw, hh)  # 顶部 0 -> 底部 255
    if toward_bottom:
        # 顶部亮、底部（中缝侧）暗
        lut = [int(round(255 * (1.0 - dim * (i / 255.0)))) for i in range(256)]
    else:
        # 顶部（中缝侧）暗、底部亮
        lut = [int(round(255 * (1.0 - dim * (1.0 - i / 255.0)))) for i in range(256)]
    fac = ramp.point(lut).convert("RGB")
    r, g, b, a = leaf.split()
    dimmed = ImageChops.multiply(Image.merge("RGB", (r, g, b)), fac)
    return Image.merge("RGBA", (*dimmed.split(), a))


def _flip_anim_card(old_card, new_card, prog, s):
    """生成翻页中间帧：旧数字上半片绕中缝向下翻折，翻过中缝后露出新数字。

    与真实翻页时钟一致：翻页片（旧数字上半）以中缝为轴向下翻转，翻转角度 0→π 期间
    其投影高度按 cos 递减，同时把翻页片做轻微垂直透视（越接近中缝越压缩），让
    “旧数字被翻下去”的过程清晰可辨。翻页片用替换式粘贴覆盖（而非半透明叠加），
    任何时刻只显示一份像素，不会出现残影；同时完整保留卡片/数字自身的 alpha，
    与静态帧亮度一致（不做二值化，避免翻页瞬间出现透明断层/亮度跳变）。
    """
    bw, bh = new_card.size
    mid = bh // 2
    theta = math.pi * max(0.0, min(1.0, prog))
    cval = math.cos(theta)
    sval = math.sin(theta)
    if prog < 0.5:
        # 翻页前半：上半露出新数字，下半仍是旧数字；旧数字上半片绕中缝向下翻转。
        # 上半/下半拼合必须“整块替换”（而不是 alpha_composite），否则两张半透明卡片
        # 在中缝处按 alpha 叠加，alpha 从单层值跳到叠加值，形成一条亮度/透明度断层带。
        frame = new_card.copy()
        frame.paste(old_card.crop((0, mid, bw, bh)), (0, mid))
        # 翻页片投影高度：cos(theta) 在 0→π/2 从 1 降到 0
        hh_ = int(round(mid * max(0.0, cval)))
        if hh_ >= 1:
            # 先垂直翻转（上半片绕中缝翻下，内容上下颠倒）+ 压暗，再压扁到投影高度
            leaf = old_card.crop((0, 0, bw, mid)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            leaf = leaf.resize((bw, hh_), Image.Resampling.BILINEAR)
            # 越接近中缝越暗，模拟翻页片的阴影渐变
            leaf = _flip_dim_leaf(leaf, 0.30 * sval, toward_bottom=False)
            _flip_paste_replace(frame, leaf, (0, mid - hh_))
    else:
        # 翻页后半：整张牌已是新数字，下半从中缝处由暗渐亮（像新片落下）
        frame = new_card.copy()
        dim = 0.40 * (1.0 + cval)
        if dim > 0.001:
            lower = frame.crop((0, mid, bw, bh))
            lower = _flip_dim_leaf(lower, dim, toward_bottom=False)
            _flip_paste_replace(frame, lower, (0, mid))
    return frame


def _flip_draw_seam(img, tx, y0, tw, th, s):
    """翻页中缝：一条深色缝隙 + 下方细高光 + 两侧铰链缺口（始终盖在翻页片之上）。"""
    mid_y = y0 + th * 0.5
    _line(img, tx + 2 * s, mid_y, tx + tw - 2 * s, mid_y, "#000000", 0.86, max(2, int(round(3.0 * s))))
    _line(img, tx + 4 * s, mid_y + 2.2 * s, tx + tw - 4 * s, mid_y + 2.2 * s, "#FFFFFF", 0.07,
          max(1, int(round(1.0 * s))))
    hinge_w, hinge_h = 7.0 * s, 18.0 * s
    for hx in (tx - hinge_w * 0.55, tx + tw - hinge_w * 0.45):
        paste_rounded(img, (hx, mid_y - hinge_h / 2, hinge_w, hinge_h), 2.0 * s, "#08090B", a=0.92)
        paste_rounded(img, (hx + 1.2 * s, mid_y - hinge_h / 2 + 2 * s, hinge_w - 2.4 * s, hinge_h - 4 * s),
                      1.0 * s, "#3A3D44", a=0.35)


def _flip_anim_patches(W, H, s, accent, card_on, key, card_hex, parts, pairs, prev_pairs, prog,
                       n, cw, ch, gap, pad_top, base, anim_idx):
    """为翻页动画帧生成“局部更新块”[(x0, y0, x1, y1, RGBA), ...]（图内坐标，互不重叠）。

    每块 = 缓存底图对应区域（含投影）+ 当前进度的翻页牌 + 中缝 + 时段英文标记。
    专注大屏据此只刷新正在翻动的那张牌的小块，不必每帧重绘整张时钟位图。
    """
    x0 = (W - (n * cw + (n - 1) * gap) * s) / 2.0
    y0 = pad_top * s
    tw, th, rad = cw * s, ch * s, 16.0 * s
    bw, bh = max(1, int(round(tw))), max(1, int(round(th)))
    pad = max(2, int(math.ceil(8.0 * s)))  # 覆盖中缝两侧铰链与线条端点，小于卡间距一半
    patches = []
    for i in anim_idx:
        txt = pairs[i]
        old_txt = prev_pairs[i] if prev_pairs is not None and i < len(prev_pairs) else txt
        tx = x0 + i * (cw + gap) * s
        px0 = max(0, int(math.floor(tx)) - pad)
        py0 = max(0, int(math.floor(y0)) - pad)
        # 起点对齐到偶数像素：局部块内的坐标是“整帧坐标 − 偶数”，int(round()) 的
        # 银行家舍入结果与整帧绘制完全一致（否则 0.5 像素处会错位 1px，中缝出现重影）
        px0 -= px0 & 1
        py0 -= py0 & 1
        px1 = min(W, int(math.ceil(tx + tw)) + pad)
        py1 = min(H, int(math.ceil(y0 + th)) + pad)
        if px1 - px0 < 2 or py1 - py0 < 2:
            continue
        patch = base.crop((px0, py0, px1, py1))
        old_card = _flip_card(old_txt, bw, bh, rad, s, key, card_hex, card_on)
        new_card = _flip_card(txt, bw, bh, rad, s, key, card_hex, card_on)
        card = _flip_anim_card(old_card, new_card, prog, s)
        composite_at(patch, card, int(round(tx)) - px0, int(round(y0)) - py0)
        if card_on:
            _flip_draw_seam(patch, tx - px0, y0 - py0, tw, th, s)
        if parts["meridiem"] and i == n - 1:
            draw_tracked(patch, parts["meridiem"], font("bold", int(round(13 * s))),
                         tx + tw - 22 * s - px0, y0 + 26 * s - py0,
                         color=accent, alpha=0.95, tracking=2.0 * s, halign="right", valign="middle")
        patches.append((px0, py0, px1, py1, patch))
    return patches


def _flip_draw_frame(W, H, s, text_hex, card_hex, accent, card_on, key, parts, date_s, pairs, count, hover,
                     show_date, n, cw, ch, gap, pad_top, ds, meta, c, ui, skip=()):
    """绘制翻页主题的完整静态画面；skip 中的牌位只保留投影、不画牌面与中缝。

    翻页动画帧复用缓存底图（skip 掉正在翻动的那张牌），每帧只需在底图上合成一张
    翻页牌并补画中缝，避免每帧重复合成投影/其余牌/日期，把单帧耗时从 ~30ms 压到 ~4ms。
    """
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    x0 = (W - (n * cw + (n - 1) * gap) * s) / 2.0
    y0 = pad_top * s
    tw, th, rad = cw * s, ch * s, 16.0 * s
    bw, bh = max(1, int(round(tw))), max(1, int(round(th)))
    for i, txt in enumerate(pairs):
        tx = x0 + i * (cw + gap) * s
        if card_on:
            rounded_shadow(img, (tx, y0, tw, th), rad, 16 * s, (0, 9 * s), "#000000", 0.34)
        if i in skip:
            continue
        card = _flip_card(txt, bw, bh, rad, s, key, card_hex, card_on)
        composite_at(img, card, int(round(tx)), int(round(y0)))
        if card_on:
            _flip_draw_seam(img, tx, y0, tw, th, s)
        if parts["meridiem"] and i == n - 1:
            draw_tracked(img, parts["meridiem"], font("bold", int(round(13 * s))), tx + tw - 22 * s, y0 + 26 * s,
                         color=accent, alpha=0.95, tracking=2.0 * s, halign="right", valign="middle")

    _zone_time(x0, y0, (n * cw + (n - 1) * gap) * s, th)
    global _TODO_ANCHOR
    _TODO_ANCHOR = None
    if show_date:
        dkey = date_font_key(c, "cn", date_s)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.78)
        dy = y0 + th + 24 * s + 28 * ds * s / 2
        total_w = (n * cw + (n - 1) * gap) * s
        # 待办入口（常驻小加号徽章）放在日期文字右侧、与日期垂直居中：先为它预留“徽章直径 + 间距 +
        # 右边距”的宽度，日期字号与对齐都在减去预留后的区间内排版，保证徽章不压日期、不被画布裁切。
        l = max(0.85, float(s))
        show_entry = not (c.get("hide_todo_entry") or c.get("fixed_mode"))
        D_todo = max(16, int(round(22 * l)))
        # 日期底衬胶囊比文字左右各宽 12s：开启底衬时间距再加上它，徽章紧贴胶囊外缘而不是压在胶囊上
        gap_todo = _date_pill_pad_x(c, s) + 6.0 * l
        edge_r = float(W) - 10.0 * l                      # 徽章右缘上限（避开最外 6l 羽化带）
        date_lim = edge_r - D_todo - gap_todo             # 日期墨迹右缘上限
        mode = c.get("date_align") if c.get("date_align") in ("left", "center", "right") else "center"
        if show_entry:
            # 左/右对齐时给日期留出徽章宽度，右对齐的徽章直接贴到画布右边距上。
            pw_res = _todo_geometry(99, l, W, H)["pw"]
            if mode == "center":
                # r36：居中时以“日期墨迹本身居中于画布中线”排版（徽章作为后缀紧贴右侧），
                # 不再把「日期 + 徽章」作为整体居中导致日期偏左。字号上限两侧对称预留
                # 「间距 + 悬停胶囊（最坏“待办 · 99+”）宽」：日期居中后徽章右侧仍能整枚
                # 容纳悬停胶囊且不出画布，悬停向右展开不压日期（窄窗只收紧字号，不左移日期）。
                max_w = float(W) - 20.0 * l - 2.0 * (gap_todo + pw_res)
            else:
                max_w = date_lim - x0
        else:
            pw_res = D_todo
            max_w = total_w * 0.86
        df, dsz, dtr = _fit_date_font(dkey, date_s, 20 * s * ds, max_w=max(40.0, max_w), tracking_ratio=0.06)
        dw = tracked_width(df, date_s, dtr)
        # 末字墨迹宽度：draw_tracked 按字符 advance + 字距排布，末字墨迹右缘 = dx + dw - adv_last + ink_r
        try:
            _l, _, _r, _ = df.getbbox(date_s[-1])
            ink_r = float(_r)
        except Exception:
            ink_r = df.getlength(date_s[-1])
        try:
            adv_last = float(df.getlength(date_s[-1]))
        except Exception:
            adv_last = ink_r
        ink_w = dw - adv_last + ink_r
        if mode == "center":
            # r36：日期墨迹本身以画布中线居中（闹钟胶囊在日期正下方也随日期居中）；
            # 徽章仅作为日期后缀紧贴右侧，悬停预留已在字号上限里考虑，不再左移日期。
            dx = float(W) / 2.0 - ink_w / 2.0
            if show_entry:
                # r36：日期墨迹恒以画布中线居中（胶囊在日期正下方随之居中）；仅在极小窗口
                # 连徽章都放不下时才把整组左移最小必要量，保证徽章不越出右边距、日期不出画布。
                grp_w = ink_w + gap_todo + D_todo
                # 整组都放不下（极小画布）时退回整组居中对称溢出，避免日期被单向推到画布外侧。
                dx = max(10.0 * l, min(dx, max(edge_r - grp_w, float(W) / 2.0 - grp_w / 2.0)))
            ax = dx + ink_w + gap_todo
        elif mode == "right":
            dx = (date_lim - ink_w) if show_entry else _date_x("right", "center", x0, x0 + total_w, dw)
            ax = dx + ink_w + gap_todo
        else:
            dx = x0
            ax = dx + ink_w + gap_todo
        _date_pill(img, c, dx, dy, dw, df, s)
        _note_date(c, dx, dy, dw, df, s)
        # 轻微落影：翻页牌是深色玻璃，日期又常叠在亮壁纸上，垫一层极淡暗影保证浅色壁纸里也清晰
        draw_tracked(img, date_s, df, dx + 1.0 * s, dy + 2.0 * s, color="#000000", alpha=0.30 * dalpha,
                     tracking=dtr, halign="left", valign="middle")
        draw_tracked(img, date_s, df, dx, dy, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
        _TODO_ANCHOR = (min(ax, edge_r - D_todo), dy)

    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    _TODO_ANCHOR = None
    return img, hs


# 翻页动画底图缓存：key -> {"base": 跳过翻动牌的底图, "hs": 热区, "zones": 区域表}
_FLIP_SCENES: "OrderedDict[tuple, dict]" = OrderedDict()
_FLIP_SCENES_MAX = 3


def _theme_flip(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None, flip_anim=None,
                flip_patches_only=False) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    n = 3 if show_sec else 2
    cw, ch, gap, pad, pad_top = 236.0, 300.0, 22.0, 24.0, 22.0
    ds = date_scale(c)
    # 日期块下方固定预留一条胶囊带（26px 设计值）：定时/闹钟胶囊（place="under"）就地画在
    # 日期正下方，和圆盘类主题一样不因有无定时任务而改变画布高度，也不回退到底部追加带。
    date_block = (28.0 * ds + 26.0 + 26.0) if show_date else 10.0
    DW = n * cw + (n - 1) * gap + 2 * pad
    DH = pad_top + ch + date_block + 20.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    text_hex = c["text_color"] or "#F4F2EC"
    card_hex = c["text_color"] or None  # None 表示数字使用默认暖白渐变
    accent = c["accent_color"] or meta["accent"]
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "bold"
    pairs = [parts["hh"], parts["mm"]] + ([parts["ss"]] if show_sec else [])
    prev_pairs = None
    prog = 0.0
    if flip_anim is not None:
        try:
            prev_pairs, prog = flip_anim
            prog = max(0.0, min(1.0, float(prog)))
            prev_pairs = list(prev_pairs) if prev_pairs is not None else None
        except Exception:
            prev_pairs, prog = None, 0.0
    anim_idx = []
    if prev_pairs is not None and 0.0 <= prog < 1.0:
        for i, txt in enumerate(pairs):
            old_txt = prev_pairs[i] if i < len(prev_pairs) else txt
            if old_txt != txt:
                anim_idx.append(i)

    args = (W, H, s, text_hex, card_hex, accent, card_on, key, parts, date_s, pairs, count, hover,
            show_date, n, cw, ch, gap, pad_top, ds, meta, c, ui)
    if not anim_idx:
        img, hs = _flip_draw_frame(*args, skip=())
        return _finish(img, hs, meta, s)

    skip = tuple(anim_idx)
    scene_key = (
        W, H, round(float(s), 5), text_hex, card_hex, accent, bool(card_on), key,
        tuple(pairs), tuple(skip), date_s, bool(show_date), int(count), bool(hover),
        c.get("font"), c.get("text_color"), c.get("accent_color"), c.get("card"),
        c.get("date_size"), c.get("date_align"), c.get("date_font"), c.get("date_color"),
        bool(c.get("todo_entry_solid_always")),
        c.get("date_alpha", 100), bool(c.get("date_pill")), c.get("date_format"),
        c.get("date_template") or "", bool(c.get("show_weekday", True)), bool(c.get("show_lunar")),
        parts.get("meridiem") or "", round(_FG_MUL, 3), round(_BG_MUL, 3), _TODO_AT_LEFT,
        bool(c.get("hide_todo_entry")), bool(c.get("fixed_mode")),
    )
    scene = _FLIP_SCENES.get(scene_key)
    if scene is None:
        base, hs = _flip_draw_frame(*args, skip=skip)
        scene = {"base": base, "hs": hs, "zones": dict(_ZONES)}
        try:
            _FLIP_SCENES[scene_key] = scene
            _FLIP_SCENES.move_to_end(scene_key)
            while len(_FLIP_SCENES) > _FLIP_SCENES_MAX:
                _FLIP_SCENES.popitem(last=False)
        except Exception:
            logging.debug("flip scene cache store failed", exc_info=True)
    else:
        _FLIP_SCENES.move_to_end(scene_key)
    _ZONES.clear()
    _ZONES.update(scene["zones"])
    base = scene["base"]
    if flip_patches_only:
        # 专注大屏：只返回“翻动牌局部更新块”，不合成整张时钟帧（省掉整帧 copy / 整块刷新）
        res = _finish(base, scene["hs"], meta, s)
        res.flip_patches = _flip_anim_patches(
            W, H, s, accent, card_on, key, card_hex, parts, pairs, prev_pairs, prog,
            n, cw, ch, gap, pad_top, base, anim_idx)
        return res
    frame = base.copy()
    x0 = (W - (n * cw + (n - 1) * gap) * s) / 2.0
    y0 = pad_top * s
    tw, th, rad = cw * s, ch * s, 16.0 * s
    bw, bh = max(1, int(round(tw))), max(1, int(round(th)))
    for i in anim_idx:
        txt = pairs[i]
        old_txt = prev_pairs[i] if i < len(prev_pairs) else txt
        tx = x0 + i * (cw + gap) * s
        old_card = _flip_card(old_txt, bw, bh, rad, s, key, card_hex, card_on)
        new_card = _flip_card(txt, bw, bh, rad, s, key, card_hex, card_on)
        card = _flip_anim_card(old_card, new_card, prog, s)
        composite_at(frame, card, int(round(tx)), int(round(y0)))
        if card_on:
            _flip_draw_seam(frame, tx, y0, tw, th, s)
        if parts["meridiem"] and i == n - 1:
            draw_tracked(frame, parts["meridiem"], font("bold", int(round(13 * s))), tx + tw - 22 * s, y0 + 26 * s,
                         color=accent, alpha=0.95, tracking=2.0 * s, halign="right", valign="middle")
    return _finish(frame, scene["hs"], meta, s)


# ===========================================================================
# 16. 点阵 DOT MATRIX —— 平黑卡片 + Doto 点阵数字 + 一抹红
# ===========================================================================
def _theme_dot(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 836.0, 344.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    text_hex = c["text_color"] or "#F2F2F2"
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "doto"
    box = (14 * s, 10 * s, 808 * s, 320 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 26 * s

    if card_on:
        rounded_shadow(img, box, rad, 18 * s, (0, 10 * s), "#000000", 0.38)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#1B1B1E"), (0.45, "#0D0D0E"), (1.0, "#060607")], "d")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        # 极细的白色描边与顶部高光，保持“平黑瓷砖”的克制感
        _card_gloss(card, int(rad), top_a=0.10, top_h=0.26, bottom_shade=0.24, bottom_h=0.28, tint="#FFFFFF")
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255,
                                             width=max(1, int(1.2 * s)))
        card.alpha_composite(mask_layer(om, "#FFFFFF", 0.11))
        _inner_stroke(card, int(rad), s, "#FFFFFF", 0.045, 1.0, 2.2)
        _card_composite(img, card, bx, by)
    else:
        soft_glow(img, (W * 0.5, H * 0.55), (W * 0.9, H * 0.9), accent, 0.10, 2.0)

    px = bx + 40 * s
    py = by + 34 * s
    right_x = bx + bw - 40 * s
    # 顶部：点阵标识 + 星期
    _circle(img, px + 5 * s, py, 4.5 * s, fill=accent, fill_a=0.98)
    draw_tracked(img, "DESK//DOT", font("monob", int(round(12.5 * s))), px + 20 * s, py, color=text_hex,
                 alpha=0.82, tracking=2.6 * s, halign="left", valign="middle")
    wd_cn = "星期" + "一二三四五六日"[now.weekday()]
    _draw_seq_tracked(img, [
        (WEEKDAY_FULL_EN[now.weekday()] + "  /  ", "monob", 11.5 * s, text_hex, 0.50),
        (wd_cn, "cnb", 12.0 * s, text_hex, 0.62),
    ], right_x, py, tracking=2.0 * s, halign="right")

    # 主时间：Doto 点阵数字；冒号用强调红圆点
    t_top = py + 38 * s
    sec_reserve = 118 * s if show_sec else 0.0
    max_w = (right_x - px) - sec_reserve
    f_main, _ = fit_digits_font(key, "HH:MM", 196 * s, max_w=max_w, max_h=142 * s)
    # 手动排版：HH 红点 MM，让冒号颜色可控
    hh, mm = parts["hh"], parts["mm"]
    colon_w = f_main.getlength(":") * 0.72
    w_hh, w_mm = f_main.getlength(hh), f_main.getlength(mm)
    total_w = w_hh + colon_w + w_mm
    tx = px - 2 * s
    rl, rt, rr, rb = f_main.getbbox("0123456789")
    base_y = t_top - rt
    dot_stops = None if c["text_color"] else _text_stops(text_hex, hi=0.16, lo=0.26)
    render_text(img, hh, f_main, tx, t_top, color=text_hex, stops=dot_stops, grad_dir="v", halign="left",
                valign="top", ref="0123456789",
                shadow=("#000000", 0.45, 8 * s, (0, 4 * s)) if not card_on else None)
    ccx = tx + w_hh + colon_w / 2
    cy_mid = base_y + (rt + rb) / 2
    dot_r = max(3.0 * s, f_main.size * 0.075)
    _circle(img, ccx, cy_mid - dot_r * 1.7, dot_r, fill=accent, fill_a=0.98)
    _circle(img, ccx, cy_mid + dot_r * 1.7, dot_r, fill=accent, fill_a=0.98)
    render_text(img, mm, f_main, tx + w_hh + colon_w, t_top, color=text_hex, stops=dot_stops, grad_dir="v",
                halign="left", valign="top",
                ref="0123456789", shadow=("#000000", 0.45, 8 * s, (0, 4 * s)) if not card_on else None)
    t_right = tx + total_w
    t_bottom = base_y + rb
    if show_sec:
        fsec, _ = fit_digits_font(key, "HH", 66 * s, max_h=56 * s)
        sx_ = min(t_right + 20 * s, right_x - 70 * s)
        render_text(img, parts["ss"], fsec, sx_, t_bottom - 2 * s, color=accent, halign="left", valign="bottom",
                    ref="0123456789")
        t_right = max(t_right, sx_ + fsec.getlength(parts["ss"]))
        _zone_time(tx, base_y + rt, t_right - tx, t_bottom - (base_y + rt))
    else:
        _zone_time(tx, base_y + rt, total_w, rb - rt)
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("monob", int(round(13 * s))), right_x, t_top + 10 * s,
                     color=accent, alpha=0.95, tracking=2.2 * s, halign="right", valign="middle")

    # 日期 + 60 点进度
    if show_date:
        ds = date_scale(c)
        dkey = date_font_key(c, "cnb" if _has_cjk(date_s) else "monob", date_s)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.80)
        d_top = by + bh - 76 * s
        # 待办入口：日期行最右端（与日期同高、右缘对齐 right_x），60 点进度在其下方，互不重叠
        todo_show_dot = _todo_show_entry(c)
        todo_res_dot = _todo_date_reserve(c, s, 2.0)[1] if todo_show_dot else 0.0
        avail_w = (right_x - px) - 120 * s - todo_res_dot
        df, dsz, dtr = _fit_date_font(dkey, date_s, (14.0 if _is_cjk_key(dkey) else 15.5) * s * ds,
                                      max_w=max(40.0, avail_w), tracking_ratio=0.05)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, right_x - todo_res_dot, dw)
        _date_pill(img, c, dx, d_top, dw, df, s)
        _note_date(c, dx, d_top, dw, df, s)
        draw_tracked(img, date_s, df, dx, d_top, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
        if todo_show_dot:
            _todo_place_right(c, s, W, right_x, d_top)
    bars_y = by + bh - 34 * s
    n_bars = 60
    step = (right_x - px - 4 * s) / float(n_bars)
    active_n = int(round((now.second if show_sec else day_progress(now) * 60)))
    active_n = max(0, min(n_bars, active_n))
    for i in range(n_bars):
        cx_ = px + i * step + 1.5 * s
        col = accent if i < active_n else text_hex
        a = 0.96 if i < active_n else 0.15
        _circle(img, cx_, bars_y, max(1.1 * s, 1.6 * s), fill=col, fill_a=a)
    draw_tracked(img, f"{now.second:02d}/60" if show_sec else f"{int(day_progress(now) * 100):02d}%",
                 font("monob", int(round(10.5 * s))), right_x, bars_y, color=text_hex, alpha=0.48,
                 tracking=1.2 * s, halign="right", valign="middle")

    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 17. 掌机 LCD —— 橄榄绿点阵屏，复古掌机
# ===========================================================================
def _theme_lcd(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 840.0, 360.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    ink = c["text_color"] or "#0F380F"
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "doto"
    box = (14 * s, 10 * s, 812 * s, 336 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 26 * s
    screen_on = card_on
    if card_on:
        rounded_shadow(img, box, rad, 18 * s, (0, 10 * s), "#000000", 0.38)
        card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        g = gradient_rgb(bw, bh, [(0.0, "#414840"), (0.5, "#2A2F28"), (1.0, "#1D211C")], "d")
        card.alpha_composite(mask_layer(rounded_mask(bw, bh, int(rad)), a=0.84, grad=g))
        # 内屏：经典 DMG 橄榄绿，圆角内嵌。先把外壳在内屏区域整块挖空，再按 0.86 单独合成：
        # 内屏与外壳不再叠加成近不透明（旧版 1-(1-.88)(1-.90)≈0.99），整块玻璃屏统一半透、透出壁纸
        ix, iy = int(18 * s), int(18 * s)
        iw, ih = bw - 2 * ix, bh - 2 * iy
        scr_mask = rounded_mask(iw, ih, int(12 * s))
        cut = Image.new("L", (bw, bh), 255)
        cut.paste(0, (ix, iy), scr_mask)
        card.putalpha(ImageChops.multiply(card.getchannel("A"), cut))
        scr = gradient_rgb(iw, ih, [(0.0, "#B6CE4E"), (0.45, "#9BBC0F"), (1.0, "#86A80C")], "d")
        scr_layer = mask_layer(scr_mask, a=0.86, grad=scr)
        card.alpha_composite(scr_layer, (ix, iy))
        # 点阵网格 + 扫描线，增加掌机 LCD 的像素颗粒感
        grid = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        step = max(4, int(round(5 * s)))
        for gx in range(0, iw, step):
            gd.line([(gx, 0), (gx, ih)], fill=rgba("#0F380F", 0.045), width=1)
        for gy in range(0, ih, step):
            gd.line([(0, gy), (iw, gy)], fill=rgba("#0F380F", 0.045), width=1)
        grid.putalpha(ImageChops.multiply(grid.getchannel("A"), rounded_mask(iw, ih, int(12 * s))))
        card.alpha_composite(grid, (ix, iy))
        # 屏幕内阴影（上沿与左沿略暗）
        soft_glow(card, (ix + iw * 0.5, iy - ih * 0.15), (iw * 1.1, ih * 0.5), "#0A1206", 0.22, 1.8)
        # 玻璃屏反光：上沿一条斜向高光带 + LCD 网格下的底部压暗
        refl = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        rd = ImageDraw.Draw(refl)
        rd.polygon([(0, 0), (iw * 0.46, 0), (iw * 0.30, ih * 0.34), (0, ih * 0.46)], fill=rgba("#FFFFFF", 0.075))
        rd.polygon([(iw * 0.52, 0), (iw * 0.60, 0), (iw * 0.42, ih * 0.34), (iw * 0.34, ih * 0.34)],
                   fill=rgba("#FFFFFF", 0.045))
        refl.putalpha(ImageChops.multiply(refl.getchannel("A"), rounded_mask(iw, ih, int(12 * s))))
        card.alpha_composite(refl, (ix, iy))
        soft_glow(card, (ix + iw * 0.5, iy + ih * 1.12), (iw * 1.06, ih * 0.42), "#3E5206", 0.30, 1.7)
        # 屏框压槽：内屏四周一圈暗线
        rim = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(rim).rounded_rectangle((ix - 1, iy - 1, ix + iw, iy + ih), radius=int(12 * s), outline=255,
                                              width=max(1, int(round(2.0 * s))))
        card.alpha_composite(mask_layer(rim, "#0B0F07", 0.55))
        # 外壳：顶部受光 + 底部暗角
        _card_gloss(card, int(rad), top_a=0.10, top_h=0.16, bottom_shade=0.26, bottom_h=0.20, tint="#F2F7E4")
        # 外框描边 + 指示灯
        om = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(om).rounded_rectangle((1, 1, bw - 2, bh - 2), radius=int(rad), outline=255,
                                             width=max(1, int(1.6 * s)))
        card.alpha_composite(mask_layer(om, "#FFFFFF", 0.12))
        _inner_stroke(card, int(rad), s, "#FFFFFF", 0.055, 1.0, 2.6)
        _card_composite(img, card, bx, by)
        _circle(img, bx + 34 * s, by + bh - 20 * s, 3.4 * s, fill=accent, fill_a=0.95)
        draw_tracked(img, "POWER", font("monob", int(round(8.5 * s))), bx + 44 * s, by + bh - 20 * s,
                     color="#E7F2C4", alpha=0.55, tracking=1.6 * s, halign="left", valign="middle")
        px, py = bx + ix + 28 * s, by + iy + 28 * s
        right_x = bx + ix + iw - 28 * s
        bottom_y = by + iy + ih - 26 * s
    else:
        px, py = 46 * s, 40 * s
        right_x = W - 46 * s
        bottom_y = H - 36 * s

    # 顶部标签
    draw_tracked(img, "DOT MATRIX CLOCK", font("monob", int(round(10.5 * s))), px, py, color=ink, alpha=0.62,
                 tracking=2.6 * s, halign="left", valign="middle")
    wd_cn = "星期" + "一二三四五六日"[now.weekday()]
    _draw_seq_tracked(img, [
        (f"{WEEKDAY_FULL_EN[now.weekday()]}  ", "monob", 10.5 * s, ink, 0.55),
        (wd_cn, "cnb", 11.0 * s, ink, 0.68),
    ], right_x, py, tracking=2.0 * s, halign="right")

    # 主时间
    t_top = py + 34 * s
    sec_reserve = 108 * s if show_sec else 0.0
    f_main, _ = fit_digits_font(key, "HH:MM", 198 * s, max_w=(right_x - px) - sec_reserve, max_h=146 * s,
                         ref="0123456789")
    lcd_stops = None if c["text_color"] else _text_stops(ink, hi=0.10, lo=0.16)
    t_ink = render_text(img, parts["hm"], f_main, px - 2 * s, t_top, color=ink, stops=lcd_stops, grad_dir="v",
                        halign="left", valign="top", ref="0123456789")
    t_right, t_bottom = t_ink[2], t_ink[3]
    if show_sec:
        fsec, _ = fit_digits_font(key, "HH", 64 * s, max_h=52 * s)
        sx_ = min(t_right + 18 * s, right_x - 62 * s)
        render_text(img, parts["ss"], fsec, sx_, t_bottom, color=ink, alpha=0.86, halign="left", valign="bottom",
                    ref="0123456789")
        draw_tracked(img, "SEC", font("monob", int(round(9.5 * s))), sx_ + 1 * s, t_bottom + 14 * s,
                     color=ink, alpha=0.55, tracking=2.0 * s, halign="left", valign="middle")
        _zone_time(px - 2 * s, t_top, (sx_ + 64 * s) - (px - 2 * s), t_bottom - t_top)
    else:
        _zone_time(px - 2 * s, t_top, t_right - (px - 2 * s), t_bottom - t_top)
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("monob", int(round(12 * s))), right_x, t_top + 8 * s,
                     color=ink, alpha=0.82, tracking=2.0 * s, halign="right", valign="middle")

    # 日期
    if show_date:
        ds = date_scale(c)
        dkey = date_font_key(c, "cnb" if _has_cjk(date_s) else "monob", date_s)
        dcol = c["date_color"] or ink
        dalpha = _date_alpha(c, 0.88)
        d_y = bottom_y - 20 * s
        # 待办入口：日期行右端（电量格左侧、与日期同高），预留徽章宽度后日期在余下区间排版
        todo_show_lcd = _todo_show_entry(c)
        todo_res_lcd = _todo_date_reserve(c, s, 2.0)[1] if todo_show_lcd else 0.0
        date_lim_l = right_x - 140 * s
        avail_w = (date_lim_l - px) - todo_res_lcd
        df, dsz, dtr = _fit_date_font(dkey, date_s, (14.0 if _is_cjk_key(dkey) else 15.0) * s * ds,
                                      max_w=max(40.0, avail_w), tracking_ratio=0.04)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, date_lim_l - todo_res_lcd, dw)
        _date_pill(img, c, dx, d_y, dw, df, s)
        _note_date(c, dx, d_y, dw, df, s)
        draw_tracked(img, date_s, df, dx, d_y, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
        if todo_show_lcd:
            _todo_place_right(c, s, W, date_lim_l, d_y)

    # 右下角电量/进度格（掌机风）
    segs, seg_w, seg_h, seg_gap = 6, 12 * s, 8 * s, 3 * s
    sx0 = right_x - segs * seg_w - (segs - 1) * seg_gap
    sy0 = bottom_y - seg_h / 2 - 8 * s
    pct = now.second / 60.0 if show_sec else day_progress(now)
    filled = max(1, int(round(pct * segs))) if pct > 0.001 else 0
    for i in range(segs):
        on = i < filled
        paste_rounded(img, (sx0 + i * (seg_w + seg_gap), sy0, seg_w, seg_h), 1.6 * s, ink,
                      a=0.86 if on else 0.16)
    draw_tracked(img, f"{int(pct * 100):02d}%", font("monob", int(round(10 * s))), right_x, sy0 + seg_h + 12 * s,
                 color=ink, alpha=0.62, tracking=1.4 * s, halign="right", valign="middle")

    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 18. 夜航 STANDBY —— NASA 夜景地球卡片 + 待机屏大字
# ===========================================================================
from dc_paths import RES_DIR

_EARTH_ASSET = RES_DIR / "assets" / "earthatnight.jpg"


@lru_cache(maxsize=8)
def _standby_card_bg(w: int, h: int, rad: int) -> Image.Image:
    """夜景地球背景卡（NASA/NOAA 公有领域素材），按卡片尺寸裁剪并压暗边缘；失败时回退渐变。"""
    w, h = max(2, int(w)), max(2, int(h))
    try:
        im = Image.open(_EARTH_ASSET).convert("RGB")
        sc = max(w / float(im.width), h / float(im.height))
        nw, nh = max(w, int(round(im.width * sc))), max(h, int(round(im.height * sc)))
        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
        left, top = (nw - w) // 2, (nh - h) // 2
        im = im.crop((left, top, left + w, top + h))
        # 稍微提亮并偏蓝，保证城市灯光细节可见
        im = Image.blend(im, Image.new("RGB", (w, h), "#0B2244"), 0.10)
        base = im
    except Exception:
        base = gradient_rgb(w, h, [(0.0, "#0D2442"), (0.5, "#07162C"), (1.0, "#02060F")], "d")
    card = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    card.alpha_composite(mask_layer(rounded_mask(w, h, int(rad)), a=0.86, grad=base))
    # 上下压暗，保证白色时间与日期在灯光密集处仍清晰
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    for y in range(h):
        t = y / max(1, h - 1)
        edge = abs(t - 0.5) * 2.0
        a = int(round(135 * (0.30 + 0.70 * (edge ** 1.6))))
        od.line([(0, y), (w, y)], fill=(2, 7, 18, a))
    ov.putalpha(ImageChops.multiply(ov.getchannel("A"), rounded_mask(w, h, int(rad))))
    card.alpha_composite(ov)
    # 地球边缘大气辉光（蓝色内发光）与顶部玻璃反光
    _card_gloss(card, int(rad), top_a=0.10, top_h=0.30, tint="#BFE0FF")
    rim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    soft_glow(rim, (w * 0.5, h * 0.52), (w * 0.92, h * 0.92), "#3D7BFF", 0.10, 2.2)
    m_ = rounded_mask(w, h, int(rad))
    inner = rounded_mask(max(1, w - 14), max(1, h - 14), max(1, int(rad) - 7))
    inner_canvas = Image.new("L", (w, h), 0)
    inner_canvas.paste(inner, (7, 7))
    ring = ImageChops.subtract(m_, inner_canvas)
    rim.putalpha(ImageChops.multiply(rim.getchannel("A"), ring))
    card.alpha_composite(rim)
    om = Image.new("L", (w, h), 0)
    ImageDraw.Draw(om).rounded_rectangle((1, 1, w - 2, h - 2), radius=int(rad), outline=255, width=max(1, int(1.4)))
    card.alpha_composite(mask_layer(om, "#FFFFFF", 0.20))
    return card


def _theme_standby(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    show_sec = bool(c["show_seconds"])
    show_date = bool(c["show_date"])
    parts = _clock_time_parts(now, c)
    date_s = _date_str(c, now.date())
    DW, DH = 832.0, 356.0
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    accent = c["accent_color"] or meta["accent"]
    text_hex = c["text_color"] or "#FFFFFF"
    card_on = c["card"] != "off"
    key = OVERRIDE_FONTS.get(c["font"]) or "semi"
    box = (12 * s, 10 * s, 808 * s, 332 * s)
    bx, by, bw, bh = [int(round(v)) for v in box]
    rad = 34 * s

    if card_on:
        rounded_shadow(img, box, rad, 20 * s, (0, 12 * s), "#000000", 0.40)
        bg = _standby_card_bg(bw, bh, int(rad))
        _card_composite(img, bg, bx, by)
    else:
        soft_glow(img, (W * 0.5, H * 0.55), (W * 0.9, H * 0.9), "#2C6BFF", 0.18, 1.9)

    px = bx + 44 * s
    py = by + 38 * s
    right_x = bx + bw - 44 * s

    # 顶部：日期/星期（待机屏小字）
    if show_date:
        ds = date_scale(c)
        dkey = date_font_key(c, "cnb" if _has_cjk(date_s) else "bold", date_s)
        dcol = c["date_color"] or text_hex
        dalpha = _date_alpha(c, 0.86)
        df, dsz, dtr = _fit_date_font(dkey, date_s, 15.5 * s * ds, max_w=(right_x - px) * 0.72, tracking_ratio=0.05)
        dw = tracked_width(df, date_s, dtr)
        dx = _date_x(c.get("date_align"), "left", px, right_x, dw)
        # r27：夜航此前从未画底衬（开关无效）；补上与主题一致的深蓝玻璃胶囊 + 橙金描边
        _date_pill(img, c, dx, py, dw, df, s)
        draw_tracked(img, date_s, df, dx, py, color=dcol, alpha=dalpha, tracking=dtr, halign="left", valign="middle")
        _note_date(c, dx, py, dw, df, s)
    draw_tracked(img, "EARTH  ·  NIGHT LIGHTS", font("monob", int(round(10 * s))), right_x, py,
                 color=text_hex, alpha=0.55, tracking=2.2 * s, halign="right", valign="middle")

    # 主时间：待机屏大字，白色 + 柔和投影
    t_top = py + 42 * s
    sec_reserve = 132 * s if show_sec else 0.0
    f_main, _ = fit_digits_font(key, "HH:MM", 188 * s, max_w=(right_x - px) - sec_reserve, max_h=136 * s,
                         ref="0123456789")
    sb_stops = None if c["text_color"] else _text_stops(text_hex, hi=0.16, lo=0.20)
    t_ink = render_text(img, parts["hm"], f_main, px - 3 * s, t_top, color=text_hex, stops=sb_stops, grad_dir="v",
                        halign="left", valign="top",
                        ref="0123456789", shadow=("#000000", 0.50, 14 * s, (0, 6 * s)),
                        glow=("#6FA8FF", 0.12, 18 * s) if text_hex.upper() in ("#FFFFFF", "#FFF") else None)
    t_right, t_bottom = t_ink[2], t_ink[3]
    if show_sec:
        cw_, ch_ = 92 * s, 62 * s
        cx_ = min(t_right + 24 * s, right_x - cw_)
        cy_ = t_bottom - ch_ - 4 * s
        paste_rounded(img, (cx_, cy_, cw_, ch_), 18 * s, accent, a=0.20, outline=accent, outline_a=0.55,
                      outline_w=max(1, int(1.2 * s)))
        fsec, _ = fit_digits_font(key, "HH", 40 * s, max_w=cw_ - 16 * s, max_h=ch_ - 16 * s)
        render_text(img, parts["ss"], fsec, cx_ + cw_ / 2, cy_ + ch_ / 2, color="#FFFFFF", halign="center",
                    valign="middle", ref="0123456789")
        _zone_time(px - 3 * s, t_top, (cx_ + cw_) - (px - 3 * s), max(1.0, cy_ + ch_ - t_top))
    else:
        _zone_time(px - 3 * s, t_top, max(1.0, t_right - (px - 3 * s)), max(1.0, t_bottom - t_top))
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("bold", int(round(14 * s))), right_x, t_top + 10 * s,
                     color=accent, alpha=0.95, tracking=2.6 * s, halign="right", valign="middle")

    # 底部：当日进度条 + 来源署名
    bar_y = by + bh - 46 * s
    prog = day_progress(now)
    _fade_line(img, px, bar_y, (right_x - px) - 96 * s, max(1, int(2.4 * s)), "#FFFFFF", 0.12, 0.30)
    paste_rounded(img, (px, bar_y - 1.2 * s, max(4 * s, ((right_x - px) - 96 * s) * prog), 2.4 * s), 1.2 * s,
                  accent, a=0.96)
    draw_tracked(img, "NASA / NOAA", font("monob", int(round(8.5 * s))), right_x, bar_y,
                 color="#FFFFFF", alpha=0.42, tracking=1.4 * s, halign="right", valign="middle")

    # 待办入口：收进夜景地球卡片右下圆角内侧（进度条与署名下方留白），不压日期/进度/署名
    _todo_place_inside(c, s, W, 786, 318)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# ===========================================================================
# 圆形表盘主题：经典指针 / 极简圆环 / 复古圆盘
# 日期统一放在表盘正下方，提醒胶囊由 render_clock 主入口自动追加到日期下方，
# 因此日期 + 胶囊在圆形皮肤上自然纵向排布，与其它主题的排版习惯一致。
# ===========================================================================
def _polar(cx: float, cy: float, r: float, deg: float) -> tuple[float, float]:
    """表盘极坐标：0° 指向 12 点，顺时针递增。"""
    rad = math.radians(deg - 90.0)
    return cx + r * math.cos(rad), cy + r * math.sin(rad)


def _watch_ticks(img: Image.Image, cx: float, cy: float, R: float, s: float,
                 main_color: str, minor_color: str, main_w: float = 3.0,
                 minor_w: float = 1.1, main_a: float = 0.95, minor_a: float = 0.5) -> None:
    """60 个分钟刻度 + 12 个主刻度。"""
    for m in range(60):
        ang = m * 6.0
        main = m % 5 == 0
        r0 = R * (0.915 if main else 0.955)
        r1 = R * 0.982
        x1, y1 = _polar(cx, cy, r0, ang)
        x2, y2 = _polar(cx, cy, r1, ang)
        _line(img, x1, y1, x2, y2, main_color if main else minor_color,
              main_a if main else minor_a,
              max(1, int(round((main_w if main else minor_w) * s))))


def _watch_numerals(img: Image.Image, cx: float, cy: float, R: float, s: float,
                    labels: list[str], key: str, color: str, alpha: float = 0.95) -> None:
    """在表盘 12 个方位画数字 / 罗马数字标签。"""
    for i, label in enumerate(labels):
        if not label:
            continue
        x, y = _polar(cx, cy, R * 0.78, i * 30.0)
        f = font(key, max(6, int(round(24 * s))))
        render_text(img, label, f, x, y, color=color, alpha=alpha, halign="center", valign="middle")


def _watch_hand(img: Image.Image, cx: float, cy: float, deg: float, length: float,
                width: float, color: str, alpha: float = 0.98) -> None:
    x, y = _polar(cx, cy, length, deg)
    _line(img, cx, cy, x, y, color, alpha, max(1, int(round(width))))


def _watch_center(img: Image.Image, cx: float, cy: float, r: float, color: str,
                  ring: str = "#000000", s: float = 1.0) -> None:
    _circle(img, cx, cy, r, fill=color, fill_a=0.98,
            outline=ring, outline_a=0.85, outline_w=max(1.0, 1.2 * s))


def _watch_date_row(img: Image.Image, c: dict, meta: dict, cx: float, y: float, s: float,
                    date_s: str, dark: bool = True) -> None:
    """在表盘正下方绘制日期 + 右侧待办入口（同一行），并登记日期热区。

    待办入口统一到日期右侧（复用 _TODO_ANCHOR），徽章恒贴在日期右侧、垂直居中。
    r36 起居中模式以“日期墨迹本身”对齐表盘中线（徽章仅作右侧后缀），字号上限按
    两侧对称预留；左/右对齐仍整体贴边排版。
    悬停胶囊由 _todo_geometry 依锚点自动选右/左展开（右侧放不下向左），不压日期。
    dark=True（深色表盘）与 dark=False（浅色复古盘）都只在 date_pill 开关开启时才画底衬，
    外观由 _DATE_PILL_STYLES 按主题决定（复古 = 米色珐琅釉面胶囊）；未开底衬时日期只有
    一层淡淡的落影保证可读，画布预算同步收紧（见 _round_date_metrics）。
    """
    ds = date_scale(c)
    dkey = date_font_key(c, "cnl", date_s)
    W = img.width
    l = max(0.85, float(s))
    show_entry = _todo_show_entry(c)
    D_todo = _todo_dims(s)[1]
    # 视觉间距：底衬开启时徽章让出胶囊外扩的横向留白（每侧 pad_x·s），再留 8l；
    # 未开底衬时徽章与日期墨迹只留 8l。
    pill_pad = _date_pill_pad_x(c, s)
    gap_todo = pill_pad + 8.0 * l
    # 内容安全区（避开最外 6l 羽化带）；底衬开启时再让出胶囊外扩的 pad_x（r27：圆皮画布较窄，
    # 左/右对齐或超大字号下底衬不再顶到羽化带 / 越出画布）
    safe = 10.0 * l + pill_pad
    edge_l, edge_r = safe, W - safe
    total_w = edge_r - edge_l
    block_extra = (gap_todo + D_todo) if show_entry else 0.0
    # 日期字号在“整体（日期+徽章）不超过画布安全宽度”内自适应。
    # r36：居中模式下日期墨迹本身对齐表盘中线，徽章后缀挂在墨迹右侧——墨迹左右余量对称，
    # 字号上限要按“两侧各留出间距 + 悬停胶囊宽”约束（居中后徽章右侧仍放得下悬停胶囊，
    # 悬停向右展开不压日期、不出画布）；左/右对齐时仍只扣一侧。
    _align = c.get("date_align") if c.get("date_align") in ("left", "center", "right") else "center"
    if _align == "center" and show_entry:
        # r36：圆皮居中时按两侧各留「间距 + 徽章直径」对称约束（total_w − 2·block_extra），
        # 日期墨迹本身即可真正对齐表盘中线；右侧放不下悬停胶囊时 _todo_geometry 自动向左展开。
        _reserve = 2.0 * block_extra
    else:
        _reserve = block_extra
    df, dsz, dtr = fit_tracked_font(dkey, date_s, 22.0 * s * ds, max_w=max(40.0, total_w - _reserve),
                                    tracking_ratio=0.09)
    dw = tracked_width(df, date_s, dtr)
    ink_w = _tracked_ink_w(df, date_s, dtr)
    block_w = ink_w + block_extra
    mode = c.get("date_align") if c.get("date_align") in ("left", "center", "right") else "center"
    if mode == "left":
        dx = edge_l
    elif mode == "right":
        dx = edge_r - block_w
    else:
        # r36：与翻页同一规则——居中时以“日期墨迹本身”对齐表盘中线（徽章作为后缀紧贴右侧），
        # 不再把「日期 + 徽章」整体居中导致日期偏左；仅当墨迹右侧放不下徽章（极小画布 /
        # 超大字号）时才把它左移最小必要量，保证徽章落在安全区内；若连整组都放不下
        # （极小画布日期超宽），退回整组居中对称溢出，避免日期被单向推到画布外侧。
        dx = cx - ink_w / 2.0
        if show_entry:
            lim = edge_r - block_w
            dx = min(dx, max(lim, cx - block_w / 2.0))
    dcol = c.get("date_color") or ("#E8EAF0" if dark else "#2B2118")
    dalpha = _date_alpha(c, 0.85)
    _note_date(c, dx, y, dw, df, s)
    # 徽章左缘锚在日期墨迹右侧（底衬留白 + 间距），垂直居中于日期文字；
    # 悬停胶囊由 _todo_geometry 依锚点自动选右/左展开（右侧放不下向左），始终夹在画布内。
    if show_entry:
        _set_todo_anchor(dx + ink_w + gap_todo, y, s, W)
    _date_pill(img, c, dx, y, dw, df, s)
    if dark:
        draw_tracked(img, date_s, df, dx + 1.5 * s, y + 2.5 * s, color="#000000", alpha=0.34 * dalpha,
                     tracking=dtr, halign="left", valign="middle")
        draw_tracked(img, date_s, df, dx, y, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")
    elif c.get("date_pill"):
        # 复古 + 底衬：深棕日期压在米色珐琅釉面上，无需额外描边/落影
        draw_tracked(img, date_s, df, dx, y, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")
    elif c.get("date_color"):
        # 复古无底衬但用户自定义了日期颜色：尊重自定义色，只补一层柔和落影托底
        draw_tracked(img, date_s, df, dx + 1.2 * s, y + 2.0 * s, color="#2A1D10", alpha=0.40 * dalpha,
                     tracking=dtr, halign="left", valign="middle")
        draw_tracked(img, date_s, df, dx, y, color=dcol, alpha=dalpha, tracking=dtr,
                     halign="left", valign="middle")
    else:
        # 复古无底衬（默认）：象牙白字 + 暖棕细描边（与表壳/朱砂印字同一套怀表墨色），
        # 深色 / 浅色 / 花哨壁纸上都不需要底衬也清晰——描边宽度随比例缩放。
        _outlined_tracked(img, date_s, df, dx, y, color="#F6ECD4", alpha=dalpha, tracking=dtr,
                          outline="#3A2816", outline_w=max(1.15, 1.25 * s))


_DIAL_CACHE: "OrderedDict[tuple, Image.Image]" = OrderedDict()


def _dial_base(key: tuple, build) -> Image.Image:
    """表盘静态层缓存：表圈 / 表盘明暗 / 刻度 / 数字这些与时间无关的部分只画一次，
    每秒刷新时直接拷贝底图再叠指针，避免 60 枚刻度与多层超采样圆每帧重绘。"""
    base = _DIAL_CACHE.get(key)
    if base is None:
        base = build()
        _DIAL_CACHE[key] = base
        while len(_DIAL_CACHE) > 6:
            _DIAL_CACHE.popitem(last=False)
    else:
        _DIAL_CACHE.move_to_end(key)
    return base.copy()


def _theme_classic(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    """经典圆盘：深色机械表盘 + 精工刻度 + 金属指针。

    r26：日期块整块落在表壳外缘之下（隔 _ROUND_DATE_GAP），画布随日期大小自适应增高；
    定时 / 闹钟胶囊在日期正下方以表盘水平中心（画布中心）居中对齐。
    """
    show_date = bool(c["show_date"])
    date_s = _date_str(c, now.date())
    face, pad = 400.0, 30.0
    ds = date_scale(c)
    date_block = _round_date_block(c, show_date, ds, face, pad)
    DW, DH = face + pad * 2.0, pad + face + date_block
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    cx, cy = W / 2.0, (pad + face / 2.0) * s
    R = face / 2.0 * s
    text_hex = c.get("text_color") or "#E8EAF0"
    accent = c.get("accent_color") or meta["accent"]

    def _build_static():
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        _classic_dial_static(img, cx, cy, R, s, text_hex, accent)
        return img

    dial_key = ("classic", W, H, round(s, 4), text_hex, accent, round(_FG_MUL, 3), round(_BG_MUL, 3))
    img = _dial_base(dial_key, _build_static)

    hour_deg = ((now.hour % 12) + now.minute / 60.0) * 30.0
    min_deg = (now.minute + now.second / 60.0) * 6.0
    sec_deg = now.second * 6.0
    _classic_hands(img, cx, cy, R, s, text_hex, accent, hour_deg, min_deg, sec_deg)
    _zone_time(cx - R, cy - R, R * 2.0, R * 2.0)

    if show_date:
        _watch_date_row(img, c, meta, cx, _round_date_center_y(c, face, pad, ds, s), s, date_s, dark=True)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


def _dial_plate(img: Image.Image, layer: Image.Image, plate: float) -> None:
    """把整片表盘图层（表圈 + 盘面 + 明暗 + 刻度）按恒定透明度合到画布上。

    盘面内部的径向明暗是叠加合成，直接画到画布上会把内部 alpha 顶到接近 255（看起来
    像不透明实心盘）。统一在独立图层里画完再整体乘以 plate（0.86/0.88×bg_alpha），盘面每处
    透明度一致、像一片玻璃透出壁纸，同时保留全部高光/暗角层次。
    """
    pl = _mul_a(plate, _BG_MUL)
    a = layer.getchannel("A")
    if pl < 0.999:
        a = a.point(lambda v: int(v * pl))
    layer.putalpha(a)
    composite_at(img, layer, 0, 0)


def _classic_dial_static(img: Image.Image, cx: float, cy: float, R: float, s: float,
                         text_hex: str, accent: str) -> None:
    """经典表盘静态层：金属表圈 + 径向明暗 + 双圈轨道 + 立体条形时标 + 12/3/6/9 阿拉伯数字。"""
    # 表盘背景与金属外圈
    soft_glow(img, (cx, cy), (R * 1.7, R * 1.7), accent, 0.16)
    # 金属表圈：三层同心圆（深色底座 + 拉丝灰 + 金色内圈），模拟精钢表壳
    rounded_shadow(img, (cx - R * 1.05, cy - R * 1.05 + 5 * s, R * 2.10, R * 2.10), R * 1.05, 16 * s, (0, 9 * s),
                   "#000000", 0.32)
    # 整片表盘先画在不透明图层里，最后统一按 0.86×bg_alpha 合入：半透明玻璃感、处处一致
    dial = Image.new("RGBA", img.size, (0, 0, 0, 0))
    _circle(dial, cx, cy, R * 1.05, fill="#1E222B", fill_a=0.92,
            outline="#565B69", outline_a=0.92, outline_w=max(1.0, 2.0 * s))
    _circle(dial, cx, cy, R * 1.02, fill=None, outline="#9AA2B2", outline_a=0.34,
            outline_w=max(1.0, 1.0 * s))
    _circle(dial, cx, cy, R * 0.985, fill="#111319", fill_a=0.93)
    # 表盘深色径向渐变感：中心略亮、边缘压暗（太阳纹打磨的柔光过渡）
    _disk_shade(dial, cx, cy, R * 0.985, "#2A3040", 0.55, (0, -R * 0.10), 1.15, 1.6)
    _disk_shade(dial, cx, cy, R * 0.985, "#000000", 0.55, (0, R * 0.28), 1.25, 1.4)
    _disk_shade(dial, cx, cy, R * 0.985, "#FFFFFF", 0.085, (-R * 0.36, -R * 0.40), 0.92, 1.5)
    _circle(dial, cx, cy, R * 0.995, fill=None, outline=accent, outline_a=0.62,
            outline_w=max(1.0, 1.1 * s))
    # 双圈轨道：外圈分钟轨（细密 60 分刻度）+ 内圈章节环细线
    _arc_stroke(dial, cx, cy, R * 0.905, 0.0, 360.0, text_hex, 0.12, max(1.0, 0.8 * s), round_caps=False)
    _watch_ticks(dial, cx, cy, R * 0.97, s, text_hex, "#8A8F9C", 3.2, 1.1)
    # 小时立体条形时标（1/2/4/5/7/8/10/11 点）：暗影底条 + 强调色内芯 + 白色高光细线，模拟镶嵌金属刻度
    for i in range(12):
        if i % 3 == 0:
            continue
        ang = i * 30.0
        dx_ = math.cos(math.radians(ang - 90.0))
        dy_ = math.sin(math.radians(ang - 90.0))
        nx_, ny_ = -dy_, dx_
        p0x, p0y = cx + dx_ * R * 0.70, cy + dy_ * R * 0.70
        p1x, p1y = cx + dx_ * R * 0.86, cy + dy_ * R * 0.86
        _line(dial, p0x + nx_ * 1.4 * s, p0y + ny_ * 1.4 * s, p1x + nx_ * 1.4 * s, p1y + ny_ * 1.4 * s,
              "#000000", 0.40, max(1, int(round(4.2 * s))))
        _line(dial, p0x, p0y, p1x, p1y, accent, 0.95, max(1, int(round(3.0 * s))))
        _line(dial, p0x - nx_ * 0.7 * s, p0y - ny_ * 0.7 * s, p1x - nx_ * 0.7 * s, p1y - ny_ * 0.7 * s,
              "#FFFFFF", 0.22, max(1, int(round(0.9 * s))))
        # 时标端点小圆帽（强调色）
        ex, ey = _polar(cx, cy, R * 0.86, ang)
        _circle(dial, ex, ey, max(1.0, 1.7 * s), fill=accent, fill_a=0.95)
    # 12 / 3 / 6 / 9 四个主方位用粗体阿拉伯数字，其余位置保持条形时标（主流三针正装表布局）
    for i, label in ((0, "12"), (3, "3"), (6, "6"), (9, "9")):
        x, y = _polar(cx, cy, R * 0.765, i * 30.0)
        fnum = font("cnb", max(6, int(round(25 * s))))
        render_text(dial, label, fnum, x + 1.0 * s, y + 1.6 * s, color="#000000", alpha=0.45,
                    halign="center", valign="middle")
        render_text(dial, label, fnum, x, y, color=text_hex, alpha=0.95, halign="center", valign="middle")
        # 主方位内侧的小强调点（呼应时标端点）
        px_, py_ = _polar(cx, cy, R * 0.615, i * 30.0)
        _circle(dial, px_, py_, max(1.0, 1.5 * s), fill=accent, fill_a=0.70)
    # 中心暗纹小圆（提升层次，不抢指针）
    _circle(dial, cx, cy, R * 0.085, fill="#0B0D12", fill_a=0.35, outline=accent,
            outline_a=0.22, outline_w=max(1.0, 0.8 * s))
    _dial_plate(img, dial, 0.86)


def _classic_hands(img: Image.Image, cx: float, cy: float, R: float, s: float,
                   text_hex: str, accent: str, hour_deg: float, min_deg: float,
                   sec_deg: float) -> None:
    """经典表盘的动态层：三根指针（含投影 / 高光 / 配重）+ 中心轴。"""
    # 指针投影（统一朝右下偏一点点，立刻有“浮在表盘上”的层次）
    for d_, ln, wd, col_ in ((hour_deg, R * 0.52, 7.0 * s, "#000000"), (min_deg, R * 0.74, 4.2 * s, "#000000"),
                             (sec_deg, R * 0.80, 1.8 * s, "#000000")):
        x0, y0 = _polar(cx + 2.2 * s, cy + 2.8 * s, ln, d_)
        _line(img, cx + 2.2 * s, cy + 2.8 * s, x0, y0, col_, 0.34, max(1, int(round(wd))))
    _watch_hand(img, cx, cy, hour_deg, R * 0.52, 7.0 * s, accent, 0.98)
    _watch_hand(img, cx, cy, min_deg, R * 0.74, 4.2 * s, text_hex, 0.97)
    # 指针中轴高光线，金属感
    for d_, ln, wd in ((hour_deg, R * 0.52, 1.6 * s), (min_deg, R * 0.74, 1.0 * s)):
        x0, y0 = _polar(cx, cy, ln * 0.92, d_)
        _line(img, cx, cy, x0, y0, "#FFFFFF", 0.22, max(1, int(round(wd))))
    # 秒针：尾部配重 + 针尖
    tail_x, tail_y = _polar(cx, cy, R * 0.16, sec_deg + 180.0)
    tip_x, tip_y = _polar(cx, cy, R * 0.80, sec_deg)
    _line(img, tail_x, tail_y, tip_x, tip_y, "#E4634F", 0.95, max(1, int(round(1.6 * s))))
    _circle(img, tip_x, tip_y, max(1.5, 2.0 * s), fill="#E4634F", fill_a=0.95)
    _watch_center(img, cx, cy, 5.6 * s, accent, "#0C0D10", s)
    _circle(img, cx, cy, 2.2 * s, fill="#FFF4D6", fill_a=0.85)


def _theme_ring(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    """极简圆环：细圆环 + 60 分钟刻度 + 秒进度弧 + 居中数字时间（无背板）。

    r26：日期块整块落在圆环外缘之下（隔 _ROUND_DATE_GAP），画布随日期大小自适应增高；
    定时 / 闹钟胶囊在日期正下方以表盘水平中心（画布中心）居中对齐。
    """
    show_date = bool(c["show_date"])
    date_s = _date_str(c, now.date())
    parts = _clock_time_parts(now, c)
    main_key = OVERRIDE_FONTS.get(c.get("font")) or "light"
    face, pad = 360.0, 26.0
    ds = date_scale(c)
    date_block = _round_date_block(c, show_date, ds, face, pad)
    DW, DH = face + pad * 2.0, pad + face + date_block
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    cx, cy = W / 2.0, (pad + face / 2.0) * s
    R = face / 2.0 * s
    text_hex = c.get("text_color") or "#F2F2F2"
    accent = c.get("accent_color") or meta["accent"]
    sec = now.second + now.microsecond / 1e6

    def _build_ring_static():
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        soft_glow(im, (cx, cy), (R * 2.55, R * 2.55), accent, 0.10)
        # 主环：强调色细环 + 顶部玻璃高光弧 + 内细环
        _circle(im, cx, cy, R, outline=accent, outline_a=0.92, outline_w=max(1.0, 2.4 * s))
        _arc_stroke(im, cx, cy, R, -62.0, 62.0, "#FFFFFF", 0.38, max(1.0, 1.3 * s), round_caps=True)
        _circle(im, cx, cy, R - 7.0 * s, outline="#FFFFFF", outline_a=0.10,
                outline_w=max(1.0, 1.0 * s))
        # 60 分钟刻度：5 分钟整点更长、用强调色，其余细淡
        for m in range(60):
            ang = m * 6.0
            major = m % 5 == 0
            r1_ = R - 10.0 * s
            r0_ = R - (21.0 if major else 15.5) * s
            x1_, y1_ = _polar(cx, cy, r0_, ang)
            x2_, y2_ = _polar(cx, cy, r1_, ang)
            _line(im, x1_, y1_, x2_, y2_, accent if major else text_hex,
                  (0.86 if major else 0.22),
                  max(1, int(round((1.7 if major else 1.0) * s))))
        return im

    dial_key = ("ring", W, H, round(s, 4), text_hex, accent, round(_FG_MUL, 3), round(_BG_MUL, 3))
    img = _dial_base(dial_key, _build_ring_static)

    # 秒进度弧：从 12 点顺时针扫到当前秒，弧头一枚带柔光的圆点（主环上的“走秒”）
    if sec > 0.04:
        _arc_stroke(img, cx, cy, R, 0.0, sec * 6.0, accent, 0.95, max(1.0, 3.0 * s), round_caps=True)
    hx_, hy_ = _polar(cx, cy, R, sec * 6.0)
    soft_glow(img, (hx_, hy_), (26.0 * s, 26.0 * s), accent, 0.55)
    _circle(img, hx_, hy_, 4.8 * s, fill=accent, fill_a=0.98)
    _circle(img, hx_ - 1.3 * s, hy_ - 1.4 * s, max(1.0, 1.6 * s), fill="#FFFFFF", fill_a=0.78)

    # 圆内数字时间 + 秒（轻投影增加层次）
    f_main, _ = fit_digits_font(main_key, "HH:MM", 150 * s, max_w=R * 1.40, max_h=R * 0.48)
    render_text(img, parts["hm"], f_main, cx, cy - R * 0.045 + 2.6 * s, color="#000000",
                alpha=0.30, halign="center", valign="middle", ref="0123456789")
    rg_stops = None if c.get("text_color") else _text_stops(text_hex, hi=0.14, lo=0.16)
    render_text(img, parts["hm"], f_main, cx, cy - R * 0.045, color=text_hex, stops=rg_stops, grad_dir="v",
                halign="center", valign="middle", ref="0123456789")
    f_sec, _ = fit_digits_font(main_key, "HH", 32 * s, max_w=R * 0.44)
    render_text(img, parts["ss"], f_sec, cx, cy + R * 0.33, color=accent, halign="center",
                valign="middle", ref="0123456789")
    if parts["meridiem"]:
        draw_tracked(img, parts["meridiem"], font("bold", int(round(11.5 * s))), cx,
                     cy - R * 0.34, color=text_hex, alpha=0.68, tracking=2.4 * s,
                     halign="center", valign="middle")
    _zone_time(cx - R, cy - R, R * 2.0, R * 2.0)

    if show_date:
        _watch_date_row(img, c, meta, cx, _round_date_center_y(c, face, pad, ds, s), s, date_s, dark=True)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


def _theme_retro(now, c, meta, work_w, work_h, ui, count, hover, force_scale=None) -> RenderResult:
    """复古圆盘：米色珐琅表盘 + 罗马数字 + 宝玑式烤蓝指针（经典怀表风）。

    r26：日期块整块落在表壳外缘之下（隔 _ROUND_DATE_GAP），画布随日期大小自适应增高；
    定时 / 闹钟胶囊在日期正下方以表盘水平中心（画布中心）居中对齐。
    """
    show_date = bool(c["show_date"])
    date_s = _date_str(c, now.date())
    face, pad = 400.0, 30.0
    ds = date_scale(c)
    date_block = _round_date_block(c, show_date, ds, face, pad)
    DW, DH = face + pad * 2.0, pad + face + date_block
    s = _scale(DW, DH, work_w, work_h, ui, c["size_pct"], force_scale)
    W, H = int(round(DW * s)), int(round(DH * s))
    cx, cy = W / 2.0, (pad + face / 2.0) * s
    R = face / 2.0 * s
    text_hex = c.get("text_color") or "#2B2118"
    accent = c.get("accent_color") or meta["accent"]

    def _build_static():
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        _retro_dial_static(im, cx, cy, R, s, text_hex, accent)
        return im

    dial_key = ("retro", W, H, round(s, 4), text_hex, accent, round(_FG_MUL, 3), round(_BG_MUL, 3))
    img = _dial_base(dial_key, _build_static)

    hour_deg = ((now.hour % 12) + now.minute / 60.0) * 30.0
    min_deg = (now.minute + now.second / 60.0) * 6.0
    sec_deg = now.second * 6.0
    _retro_hands(img, cx, cy, R, s, text_hex, accent, hour_deg, min_deg, sec_deg)
    _zone_time(cx - R, cy - R, R * 2.0, R * 2.0)

    if show_date:
        _watch_date_row(img, c, meta, cx, _round_date_center_y(c, face, pad, ds, s), s, date_s, dark=False)
    hs = overlay_hidden_entry(img, c, meta, count, hover, s)
    return _finish(img, hs, meta, s)


# 复古圆盘配色（r26 经典怀表风）：做旧象牙珐琅盘 + 古金黄铜三层表壳 + 朱砂/暖棕印字
_RETRO_BRASS_D = "#6B5330"     # 表壳底座暗部
_RETRO_BRASS_M = "#B08A4E"     # 表壳主面
_RETRO_BRASS_L = "#E6C98C"     # 表壳倒角高光
_RETRO_BRASS_OL = "#3B2B17"    # 表壳最外轮廓
_RETRO_ENAMEL = "#EFE0BF"      # 象牙珐琅釉面基底
_RETRO_ENAMEL_L = "#FCF4DF"    # 釉面暖光
_RETRO_ENAMEL_D = "#CBAA78"    # 釉面阴影 / 做旧棕黄
_RETRO_INK = "#5E4526"         # 轨道 / 刻度暖棕墨色
_RETRO_INK_D = "#3A2816"       # 重墨（外轮廓 / 投影）
_RETRO_VERMILION = "#9E4B32"   # 朱砂色（宝石轴承 / 数字重色，接近默认强调色 #8A4B2D）
_RETRO_BLUE = "#2C4E7E"        # 烤蓝钢（宝玑式指针）


def _breguet_hand_pts(cx: float, cy: float, deg: float, length: float, half_w: float,
                      tail: float, tip_r: float, band: float) -> tuple[list, tuple]:
    """宝玑式「偏心圆月」指针轮廓：细长锥形杆 + 靠近针尖的镂空圆环，返回 (杆多边形, 环参数)。

    圆环圆心在 (length - tip_r) 处、外径 tip_r（环最前端恰好到针尖位置），环带宽 band、
    中心镂空（内径 tip_r - band）。杆为细长四边形（尾端略宽、向环收窄），止于圆环内缘，
    不穿过环心——镂空处透出珐琅盘面。返回 (poly, (hx, hy, tip_r, inner_r))。
    """
    ln = max(1.0, float(length))
    tr = min(float(tip_r), ln * 0.34)
    bt = max(band, tr * 0.30)
    bt = min(bt, tr - 0.5)
    hr = max(0.0, tr - bt)
    ux, uy = math.cos(math.radians(deg - 90.0)), math.sin(math.radians(deg - 90.0))
    nx, ny = -uy, ux
    ring_c = ln - tr
    hx, hy = cx + ux * ring_c, cy + uy * ring_c
    # 杆止于圆环内缘（环心一侧），不进入镂空区域
    shaft_end = max(tail, ring_c - hr)
    w0, w1 = half_w, half_w * 0.52
    bx, by = cx - ux * tail, cy - uy * tail
    ex, ey = cx + ux * shaft_end, cy + uy * shaft_end
    poly = [(bx + nx * w0, by + ny * w0), (bx - nx * w0, by - ny * w0),
            (ex - nx * w1, ey - ny * w1), (ex + nx * w1, ey + ny * w1)]
    return poly, (hx, hy, tr, hr)


def _draw_breguet_hand(base: Image.Image, cx: float, cy: float, deg: float, length: float,
                       half_w: float, tail: float, tip_r: float, band: float, color: str,
                       alpha: float = 0.97, s: float = 1.0, sheen: bool = True) -> None:
    """画一根宝玑式烤蓝指针：锥形杆 + 偏心镂空圆环（环心真镂空，透出盘面）+ 针尖小圆点。"""
    poly, (hx, hy, tr, hr) = _breguet_hand_pts(cx, cy, deg, length, half_w, tail, tip_r, band)
    _polygon(base, poly, color, alpha)
    # 圆环：环带绘制（外径 tr、内径 hr），内部保持镂空透出珐琅盘面
    _ring(base, hx, hy, tr, hr, color, alpha)
    ux, uy = math.cos(math.radians(deg - 90.0)), math.sin(math.radians(deg - 90.0))
    if sheen:
        ring_c = length - tr
        x0, y0 = cx + ux * length * 0.14, cy + uy * length * 0.14
        x1_, y1_ = cx + ux * max(0.0, ring_c - tr), cy + uy * max(0.0, ring_c - tr)
        if (x1_ - x0) * ux + (y1_ - y0) * uy > 0.1:
            _line(base, x0, y0, x1_, y1_, "#FFFFFF", 0.22 * alpha,
                  max(1, int(round(max(0.8, half_w * 0.32 * s)))))
    # 宝玑针尖：圆环最前端外侧的一枚小圆点（月尖）
    ex, ey = cx + ux * length, cy + uy * length
    _circle(base, ex, ey, max(1.2, half_w * 0.52), fill=color, fill_a=alpha)


def _ring(base: Image.Image, cx: float, cy: float, r_out: float, r_in: float, color: str,
          alpha: float = 1.0) -> None:
    """抗锯齿环带（外半径 r_out、内半径 r_in，3 倍超采样 LANCZOS）：用于镂空指针圆环 / 轴眼。"""
    r_out = max(0.8, float(r_out))
    r_in = max(0.0, min(float(r_in), r_out - 0.4))
    size = int(math.ceil((r_out + 2.0) * 2.0))
    if size <= 2:
        return
    ss = 3
    big = Image.new("L", (size * ss, size * ss), 0)
    d = ImageDraw.Draw(big)
    c = size * ss / 2.0
    ro, ri = r_out * ss, r_in * ss
    d.ellipse((c - ro, c - ro, c + ro, c + ro), fill=255)
    if r_in > 0.05:
        d.ellipse((c - ri, c - ri, c + ri, c + ri), fill=0)
    m = big.resize((size, size), Image.Resampling.LANCZOS)
    if _FG_MUL < 0.999:
        alpha = _mul_a(alpha, _FG_MUL)
    composite_at(base, mask_layer(m, color, alpha), int(round(cx - size / 2.0)), int(round(cy - size / 2.0)))


def _retro_case_and_face(dial: Image.Image, cx: float, cy: float, R: float, s: float) -> None:
    """复古怀表共用底：古金黄铜多层表壳（1.05R 外缘）+ 做旧象牙珐琅盘面（1.008R）。

    主表盘（_retro_dial_static）与倒计时秒表盘（_countdown_dial_static 的复古分支）共用，
    保证两套画面材质完全一致。
    """
    # ── 表壳：古金黄铜四层（暗座 → 主面 → 倒角高光 → 内台阶）──────────────────────
    _circle(dial, cx, cy, R * 1.05, fill=_RETRO_BRASS_D, fill_a=0.94, outline=_RETRO_BRASS_OL,
            outline_a=0.90, outline_w=max(1.0, 1.8 * s))
    _circle(dial, cx, cy, R * 1.035, fill=None, outline=_RETRO_BRASS_M, outline_a=0.72,
            outline_w=max(1.2, 3.0 * s))
    _arc_stroke(dial, cx, cy, R * 1.033, -72.0, 68.0, _RETRO_BRASS_L, 0.55, max(1.0, 1.6 * s), round_caps=True)
    _arc_stroke(dial, cx, cy, R * 1.033, 108.0, 248.0, "#2E2115", 0.35, max(1.0, 1.4 * s), round_caps=True)
    _circle(dial, cx, cy, R * 1.012, fill=None, outline=_RETRO_BRASS_OL, outline_a=0.55,
            outline_w=max(1.0, 1.2 * s))
    # ── 珐琅盘面：象牙釉面 + 左上暖光 + 右下做旧阴影 + 外缘一圈淡黄晕 ───────────────
    _circle(dial, cx, cy, R * 1.008, fill=_RETRO_ENAMEL, fill_a=0.96)
    _disk_shade(dial, cx, cy, R * 1.008, _RETRO_ENAMEL_L, 0.62, (-R * 0.34, -R * 0.40), 0.92, 1.5)
    _disk_shade(dial, cx, cy, R * 1.008, _RETRO_ENAMEL_D, 0.40, (R * 0.30, R * 0.40), 1.25, 1.4)
    _arc_stroke(dial, cx, cy, R * 0.988, 0.0, 360.0, _RETRO_ENAMEL_D, 0.40, max(1.0, 5.0 * s), round_caps=False)
    _circle(dial, cx, cy, R * 0.955, fill=None, outline=_RETRO_INK_D, outline_a=0.38,
            outline_w=max(1.0, 1.2 * s))


def _retro_track(dial: Image.Image, cx: float, cy: float, R: float, s: float) -> None:
    """复古共用刻度层：双线轨道分钟圈（外粗内细）+ 60 枚分钟刻度 + 5 分位朱砂圆点 + 放射纹浅浮雕。"""
    _arc_stroke(dial, cx, cy, R * 0.930, 0.0, 360.0, _RETRO_INK, 0.70, max(1.0, 1.3 * s), round_caps=False)
    _arc_stroke(dial, cx, cy, R * 0.874, 0.0, 360.0, _RETRO_INK, 0.50, max(1.0, 0.9 * s), round_caps=False)
    for m in range(60):
        ang = m * 6.0
        major = m % 5 == 0
        r0_ = R * (0.892 if major else 0.900)
        r1_ = R * 0.920
        x1_, y1_ = _polar(cx, cy, r0_, ang)
        x2_, y2_ = _polar(cx, cy, r1_, ang)
        _line(dial, x1_, y1_, x2_, y2_, _RETRO_INK_D if major else _RETRO_INK,
              0.86 if major else 0.58, max(1, int(round((1.8 if major else 1.0) * s))))
    # 5 分位外侧小圆点（分钟轨道上的强调点，按“轨道上的分钟珠”惯例）
    for m in range(0, 60, 5):
        px_, py_ = _polar(cx, cy, R * 0.836, m * 6.0)
        _circle(dial, px_, py_, max(1.2, 2.0 * s), fill=_RETRO_VERMILION, fill_a=0.86)
    # 放射纹浅浮雕：象牙盘上的细密放射纹（从中心向外 48 条极淡的线）
    for k in range(96):
        if k % 2:
            continue
        ang = k * 3.75
        x1_, y1_ = _polar(cx, cy, R * 0.105, ang)
        x2_, y2_ = _polar(cx, cy, R * 0.800, ang)
        _line(dial, x1_, y1_, x2_, y2_, _RETRO_INK, 0.055, max(1, int(round(0.9 * s))))


def _retro_dial_static(img: Image.Image, cx: float, cy: float, R: float, s: float,
                       text_hex: str, accent: str) -> None:
    """复古表盘静态层（r26 经典怀表风）：古金黄铜多层表壳 + 做旧象牙珐琅盘面 +
    双线轨道分钟圈 + 加粗罗马数字（时钟惯例 IIII）+ 放射纹浅浮雕 + 中心轴眼。

    整片表盘在独立图层里画完后按 0.88×bg_alpha 统一合入：半透珐琅盘面处处一致。
    """
    # 暖色柔光 + 双层投影，让表盘从壁纸上“浮起来”
    soft_glow(img, (cx, cy), (R * 2.1, R * 2.1), "#C9A46E", 0.10)
    rounded_shadow(img, (cx - R * 1.05, cy - R * 1.05 + 4 * s, R * 2.10, R * 2.10), R * 1.05,
                   12 * s, (0, 5 * s), "#3A2A18", 0.26)
    rounded_shadow(img, (cx - R * 1.05, cy - R * 1.05 + 10 * s, R * 2.10, R * 2.10), R * 1.05,
                   26 * s, (0, 12 * s), "#2A1D10", 0.28)
    dial = Image.new("RGBA", img.size, (0, 0, 0, 0))
    _retro_case_and_face(dial, cx, cy, R, s)
    _retro_track(dial, cx, cy, R, s)
    # ── 全 12 枚加粗罗马数字（钟表惯例 4 点用 IIII）：深墨色 + 右下一缕压印投影 ──────
    romans = ["XII", "I", "II", "III", "IIII", "V", "VI", "VII", "VIII", "IX", "X", "XI"]
    for i, label in enumerate(romans):
        x, y = _polar(cx, cy, R * 0.775, i * 30.0)
        fnum = font("serifb", max(6, int(round((27 if len(label) <= 2 else 22) * s))))
        render_text(dial, label, fnum, x + 1.0 * s, y + 1.4 * s, color=_RETRO_INK_D,
                    alpha=0.30, halign="center", valign="middle")
        render_text(dial, label, fnum, x, y, color=text_hex, alpha=0.94,
                    halign="center", valign="middle")
    # 四主方位（12/3/6/9）内的朱砂小方块时标 + 其余方位内侧的细菱形点
    for i in range(12):
        ang = i * 30.0
        if i % 3 == 0:
            px_, py_ = _polar(cx, cy, R * 0.628, ang)
            d_ = max(1.6, 2.6 * s)
            _polygon(dial, [(px_, py_ - d_ * 1.5), (px_ + d_, py_), (px_, py_ + d_ * 1.5), (px_ - d_, py_)],
                     _RETRO_VERMILION, 0.82)
        else:
            px_, py_ = _polar(cx, cy, R * 0.640, ang)
            _circle(dial, px_, py_, max(1.0, 1.5 * s), fill=_RETRO_INK, fill_a=0.52)
    # ── 中心装饰：细刻花小圆环 + 外一圈朱砂细环（老式珐琅表的中心刻度圈）─────────────
    _circle(dial, cx, cy, R * 0.120, fill=None, outline=_RETRO_INK, outline_a=0.30,
            outline_w=max(1.0, 0.9 * s))
    _circle(dial, cx, cy, R * 0.072, fill=None, outline=_RETRO_VERMILION, outline_a=0.46,
            outline_w=max(1.0, 1.0 * s))
    _dial_plate(img, dial, 0.88)


def _retro_hands(img: Image.Image, cx: float, cy: float, R: float, s: float,
                 text_hex: str, accent: str, hour_deg: float, min_deg: float,
                 sec_deg: float) -> None:
    """复古表盘动态层（r26）：烤蓝钢宝玑式镂空圆月时针 / 分针 + 朱砂细秒针 + 黄铜轴帽。

    主表盘（_theme_retro）与倒计时秒表盘（_countdown_watch 的复古分支）共用。
    """
    # 指针投影（统一偏右下，浮在珐琅盘上的层次）：投影与指针同轮廓（杆 + 镂空环），
    # 不再是一条直线，否则圆环外侧会露出一截“假针尖”
    shx, shy = 2.0 * s, 2.6 * s
    for deg, ln, hw, tail, tip_r, band in (
            (hour_deg, R * 0.50, 3.6 * s, R * 0.12, R * 0.070, R * 0.028),
            (min_deg, R * 0.72, 2.6 * s, R * 0.14, R * 0.058, R * 0.024)):
        poly, (hx, hy, tr, hr) = _breguet_hand_pts(cx + shx, cy + shy, deg, ln, hw * 1.18, tail, tip_r, band)
        _polygon(img, poly, "#3A2816", 0.22)
        _ring(img, hx, hy, tr, hr, "#3A2816", 0.22)
    ux, uy = math.cos(math.radians(sec_deg - 90.0)), math.sin(math.radians(sec_deg - 90.0))
    _line(img, cx + shx - ux * R * 0.16, cy + shy - uy * R * 0.16,
          cx + shx + ux * R * 0.80, cy + shy + uy * R * 0.80, "#3A2816", 0.24,
          max(1, int(round(1.5 * s))))
    # 时针 / 分针：烤蓝钢宝玑式（锥形杆 + 偏心镂空圆环），针尖略短于分针
    _draw_breguet_hand(img, cx, cy, hour_deg, R * 0.50, 3.6 * s, R * 0.12,
                       tip_r=R * 0.070, band=R * 0.028, color=_RETRO_BLUE, alpha=0.97, s=s)
    _draw_breguet_hand(img, cx, cy, min_deg, R * 0.72, 2.6 * s, R * 0.14,
                       tip_r=R * 0.058, band=R * 0.024, color=_RETRO_BLUE, alpha=0.96, s=s)
    # 秒针：细长朱砂针 + 尾端小配重环 + 针尖圆点（老式怀表细秒针）
    tail_x, tail_y = _polar(cx, cy, R * 0.17, sec_deg + 180.0)
    tip_x, tip_y = _polar(cx, cy, R * 0.80, sec_deg)
    _line(img, tail_x, tail_y, tip_x, tip_y, _RETRO_VERMILION, 0.94, max(1, int(round(1.35 * s))))
    tw_x, tw_y = _polar(cx, cy, R * 0.115, sec_deg + 180.0)
    _circle(img, tw_x, tw_y, max(1.5, 2.8 * s), fill=None, outline=_RETRO_VERMILION, outline_a=0.90,
            outline_w=max(1.0, 1.1 * s))
    _circle(img, tip_x, tip_y, max(1.6, 2.2 * s), fill=_RETRO_VERMILION, fill_a=0.95)
    # 中心轴：黄铜座 + 朱砂宝石眼 + 高光点
    _watch_center(img, cx, cy, 7.2 * s, _RETRO_BRASS_M, _RETRO_INK_D, s)
    _circle(img, cx, cy, 4.4 * s, fill=_RETRO_BRASS_L, fill_a=0.55)
    _circle(img, cx, cy, 2.6 * s, fill=_RETRO_VERMILION, fill_a=0.95)
    _circle(img, cx - 0.8 * s, cy - 0.9 * s, max(1.0, 1.0 * s), fill="#FFF4D9", fill_a=0.80)


# ===========================================================================
# 倒计时替换显示：把当前倒计时放大显示在原时钟位置。
#   - 有指针的圆形主题（classic / retro）→ 秒表指针样式；
#   - 其余主题 → 大字倒计时 + 进度环。
# 日期与待办入口照常显示，双击空白恢复由调用方处理。
# ===========================================================================
def _clip_text(text: str, f, max_w: float) -> str:
    if f.getlength(text) <= max_w:
        return text
    ell = "…"
    while text and f.getlength(text + ell) > max_w:
        text = text[:-1]
    return (text + ell) if text else ""


def render_countdown_display(cfg: dict, now: datetime, label: str, left: float, total: float,
                             work_w: int, work_h: int, ui: float, count: int = 0,
                             hover: bool = False, timer_briefs: tuple = ()) -> RenderResult:
    """圆形指针皮肤（classic / retro）的倒计时显示：秒表指针样式呈现剩余时长。

    其余主题一律走 render_clock(countdown=...) 的“原位替换”（保留原界面，仅时间数字区
    变成剩余时长），不再使用独立的“大字 + 进度环”界面。
    """
    meta = theme_meta(cfg.get("theme", "obsidian"))
    global _FG_MUL, _BG_MUL, _TODO_AT_LEFT, _TODO_SLOT, _TODO_ANCHOR
    _ZONES.clear()
    _TODO_AT_LEFT = False
    _TODO_SLOT = None
    _TODO_ANCHOR = None
    try:
        _FG_MUL = max(0.3, min(1.0, float(cfg.get("fg_alpha", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        _FG_MUL = 1.0
    try:
        _BG_MUL = max(0.3, min(1.0, float(cfg.get("bg_alpha", 100) or 100) / 100.0))
    except (TypeError, ValueError):
        _BG_MUL = 1.0
    try:
        res = _countdown_watch(cfg, meta, now, label, left, work_w, work_h, ui, count, hover)
        # 待办入口的悬停胶囊外框（_countdown_watch 内由 overlay_hidden_entry 登记）：
        # 必须在清理全局状态前取出来，交给胶囊带避让，否则悬停时胶囊带会按变大的热区缩小重排。
        todo_slot = _TODO_SLOT
    finally:
        _FG_MUL = 1.0
        _BG_MUL = 1.0
        _TODO_AT_LEFT = False
        _TODO_SLOT = None
        _TODO_ANCHOR = None
    # 倒计时画面同样保留定时胶囊带（画进底部留白，不改变画布尺寸与构图）：
    # 双击同一枚胶囊即可恢复原时钟
    briefs = tuple(timer_briefs or ()) if bool(cfg.get("show_timer_badges", True)) else ()
    res = _attach_timer_chips_inplace(res, cfg, meta, briefs, slot=todo_slot)
    _soften_window_edges(res.img, res.scale)
    res.zones = dict(_ZONES)
    _ZONES.clear()
    return res


def _countdown_dial_static(img: Image.Image, dark: bool, cx: float, cy: float, R: float, s: float,
                           text_hex: str, accent: str, face_fill: str, minor: str) -> None:
    """倒计时秒表表盘的静态层（与 classic / retro 同材质）：表圈 + 径向明暗 + 内圈 + 刻度。"""
    dial = Image.new("RGBA", img.size, (0, 0, 0, 0))
    if dark:
        soft_glow(img, (cx, cy), (R * 1.7, R * 1.7), accent, 0.16)
        rounded_shadow(img, (cx - R * 1.05, cy - R * 1.05 + 5 * s, R * 2.10, R * 2.10), R * 1.05,
                       16 * s, (0, 9 * s), "#000000", 0.32)
        _circle(dial, cx, cy, R * 1.05, fill="#1E222B", fill_a=0.92, outline="#565B69",
                outline_a=0.92, outline_w=max(1.0, 2.0 * s))
        _circle(dial, cx, cy, R * 1.02, fill=None, outline="#9AA2B2", outline_a=0.34,
                outline_w=max(1.0, 1.0 * s))
        _circle(dial, cx, cy, R * 0.985, fill=face_fill, fill_a=0.93)
        _disk_shade(dial, cx, cy, R * 0.985, "#2A3040", 0.55, (0, -R * 0.10), 1.15, 1.6)
        _disk_shade(dial, cx, cy, R * 0.985, "#000000", 0.55, (0, R * 0.28), 1.25, 1.4)
        _disk_shade(dial, cx, cy, R * 0.985, "#FFFFFF", 0.085, (-R * 0.36, -R * 0.40), 0.92, 1.5)
        _arc_stroke(dial, cx, cy, R * 0.905, 0.0, 360.0, text_hex, 0.10, max(1.0, 0.8 * s),
                    round_caps=False)
    else:
        # r26：复古秒表盘与 retro 主表盘同一套材质（黄铜表壳 + 象牙珐琅 + 轨道分钟圈 + 放射纹）
        soft_glow(img, (cx, cy), (R * 2.1, R * 2.1), "#C9A46E", 0.10)
        rounded_shadow(img, (cx - R * 1.05, cy - R * 1.05 + 4 * s, R * 2.10, R * 2.10), R * 1.05,
                       12 * s, (0, 5 * s), "#3A2A18", 0.26)
        rounded_shadow(img, (cx - R * 1.05, cy - R * 1.05 + 10 * s, R * 2.10, R * 2.10), R * 1.05,
                       26 * s, (0, 12 * s), "#2A1D10", 0.28)
        _retro_case_and_face(dial, cx, cy, R, s)
        _retro_track(dial, cx, cy, R, s)
        # 中心装饰圈（与主表盘一致：细棕环 + 朱砂小环）
        _circle(dial, cx, cy, R * 0.120, fill=None, outline=_RETRO_INK, outline_a=0.30,
                outline_w=max(1.0, 0.9 * s))
        _circle(dial, cx, cy, R * 0.072, fill=None, outline=_RETRO_VERMILION, outline_a=0.46,
                outline_w=max(1.0, 1.0 * s))
    if dark:
        _circle(dial, cx, cy, R * 0.995, fill=None, outline=accent, outline_a=0.58,
                outline_w=max(1.0, 1.1 * s))
        _watch_ticks(dial, cx, cy, R * 0.97, s, text_hex, minor, 3.2, 1.1)
    _dial_plate(img, dial, 0.86 if dark else 0.88)


def _countdown_watch(cfg: dict, meta: dict, now: datetime, label: str, left: float,
                     work_w: int, work_h: int, ui: float, count: int, hover: bool) -> RenderResult:
    """秒表指针样式：表盘指针按剩余时间走，中心显示剩余时长。"""
    dark = cfg.get("theme") == "classic"
    date_s = _date_str(cfg, now.date())
    face, pad = 400.0, 30.0
    ds = date_scale(cfg)
    show_date = bool(cfg.get("show_date"))
    # r26：日期块与主表盘同一套预算（落在表壳外缘之下），胶囊带在其下预留，画布高度不随任务变化
    date_block = _round_date_block(cfg, show_date, ds, face, pad)
    DW, DH = face + pad * 2.0, pad + face + date_block
    s = _scale(DW, DH, work_w, work_h, ui, cfg["size_pct"], None)
    W, H = int(round(DW * s)), int(round(DH * s))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cx, cy = W / 2.0, (pad + face / 2.0) * s
    R = face / 2.0 * s
    accent = cfg.get("accent_color") or meta["accent"]
    if dark:
        text_hex = cfg.get("text_color") or "#E8EAF0"
        face_fill, face_out, minor = "#14161B", "#3A3E48", "#8A8F9C"
    else:
        text_hex = cfg.get("text_color") or "#2B2118"
        face_fill, face_out, minor = "#F0E4C8", "#5A4632", "#A08866"

    # 与 classic / retro 主表盘同一套材质语言：投影 + 金属外圈 + 径向明暗。
    # 倒计时每秒重绘，静态表盘同样走缓存，只重画指针与中心读数。
    dial_key = ("countdown", dark, W, H, round(s, 4), text_hex, accent, face_fill, minor,
                round(_FG_MUL, 3), round(_BG_MUL, 3))

    def _build_cd_static():
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        _countdown_dial_static(im, dark, cx, cy, R, s, text_hex, accent, face_fill, minor)
        return im

    img = _dial_base(dial_key, _build_cd_static)
    hh = (left / 3600.0) % 12.0
    mm = (left / 60.0) % 60.0
    ss = left % 60.0
    if not dark:
        # 复古秒表盘：与 retro 主表盘同一套指针（烤蓝宝玑镂空针 + 朱砂细秒针 + 黄铜轴帽）
        _retro_hands(img, cx, cy, R, s, text_hex, accent, hh * 30.0, mm * 6.0, ss * 6.0)
    else:
        sh_col = "#000000"
        for deg_, ln, wd in ((hh * 30.0, R * 0.50, 7.0 * s), (mm * 6.0, R * 0.72, 4.2 * s),
                             (ss * 6.0, R * 0.80, 1.6 * s)):
            x0, y0 = _polar(cx + 2.2 * s, cy + 2.8 * s, ln, deg_)
            _line(img, cx + 2.2 * s, cy + 2.8 * s, x0, y0, sh_col, 0.32, max(1, int(round(wd))))
        _watch_hand(img, cx, cy, hh * 30.0, R * 0.50, 7.0 * s, accent, 0.98)
        _watch_hand(img, cx, cy, mm * 6.0, R * 0.72, 4.2 * s, text_hex, 0.96)
        for deg_, ln, wd in ((hh * 30.0, R * 0.50, 1.6 * s), (mm * 6.0, R * 0.72, 1.0 * s)):
            x0, y0 = _polar(cx, cy, ln * 0.92, deg_)
            _line(img, cx, cy, x0, y0, "#FFFFFF", 0.22, max(1, int(round(wd))))
        tail_x, tail_y = _polar(cx, cy, R * 0.16, ss * 6.0 + 180.0)
        tip_x, tip_y = _polar(cx, cy, R * 0.80, ss * 6.0)
        _line(img, tail_x, tail_y, tip_x, tip_y, "#E4634F", 0.95, max(1, int(round(1.6 * s))))
        _circle(img, tip_x, tip_y, max(1.5, 1.9 * s), fill="#E4634F", fill_a=0.95)
        _watch_center(img, cx, cy, 5.0 * s, accent, "#0C0D10", s)
        _circle(img, cx, cy, max(1.2, 1.8 * s), fill="#FFF4D6", fill_a=0.85)

    # 中心剩余时长 + 标签
    rem = format_left(left)
    f_rem, _ = fit_digits_font("light", "HH:MM:SS", R * 0.34, max_w=R * 1.1, max_h=R * 0.34)
    # 主题数字字体保持不变（皮肤风格不变）；只有中文「天」换中文字体，避免豆腐块
    render_mixed_cjk(img, rem, f_rem, cx, cy + R * 0.22, cjk_key="cnl", color=text_hex,
                     halign="center", valign="middle", ref="0123456789天:")
    if label:
        fl = font("cn", max(6, int(round(15 * s))))
        render_text(img, _clip_text(label, fl, max(1, int(R * 0.9))), fl, cx, cy + R * 0.46,
                    color=accent, alpha=0.9, halign="center", valign="middle")
    _zone_time(cx - R, cy - R, R * 2.0, R * 2.0)

    if show_date:
        _watch_date_row(img, cfg, meta, cx, _round_date_center_y(cfg, face, pad, ds, s), s, date_s, dark=dark)
    hs = overlay_hidden_entry(img, cfg, meta, count, hover, s)
    return _finish(img, hs, meta, s)


THEME_RENDERERS = {
    "obsidian": _theme_obsidian,
    "minimal": _theme_minimal,
    "glass": _theme_glass,
    "neon": _theme_neon,
    "editorial": _theme_editorial,
    "cream": _theme_cream,
    "dawn": _theme_dawn,
    "terminal": _theme_terminal,
    "gold": _theme_gold,
    "frosted": _theme_frosted,
    "aurora": _theme_aurora,
    "cyber": _theme_cyber,
    "ink": _theme_ink,
    "monitor": _theme_monitor,
    "flip": _theme_flip,
    "dot": _theme_dot,
    "lcd": _theme_lcd,
    "standby": _theme_standby,
    "classic": _theme_classic,
    "ring": _theme_ring,
    "retro": _theme_retro,
}

# 各主题默认日期格式（仅用于说明 / 首次选择主题时可选）
THEME_DEFAULT_DATE = {
    "obsidian": "dot", "minimal": "dot", "glass": "dot", "neon": "slash", "editorial": "cn",
    "cream": "cn", "dawn": "cn", "terminal": "slash", "gold": "cn",
    "frosted": "dot", "aurora": "slash", "cyber": "slash", "ink": "cn", "monitor": "dot",
    "flip": "dot", "dot": "slash", "lcd": "cn", "standby": "cn",
    "classic": "dot", "ring": "slash", "retro": "cn",
}


_RENDER_CACHE: "OrderedDict[tuple, RenderResult]" = OrderedDict()
_RENDER_CACHE_MAX = 8


def _clone_result(res: RenderResult) -> RenderResult:
    return RenderResult(img=res.img.copy(), hotspot=res.hotspot, anchor=res.anchor, width=res.width,
                        height=res.height, scale=res.scale, zones=dict(res.zones or {}),
                        flip_patches=list(res.flip_patches or ()))


def _render_cache_key(cfg: dict, now: datetime, work_w: int, work_h: int, ui: float, task_count: int,
                      hover: bool, force_scale: Optional[float], timer_briefs: tuple = ()) -> tuple:
    sec = (now.year, now.month, now.day, now.hour, now.minute,
           now.second if cfg.get("show_seconds") else 0)
    appearance = (
        cfg.get("theme"), cfg.get("font"), cfg.get("size_pct"), cfg.get("text_color"), cfg.get("accent_color"),
        cfg.get("card"), int(cfg.get("fg_alpha", 100) or 100), int(cfg.get("bg_alpha", 100) or 100),
        bool(cfg.get("show_seconds")), cfg.get("use_24h"), bool(cfg.get("show_date")),
        bool(cfg.get("show_weekday", True)), bool(cfg.get("show_lunar")), cfg.get("date_format"),
        cfg.get("date_template") or "", cfg.get("date_size"), cfg.get("date_align"), cfg.get("date_font"),
        cfg.get("date_color"), cfg.get("date_alpha", 100), bool(cfg.get("date_pill")),
        bool(cfg.get("show_timer_badges", True)), cfg.get("timer_badge_size", 100),
        cfg.get("timer_badge_alpha", 100), cfg.get("timer_badge_text_alpha", 100),
        bool(cfg.get("hide_todo_entry")), bool(cfg.get("fixed_mode")),
        bool(cfg.get("todo_entry_solid_always")),
    )
    return (appearance, sec, int(work_w), int(work_h), round(float(ui), 4), int(task_count), bool(hover),
            None if force_scale is None else round(float(force_scale), 5), tuple(timer_briefs or ()))


def clear_render_cache() -> None:
    """清空主题渲染缓存（测试或切换显示器后可调用）。"""
    _RENDER_CACHE.clear()


def render_clock(cfg: dict, now: datetime, work_w: int, work_h: int, ui: float, task_count: int = 0,
                 hover: bool = False, force_scale: Optional[float] = None, use_cache: bool = True,
                 flip_anim: Optional[tuple] = None, timer_briefs: tuple = (),
                 countdown: Optional[dict] = None, flip_patches_only: bool = False) -> RenderResult:
    """渲染时钟。cfg 为 Config.data（普通 dict）；任何异常回退到墨影主题，保证不黑屏。

    结果按“外观配置 + 时间戳 + 画布参数”做小型 LRU 缓存：悬停待办胶囊、来回切换主题、
    重复绘制同一秒时直接复用离屏位图，不必重新栅格化全部文字与阴影。
    flip_anim=(旧数字组, 进度 0..1) 用于翻页主题的翻页动效帧，此类中间帧不进入缓存。
    timer_briefs=((kind, text, paused), ...) 为日期下方的定时 / 闹钟小图标摘要，
    倒计时胶囊会随 text（实时剩余）变化，因此也参与缓存键。
    countdown={"label", "left", "total"} 时进入“倒计时原位替换”：保留当前主题的卡片、
    日期与构图，仅把时间数字区换成剩余时长（MM:SS / H:MM:SS），不再另开一套界面。
    """
    global _FG_MUL, _BG_MUL, _TODO_AT_LEFT, _TODO_SLOT, _TODO_ANCHOR, _CD_LEFT, _CD_LABEL
    key = None
    if countdown is None and use_cache and flip_anim is None:
        try:
            key = _render_cache_key(cfg, now, work_w, work_h, ui, task_count, hover, force_scale, timer_briefs)
        except Exception:
            key = None
        cached = _RENDER_CACHE.get(key) if key is not None else None
        if cached is not None:
            _RENDER_CACHE.move_to_end(key)
            return _clone_result(cached)

    theme_id = cfg.get("theme", "obsidian")
    meta = theme_meta(theme_id)
    fn = THEME_RENDERERS.get(theme_id, _theme_obsidian)

    # 倒计时原位替换：剩余时长交给 _clock_time_parts。恒用 H:MM:SS 三组（保留小时位），
    # 分钟累计满 60 自动进位到小时；不因剩余 <1h 就缩成 MM:SS 两组，页面格式尽量不变。
    theme_cfg = cfg
    if countdown is not None:
        left = float(countdown.get("left") or 0)
        total = float(countdown.get("total") or 0)
        _CD_LEFT = max(0.0, left)
        _CD_LABEL = str(countdown.get("label") or "").strip() or "倒计时"
        theme_cfg = dict(cfg)
        theme_cfg["use_24h"] = True
        theme_cfg["show_seconds"] = True

    def _render_theme(todo_left: bool) -> "RenderResult":
        global _FG_MUL, _BG_MUL, _TODO_AT_LEFT
        _ZONES.clear()
        _TODO_AT_LEFT = bool(todo_left)
        try:
            _FG_MUL = max(0.3, min(1.0, float(theme_cfg.get("fg_alpha", 100) or 100) / 100.0))
        except (TypeError, ValueError):
            _FG_MUL = 1.0
        try:
            _BG_MUL = max(0.3, min(1.0, float(theme_cfg.get("bg_alpha", 100) or 100) / 100.0))
        except (TypeError, ValueError):
            _BG_MUL = 1.0
        try:
            try:
                if flip_anim is not None and fn is _theme_flip:
                    return fn(now, theme_cfg, meta, work_w, work_h, ui, task_count, hover, force_scale,
                              flip_anim=flip_anim, flip_patches_only=bool(flip_patches_only))
                return fn(now, theme_cfg, meta, work_w, work_h, ui, task_count, hover, force_scale)
            except Exception:
                logging.exception("主题 %s 渲染失败，回退到墨影", theme_id)
                fallback_meta = theme_meta("obsidian")
                fallback_cfg = dict(theme_cfg)
                fallback_cfg["theme"] = "obsidian"
                fallback_cfg["text_color"] = None
                fallback_cfg["accent_color"] = None
                _ZONES.clear()
                return _theme_obsidian(now, fallback_cfg, fallback_meta, work_w, work_h, ui,
                                       task_count, hover, force_scale)
        finally:
            _FG_MUL = 1.0
            _BG_MUL = 1.0

    briefs = tuple(timer_briefs or ()) if bool(theme_cfg.get("show_timer_badges", True)) else ()
    # 待办入口默认在右下角（翻页主题由 _flip_draw_frame 临时指定日期右侧锚点），不因定时胶囊而移位
    _TODO_SLOT = None
    _TODO_ANCHOR = None
    try:
        res = _render_theme(False)
        # 倒计时原位替换：在时间数字区正下方加一行主题色的倒计时名称，标明当前显示的是哪条倒计时；
        # 仅当下方（与日期之间）有足够空间时才画，避免挤到日期或圆盘边缘
        if countdown is not None and _CD_LABEL:
            tz = _ZONES.get("time")
            dz = _ZONES.get("date")
            if tz is not None:
                fl = font("cn", max(7, int(round(12.0 * res.scale))))
                asc, desc = fl.getmetrics()
                th = float(asc + desc)
                ly = float(tz[1]) + float(tz[3]) + 4.0 * res.scale + th / 2.0
                if dz is not None and (ly + th / 2.0) > (float(dz[1]) - 1.0):
                    # 空间不足（圆盘/极简等日期紧贴时间区）：放弃标签，仅显示数字
                    ly = None
                if ly is not None:
                    render_text(res.img, _CD_LABEL, fl, float(tz[0]) + float(tz[2]) / 2.0, ly,
                                color=theme_cfg.get("accent_color") or meta["accent"],
                                alpha=0.9, halign="center", valign="middle")
        # 定时 / 闹钟胶囊：在日期正下方追加一条独立的胶囊带（以日期水平中心对齐、最多 3 个、
        # 按紧迫程度排序）；位于时钟末尾，与日期文字、右下角待办入口上下分离、绝不重叠。
        # 没有任务时不追加胶囊带、不显示任何东西。时钟过窄时先等比缩小、仍放不下再减枚，绝不换行堆叠。
        res = _attach_timer_chips(res, theme_cfg, meta, briefs)
        # 最终画布（含追加的胶囊带）四边最外的投影平滑淡出到全透明：窗口边界不再硬切出暗边
        _soften_window_edges(res.img, res.scale)
    finally:
        _CD_LEFT = None
        _CD_LABEL = ""
        _TODO_AT_LEFT = False
        _TODO_SLOT = None
        _TODO_ANCHOR = None
    res.zones = dict(_ZONES)
    _ZONES.clear()
    if key is not None:
        try:
            _RENDER_CACHE[key] = _clone_result(res)
            _RENDER_CACHE.move_to_end(key)
            while len(_RENDER_CACHE) > _RENDER_CACHE_MAX:
                _RENDER_CACHE.popitem(last=False)
        except Exception:
            logging.debug("render cache store failed", exc_info=True)
    return res



# ===========================================================================
# 22. 专注大屏（r28）—— 参考图风格：双联翻页牌（粗黑外框 / 内板渐变 / 铰链药丸窗 /
#     淡紫粗窄数字）+ 同气质冷紫灰圆盘；只服务专注大屏，不改动主桌面主题。
# ===========================================================================
_FOCUS_BG = (22, 21, 28)        # #16151C 专注大屏底色
_FOCUS_DATE_COLOR = "#5E5B6A"   # 日历文字（细体低饱和灰紫）
_FOCUS_ICON_COLOR = "#5C5967"   # 右下角两枚裸图标

# 几何（设计 px，基准 2559×1597 参考图）
_FP_W = 682.0                   # 单对牌宽
_FP_H = 554.0                   # 牌高
_FP_GAP = 107.0                 # 组间距
_FP_INSET = 21.0                # 外框厚
_FP_PW = 299.0                  # 单块内板宽
_FP_PH = 512.0                  # 单块内板高
_FP_PRAD = 15.0                 # 内板圆角
_FP_ORAD = 57.0                 # 外框圆角
_FP_SEAM_Y = 267.0              # 中缝顶（牌内 y）
_FP_SEAM_H = 20.0               # 中缝高
_FP_HINGE_W = 22.0              # 铰链药丸窗宽
_FP_HINGE_H = 108.0             # 铰链药丸窗高
_FP_HINGE_Y = 222.0             # 铰链窗顶（牌内 y）
_FP_HINGE_PAD = 11.0            # 铰链黑体向窗两侧外扩
_FP_HINGE_PAD_Y = 10.0          # 铰链黑体向窗上下外扩
_FP_DIGIT_SIZE = 360.0          # dinb 字号：此处 "0" 墨迹高 = 262，与参考图一致

# 面板上下分段渐变（参考图像素取色）
_FP_FILL_GRAD = [(0.0, "#2A282F"), (0.47, "#211F27"), (0.4805, "#1E1C25"), (0.5195, "#37333F"), (1.0, "#3A3545")]
# 铰链药丸窗竖向渐变：上暗→靠中缝最亮→中缝黑→下半再亮一次→底回落
_FP_HINGE_GRAD = [(0.0, "#0C0C0D"), (0.48, "#2E2B3B"), (0.52, "#030304"), (0.75, "#1F1D27"), (1.0, "#010101")]
# 数字渐变：上半 #B5ADC7 → #9F95B4（靠中缝），下半恒定 #C8BDDD
_FP_DIGIT_GRAD = [(0.0, "#B5ADC7"), (0.4805, "#9F95B4"), (0.5195, "#C8BDDD"), (1.0, "#C8BDDD")]


def _focus_flip_metrics(work_w: int, work_h: int, n_pairs: int) -> tuple:
    """专注大屏翻页时钟的尺寸：总宽占屏宽 88.3%、牌高占屏高 34.7%（参考图比例）。

    返回 (k, W, H, pw, gap)：k 设计→像素缩放比，W/H 时钟区域像素尺寸，pw 单对牌宽，gap 组间距。
    """
    total_w_d = n_pairs * _FP_W + (n_pairs - 1) * _FP_GAP
    k = min((work_w * 0.883) / 2260.0, (work_h * 0.360) / _FP_H)
    k = max(0.12, min(3.0, k))
    H = max(10, int(round(_FP_H * k)))
    k = H / _FP_H
    # 单对牌宽按“总宽≈0.883 屏宽”整体取整分配，保证三对牌占宽与参考图一致（2260/2559）
    total = max(6, int(round(min(work_w * 0.883, total_w_d * k))))
    pw = max(4, int(round((total - (n_pairs - 1) * _FP_GAP * k) / n_pairs)))
    gap = max(0, int(round(_FP_GAP * k))) if n_pairs > 1 else 0
    if n_pairs > 1:
        gap = max(0, int(round((total - n_pairs * pw) / (n_pairs - 1))))
    W = n_pairs * pw + (n_pairs - 1) * gap
    return k, W, H, pw, gap


def _focus_pair_geo(pw: int, ph: int, k: float) -> dict:
    """牌内几何（像素，整数）：面板 / 中缝 / 四个铰链窗位置。"""
    pw_in = max(2, int(round(_FP_INSET * k)))
    pwid = max(2, int(round(_FP_PW * k)))
    phei = max(4, int(round(_FP_PH * k)))
    return {
        "inset": pw_in, "pwid": pwid, "phei": phei,
        "prad": max(1, int(round(_FP_PRAD * k))),
        "orad": max(1, min(int(round(_FP_ORAD * k)), pw // 2, ph // 2)),
        "seam_y": int(round(_FP_SEAM_Y * k)), "seam_h": max(1, int(round(_FP_SEAM_H * k))),
        "hw": max(3, int(round(_FP_HINGE_W * k))), "hh": max(6, int(round(_FP_HINGE_H * k))),
        "hy": int(round(_FP_HINGE_Y * k)),
        "hpad": max(2, int(round(_FP_HINGE_PAD * k))),
        "hpad_y": max(2, int(round(_FP_HINGE_PAD_Y * k))),
        "psize": max(6, int(round(_FP_DIGIT_SIZE * k))),
    }


@lru_cache(maxsize=16)
def _focus_panel_base(pwid: int, phei: int) -> Image.Image:
    """单块内板的静态底：分段渐变填充 + 均匀底描边 + 上下两段顶缘亮边（只读）。"""
    k = phei / _FP_PH
    prad = max(1, int(round(_FP_PRAD * k)))
    fill = gradient_rgb(pwid, phei, _FP_FILL_GRAD, "v")
    pmask = rounded_mask(pwid, phei, prad)
    ow = max(1, int(round(2.0 * k)))
    omask = outline_mask(pwid, phei, prad, ow)
    seam_top = max(1, min(phei - 2, int(round((_FP_SEAM_Y - _FP_INSET) * k))))
    seam_bot = max(seam_top + 1, min(phei - 1, int(round((_FP_SEAM_Y + _FP_SEAM_H - _FP_INSET) * k))))
    hi_u = Image.new("L", (pwid, phei), 0)
    hi_l = Image.new("L", (pwid, phei), 0)
    ImageDraw.Draw(hi_u).rectangle((0, 0, pwid - 1, max(1, int(round(2.0 * k))) - 1), fill=255)
    hi_u = ImageChops.multiply(omask, hi_u)
    # 下半块顶缘（紧贴中缝下方）：横贯整块面板的 2~3px 亮线（参考图 (74,72,88)/(69,67,82)）
    hl = max(1, int(round(2.5 * k)))
    ImageDraw.Draw(hi_l).rectangle((0, seam_bot, pwid - 1, seam_bot + hl - 1), fill=255)
    hi_l = ImageChops.multiply(pmask, hi_l)
    layer = Image.new("RGBA", (pwid, phei), (0, 0, 0, 0))
    layer.alpha_composite(mask_layer(pmask, grad=fill))
    layer.alpha_composite(mask_layer(omask, "#2D2B36", 1.0))
    layer.alpha_composite(mask_layer(hi_u, "#42404F", 1.0))
    layer.alpha_composite(mask_layer(hi_l, "#4A4858", 1.0))
    return layer


@lru_cache(maxsize=16)
def _focus_pair_static(pw: int, ph: int):
    """单对翻页牌的静态层（不含数字/动效）：(base, top, geo)。

    base = 纯黑圆角外框 + 1px 微亮描边 + 左右两块内板（上下分段渐变 + 渐变描边）；
    top  = 铰链黑体 + 四枚药丸窗（竖向渐变）+ 横贯中缝黑带；压在数字之上。
    """
    k = pw / _FP_W
    g = _focus_pair_geo(pw, ph, k)
    inset, pwid, phei, prad, orad = g["inset"], g["pwid"], g["phei"], g["prad"], g["orad"]
    base = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    # 外框：纯黑圆角底板 + 最外 1px 微亮凉边（参考图 (34,33,42)）
    base.alpha_composite(mask_layer(rounded_mask(pw, ph, orad), "#000000", 1.0))
    base.alpha_composite(mask_layer(outline_mask(pw, ph, orad, max(1, int(round(1.0 * k)))),
                                    "#22212A", 1.0))
    # 内板（共享 _focus_panel_base，保证与整帧/局部块逐像素一致）
    slab = _focus_panel_base(pwid, phei)
    for ox in (inset, pw - inset - pwid):
        base.alpha_composite(slab, (ox, inset))
    top = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    # 四个铰链窗：左右面板各两枚（外侧贴边、内侧贴中间分隔）
    hw, hh, hy, hp, hpy = g["hw"], g["hh"], g["hy"], g["hpad"], g["hpad_y"]
    hgrad = gradient_rgb(hw, hh, _FP_HINGE_GRAD, "v")
    hmask = rounded_mask(hw, hh, hw // 2)
    bw, bh = hw + hp * 2, hh + hpy * 2
    bmask = rounded_mask(bw, bh, min(bw, bh) // 2)
    for wx in (inset, inset + pwid - hw, pw - inset - pwid, pw - inset - hw):
        bx, by = max(0, min(pw - bw, wx - hp)), max(0, min(ph - bh, hy - hpy))
        top.alpha_composite(mask_layer(bmask, "#000000", 1.0), (bx, by))
        top.alpha_composite(mask_layer(hmask, grad=hgrad), (wx, hy))
    # 中缝：横贯整对牌的纯黑带（盖住数字与窗中部）
    sy, sh = g["seam_y"], g["seam_h"]
    ImageDraw.Draw(top).rectangle((0, sy, pw - 1, sy + sh - 1), fill=(0, 0, 0, 255))
    return base, top, g


@lru_cache(maxsize=64)
def _focus_digit_layer(ch: str, pwid: int, phei: int, size: int) -> Image.Image:
    """单块内板上的数字 RGBA 层（面板尺寸、透明底；数字按真实墨迹居中）。"""
    f = font("dinb", size)
    mask = Image.new("L", (pwid, phei), 0)
    try:
        l, t, r, b = f.getbbox(ch)
    except Exception:
        l, t, r, b = 0, 0, 0, 0
    if r > l and b > t:
        x0 = (pwid - (r - l)) / 2.0 - l
        y0 = (phei - (b - t)) / 2.0 - t
        ImageDraw.Draw(mask).text((x0, y0), ch, font=f, fill=255)
    grad = gradient_rgb(pwid, phei, _FP_DIGIT_GRAD, "v")
    return mask_layer(mask, grad=grad)


@lru_cache(maxsize=48)
def _focus_panel_layer(txt: str, pwid: int, phei: int, size: int) -> Image.Image:
    """面板内容层（内板底 + 数字）：供整帧与翻折片复用，只读。"""
    layer = _focus_panel_base(pwid, phei).copy()
    layer.alpha_composite(_focus_digit_layer(txt, pwid, phei, size))
    return layer


def _focus_panel_anim(old_txt: str, new_txt: str, pwid: int, phei: int, size: int, prog: float) -> Image.Image:
    """专注大屏翻页中间帧（单块面板）：旧数字上半片绕中缝向下翻折，翻过中缝露出新数字。"""
    old = _focus_panel_layer(old_txt, pwid, phei, size)
    new = _focus_panel_layer(new_txt, pwid, phei, size)
    mid = phei // 2
    theta = math.pi * max(0.0, min(1.0, prog))
    cval, sval = math.cos(theta), math.sin(theta)
    if prog < 0.5:
        frame = new.copy()
        frame.paste(old.crop((0, mid, pwid, phei)), (0, mid))
        hh_ = int(round(mid * max(0.0, cval)))
        if hh_ >= 1:
            leaf = old.crop((0, 0, pwid, mid)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            leaf = leaf.resize((pwid, hh_), Image.Resampling.BILINEAR)
            leaf = _flip_dim_leaf(leaf, 0.30 * sval, toward_bottom=False)
            _flip_paste_replace(frame, leaf, (0, mid - hh_))
    else:
        frame = new.copy()
        dim = 0.40 * (1.0 + cval)
        if dim > 0.001:
            lower = _flip_dim_leaf(frame.crop((0, mid, pwid, phei)), dim, toward_bottom=False)
            _flip_paste_replace(frame, lower, (0, mid))
    return frame


def _focus_pair_render(pw: int, ph: int, digits, anims=None, label: str = "") -> Image.Image:
    """渲染一对翻页牌（RGBA，透明底外框）。

    digits=(左数字, 右数字)；anims={侧: (旧, 新, 进度)} 表示该侧正在翻页。
    整帧与局部块共用此函数，保证两条路径逐像素一致。
    """
    base, top, g = _focus_pair_static(pw, ph)
    img = base.copy()
    pwid, phei, size = g["pwid"], g["phei"], g["psize"]
    inset = g["inset"]
    xs = (inset, pw - inset - pwid)
    for side in (0, 1):
        txt = digits[side]
        if anims and side in anims:
            old_txt, new_txt, prog = anims[side]
            layer = _focus_panel_anim(str(old_txt), str(new_txt), pwid, phei, size, float(prog))
        else:
            layer = _focus_panel_layer(str(txt), pwid, phei, size)
        img.alpha_composite(layer, (xs[side], inset))
    img.alpha_composite(top, (0, 0))
    if label:
        # 12 小时制 AM/PM 小标：末对牌右上内侧，低对比淡紫
        f = font("bold", max(8, int(round(size * 0.085))))
        draw_tracked(img, label, f, pw - inset - int(round(26 * pw / _FP_W)), inset + int(round(52 * ph / _FP_H)),
                     color="#9F95B4", alpha=0.85, tracking=1.4 * pw / _FP_W,
                     halign="right", valign="middle")
    return img


def render_focus_clock(style: str, cfg: dict, now: datetime, work_w: int, work_h: int,
                       flip_anim=None, flip_patches_only: bool = False) -> RenderResult:
    """专注大屏专用时钟渲染（r28 参考图风格）。

    style="flip"：双联翻页牌（默认，含翻页动效与局部更新块）；
    style="classic"：同气质冷紫灰圆盘（与 flip 等高、同心，切换不跳位）。
    返回的 img 为时钟外接矩形 RGBA（透明底），由 deskclock 贴到 #16151C 整屏底图上。
    """
    parts = _clock_time_parts(now, cfg)
    show_sec = bool(cfg.get("show_seconds"))
    pairs = [parts["hh"], parts["mm"]] + ([parts["ss"]] if show_sec else [])
    if style == "classic":
        return _focus_classic_render(cfg, now, work_w, work_h)
    return _focus_flip_render(cfg, now, work_w, work_h, parts, pairs, flip_anim, flip_patches_only)


def _focus_flip_render(cfg, now, work_w, work_h, parts, pairs, flip_anim, flip_patches_only) -> RenderResult:
    n_pairs = len(pairs)
    k, W, H, pw, gap = _focus_flip_metrics(work_w, work_h, n_pairs)
    prev_pairs, prog = None, 0.0
    if flip_anim is not None:
        try:
            prev_pairs, prog = flip_anim
            prog = max(0.0, min(1.0, float(prog)))
            prev_pairs = list(prev_pairs) if prev_pairs is not None else None
        except Exception:
            prev_pairs, prog = None, 0.0
    pending = set()
    if prev_pairs is not None and 0.0 <= prog < 1.0:
        for i, txt in enumerate(pairs):
            old_txt = prev_pairs[i] if i < len(prev_pairs) else txt
            if old_txt != txt:
                pending.add(i)
    meridiem = parts.get("meridiem") or ""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    patches = []
    for pi in range(n_pairs):
        x0 = pi * (pw + gap)
        txt = str(pairs[pi])
        old_txt = str(prev_pairs[pi]) if (prev_pairs is not None and pi < len(prev_pairs)) else txt
        label = meridiem if (meridiem and pi == n_pairs - 1) else ""
        anims = None
        if pi in pending:
            anims = {}
            n = max(len(txt), len(old_txt))
            for s_i in range(2):
                nc = txt[s_i] if s_i < len(txt) else ""
                oc = old_txt[s_i] if s_i < len(old_txt) else nc
                if oc != nc:
                    anims[s_i] = (oc, nc, prog)
            if flip_patches_only:
                # 正在翻动的牌位：底图跳过，仅输出整对牌的局部更新块
                pair_img = _focus_pair_render(pw, H, (txt[0] if txt else "", txt[1] if len(txt) > 1 else ""),
                                              anims, label)
                patches.append((x0, 0, x0 + pw, H, pair_img))
                continue
        pair_img = _focus_pair_render(pw, H, (txt[0] if txt else "", txt[1] if len(txt) > 1 else ""),
                                      anims, label)
        img.alpha_composite(pair_img, (x0, 0))
    _zone_time(0.0, 0.0, float(W), float(H))
    res = _finish(img, (0, 0, 0, 0), {"anchor": "nw"}, k)
    res.flip_patches = patches
    return res


@lru_cache(maxsize=8)
def _focus_classic_static(D: int, R: float) -> Image.Image:
    """专注大屏圆盘静态层：黑表圈 + 冷紫灰盘面（同翻页牌分段渐变语言）+ 刻度 + 12/3/6/9 数字。"""
    k = D / 554.0
    img = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    cx = cy = D / 2.0
    # 表圈：纯黑外环 + 微亮凉边（同翻页牌外框）
    _circle(img, cx, cy, R, fill="#000000", fill_a=1.0)
    _circle(img, cx, cy, R, fill=None, outline="#22212A", outline_a=1.0, outline_w=max(1.0, 1.0 * k))
    # 盘面：竖向分段渐变（上 42,40,47 → 33,31,39，中缝感 → 下半 55,51,63 → 58,53,69）
    r_in = R - max(2.0, 21.0 * k)
    size = int(math.ceil(r_in * 2)) + 4
    grad = gradient_rgb(size, size, [(0.0, "#38353F"), (0.30, "#2E2C36"), (0.47, "#27252F"),
                                     (0.53, "#34313D"), (0.80, "#3A3645"), (1.0, "#3C3747")], "v")
    face = mask_layer(rounded_mask(size, size, size // 2), grad=grad)
    composite_at(img, face, int(round(cx - size / 2.0)), int(round(cy - size / 2.0)))
    # 盘面内外细环（亮边语言：上半略亮、下半略暗）
    _circle(img, cx, cy, r_in, fill=None, outline="#4C4A5A", outline_a=0.95, outline_w=max(1.0, 1.6 * k))
    _circle(img, cx, cy, r_in * 0.955, fill=None, outline="#2D2B37", outline_a=0.80, outline_w=max(1.0, 1.0 * k))
    _circle(img, cx, cy, r_in * 0.60, fill=None, outline="#4A4758", outline_a=0.35, outline_w=max(1.0, 0.8 * k))
    # 60 分钟刻度 + 12 主刻度
    for m in range(60):
        ang = m * 6.0
        main = m % 5 == 0
        r0 = r_in * (0.865 if main else 0.915)
        r1 = r_in * 0.945
        x1, y1 = _polar(cx, cy, r0, ang)
        x2, y2 = _polar(cx, cy, r1, ang)
        _line(img, x1, y1, x2, y2, "#9F95B4" if main else "#4A4758",
              0.92 if main else 0.60, max(1, int(round((3.0 if main else 1.2) * k))))
    # 12/3/6/9：淡紫粗窄数字（与翻页数字同字体同色）
    for i, label in ((0, "12"), (3, "3"), (6, "6"), (9, "9")):
        x, y = _polar(cx, cy, r_in * 0.70, i * 30.0)
        f = font("dinb", max(8, int(round(44 * k))))
        render_text(img, label, f, x, y, color="#C8BDDD", alpha=0.96, halign="center", valign="middle")
    # 其余整点：淡紫小菱形点（呼应翻页牌简洁几何）
    for i in range(12):
        if i % 3 == 0:
            continue
        x, y = _polar(cx, cy, r_in * 0.72, i * 30.0)
        _circle(img, x, y, max(1.2, 3.2 * k), fill="#9F95B4", fill_a=0.72)
    return img


def _focus_classic_render(cfg, now, work_w: int, work_h: int) -> RenderResult:
    """专注大屏圆盘：与翻页时钟同高同心（screen y 与尺寸一致），冷紫灰配色。"""
    k_h, _W, H, _pw, _gap = _focus_flip_metrics(work_w, work_h, 3 if cfg.get("show_seconds") else 2)
    D = H
    R = D / 2.0 - max(2.0, 6.0 * k_h)
    img = _focus_classic_static(D, round(R, 2)).copy()
    cx = cy = D / 2.0
    s = D / 554.0
    hour_deg = ((now.hour % 12) + now.minute / 60.0) * 30.0
    min_deg = (now.minute + now.second / 60.0) * 6.0
    sec_deg = now.second * 6.0
    # 指针投影
    for d_, ln, wd in ((hour_deg, R * 0.50, 9.0), (min_deg, R * 0.72, 6.0), (sec_deg, R * 0.80, 2.2)):
        x1, y1 = _polar(cx + 2.4 * s, cy + 3.0 * s, ln, d_)
        _line(img, cx + 2.4 * s, cy + 3.0 * s, x1, y1, "#000000", 0.35, max(1, int(round(wd * s))))
    # 时针 / 分针：淡紫同色系（时深分浅，层次分明），圆头棒针
    _watch_hand(img, cx, cy, hour_deg, R * 0.50, 9.0 * s, "#B9AEDA", 0.98)
    _watch_hand(img, cx, cy, min_deg, R * 0.72, 6.0 * s, "#DCD4EE", 0.98)
    # 秒针：低饱和灰紫细针 + 尾部配重
    tail_x, tail_y = _polar(cx, cy, R * 0.17, sec_deg + 180.0)
    tip_x, tip_y = _polar(cx, cy, R * 0.80, sec_deg)
    _line(img, tail_x, tail_y, tip_x, tip_y, "#8E86A6", 0.95, max(1, int(round(2.0 * s))))
    _circle(img, tip_x, tip_y, max(1.4, 2.4 * s), fill="#8E86A6", fill_a=0.95)
    # 轴心：深底 + 淡紫圈 + 亮芯
    _watch_center(img, cx, cy, 7.0 * s, "#15141B", "#C8BDDD", s)
    _circle(img, cx, cy, 2.6 * s, fill="#DCD4EE", fill_a=0.90)
    _zone_time(cx - R, cy - R, R * 2.0, R * 2.0)
    return _finish(img, (0, 0, 0, 0), {"anchor": "nw"}, s)
