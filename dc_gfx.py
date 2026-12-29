# -*- coding: utf-8 -*-
"""Pillow 绘图工具箱：抗锯齿卡片、阴影、辉光、渐变文字、字距排版。

所有函数只依赖 Pillow，不依赖 Tk，便于单独生成主题预览图。
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from dc_paths import RES_DIR

_FONT_DIR = Path(r"C:\Windows\Fonts")
_ASSET_DIR = RES_DIR / "assets"
# 随包附带的开源字体（不依赖系统是否安装）
BUNDLED_FONT_FILES = {
    "doto": _ASSET_DIR / "fonts" / "Doto.ttf",  # Doto 点阵字体（SIL OFL 1.1）
}
FONT_FILES = {
    "light": "segoeuil.ttf",     # Segoe UI Light
    "sans": "segoeui.ttf",       # Segoe UI
    "semi": "seguisb.ttf",       # Segoe UI Semibold
    "bold": "segoeuib.ttf",      # Segoe UI Bold
    "mono": "consola.ttf",       # Consolas
    "monob": "consolab.ttf",     # Consolas Bold
    "serif": "georgia.ttf",      # Georgia
    "serifi": "georgiai.ttf",
    "serifb": "georgiab.ttf",
    "cn": "msyh.ttc",            # 微软雅黑
    "cnl": "msyhl.ttc",          # 微软雅黑 Light
    "cnb": "msyhbd.ttc",
    "song": "simsun.ttc",        # 宋体
    "kai": "simkai.ttf",         # 楷体
    "fen": "simfang.ttf",        # 仿宋
    "zhongs": "STZHONGS.TTF",    # 华文中宋
    "din": "bahnschrift.ttf",    # Bahnschrift（工业 DIN 风，取 SemiBold 变体）
    "dinb": "bahnschrift.ttf",   # Bahnschrift 粗窄体（专注大屏翻页数字：Weight 700 / Width 84）
    "dinl": "bahnschrift.ttf",   # Bahnschrift 细窄体（专注大屏日期数字：Weight 300 / Width 83）
    "round": "GOTHIC.TTF",       # Century Gothic（几何圆体）
}

# 时钟数字字体：只保留少量最适合读时的风格，跟随主题或手动指定
OVERRIDE_FONTS = {
    "auto": None,
    "light": "light",
    "sans": "semi",
    "bold": "bold",
    "mono": "monob",
    "serif": "serif",
    "din": "din",
    "round": "round",
}


@lru_cache(maxsize=256)
def font(key: str, size: int) -> ImageFont.FreeTypeFont:
    size = max(6, int(round(size)))
    bundled = BUNDLED_FONT_FILES.get(key)
    path = bundled if (bundled is not None and bundled.is_file()) else (_FONT_DIR / FONT_FILES.get(key, FONT_FILES["sans"]))
    try:
        f = ImageFont.truetype(str(path), size)
        if key == "din":
            # Bahnschrift 是可变字体，固定用 SemiBold 实例，读时更清晰有力
            try:
                f.set_variation_by_name("SemiBold")
            except Exception:
                pass
        elif key == "dinb":
            # Bahnschrift 粗窄体：Weight 700 + Width 84（0 墨迹宽高比 ≈ 0.50，接近大屏翻页参考数字）
            try:
                f.set_variation_by_axes([700, 84])
            except Exception:
                try:
                    f.set_variation_by_name("Bold SemiCondensed")
                except Exception:
                    pass
        elif key == "dinl":
            # Bahnschrift 细窄体：Weight 300 + Width 83，供专注大屏日期数字使用
            try:
                f.set_variation_by_axes([300, 83])
            except Exception:
                try:
                    f.set_variation_by_name("Light SemiCondensed")
                except Exception:
                    pass
        elif key == "doto":
            # Doto 可变字体：Bold 字重的点阵数字既清晰又有辨识度
            try:
                f.set_variation_by_name("Bold")
            except Exception:
                pass
        return f
    except Exception:
        try:
            return ImageFont.truetype(str(_FONT_DIR / "segoeui.ttf"), size)
        except Exception:
            return ImageFont.load_default()


# ---------------------------------------------------------------------------
# 颜色
# ---------------------------------------------------------------------------
def rgb(color: str | tuple) -> tuple[int, int, int]:
    if isinstance(color, tuple):
        return int(color[0]), int(color[1]), int(color[2])
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def rgba(color: str | tuple, a: float = 1.0) -> tuple[int, int, int, int]:
    r, g, b = rgb(color)
    return r, g, b, max(0, min(255, int(round(a * 255))))


def luma(color: str | tuple) -> float:
    r, g, b = rgb(color)
    return 0.299 * r + 0.587 * g + 0.114 * b


def contrast_fg(bg: str | tuple) -> str:
    return "#101014" if luma(bg) > 150 else "#FFFFFF"


def mix(c1: str | tuple, c2: str | tuple, t: float) -> tuple[int, int, int]:
    a, b = rgb(c1), rgb(c2)
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))  # type: ignore[return-value]


def _norm_stops(stops: Sequence) -> list[tuple[float, tuple[int, int, int]]]:
    out = [(float(p), rgb(c)) for p, c in stops]
    out.sort(key=lambda x: x[0])
    return out


def _interp(stops: Sequence[tuple[float, tuple[int, int, int]]], t: float) -> tuple[int, int, int]:
    if t <= stops[0][0]:
        return stops[0][1]
    if t >= stops[-1][0]:
        return stops[-1][1]
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if p0 <= t <= p1:
            k = (t - p0) / max(1e-9, p1 - p0)
            return tuple(int(round(c0[j] + (c1[j] - c0[j]) * k)) for j in range(3))  # type: ignore[return-value]
    return stops[-1][1]


def _freeze_stops(stops: Sequence) -> tuple:
    out = []
    for p, c in stops:
        out.append((float(p), c if isinstance(c, str) else tuple(c)))
    return tuple(out)


@lru_cache(maxsize=64)
def _gradient_rgb(w: int, h: int, direction: str, st: tuple) -> Image.Image:
    norm = _norm_stops(st)
    if direction == "v":
        line = Image.new("RGB", (1, h))
        px = line.load()
        for y in range(h):
            px[0, y] = _interp(norm, y / max(1, h - 1))
        return line.resize((w, h), Image.Resampling.NEAREST)
    if direction == "h":
        line = Image.new("RGB", (w, 1))
        px = line.load()
        for x in range(w):
            px[x, 0] = _interp(norm, x / max(1, w - 1))
        return line.resize((w, h), Image.Resampling.NEAREST)
    # 斜向：先画 64x64 小图再放大，避免逐像素处理大图
    small = Image.new("RGB", (64, 64))
    px = small.load()
    for yy in range(64):
        for xx in range(64):
            px[xx, yy] = _interp(norm, (xx + yy) / 126.0)
    return small.resize((w, h), Image.Resampling.BICUBIC)


def gradient_rgb(w: int, h: int, stops: Sequence, direction: str = "v") -> Image.Image:
    """生成多段渐变 RGB 图（结果带缓存，调用方不要原地修改）。direction: v / h / d。"""
    return _gradient_rgb(max(1, int(w)), max(1, int(h)), direction, _freeze_stops(stops))


# ---------------------------------------------------------------------------
# 抗锯齿遮罩与卡片
# ---------------------------------------------------------------------------
@lru_cache(maxsize=16)
def rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    w, h = max(1, int(w)), max(1, int(h))
    radius = max(0, min(int(radius), w // 2, h // 2))
    # 小尺寸圆角（按钮 / 胶囊 / 表盘刻度）用 4 倍超采样让弧边更顺滑；大尺寸卡片用 2 倍控制内存。
    ss = 4 if w * h <= 65536 else 2
    big = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=radius * ss, fill=255)
    return big.resize((w, h), Image.Resampling.LANCZOS)


@lru_cache(maxsize=24)
def outline_mask(w: int, h: int, radius: int, width: int) -> Image.Image:
    w, h = max(1, int(w)), max(1, int(h))
    width = max(1, int(width))
    outer = rounded_mask(w, h, radius)
    iw, ih = max(1, w - 2 * width), max(1, h - 2 * width)
    inner = rounded_mask(iw, ih, max(0, radius - width))
    canvas = Image.new("L", (w, h), 0)
    if iw > 1 and ih > 1:
        canvas.paste(inner, (width, width))
    elif w > 2 * width and h > 2 * width:
        canvas.paste(inner, (width, width))
    return ImageChops.subtract(outer, canvas)


def mask_layer(mask: Image.Image, color: Optional[str | tuple] = None, a: float = 1.0,
               grad: Optional[Image.Image] = None) -> Image.Image:
    if grad is not None:
        layer = grad.convert("RGBA")
    else:
        layer = Image.new("RGBA", mask.size, rgba(color or "#FFFFFF", 0))
    if a < 0.999:
        mask = mask.point(lambda v: int(v * a))
    layer.putalpha(mask)
    return layer


def composite_at(base: Image.Image, layer: Image.Image, x: int, y: int) -> None:
    """把 layer 合成到 base 的 (x,y)，自动裁掉越界部分（支持负坐标）。"""
    x, y = int(round(x)), int(round(y))
    sx = max(0, -x)
    sy = max(0, -y)
    dx = max(0, x)
    dy = max(0, y)
    w = min(layer.width - sx, base.width - dx)
    h = min(layer.height - sy, base.height - dy)
    if w <= 0 or h <= 0:
        return
    if sx or sy or w < layer.width or h < layer.height:
        layer = layer.crop((sx, sy, sx + w, sy + h))
    base.alpha_composite(layer, (dx, dy))


def paste_rounded(base: Image.Image, box: tuple, radius: int, color: Optional[str] = None,
                  grad: Optional[Image.Image] = None, a: float = 1.0,
                  outline: Optional[str] = None, outline_a: float = 1.0, outline_w: int = 1,
                  outline_grad: Optional[Image.Image] = None) -> None:
    x, y, w, h = [int(round(v)) for v in box]
    if w <= 0 or h <= 0:
        return
    r = max(0, min(int(radius), w // 2, h // 2))
    m = rounded_mask(w, h, r)
    if grad is not None and grad.size != (w, h):
        grad = grad.resize((w, h), Image.Resampling.BICUBIC)
    composite_at(base, mask_layer(m, color, a, grad), x, y)
    if outline or outline_grad is not None:
        om = outline_mask(w, h, r, max(1, int(outline_w)))
        if outline_grad is not None:
            og = outline_grad if outline_grad.size == (w, h) else outline_grad.resize((w, h), Image.Resampling.BICUBIC)
            composite_at(base, mask_layer(om, a=outline_a, grad=og), x, y)
        else:
            composite_at(base, mask_layer(om, color=outline, a=outline_a), x, y)


@lru_cache(maxsize=32)
def _shadow_layer(w: int, h: int, radius: int, blur: float, color: str, a: float) -> tuple[Image.Image, int]:
    pad = int(math.ceil(blur * 3)) + 2
    m = Image.new("L", (w + 2 * pad, h + 2 * pad), 0)
    ImageDraw.Draw(m).rounded_rectangle(
        (pad, pad, pad + w - 1, pad + h - 1), radius=max(0, min(int(radius), w // 2, h // 2)), fill=255
    )
    m = m.filter(ImageFilter.GaussianBlur(max(0.1, blur)))
    if a < 0.999:
        m = m.point(lambda v: int(v * a))
    return mask_layer(m, color), pad


def rounded_shadow(base: Image.Image, box: tuple, radius: int, blur: float,
                   offset: tuple = (0, 6), color: str = "#000000", a: float = 0.5) -> None:
    """圆角投影（按尺寸/模糊半径缓存，重复帧几乎零成本）。"""
    x, y, w, h = [int(round(v)) for v in box]
    if w <= 0 or h <= 0:
        return
    layer, pad = _shadow_layer(w, h, max(0, int(round(radius))), round(max(0.1, float(blur)), 2), color, round(float(a), 3))
    composite_at(base, layer, x - pad + int(round(offset[0])), y - pad + int(round(offset[1])))


def rounded_glow(base: Image.Image, box: tuple, radius: int, blur: float, color: str, a: float = 0.5) -> None:
    """向外扩散的彩色辉光（常与卡片边框搭配）。"""
    rounded_shadow(base, box, radius, blur, (0, 0), color, a)


@lru_cache(maxsize=4)
def _radial_mask(n: int = 192) -> Image.Image:
    """椭圆径向渐变遮罩：中心不透明，边缘精确衰减到 0。"""
    img = Image.new("L", (n, n), 0)
    px = img.load()
    c = (n - 1) / 2.0
    for y in range(n):
        dy = (y - c) / c
        for x in range(n):
            dx = (x - c) / c
            d = math.sqrt(dx * dx + dy * dy)
            v = 1.0 - d
            if v > 0:
                v = v * v * (3.0 - 2.0 * v)
                px[x, y] = int(255 * v)
    return img


def soft_glow(base: Image.Image, center: tuple, size: tuple, color: str, a: float = 0.5,
              falloff: float = 1.0) -> None:
    """椭圆形柔光斑，用作背景氛围光；边缘平滑衰减到全透明，不会出现硬边。"""
    w, h = max(2, int(size[0])), max(2, int(size[1]))
    g = _radial_mask(192).resize((w, h), Image.Resampling.BICUBIC)
    if falloff != 1.0:
        g = g.point(lambda v: int(255 * ((v / 255.0) ** falloff)))
    if a < 0.999:
        g = g.point(lambda v: int(v * a))
    layer = mask_layer(g, color)
    composite_at(base, layer, int(center[0] - w / 2), int(center[1] - h / 2))


def clip_layer(base: Image.Image, layer: Image.Image, box: tuple, radius: int) -> None:
    """把完整尺寸的 layer 以圆角矩形裁切后叠到 base。"""
    x, y, w, h = [int(round(v)) for v in box]
    region = layer.crop((x, y, x + w, y + h))
    m = rounded_mask(w, h, radius)
    region.putalpha(ImageChops.multiply(region.getchannel("A"), m))
    composite_at(base, region, x, y)


# ---------------------------------------------------------------------------
# 文字
# ---------------------------------------------------------------------------
def ink_origin(f: ImageFont.FreeTypeFont, text: str, x: float, y: float,
               halign: str = "left", valign: str = "top", ref: Optional[str] = None) -> tuple[int, int, tuple]:
    """根据字形实际墨迹边界计算 draw.text 的起点，返回 (dx, dy, ink_bbox)。"""
    l, t, r, b = f.getbbox(text)
    if ref:
        _, rt, _, rb = f.getbbox(ref)
    else:
        rt, rb = t, b
    if halign == "left":
        dx = x - l
    elif halign == "right":
        dx = x - r
    elif halign == "center":
        dx = x - (l + r) / 2
    else:
        dx = x
    if valign == "top":
        dy = y - rt
    elif valign == "bottom":
        dy = y - rb
    elif valign == "middle":
        dy = y - (rt + rb) / 2
    else:
        dy = y
    dx, dy = int(round(dx)), int(round(dy))
    return dx, dy, (dx + l, dy + t, dx + r, dy + b)


@lru_cache(maxsize=768)
def fit_font(key: str, text: str, target: float, max_w: Optional[float] = None,
             max_h: Optional[float] = None, ref: str = "0123456789") -> tuple[ImageFont.FreeTypeFont, int]:
    """按目标字号取字体；若超出宽/高限制则等比缩小。高度以 ref 的墨迹高度衡量。"""
    target = max(6, int(round(target)))
    f = font(key, target)
    factor = 1.0
    if max_w:
        adv = f.getlength(text)
        if adv > 0:
            factor = min(factor, float(max_w) / adv)
    if max_h:
        _, t, _, b = f.getbbox(ref)
        ih = max(1, b - t)
        factor = min(factor, float(max_h) / ih)
    if factor < 0.995:
        size = max(6, int(target * factor * 0.992))
        f = font(key, size)
        return f, size
    return f, target


@lru_cache(maxsize=64)
def digits_sample(key: str, pattern: str, target: float) -> str:
    """按字体里最宽的数字字符拼出参考串（pattern 中的 H/M/S 替换为最宽数字）。"""
    probe = font(key, max(6, int(round(target))))
    widest = max("0123456789", key=lambda ch: probe.getlength(ch))
    return "".join(widest if ch in "HhMmSs" else ch for ch in pattern)


@lru_cache(maxsize=256)
def fit_digits_font(key: str, pattern: str, target: float, max_w: Optional[float] = None,
                    max_h: Optional[float] = None, ref: str = "0123456789"):
    """按“最宽数字组合”计算字号：同一时钟内的时 / 分 / 秒 / 日期数字字号统一，
    不会因为当前数字（如 11 比 34 窄）而忽大忽小；pattern 用 H/M/S 占位（如 "HH:MM"）。"""
    sample = digits_sample(key, pattern, target)
    return fit_font(key, sample, target, max_w=max_w, max_h=max_h, ref=ref)


def render_text(base: Image.Image, text: str, f: ImageFont.FreeTypeFont, x: float, y: float, *,
                color: str = "#FFFFFF", alpha: float = 1.0, stops: Optional[Sequence] = None,
                grad_dir: str = "v", halign: str = "left", valign: str = "top",
                shadow: Optional[tuple] = None, glow: Optional[tuple] = None,
                ref: Optional[str] = None) -> tuple:
    """绘制抗锯齿文字（支持渐变、投影、辉光）。shadow=(color,a,blur,(dx,dy))，glow=(color,a,blur)。

    返回墨迹视觉边界 (l,t,r,b)。
    """
    dx, dy, ink = ink_origin(f, text, x, y, halign, valign, ref)
    l, t, r, b = f.getbbox(text)
    tw, th = max(1, r - l), max(1, b - t)
    big = int(math.ceil(max(
        (shadow[2] * 3 + 4) if shadow else 0,
        (glow[2] * 3 + 4) if glow else 0,
        8,
    )))
    mw, mh = tw + 2 * big, th + 2 * big
    mask = Image.new("L", (mw, mh), 0)
    ImageDraw.Draw(mask).text((big - l, big - t), text, font=f, fill=255)
    base_x, base_y = dx + l - big, dy + t - big

    if shadow:
        s_col, s_a, s_blur, s_off = shadow
        sm = mask.filter(ImageFilter.GaussianBlur(max(0.1, s_blur)))
        composite_at(base, mask_layer(sm, s_col, s_a), base_x + s_off[0], base_y + s_off[1])
    if glow:
        g_col, g_a, g_blur = glow
        gm = mask.filter(ImageFilter.GaussianBlur(max(0.1, g_blur)))
        composite_at(base, mask_layer(gm, g_col, g_a), base_x, base_y)

    if stops is not None:
        grad = gradient_rgb(mw, mh, stops, grad_dir)
        layer = grad.convert("RGBA")
        mm = mask if alpha >= 0.999 else mask.point(lambda v: int(v * alpha))
        layer.putalpha(mm)
        composite_at(base, layer, base_x, base_y)
    else:
        composite_at(base, mask_layer(mask, color, alpha), base_x, base_y)
    return ink


def _is_cjk_char(ch: str) -> bool:
    """是否中日韩文字（拉丁字体没有这些字形，直接画会变成豆腐块方框）。"""
    o = ord(ch)
    return (0x2E80 <= o <= 0x9FFF) or (0xF900 <= o <= 0xFAFF) or (0xFF00 <= o <= 0xFF60)


def render_mixed_cjk(base: Image.Image, text: str, f: ImageFont.FreeTypeFont, x: float, y: float, *,
                     cjk_key: str = "cnl", color: str = "#FFFFFF", alpha: float = 1.0,
                     halign: str = "center", valign: str = "middle",
                     ref: Optional[str] = None) -> None:
    """绘制“拉丁字形 + 中文字形”混排文本。

    主题数字字体保持不变（皮肤风格不变），只有中文（本项目里只有「天」一个字）
    换用中文字体：拉丁字体没有中文字形，整串换字体会让皮肤风格跑偏，
    不换又会出现豆腐块，所以按字符分段绘制。
    """
    if not text:
        return
    runs: list[list] = []
    for ch in text:
        cjk = _is_cjk_char(ch)
        if runs and runs[-1][1] == cjk:
            runs[-1][0] += ch
        else:
            runs.append([ch, cjk])
    if len(runs) == 1 and not runs[0][1]:
        render_text(base, text, f, x, y, color=color, alpha=alpha, halign=halign,
                    valign=valign, ref=ref)
        return
    try:
        fs = max(6, int(round(getattr(f, "size", 24))))
    except Exception:
        fs = 24
    fcjk = font(cjk_key, fs)
    parts = []
    total = 0.0
    for t, cjk in runs:
        pf = fcjk if cjk else f
        w = float(pf.getlength(t))
        parts.append((t, pf, cjk, w))
        total += w
    if halign == "center":
        cx = x - total / 2.0
    elif halign == "right":
        cx = x - total
    else:
        cx = x
    # 垂直基准取主字体 ref 的墨迹中线；中文段落按自己的 ref 中线做补偿，保证同行对齐
    rmid = 0.0
    try:
        _, rt, _, rb = f.getbbox(ref or "0123456789")
        rmid = (rt + rb) / 2.0
    except Exception:
        pass
    for t, pf, cjk, w in parts:
        yy = y
        if cjk and valign == "middle":
            try:
                _, ct, _, cb = pf.getbbox(ref or "0123456789")
                yy = y + ((ct + cb) / 2.0 - rmid)
            except Exception:
                pass
        render_text(base, t, pf, cx, yy, color=color, alpha=alpha, halign="left",
                    valign=valign, ref=ref)
        cx += w


def render_tabular(base: Image.Image, text: str, f: ImageFont.FreeTypeFont, cx: float, cy: float, *,
                   color: str = "#FFFFFF", alpha: float = 1.0,
                   stops: Optional[Sequence] = None, grad_dir: str = "v",
                   shadow: Optional[tuple] = None, glow: Optional[tuple] = None,
                   cell_w: Optional[float] = None, tracking: float = 0.0,
                   ref: str = "0123456789") -> tuple:
    """等宽格子排版数字：每个字符占相同宽度，整串以 cx 水平居中、按 ref 垂直居中。

    与 render_text(halign="center") 的区别：后者按实际墨迹边界居中，数字变化时
    （如 11 -> 34）整串会左右偏移；本函数按固定格宽排布，数字变化时位置完全稳定，
    适合翻页牌等需要严格对齐的读时数字。返回整串的墨迹视觉边界 (l, t, r, b)。
    """
    if not text:
        return (cx, cy, cx, cy)
    if cell_w is None:
        cell_w = max(f.getlength(ch) for ch in "0123456789")
    cell = max(1.0, float(cell_w) + float(tracking))
    n = len(text)
    start = float(cx) - cell * n / 2.0
    left = top = None
    right = bottom = None
    for i, ch in enumerate(text):
        ccx = start + cell * (i + 0.5)
        # render_text(halign="center") 按排版框居中，而 TrueType 数字的墨迹相对排版框
        # 常有左右偏移（如 1 偏左、0 居中）；这里按真实墨迹边界校正，使每位数字严格居中。
        l0, _, r0, _ = f.getbbox(ch)
        layout_c = (l0 + r0) / 2.0
        m = f.getmask(ch, mode="L")
        bb = m.getbbox()
        tight_c = (bb[0] + bb[2]) / 2.0 if bb else layout_c
        ink = render_text(base, ch, f, ccx - tight_c + layout_c, cy, color=color, alpha=alpha,
                          stops=stops, grad_dir=grad_dir, halign="center", valign="middle",
                          shadow=shadow, glow=glow, ref=ref)
        l, t, r, b = ink
        if left is None or l < left:
            left = l
        if top is None or t < top:
            top = t
        if right is None or r > right:
            right = r
        if bottom is None or b > bottom:
            bottom = b
    return (left, top, right, bottom)


@lru_cache(maxsize=128)
def glyph_preview(text: str, key: str, px: int, color: str, alpha: float = 1.0) -> Image.Image:
    """缓存一段文字的离屏字形图（用于设置面板里的“88”字体预览，避免每次重绘重新栅格化）。

    返回的 RGBA 图像只读使用（面板仅做 composite_at 贴图），不要就地修改。
    """
    px = max(6, int(round(px)))
    f = font(key, px)
    l, t, r, b = f.getbbox(text)
    w, h = max(1, int(r - l)), max(1, int(b - t))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    render_text(img, text, f, -l, -t, color=color, alpha=alpha, halign="left", valign="top")
    return img


def draw_glow_text(base: Image.Image, origin: tuple, text: str, f: ImageFont.FreeTypeFont,
                   fill: str, glow_color: str, glow_alpha: float = 0.55, blur: float = 12.0) -> None:
    """给定 draw.text 起点绘制辉光文字（坐标与普通 draw.text 一致）。"""
    ox, oy = int(round(origin[0])), int(round(origin[1]))
    l, t, r, b = f.getbbox(text)
    big = int(math.ceil(blur * 3 + 4))
    mw, mh = max(1, r - l) + 2 * big, max(1, b - t) + 2 * big
    mask = Image.new("L", (mw, mh), 0)
    ImageDraw.Draw(mask).text((big - l, big - t), text, font=f, fill=255)
    gm = mask.filter(ImageFilter.GaussianBlur(max(0.1, blur)))
    composite_at(base, mask_layer(gm, glow_color, glow_alpha), ox + l - big, oy + t - big)
    ImageDraw.Draw(base).text((ox, oy), text, font=f, fill=rgba(fill, 1.0))


def tracked_width(f: ImageFont.FreeTypeFont, text: str, tracking: float = 0.0) -> float:
    if not text:
        return 0.0
    return sum(f.getlength(ch) for ch in text) + tracking * max(0, len(text) - 1)


def draw_tracked(base: Image.Image, text: str, f: ImageFont.FreeTypeFont, x: float, y: float, *,
                 color: str = "#FFFFFF", alpha: float = 1.0, tracking: float = 0.0,
                 halign: str = "left", valign: str = "middle", ref: str = "Ag中文") -> float:
    """带字距的文字，alpha 合成到 base；返回总宽度。"""
    if not text:
        return 0.0
    total = tracked_width(f, text, tracking)
    if halign == "center":
        sx = x - total / 2
    elif halign == "right":
        sx = x - total
    else:
        sx = x
    _, rt, _, rb = f.getbbox(ref)
    if valign == "top":
        y0 = y - rt
    elif valign == "bottom":
        y0 = y - rb
    else:
        y0 = y - (rt + rb) / 2
    if alpha >= 0.999:
        d = ImageDraw.Draw(base)
        cur = sx
        for ch in text:
            if ch != " ":
                d.text((cur, y0), ch, font=f, fill=rgba(color, 1.0))
            cur += f.getlength(ch) + tracking
    else:
        pad = 4
        layer = Image.new("RGBA", (int(total) + pad * 2, int(rb - rt) + pad * 2 + 8), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        cur = pad
        for ch in text:
            if ch != " ":
                d.text((cur, pad - rt), ch, font=f, fill=rgba(color, 1.0))
            cur += f.getlength(ch) + tracking
        if alpha < 0.999:
            layer.putalpha(layer.getchannel("A").point(lambda v: int(v * alpha)))
        composite_at(base, layer, int(round(sx - pad)), int(round(y0 + rt - pad)))
    return total


@lru_cache(maxsize=768)
def fit_tracked_font(key: str, text: str, target: float, max_w: float, tracking_ratio: float = 0.0,
                     ref: str = "Ag中文") -> tuple[ImageFont.FreeTypeFont, float, float]:
    """以字距 tracking = size * tracking_ratio 排版，自动缩小字号以适应 max_w。返回 (font, size, tracking)。"""
    size = max(6, int(round(target)))
    while size > 6:
        f = font(key, size)
        tr = size * tracking_ratio
        if tracked_width(f, text, tr) <= max_w:
            return f, float(size), tr
        size = max(6, int(size * 0.94))
    f = font(key, 6)
    return f, 6.0, 6 * tracking_ratio


def sparkle(base: Image.Image, cx: float, cy: float, r: float, color: str, a: float = 1.0) -> None:
    """四角星装饰（4 倍超采样遮罩，边缘平滑无锯齿）。"""
    r = max(1.0, float(r))
    k = r * 0.24
    pts = [(0.0, -r), (k, -k), (r, 0.0), (k, k), (0.0, r), (-k, k), (-r, 0.0), (-k, -k)]
    pad = int(math.ceil(r)) + 2
    size = pad * 2
    ss = 4
    mask = Image.new("L", (size * ss, size * ss), 0)
    c = pad * ss
    ImageDraw.Draw(mask).polygon([(c + px * ss, c + py * ss) for px, py in pts], fill=255)
    mask = mask.resize((size, size), Image.Resampling.BOX)
    composite_at(base, mask_layer(mask, color, a), int(round(cx - pad)), int(round(cy - pad)))


def wavy_line(base: Image.Image, x1: float, x2: float, y: float, amplitude: float, period: float,
              width: int, color: str, a: float = 1.0, phase: float = 0.0) -> None:
    if x2 <= x1:
        return
    n = max(12, int(x2 - x1))
    pts = []
    for i in range(n + 1):
        t = i / n
        xx = x1 + (x2 - x1) * t
        yy = y + math.sin((t * (x2 - x1) / max(1.0, period)) * 2 * math.pi + phase) * amplitude
        pts.append((xx, yy))
    lw = max(1, int(width))
    pad = lw + 4
    layer_w = int(math.ceil(x2 - x1)) + pad * 2
    layer_h = int(math.ceil(amplitude * 2)) + pad * 2 + 4
    ox, oy = x1 - pad, y - amplitude - pad
    ss = 4
    mask = Image.new("L", (layer_w * ss, layer_h * ss), 0)
    d = ImageDraw.Draw(mask)
    local = [((px - ox) * ss, (py - oy) * ss) for px, py in pts]
    d.line(local, fill=255, width=lw * ss, joint="curve")
    r = lw * ss / 2.0
    for px, py in (local[0], local[-1]):
        d.ellipse((px - r, py - r, px + r, py + r), fill=255)
    mask = mask.resize((layer_w, layer_h), Image.Resampling.BOX)
    composite_at(base, mask_layer(mask, color, a), int(round(ox)), int(round(oy)))


def fmt_hm(parts: dict) -> str:
    return parts["hm"]


def fmt_hms(parts: dict) -> str:
    return parts["hms"]


def zero_pad(v: int, n: int = 2) -> str:
    return str(int(v)).zfill(n)
