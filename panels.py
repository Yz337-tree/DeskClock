# -*- coding: utf-8 -*-
"""DeskClock 面板层：隐藏待办清单 + 外观设置。

两块面板都是无边框圆角窗口，内容用 Pillow 绘制到 Canvas，保持与时钟一致的视觉语言；
待办输入框使用原生 tk.Entry，确保中文输入法、粘贴、光标都正常工作。
"""
from __future__ import annotations

import calendar
import ctypes
import difflib
import logging
import math
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

from PIL import Image, ImageChops, ImageDraw, ImageTk

from clock_themes import (
    date_font_key as resolve_date_font,
    theme_date_pill_palette as _pill_palette,
)
from core import (
    DATE_TEMPLATE_DEFAULT, _clean_template, bring_to_front,
    WEEKDAY_CN, format_date, format_due, format_hotkey, is_day_period, lunar_text, make_tool_window, normalize_hm,
    parse_due, parse_due_input, parse_hm_input,
)
from dc_gfx import (
    OVERRIDE_FONTS, composite_at, contrast_fg, draw_tracked, font, glyph_preview, gradient_rgb,
    mask_layer, outline_mask, paste_rounded, render_mixed_cjk, render_text, rgba, rgb,
    rounded_mask,
)
from dc_meta import (
    DATE_ALIGN_CHOICES, DATE_FONT_CHOICES, DATE_FORMATS, DATE_SIZE_MAX, DATE_SIZE_MIN,
    FONT_CHOICES, THEME_META as _META, THEME_ORDER, palette_for,
)
from holidays import calendar_label as holiday_calendar_label, day_info as holiday_day_info
from timers import REPEATS, WEEK_CN, format_left, normalize_hhmm

_FW_TRANS = str.maketrans("０１２３４５６７８９．：，", "0123456789.:,")

log = logging.getLogger("deskclock.panels")

# 颜色键透明必须用纯黑：旧实现用 #010203，半透明投影混色后会变成不透明深色，
# 在桌面/浅色壁纸上表现为窗口四周一圈硬黑边；纯黑键色下黑色投影自然融入透明，
# 只保留干净的圆角与 1px 描边，边缘不再发脏。
KEY_COLOR = "#000000"
MARGIN_L = 9.0

DEFAULT_TEXT = {
    "obsidian": "#ECECEF", "minimal": "#F4F3EF", "glass": "#F3F5FF", "neon": "#E9FFFB",
    "editorial": "#1F1B16", "cream": "#4B3528", "dawn": "#FFE9D8", "terminal": "#CFFFE0", "gold": "#F0D488",
    "frosted": "#17324D", "aurora": "#E8FFFA", "cyber": "#F5E9FF", "ink": "#1C2523", "monitor": "#E6F6FA",
    "flip": "#F4F2EC", "dot": "#F2F2F2", "lcd": "#0F380F", "standby": "#FFFFFF",
    # r27 补齐圆形皮肤默认文字色（此前缺键导致颜色面板回退 #FFFFFF）
    "classic": "#E8EAF0", "ring": "#F2F2F2", "retro": "#2B2118",
}


# ---------------------------------------------------------------------------
# 小型绘图辅助
# ---------------------------------------------------------------------------
def _polyline(base: Image.Image, pts: list[tuple[float, float]], color: str, alpha: float = 1.0,
              width: float = 2.0) -> None:
    lw = max(1, int(round(width)))
    pad = lw + 3
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0 = int(math.floor(min(xs))) - pad
    y0 = int(math.floor(min(ys))) - pad
    w = int(math.ceil(max(xs) - min(xs))) + pad * 2 + 2
    h = int(math.ceil(max(ys) - min(ys))) + pad * 2 + 2
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(layer).line([(x - x0, y - y0) for x, y in pts], fill=rgba(color, alpha), width=lw, joint="curve")
    composite_at(base, layer, x0, y0)


def _line(base: Image.Image, x1: float, y1: float, x2: float, y2: float, color: str,
          alpha: float = 1.0, width: float = 1.0) -> None:
    _polyline(base, [(x1, y1), (x2, y2)], color, alpha, width)


def _circle(base: Image.Image, cx: float, cy: float, r: float, fill: Optional[str] = None, fill_a: float = 1.0,
            outline: Optional[str] = None, outline_a: float = 1.0, outline_w: float = 1.6) -> None:
    d = max(2, int(round(2 * r)))
    x0, y0 = int(round(cx - r)), int(round(cy - r))
    if fill:
        composite_at(base, mask_layer(rounded_mask(d, d, d // 2), fill, fill_a), x0, y0)
    if outline:
        composite_at(base, mask_layer(outline_mask(d, d, d // 2, max(1, int(round(outline_w)))), outline, outline_a), x0, y0)


def _star_points(cx: float, cy: float, outer: float, inner: float) -> list[tuple[float, float]]:
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rr = outer if i % 2 == 0 else inner
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    return pts


def _star(base: Image.Image, cx: float, cy: float, r: float, color: str, alpha: float = 1.0,
          filled: bool = True, width: float = 2.0) -> None:
    pts = _star_points(cx, cy, r, r * 0.44)
    if not filled:
        _polyline(base, pts + [pts[0]], color, alpha, width)
        return
    pad = 3
    size = int(math.ceil(2 * r)) + pad * 2
    x0, y0 = int(math.floor(cx - r)) - pad, int(math.floor(cy - r)) - pad
    ss = 3
    m = Image.new("L", (size * ss, size * ss), 0)
    loc = [((px - x0) * ss, (py - y0) * ss) for px, py in pts]
    ImageDraw.Draw(m).polygon(loc, fill=255)
    m = m.resize((size, size), Image.Resampling.LANCZOS)
    composite_at(base, mask_layer(m, color, alpha), x0, y0)


def _ellipsize(f: Any, text: str, max_w: float) -> str:
    if f.getlength(text) <= max_w:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if f.getlength(text[:mid].rstrip() + "…") <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + "…") if lo > 0 else "…"


# ---------------------------------------------------------------------------
# 面板基类
# ---------------------------------------------------------------------------
class BasePanel(tk.Toplevel):
    def __init__(self, app, logical_w: float, logical_h: float):
        super().__init__(app.root)
        self.app = app
        self.ui = app.ui
        self.pal = palette_for(app.config.data["theme"], app.config.data.get("accent_color"))
        self.lw, self.lh = float(logical_w), float(logical_h)
        self.m = int(round(MARGIN_L * self.ui))
        self.W = int(round(self.lw * self.ui))
        self.H = int(round(self.lh * self.ui))
        self.regions: list[dict] = []
        self._img_item = None
        self.photo = None
        self._hover_key = None
        self._x: Optional[int] = None
        self._y: Optional[int] = None
        self._geom: Optional[tuple[int, int, int, int]] = None
        self._drag = None
        self._slider = None
        self._hwnd: Optional[int] = None
        self.withdraw()
        self.overrideredirect(True)
        self.configure(bg=KEY_COLOR)
        self.attributes("-transparentcolor", KEY_COLOR)
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.985)
        except Exception:
            pass
        self.canvas = tk.Canvas(self, bg=KEY_COLOR, highlightthickness=0, bd=0, takefocus=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion_pressed)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Button-3>", self._on_right_press)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        # 统一绑定在 Toplevel 上：画布或子控件（如输入框）上的滚轮事件都会沿绑定标签冒泡到这里，且只触发一次
        self.bind("<MouseWheel>", self._on_wheel)
        self.bind("<Escape>", lambda e: self.app.close_panel(self))
        self.protocol("WM_DELETE_WINDOW", lambda: self.app.close_panel(self))

    # ---- 坐标换算 ----
    def px(self, v: float) -> float:
        return v * self.ui

    def pi(self, v: float) -> int:
        return int(round(v * self.ui))

    def region(self, x: float, y: float, w: float, h: float, kind: str, key: Any, arg: Any = None, **extra: Any) -> None:
        r = {
            "x0": self.m + self.pi(x), "y0": self.m + self.pi(y),
            "x1": self.m + self.pi(x + w), "y1": self.m + self.pi(y + h),
            "kind": kind, "key": key, "arg": arg,
        }
        r.update(extra)
        self.regions.append(r)

    # ---- 画图封装（逻辑坐标） ----
    def rr(self, img: Image.Image, x: float, y: float, w: float, h: float, r: float, *,
           fill: Optional[str] = None, alpha: float = 1.0, grad: Optional[Image.Image] = None,
           outline: Optional[str] = None, outline_a: float = 1.0, outline_w: float = 1.0) -> None:
        paste_rounded(img, (self.px(x), self.px(y), self.px(w), self.px(h)), int(round(self.px(r))),
                      color=fill, grad=grad, a=alpha, outline=outline, outline_a=outline_a,
                      outline_w=max(1, int(round(self.px(outline_w)))))

    def text(self, img: Image.Image, text: str, key: str, size: float, x: float, y: float, color: str,
             alpha: float = 1.0, halign: str = "left", valign: str = "middle", ref: Optional[str] = None) -> None:
        f = font(key, max(6, int(round(self.px(size)))))
        render_text(img, text, f, self.px(x), self.px(y), color=color, alpha=alpha, halign=halign, valign=valign, ref=ref)

    def text_mixed(self, img: Image.Image, text: str, key: str, size: float, x: float, y: float,
                   color: str, alpha: float = 1.0, halign: str = "left", valign: str = "middle",
                   ref: Optional[str] = None, cjk_key: str = "cn") -> None:
        """文字绘制：中文用中文字体，其余用指定字体（拉丁字体没有中文字形）。"""
        f = font(key, max(6, int(round(self.px(size)))))
        render_mixed_cjk(img, text, f, self.px(x), self.px(y), cjk_key=cjk_key, color=color,
                         alpha=alpha, halign=halign, valign=valign, ref=ref)

    def ttrack(self, img: Image.Image, text: str, key: str, size: float, x: float, y: float, color: str,
               alpha: float = 1.0, tracking: float = 0.0, halign: str = "left", valign: str = "middle",
               ref: Optional[str] = None) -> float:
        f = font(key, max(6, int(round(self.px(size)))))
        return draw_tracked(img, text, f, self.px(x), self.px(y), color=color, alpha=alpha,
                            tracking=self.px(tracking), halign=halign, valign=valign, ref=ref or "Ag中文")

    def text_w(self, text: str, key: str, size: float) -> float:
        """文字宽度（逻辑单位）。"""
        f = font(key, max(6, int(round(self.px(size)))))
        return f.getlength(text) / self.ui

    def glyph(self, img: Image.Image, text: str, key: str, size: float, x: float, y: float, color: str,
              alpha: float = 1.0, halign: str = "right") -> None:
        """贴一段带缓存的离屏字形图（用于字体预览“88”，避免每次重绘都重新栅格化）。"""
        px_size = max(6, int(round(self.px(size))))
        g = glyph_preview(text, key, px_size, color, round(float(alpha), 3))
        gw, gh = g.size
        if halign == "right":
            left = self.px(x) - gw
        elif halign == "center":
            left = self.px(x) - gw / 2.0
        else:
            left = self.px(x)
        composite_at(img, g, int(round(left)), int(round(self.px(y) - gh / 2.0)))

    # ---- 统一面板排版辅助（所有窗口共用同一套骨架与刻度） ----
    PANEL_PAD = 24.0        # 左右内边距
    HEADER_H = 56.0         # 标题栏高度
    FOOTER_H = 44.0         # 底栏高度
    CARD_R = 12.0           # 卡片圆角
    BTN_H = 36.0            # 标准按钮 / 输入框高度
    SMALL_BTN_H = 28.0      # 小胶囊按钮高度

    def _hdr_title(self, content: Image.Image, x: float, y: float, title: str) -> float:
        self.text(content, title, "cnb", 20.0, x, y, self.pal["text"], 0.97)
        return x + self.text_w(title, "cnb", 20.0)

    def _hdr_pill(self, content: Image.Image, x: float, y: float, text: str, accent: bool = False) -> None:
        p = self.pal
        pf = font("cnb", max(6, self.pi(11.0)))
        w = pf.getlength(text) / self.ui + 20.0
        self.rr(content, x, y - 11.0, w, 22.0, 11.0, fill=p["accent"] if accent else p["surface2"], alpha=0.95)
        self.text(content, text, "cnb", 11.0, x + w / 2.0, y, p["on_accent"] if accent else p["muted"], 0.95, halign="center")

    def _panel_header(self, content: Image.Image, title: str, subtitle: str = "", pill: str = "",
                      pill_accent: bool = False,
                      right_items: Optional[list[tuple[str, str, Any]]] = None,
                      close_key: str = "close", h: float = HEADER_H,
                      sep: bool = False) -> float:
        """统一标题栏：整栏可拖 + 左标题 20 粗 + 副标题 + 计数胶囊 + 右侧文字小胶囊 + 关闭 ×。

        返回标题/胶囊之后的 x 坐标；close_key 的点击区域固定为 30×30（热区 32×32）。
        right_items: [(label, key, arg), ...]，在关闭按钮左侧依次排开（文字小胶囊 26 高）。
        """
        p = self.pal
        hk = self._hover_key or ("", "")
        W = self.lw
        self.region(0, 0, W, h, "drag", "drag")
        ccx, ccy = W - self.PANEL_PAD - 15.0, h / 2.0
        # 先算右侧按钮占位：标题 / 副标题 / 计数胶囊只在剩余宽度内绘制，超长自动省略，避免压到按钮上
        limit = ccx - 15.0 - 8.0 - 6.0
        for label, _key, _arg in reversed(right_items or []):
            limit -= self.text_w(label, "cnb", 11.0) + 18.0 + 6.0
        x = self.PANEL_PAD
        x = self._hdr_title(content, x, h / 2.0, title) + 10.0
        if subtitle and x < limit:
            f_sub = font("cn", max(6, self.pi(12.0)))
            sub = _ellipsize(f_sub, subtitle, self.px(max(8.0, limit - x)))
            self.text(content, sub, "cn", 12.0, x, h / 2.0 + 1.0, p["muted"], 0.9)
            x += self.text_w(sub, "cn", 12.0) + 10.0
        if pill and x < limit:
            pf = font("cnb", max(6, self.pi(11.0)))
            pw_ = pf.getlength(pill) / self.ui + 20.0
            if x + pw_ > limit:
                pill = _ellipsize(pf, pill, max(8.0, self.px(max(8.0, limit - x)) - 20.0))
                pw_ = pf.getlength(pill) / self.ui + 20.0
            self._hdr_pill(content, x, h / 2.0, pill, accent=pill_accent)
            x += pw_ + 8.0
        # 关闭按钮（最右）
        if hk == ("click", close_key):
            self.rr(content, ccx - 15, ccy - 15, 30, 30, 9, fill=p["hover"], alpha=0.95)
        xc = p["text"] if hk == ("click", close_key) else p["muted"]
        _line(content, self.px(ccx - 5), self.px(ccy - 5), self.px(ccx + 5), self.px(ccy + 5), xc, 0.9, self.px(1.7))
        _line(content, self.px(ccx - 5), self.px(ccy + 5), self.px(ccx + 5), self.px(ccy - 5), xc, 0.9, self.px(1.7))
        self.region(ccx - 16, ccy - 16, 32, 32, "click", close_key)
        # 右侧文字小胶囊（从右向左排）
        rx = ccx - 15.0 - 8.0
        for label, key, arg in reversed(right_items or []):
            w = self.text_w(label, "cnb", 11.0) + 18.0
            rx -= w
            hov = hk == ("click", key)
            self.rr(content, rx, h / 2.0 - 13.0, w, 26.0, 8.0,
                    fill=p["hover"] if hov else p["surface2"], alpha=0.95,
                    outline=p["line"], outline_a=0.8, outline_w=1.0)
            self.text(content, label, "cnb", 11.0, rx + w / 2.0, h / 2.0,
                      p["accent"] if hov else p["muted"], 0.95, halign="center")
            self.region(rx, h / 2.0 - 14.0, w, 28.0, "click", key, arg)
            rx -= 6.0
        if sep:
            _line(content, self.px(self.PANEL_PAD), self.px(h), self.px(W - self.PANEL_PAD), self.px(h),
                  p["line"], 0.85, max(1, self.px(1.0)))
        return x

    def _panel_footer(self, content: Image.Image, sep_y: float, hint: str = "",
                      hint_alpha: float = 0.9, hint_color: Optional[str] = None) -> float:
        """统一底栏：分隔线 + 左侧提示 + 右侧「Esc 收起」，返回底栏中线 y。"""
        p = self.pal
        W = self.lw
        _line(content, self.px(self.PANEL_PAD), self.px(sep_y), self.px(W - self.PANEL_PAD), self.px(sep_y),
              p["line"], 0.85, max(1, self.px(1.0)))
        cy = sep_y + self.FOOTER_H / 2.0
        esc_w = self.text_w("Esc 收起", "cn", 11.0)
        if hint:
            f_hint = font("cn", max(6, self.pi(11.0)))
            max_w = W - 2.0 * self.PANEL_PAD - esc_w - 12.0
            hint = _ellipsize(f_hint, hint, self.px(max(24.0, max_w)))
            self.text(content, hint, "cn", 11.0, self.PANEL_PAD, cy, hint_color or p["faint"], hint_alpha)
        self.text(content, "Esc 收起", "cn", 11.0, W - self.PANEL_PAD, cy, p["faint"], 0.95, halign="right")
        return cy

    def _btn(self, content: Image.Image, x: float, y: float, w: float, h: float, label: str, key: str,
             arg: Any = None, kind: str = "secondary", r: float = 10.0, fs: float = 12.0,
             font_key: str = "cnb") -> None:
        """标准按钮：primary 实底强调 / secondary 表面 / ghost 纯文字；统一 hover 与热区。"""
        p = self.pal
        hk = self._hover_key or ("", "")
        hov = hk == ("click", key)
        if kind == "primary":
            self.rr(content, x, y, w, h, r, fill=p["accent"], alpha=1.0 if hov else 0.94)
            tcol, ta = p["on_accent"], 0.98
        elif kind == "ghost":
            if hov:
                self.rr(content, x, y, w, h, r, fill=p["hover"], alpha=0.95)
            tcol, ta = (p["text"] if hov else p["muted"]), 0.95
        elif kind == "danger":
            self.rr(content, x, y, w, h, r, fill=p["danger"] if hov else p["surface2"],
                    alpha=0.30 if hov else 0.95, outline=p["line"], outline_a=0.85, outline_w=1.0)
            tcol, ta = (p["danger"] if hov else p["muted"]), 0.95
        else:
            self.rr(content, x, y, w, h, r, fill=p["hover"] if hov else p["surface2"], alpha=0.95,
                    outline=p["line"], outline_a=0.85, outline_w=1.0)
            tcol, ta = (p["accent"] if hov else p["muted"]), 0.95
        self.text(content, label, font_key, fs, x + w / 2.0, y + h / 2.0, tcol, ta, halign="center")
        self.region(x, y, w, h, "click", key, arg)

    def _chip_btn(self, content: Image.Image, x: float, y: float, label: str, key: str, arg: Any = None,
                  h: float = 28.0, active: bool = False, kind: str = "secondary",
                  fs: float = 11.0, w: Optional[float] = None) -> float:
        """小胶囊按钮（按文字自适应宽度，也可指定等宽 w），返回宽度。"""
        p = self.pal
        hk = self._hover_key or ("", "")
        if w is None:
            w = self.text_w(label, "cnb", fs) + 18.0
        hov = hk == ("click", key)
        if active or kind == "primary":
            self.rr(content, x, y, w, h, 8.0, fill=p["accent"], alpha=0.94 if (active or hov) else 0.85)
            tcol = p["on_accent"]
        else:
            self.rr(content, x, y, w, h, 8.0, fill=p["hover"] if hov else p["surface2"], alpha=0.95,
                    outline=p["accent"] if hov else p["line"], outline_a=0.55 if hov else 0.8, outline_w=1.0)
            tcol = p["accent"] if hov else p["muted"]
        self.text(content, label, "cnb", fs, x + w / 2.0, y + h / 2.0, tcol, 0.95, halign="center")
        self.region(x, y, w, h, "click", key, arg)
        return w

    def _card(self, content: Image.Image, x: float, y: float, w: float, h: float, r: float = CARD_R,
              fill: Optional[str] = None, alpha: float = 0.92) -> None:
        p = self.pal
        self.rr(content, x, y, w, h, r, fill=fill or p["surface"], alpha=alpha,
                outline=p["line"], outline_a=0.85, outline_w=1.0)

    def _section(self, content: Image.Image, x: float, y: float, title: str, tracking: float = 1.4,
                 fs: float = 11.5) -> float:
        """卡片内小标题：左侧 3px 强调竖条 + 文字，返回文字右侧 x。"""
        p = self.pal
        self.rr(content, x, y - 6.0, 3.0, 12.0, 1.5, fill=p["accent"], alpha=0.95)
        self.ttrack(content, title, "cnb", fs, x + 9.0, y, p["muted"], 0.92, tracking=tracking)
        return x + 9.0 + self.text_w(title, "cnb", fs) + 8.0

    def _toggle(self, content: Image.Image, x: float, y: float, on: bool, key: str, arg: Any = None) -> None:
        """统一拨动开关（34×18），中心 y；点击热区 44×28。"""
        p = self.pal
        w, h = 34.0, 18.0
        self.rr(content, x, y - h / 2.0, w, h, h / 2.0, fill=p["accent"] if on else p["surface2"],
                alpha=0.95 if on else 0.95, outline=p["line"], outline_a=0.7, outline_w=1.0)
        kx = x + w - 9.0 if on else x + 9.0
        _circle(content, self.px(kx), self.px(y), self.px(6.4),
                fill=p["on_accent"] if on else p["muted"], fill_a=0.98)
        self.region(x - 8, y - 14.0, w + 16, 28.0, "click", key, arg)

    # ---- 绘制与呈递 ----
    def _paint(self, content: Image.Image) -> None:
        W, H, m, ui = self.W, self.H, self.m, self.ui
        final = Image.new("RGBA", (W + 2 * m, H + 2 * m), (0, 0, 0, 0))
        rad = int(round(18 * ui))
        # 颜色键窗口无法表达半透明投影（会变成硬黑边），改为干净的圆角卡片 + 细描边
        if content.size != (W, H):
            content = content.resize((W, H), Image.Resampling.BILINEAR)
        content.putalpha(ImageChops.multiply(content.getchannel("A"), rounded_mask(W, H, rad)))
        composite_at(final, content, m, m)
        bm = outline_mask(W, H, rad, max(1, int(round(1.2 * ui))))
        composite_at(final, mask_layer(bm, self.pal["line"], 0.95), m, m)
        # 颜色键窗口只有 1-bit 透明：圆角抗锯齿像素若直接按 alpha 叠到键色（黑）上，
        # 会在面板四角留下一圈 1px 暗边。改为先垫面板自身底色合成，再只把覆盖率为 0 的
        # 外部像素留给键色 —— 圆角依旧平滑过渡，亮色主题下也不再有黑边。
        matte = Image.alpha_composite(Image.new("RGBA", final.size, rgba(self.pal["bg"], 1.0)), final).convert("RGB")
        solid = final.getchannel("A").point(lambda v: 255 if v >= 64 else 0)
        base = Image.new("RGB", final.size, rgb(KEY_COLOR))
        base.paste(matte, (0, 0), solid)
        self.photo = ImageTk.PhotoImage(base)
        if self._img_item is None:
            self._img_item = self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        else:
            self.canvas.itemconfig(self._img_item, image=self.photo)
        self.canvas.config(width=W + 2 * m, height=H + 2 * m)
        self._sync_geometry()

    def _sync_geometry(self) -> None:
        if not self.winfo_exists():
            return
        w, h = self.W + 2 * self.m, self.H + 2 * self.m
        if self._x is not None and self._y is not None and self.winfo_ismapped():
            # 与拖动保持一致（允许部分移出屏幕），避免拖动后被一次重绘又弹回屏幕内
            x, y = self.app.clamp_panel_pos(self._x, self._y, w, h, allow_partial=True)
            self._x, self._y = x, y
            geom = (w, h, int(x), int(y))
            if getattr(self, "_geom", None) != geom:
                self._geom = geom
                self.geometry(f"{w}x{h}+{x}+{y}")

    def show_at(self, x: int, y: int, focus_widget: Optional[tk.Widget] = None) -> None:
        if not self.winfo_exists():
            return
        w, h = self.W + 2 * self.m, self.H + 2 * self.m
        x, y = self.app.clamp_panel_pos(x, y, w, h)
        self._x, self._y = x, y
        self._geom = (w, h, int(x), int(y))
        # 映射前一帧就确定最终不透明度：不再做“先显示再透明→淡入”的动画，
        # 否则首帧会以旧不透明度闪出再消失，在桌面被其它窗口遮挡、系统繁忙时尤其明显。
        try:
            self.attributes("-alpha", 0.985)
        except Exception:
            pass
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.deiconify()
        # 先让 Tk 完成窗口层级建立再取顶层句柄：deiconify 后立刻取 winfo_id 的父窗口
        # 可能拿到 0，从而误把内部子窗口（TkChild）当顶层——置前/置顶就全部失效
        self.update_idletasks()
        if self._hwnd is None:
            self._hwnd = make_tool_window(self)
            # 解除 Win32 侧与时钟窗口的从属（owner）关系：面板激活/置前时不再连带改变时钟的
            # z 序，避免时钟处于桌面层且上方有其它窗口时被一同提起、闪一下再落回。
            try:
                ctypes.windll.user32.SetWindowLongPtrW(self._hwnd, -8, 0)  # GWLP_HWNDPARENT = 0
            except Exception:
                pass
        # 只做一次置前（SetForegroundWindow + HWND_TOPMOST），避免 lift / -topmost / SetWindowPos 反复升降
        bring_to_front(self._hwnd)
        target = focus_widget or self
        try:
            target.focus_set()
        except Exception:
            self.focus_set()

    def pixel_size(self) -> tuple[int, int]:
        return self.W + 2 * self.m, self.H + 2 * self.m

    # ---- 事件 ----
    def _find(self, x: int, y: int) -> Optional[dict]:
        # 逆序遍历：后注册的控件（按钮 / 开关 / 滑块）优先于先注册的整栏拖拽区
        for r in reversed(self.regions):
            if r["x0"] <= x <= r["x1"] and r["y0"] <= y <= r["y1"]:
                return r
        return None

    def _cursor_for(self, r: Optional[dict]) -> str:
        if not r:
            return ""
        k = r["kind"]
        if k == "drag":
            return "fleur"
        if k in ("click", "slider"):
            return "hand2"
        return ""

    def _on_motion(self, e) -> None:
        self._mouse_xy = (e.x, e.y)
        if self._drag or self._slider:
            return
        r = self._find(e.x, e.y)
        key = (r["kind"], r.get("key")) if r else None
        if r and r["kind"] == "row":
            key = (r["kind"], r.get("key"))
        if key != self._hover_key:
            self._hover_key = key
            self.canvas.config(cursor=self._cursor_for(r))
            self.on_hover_changed(key, r)

    def _on_leave(self, _e) -> None:
        if self._drag or self._slider:
            return
        if self._hover_key is not None:
            self._hover_key = None
            self.canvas.config(cursor="")
            self.on_hover_changed(None, None)

    def _on_press(self, e) -> None:
        r = self._find(e.x, e.y)
        if not r:
            return
        if r["kind"] == "drag":
            self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())
            self.canvas.config(cursor="fleur")
        elif r["kind"] == "slider":
            self._slider = r
            self.canvas.config(cursor="hand2")
            self._apply_slider(e.x)
        elif r["kind"] == "click":
            self.on_click(r)

    def _on_motion_pressed(self, e) -> None:
        if self._slider:
            self._apply_slider(e.x)
            return
        if self._drag:
            dx, dy = self._drag
            nx, ny = e.x_root - dx, e.y_root - dy
            w, h = self.pixel_size()
            nx, ny = self.app.clamp_panel_pos(nx, ny, w, h, allow_partial=True)
            self._x, self._y = nx, ny
            self._geom = (w, h, int(nx), int(ny))
            self.geometry(f"{w}x{h}+{nx}+{ny}")

    def _on_release(self, _e) -> None:
        if self._slider:
            self._slider = None
            self.canvas.config(cursor=self._cursor_for(self._find(_e.x, _e.y)))
            self.on_drag_end()
        if self._drag:
            self._drag = None
            self.canvas.config(cursor="")
            self.on_drag_end()

    def _on_right_press(self, e) -> None:
        if not self.winfo_exists():
            return
        r = self._find(e.x, e.y)
        if r and r["kind"] == "click":
            self.on_right_click(r)

    def _on_wheel(self, e) -> None:
        self._mouse_xy = (e.x, e.y)
        self.on_wheel(e.delta)

    def _apply_slider(self, x: int) -> None:
        r = self._slider
        if not r:
            return
        hit0, hit1 = r["x0"], r["x1"]
        tx0, tx1 = r["tx0"], r["tx1"]
        # 用包含内边距的热区，但数值按轨道长度映射
        t = (x - tx0) / max(1.0, float(tx1 - tx0))
        t = max(0.0, min(1.0, t))
        lo, hi, step = r["vmin"], r["vmax"], max(1e-6, r["vstep"])
        val = lo + (hi - lo) * t
        val = round(val / step) * step
        val = max(lo, min(hi, val))
        self.on_slider(r["key"], int(round(val)))

    # ---- 供子类覆写 ----
    def on_click(self, region: dict) -> None:
        pass

    def on_right_click(self, region: dict) -> None:
        pass

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        pass

    def on_slider(self, key: str, value: int) -> None:
        pass

    def on_wheel(self, delta: int) -> None:
        pass

    def on_drag_end(self) -> None:
        pass

    def refresh_theme(self) -> None:
        self.pal = palette_for(self.app.config.data["theme"], self.app.config.data.get("accent_color"))
        self.render()

    def hide(self) -> None:
        self._hover_key = None
        self._drag = None
        self._slider = None
        try:
            self.withdraw()
        except Exception:
            pass
        # 收起后释放大位图，避免常驻内存被隐藏面板拖住
        if self._img_item is not None:
            try:
                self.canvas.itemconfig(self._img_item, image="")
            except Exception:
                pass
        self.photo = None

    def render(self) -> None:
        pass


# ---------------------------------------------------------------------------
# 待办清单面板
# ---------------------------------------------------------------------------
class TaskPanel(BasePanel):
    PH = "添加一件待办，按回车保存…"

    def __init__(self, app):
        super().__init__(app, 380.0, 320.0)
        self.store = app.tasks
        self.show_done = False
        self.scroll = 0.0
        self.hover_row: Optional[str] = None
        self.last_deleted: Optional[tuple] = None
        self.last_cleared: Optional[list] = None
        self._action_token = 0
        self._ph_active = False
        self._entry_var = tk.StringVar(master=self)
        self._entry_font = tkfont.Font(self, family="Microsoft YaHei UI", size=11)
        self.entry = tk.Entry(
            self, textvariable=self._entry_var, relief="flat", bd=0, highlightthickness=0,
            insertwidth=2, exportselection=False,
        )
        self.entry.configure(font=self._entry_font)
        self._entry_win = self.canvas.create_window(0, 0, anchor="nw", window=self.entry)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.entry.bind("<Escape>", self._on_escape)
        self._style_entry()
        self._set_placeholder()
        self.render()

    # ---- 输入框 ----
    def _style_entry(self) -> None:
        p = self.pal
        self.entry.configure(
            bg=p["field"], fg=p["text"], insertbackground=p["accent"],
            selectbackground=p["accent"], selectforeground=p["on_accent"],
            disabledbackground=p["field"], disabledforeground=p["faint"],
        )

    def _set_placeholder(self) -> None:
        self._ph_active = True
        self._entry_var.set(self.PH)
        self.entry.configure(fg=self.pal["faint"])
        try:
            self.entry.icursor(0)
        except Exception:
            pass

    def _clear_placeholder_for_focus(self) -> None:
        if self._ph_active:
            self._ph_active = False
            self._entry_var.set("")
            self.entry.configure(fg=self.pal["text"])

    def _on_focus_in(self, _e) -> None:
        self._clear_placeholder_for_focus()

    def _on_focus_out(self, _e) -> None:
        if not self._entry_var.get().strip():
            self._set_placeholder()

    def _on_escape(self, _e) -> str:
        self.app.close_panel(self)
        return "break"

    def _value(self) -> str:
        return "" if self._ph_active else self._entry_var.get().strip()

    def _on_enter(self, _e=None) -> str:
        self._add_from_entry()
        return "break"

    def _add_from_entry(self) -> None:
        txt = self._value()
        if not txt:
            return
        self.store.add(txt)
        self.scroll = 0.0
        self.last_deleted = None
        self.last_cleared = None
        self._action_token += 1
        self._ph_active = False
        self._entry_var.set("")
        self.entry.configure(fg=self.pal["text"])
        self.entry.focus_set()
        self.app.on_tasks_changed()
        self.render()

    def focus_entry(self) -> None:
        if not self.winfo_exists():
            return
        self._clear_placeholder_for_focus()
        self.entry.focus_set()
        try:
            self.entry.icursor("end")
        except Exception:
            pass

    def refresh_theme(self) -> None:
        self.pal = palette_for(self.app.config.data["theme"], self.app.config.data.get("accent_color"))
        self._style_entry()
        if self._ph_active:
            self.entry.configure(fg=self.pal["faint"])
        self.render()

    # ---- 主题刷新 ----
    def _action_expire(self, token: int) -> None:
        if token != self._action_token or not self.winfo_exists():
            return
        self.last_deleted = None
        self.last_cleared = None
        self.render()

    def _arm_action(self) -> None:
        self._action_token += 1
        token = self._action_token
        self.after(6500, lambda: self._action_expire(token))

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.hover_row = region.get("hover_row") if region else None
        self.render()

    def on_wheel(self, delta: int) -> None:
        if getattr(self, "_scroll_max", 0.0) <= 0:
            return
        step = -52.0 if delta > 0 else 52.0
        self.scroll = max(0.0, min(self._scroll_max, self.scroll + step))
        self.render()

    def on_click(self, region: dict) -> None:
        key = region.get("key")
        arg = region.get("arg")
        if not isinstance(key, str):
            return
        if key == "add":
            self._add_from_entry()
        elif key == "close":
            self.app.close_panel(self)
        elif key == "settings":
            self.app.open_settings()
        elif key in ("timers", "timer_manage"):
            self.app.toggle_timers_panel()
        elif key.startswith("toggle:"):
            t = self.store.toggle_done(arg)
            if t is not None and t.get("done"):
                self.app.cancel_task_alarm(arg)
            self.hover_row = None
            self.app.on_tasks_changed()
            self.render()
        elif key.startswith("plan:"):
            self.app.open_task_alarm(arg)
            return
        elif key.startswith("star:"):
            self.store.toggle_star(arg)
            self.app.on_tasks_changed()
            self.render()
        elif key.startswith("delete:"):
            self.app.cancel_task_alarm(arg)
            res = self.store.delete(arg)
            if res:
                self.last_deleted = res
                self.last_cleared = None
                self._arm_action()
            self.hover_row = None
            self.app.on_tasks_changed()
            self.render()
        elif key == "undo_delete":
            if self.last_deleted:
                task, idx = self.last_deleted
                self.store.restore(task, idx)
                self.last_deleted = None
            self.app.on_tasks_changed()
            self.render()
        elif key == "undo_clear":
            if self.last_cleared:
                for task in self.last_cleared:
                    self.store.restore(task)
                self.last_cleared = None
            self.app.on_tasks_changed()
            self.render()
        elif key == "clear_done":
            done_ids = [t["id"] for t in self.store.done()]
            removed = self.store.clear_done()
            for tid in done_ids:
                self.app.cancel_task_alarm(tid)
            if removed:
                self.last_cleared = removed
                self.last_deleted = None
                self.show_done = False
                self._arm_action()
            self.hover_row = None
            self.app.on_tasks_changed()
            self.render()
        elif key == "done_header":
            self.show_done = not self.show_done
            self.render()

    # ---- 绘制 ----
    def _draw_row(self, img: Image.Image, t: dict, top: float, wl: float, state: str, hovered: bool) -> None:
        p = self.pal
        u = self.ui
        cy = top + 24.0
        hk = self._hover_key or ("", "")
        if hovered:
            self.rr(img, 12, top + 2, wl - 24, 44, 12, fill=p["hover"], alpha=0.92)
            if state == "pending" and t.get("star"):
                self.rr(img, 15, top + 12, 3.2, 22, 1.6, fill=p["accent"], alpha=0.95)
        # 勾选圈
        cx = 38.0
        r = 9.5
        if state == "done":
            _circle(img, self.px(cx), self.px(cy), self.px(r), fill=p["accent"], fill_a=0.88)
            _polyline(img, [(self.px(cx - 4.2), self.px(cy + 0.2)), (self.px(cx - 1.2), self.px(cy + 3.0)),
                            (self.px(cx + 4.4), self.px(cy - 3.2))], p["on_accent"], 1.0, self.px(2.1))
        else:
            is_hover_box = hovered or hk == ("click", f"toggle:{t['id']}")
            if is_hover_box:
                _circle(img, self.px(cx), self.px(cy), self.px(r), fill=p["accent"], fill_a=0.14,
                        outline=p["accent"], outline_a=0.95, outline_w=self.px(1.8))
            else:
                _circle(img, self.px(cx), self.px(cy), self.px(r), outline=p["muted"], outline_a=0.62, outline_w=self.px(1.6))
        # 文本（设置了提醒时右侧留出到期标记的位置）
        ft = font("cn", max(6, int(round(self.px(15.0)))))
        due_txt = format_due(t.get("due")) if t.get("due") else ""
        alarm_on = bool(t.get("alarm")) and bool(t.get("alarm_id")) and self.app.timers.get(t.get("alarm_id")) is not None
        max_text_w = self.px(wl - 60.0 - 66.0 - (86.0 if due_txt else 0.0))
        txt = _ellipsize(ft, t["text"], max_text_w)
        tw = ft.getlength(txt)
        tx = self.px(60.0)
        if state == "done":
            render_text(img, txt, ft, tx, self.px(cy), color=p["muted"], alpha=0.82, halign="left", valign="middle")
            _line(img, tx, self.px(cy), tx + tw + self.px(1), self.px(cy), p["muted"], 0.55, max(1, self.px(1.2)))
        else:
            render_text(img, txt, ft, tx, self.px(cy), color=p["text"], alpha=0.96, halign="left", valign="middle")
        # 到期 / 闹钟标记
        if due_txt:
            fb = font("cnb" if alarm_on and state == "pending" else "cn", max(6, int(round(self.px(10.6)))))
            btxt = _ellipsize(fb, due_txt, self.px(80))
            bw = fb.getlength(btxt) / u
            bx_right = wl - (70.0 if state == "pending" else 46.0)
            if alarm_on and state == "pending":
                _circle(img, self.px(bx_right - bw - 7.0), self.px(cy), self.px(2.2), fill=p["accent"], fill_a=0.95)
                render_text(img, btxt, fb, self.px(bx_right), self.px(cy), color=p["accent"], alpha=0.95,
                            halign="right", valign="middle")
            else:
                render_text(img, btxt, fb, self.px(bx_right), self.px(cy), color=p["muted"], alpha=0.76,
                            halign="right", valign="middle")
        # 右侧按钮
        star_cx, del_cx = wl - 58.0, wl - 30.0
        if state == "pending":
            star_hover = hk == ("click", f"star:{t['id']}")
            if hovered or t.get("star"):
                if t.get("star"):
                    _star(img, self.px(star_cx), self.px(cy), self.px(5.6), p["accent"], 0.98 if (hovered or star_hover) else 0.88, True)
                else:
                    _star(img, self.px(star_cx), self.px(cy), self.px(5.4), p["muted"], 0.85 if star_hover else 0.55, False,
                          self.px(1.5))
        else:
            del_cx = wl - 32.0
        del_hover = hk == ("click", f"delete:{t['id']}")
        if hovered:
            col = p["danger"] if del_hover else p["muted"]
            a = 1.0 if del_hover else 0.78
            dx, dy, arm = self.px(del_cx), self.px(cy), self.px(4.6)
            _line(img, dx - arm, dy - arm, dx + arm, dy + arm, col, a, self.px(1.7))
            _line(img, dx - arm, dy + arm, dx + arm, dy - arm, col, a, self.px(1.7))

    def render(self) -> None:
        if not self.winfo_exists():
            return
        p = palette_for(self.app.config.data["theme"], self.app.config.data.get("accent_color"))
        self.pal = p
        self.regions = []
        u = self.ui
        PAD = self.PANEL_PAD
        Wl = 380.0
        pending = self.store.pending()
        done = self.store.done()

        rows_top = 148.0
        row_h = 48.0
        max_list = 288.0
        done_h = 36.0
        items: list[tuple[str, Any, float]] = []
        for t in pending:
            items.append(("task", t, row_h))
        if not pending and not done:
            items.append(("empty", None, 124.0))
        elif not pending and done:
            items.append(("alldone", None, 40.0))
        if done:
            items.append(("done_header", None, done_h))
            if self.show_done:
                for t in done:
                    items.append(("done_task", t, row_h))
        content_h = sum(h for _, _, h in items)
        visible_h = min(content_h, max_list) if content_h > 0 else 124.0
        scroll_max = max(0.0, content_h - visible_h)
        self._scroll_max = scroll_max
        self.scroll = max(0.0, min(self.scroll, scroll_max))
        list_bottom = rows_top + visible_h
        timer_top = list_bottom + 10.0
        timer_h = 36.0
        footer_sep = timer_top + timer_h + 10.0
        Hl = footer_sep + self.FOOTER_H

        self.lw, self.lh = Wl, Hl
        self.W, self.H = self.pi(Wl), self.pi(Hl)
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))

        # ---- 顶栏：标题 + 计数胶囊 + 定时 / 设置文字胶囊 + 关闭 ----
        hk = self._hover_key or ("", "")
        no_pending = (len(pending) == 0)
        cnt_txt = ("全部完成" if done else "暂无待办") if no_pending else f"{len(pending)} 项待完成"
        self._panel_header(content, "待办清单", pill=cnt_txt, pill_accent=(no_pending and done),
                           right_items=[("定时", "timers", None), ("设置", "settings", None)])
        _line(content, self.px(PAD), self.px(56), self.px(Wl - PAD), self.px(56), p["line"], 0.85, max(1, self.px(1.0)))

        # ---- 输入区：40 高输入框 + 右端「＋」主按钮 ----
        self.rr(content, PAD, 68, Wl - PAD * 2, 40, 10, fill=p["field"], alpha=1.0, outline=p["line"],
                outline_a=0.95, outline_w=max(1, self.px(1.1)))
        acx, acy = Wl - PAD - 20.0, 88.0
        add_hover = hk == ("click", "add")
        self.rr(content, acx - 15, acy - 15, 30, 30, 15, fill=p["accent"], alpha=1.0 if add_hover else 0.92)
        _line(content, self.px(acx - 5.5), self.px(acy), self.px(acx + 5.5), self.px(acy), p["on_accent"], 1.0, self.px(2.0))
        _line(content, self.px(acx), self.px(acy - 5.5), self.px(acx), self.px(acy + 5.5), p["on_accent"], 1.0, self.px(2.0))
        self.region(acx - 17, acy - 17, 34, 34, "click", "add")

        # ---- 分区标题（28 高） ----
        self._section(content, PAD, 132.0, "待完成", fs=11.5)

        # ---- 列表（裁剪到视口） ----
        vh_px = max(1, self.pi(visible_h))
        list_img = Image.new("RGBA", (self.W, vh_px), rgba(p["bg"], 1.0))
        y = -self.scroll
        for kind, item, h in items:
            top, bot = y, y + h
            if bot > 0.5 and top < visible_h - 0.5:
                if kind == "task":
                    self._draw_row(list_img, item, top, Wl, "pending", self.hover_row == item["id"])
                elif kind == "done_task":
                    self._draw_row(list_img, item, top, Wl, "done", self.hover_row == item["id"])
                elif kind == "empty":
                    ecx = Wl / 2
                    _circle(list_img, self.px(ecx), self.px(top + 34), self.px(24), fill=p["accent"], fill_a=0.10,
                            outline=p["accent"], outline_a=0.38, outline_w=self.px(1.6))
                    _polyline(list_img, [(self.px(ecx - 9), self.px(top + 34.5)), (self.px(ecx - 2.6), self.px(top + 41)),
                                         (self.px(ecx + 10), self.px(top + 27.5))], p["accent"], 0.95, self.px(2.6))
                    self.text(list_img, "今天还没有待办", "cnb", 15.0, ecx, top + 79, p["text"], 0.90, halign="center")
                    self.text(list_img, "写下第一件想完成的事，回车即可添加", "cn", 12.0, ecx, top + 102, p["muted"], 0.85,
                              halign="center")
                elif kind == "alldone":
                    _circle(list_img, self.px(38), self.px(top + 20), self.px(9.5), fill=p["accent"], fill_a=0.16,
                            outline=p["accent"], outline_a=0.6, outline_w=self.px(1.5))
                    _polyline(list_img, [(self.px(33.6), self.px(top + 20.2)), (self.px(36.6), self.px(top + 23.0)),
                                         (self.px(42.2), self.px(top + 16.8))], p["accent"], 0.95, self.px(2.0))
                    self.text(list_img, "待完成已清空，干得漂亮", "cn", 13.5, 58, top + 20, p["muted"], 0.88)
                elif kind == "done_header":
                    dh_hover = hk == ("click", "done_header")
                    cyh = top + 18.0
                    chev_col = p["accent"] if dh_hover else p["faint"]
                    if self.show_done:
                        _polyline(list_img, [(self.px(28), self.px(cyh - 2)), (self.px(32), self.px(cyh + 2.5)),
                                             (self.px(36), self.px(cyh - 2))], chev_col, 0.95, self.px(1.7))
                    else:
                        _polyline(list_img, [(self.px(30), self.px(cyh - 4)), (self.px(34.5), self.px(cyh)),
                                             (self.px(30), self.px(cyh + 4))], chev_col, 0.95, self.px(1.7))
                    self.text(list_img, f"已完成 {len(done)}", "cnb", 12.5, 46, cyh,
                              p["accent"] if dh_hover else p["muted"], 0.92)
                    cbx = Wl - PAD - 58.0
                    chov = hk == ("click", "clear_done")
                    self.rr(list_img, cbx, cyh - 12.0, 58.0, 24.0, 8.0, fill=p["hover"] if chov else p["surface2"],
                            alpha=0.95, outline=p["line"], outline_a=0.8, outline_w=1.0)
                    self.text(list_img, "清除", "cnb", 11.0, cbx + 29.0, cyh,
                              p["danger"] if chov else p["muted"], 0.95, halign="center")
                    self.text(list_img, "收起" if self.show_done else "展开", "cn", 11.0, cbx - 10.0, cyh,
                              p["muted"], 0.68, halign="right")
            y += h

        # 合成列表
        composite_at(content, list_img, 0, self.pi(rows_top))

        # ---- 行交互热区 ----
        y = -self.scroll
        vt0, vt1 = rows_top, rows_top + visible_h
        for kind, item, h in items:
            top, bot = y, y + h
            if bot > 0.5 and top < visible_h - 0.5:
                if kind in ("task", "done_task"):
                    st = "pending" if kind == "task" else "done"
                    sid = item["id"]
                    sy0 = max(vt0, rows_top + top)
                    sy1 = min(vt1, rows_top + bot)
                    if sy1 - sy0 >= 18:
                        self.region(10, sy0, Wl - 20, sy1 - sy0, "row", f"row:{sid}", sid, hover_row=sid)
                        self.region(20, sy0, 36, sy1 - sy0, "click", f"toggle:{sid}", sid, hover_row=sid)
                        if st == "pending":
                            self.region(60, sy0, Wl - 60 - 80, sy1 - sy0, "click", f"plan:{sid}", sid, hover_row=sid)
                            self.region(Wl - 76, sy0, 34, sy1 - sy0, "click", f"star:{sid}", sid, hover_row=sid)
                            self.region(Wl - 48, sy0, 34, sy1 - sy0, "click", f"delete:{sid}", sid, hover_row=sid)
                        else:
                            self.region(Wl - 50, sy0, 34, sy1 - sy0, "click", f"delete:{sid}", sid, hover_row=sid)
                elif kind == "done_header":
                    sy0, sy1 = max(vt0, rows_top + top), min(vt1, rows_top + bot)
                    if sy1 - sy0 >= 18:
                        self.region(12, sy0, Wl - 24, sy1 - sy0, "click", "done_header", hover_row=None)
                        cbx = Wl - PAD - 58.0
                        by0, by1 = rows_top + top + 6.0, rows_top + top + 30.0
                        if by0 >= vt0 and by1 <= vt1:
                            self.region(cbx, by0, 58.0, 24.0, "click", "clear_done", None)
            y += h

        # ---- 滚动条 ----
        if scroll_max > 0.01:
            track_top = rows_top + 4
            track_h = visible_h - 8
            thumb_h = max(22.0, track_h * visible_h / content_h)
            ty = track_top + (track_h - thumb_h) * (self.scroll / scroll_max)
            self.rr(content, Wl - 7, track_top, 3, track_h, 1.5, fill=p["line"], alpha=0.7)
            self.rr(content, Wl - 7, ty, 3, thumb_h, 1.5, fill=p["accent"], alpha=0.6)

        # ---- 最近定时摘要条（36 高） ----
        self.rr(content, PAD, timer_top, Wl - PAD * 2, timer_h, 10, fill=p["surface"], alpha=0.82,
                outline=p["line"], outline_a=0.75, outline_w=1.0)
        store = getattr(self.app, "timers", None)
        nxt = store.next_summary() if store is not None else None
        tcy = timer_top + timer_h / 2.0
        _circle(content, self.px(PAD + 16), self.px(tcy), self.px(4.6), fill=p["accent"], fill_a=0.9)
        if nxt:
            item, left = nxt
            label = f"{item.get('label') or '提醒'} · {format_left(left)}"
            if item.get("repeat") not in (None, "once"):
                label += f" · {REPEATS.get(item['repeat'], '')}"
            self.text(content, label[:22], "cn", 12.0, PAD + 30, tcy, p["text"], 0.92)
        else:
            self.text(content, "暂无定时 · 可添加倒计时 / 闹钟", "cn", 12.0, PAD + 30, tcy, p["muted"], 0.82)
        mb_w, mb_h = 56.0, 26.0
        mx = Wl - PAD - mb_w
        m_hov = hk == ("click", "timers")
        self.rr(content, mx, tcy - mb_h / 2.0, mb_w, mb_h, 8, fill=p["hover"] if m_hov else p["surface2"], alpha=0.95,
                outline=p["line"], outline_a=0.8, outline_w=1.0)
        self.text(content, "定时", "cnb", 11.0, mx + mb_w / 2.0, tcy, p["accent"] if m_hov else p["muted"], 0.95,
                  halign="center")
        self.region(mx, tcy - mb_h / 2.0, mb_w, mb_h, "click", "timers")

        # ---- 底栏：撤销 / 提示 + Esc 收起 ----
        undo_label, undo_key = "", None
        if self.last_deleted is not None:
            undo_label, undo_key = "撤销删除", "undo_delete"
        elif self.last_cleared:
            undo_label, undo_key = f"撤销清除 ({len(self.last_cleared)})", "undo_clear"
        fcy = self._panel_footer(content, footer_sep, hint="" if undo_key else "点圆圈完成 · 点文字设提醒")
        if undo_key:
            lw_ = self.text_w(undo_label, "cnb", 12.0) + 18.0
            lh_hover = hk == ("click", undo_key)
            if lh_hover:
                self.rr(content, PAD - 6, fcy - 15, lw_, 30, 9, fill=p["hover"], alpha=0.92)
            self.text(content, undo_label, "cnb", 12.0, PAD, fcy, p["accent"], 0.95)
            self.region(PAD - 6, fcy - 15, lw_, 30, "click", undo_key)

        self._paint(content)
        # 嵌入输入框（与 40 高输入框垂直居中）
        self.canvas.coords(self._entry_win, self.m + self.pi(PAD + 14), self.m + self.pi(88 - 15))
        self.canvas.itemconfig(self._entry_win, width=self.pi(Wl - PAD * 2 - 58), height=self.pi(30))
        self.canvas.tag_raise(self._entry_win)

    def show_at(self, x: int, y: int, focus_widget: Optional[tk.Widget] = None) -> None:
        super().show_at(x, y, focus_widget=self.entry)
        self.focus_entry()


# ---------------------------------------------------------------------------
# 设置面板
# ---------------------------------------------------------------------------
class SettingsPanel(BasePanel):
    """四页式设置面板：风格 / 内容 / 行为 / 方案。"""

    LIST_ROWS = 4
    LIST_ROW_H = 34.0      # 方案 / 历史列表的单行步高（空列表也保留同高占位，避免切页/增删时高度跳动）
    EMPTY_LIST_H = LIST_ROWS * LIST_ROW_H - 4.0   # 空列表占位高度

    def __init__(self, app):
        self.tab = 0
        self._reset_armed_until = 0.0
        self._reset_timer = None
        self._recording: Optional[int] = None
        self._record_hint = ""
        self._preset_page = 0
        self._hist_page = 0
        self._msg = ""
        self._msg_ok = True
        self._placed: dict[int, tuple[float, float, float, float]] = {}
        super().__init__(app, 472.0, 930.0)
        self._tpl_entry = _InlineEntry(self, DATE_TEMPLATE_DEFAULT, on_commit=self._commit_template)
        self._preset_entry = _InlineEntry(self, "方案名称（留空自动编号）")
        self._day_entry = _InlineEntry(self, "07:00", on_commit=self._commit_day_start)
        self._night_entry = _InlineEntry(self, "19:00", on_commit=self._commit_night_start)
        self._entries = [self._tpl_entry, self._preset_entry, self._day_entry, self._night_entry]
        self.bind("<KeyPress>", self._on_key_press)
        self.render()

    @property
    def c(self) -> dict:
        return self.app.config.data

    # ---- 输入框提交 ----
    def _commit_template(self, text: str) -> None:
        val = _clean_template(text)
        self.app.set_config("date_template", val)
        self._tpl_entry.set_text(val)
        if self.winfo_exists():
            self.render()

    def _commit_day_start(self, text: str) -> None:
        val = normalize_hm(text, self.c.get("day_start", "07:00"))
        self.app.set_config("day_start", val)
        self._day_entry.set_text(val)
        if self.winfo_exists():
            self.render()

    def _commit_night_start(self, text: str) -> None:
        val = normalize_hm(text, self.c.get("night_start", "19:00"))
        self.app.set_config("night_start", val)
        self._night_entry.set_text(val)
        if self.winfo_exists():
            self.render()

    def _field_box(self, content: Image.Image, x: float, y: float, w: float, h: float) -> None:
        """输入框的圆角底槽（与 Entry 自身底色一致，视觉上融为一个输入框）。"""
        p = self.pal
        self.rr(content, x, y, w, h, 9, fill=p["field"], alpha=1.0, outline=p["line"], outline_a=0.95, outline_w=1.0)

    def _place_entry(self, entry: _InlineEntry, x: float, y: float, w: float, h: float) -> None:
        # 预留左右内边距，让文字不贴边
        self._placed[id(entry)] = (x + 9.0, y + 2.0, max(10.0, w - 18.0), max(10.0, h - 4.0))

    def _sync_entry(self, entry: _InlineEntry, value: str) -> None:
        """未聚焦时让输入框显示最新配置值，避免边输入边被重绘覆盖。"""
        try:
            focused = self.focus_get() is entry.widget
        except Exception:
            focused = False
        if focused:
            return
        if entry.active or entry.var.get() != value:
            entry.set_text(value)

    def _flush_entries(self) -> None:
        for e in self._entries:
            try:
                e.flush()
            except Exception:
                log.debug("entry flush failed", exc_info=True)

    def _clamp_pages(self) -> None:
        presets = self.c.get("presets") or []
        hist = self.c.get("history") or []
        pn = max(1, (len(presets) + self.LIST_ROWS - 1) // self.LIST_ROWS)
        hn = max(1, (len(hist) + self.LIST_ROWS - 1) // self.LIST_ROWS)
        self._preset_page = max(0, min(pn - 1, self._preset_page))
        self._hist_page = max(0, min(hn - 1, self._hist_page))

    # ---- 事件 ----
    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.render()

    def on_slider(self, key: str, value: int) -> None:
        self._flush_entries()
        if key in ("clock_x", "clock_y"):
            self.app.set_clock_position_fraction(key.split("_")[1], value / 100.0)
        else:
            self.app.set_config(key, value, live=True)
        self.render()

    def on_drag_end(self) -> None:
        self.app.save_config()

    def on_click(self, region: dict) -> None:
        key = region.get("key")
        arg = region.get("arg")
        if not isinstance(key, str):
            return
        self._flush_entries()
        if key == "close":
            self.app.close_panel(self)
        elif key.startswith("tab:"):
            self.tab = int(key.split(":", 1)[1])
            self.render()
        elif key.startswith("theme:"):
            self.app.apply_theme(arg)
            self.render()
        elif key.startswith("font:"):
            self.app.set_config("font", arg)
            self.render()
        elif key.startswith("datefmt:"):
            self.app.set_config("date_format", arg)
            self.render()
        elif key.startswith("datealign:"):
            self.app.set_config("date_align", arg)
            self.render()
        elif key.startswith("datefont:"):
            self.app.set_config("date_font", arg)
            self.render()
        elif key.startswith("seg:"):
            self.app.set_config(arg, key.split(":", 1)[1] == "1")
            self.render()
        elif key.startswith("use_24h:"):
            self.app.set_config("use_24h", key.endswith(":1"))
            self.render()
        elif key.startswith("toggle:"):
            opt = key.split(":", 1)[1]
            if opt == "autostart":
                self.app.toggle_autostart()
            elif opt == "click_through":
                self.app.set_config("click_through", not self.c["click_through"])
            elif opt == "locked":
                self.app.set_config("locked", not self.c["locked"])
            elif opt == "hotkeys_enabled":
                self.app.toggle_hotkeys()
            elif opt == "fullscreen_pause":
                self.app.set_config("fullscreen_pause", not self.c["fullscreen_pause"])
            elif opt in self.c:
                self.app.set_config(opt, not self.c[opt])
            self.render()
        elif key == "open_timers":
            self.app.toggle_timers_panel()
        elif key == "holiday_update":
            self.app.check_holiday_update(manual=True)
            self.render()
        elif key == "pos_auto":
            self.app.reset_position()
            self.render()
        elif key.startswith("pos_"):
            self.app.set_clock_position_preset(key.split("_", 1)[1])
            self.render()
        elif key.startswith("monitor:"):
            self.app.switch_monitor(arg)
            self.render()
        elif key.startswith("daytheme:"):
            self.app.set_config("day_theme", arg)
            self.render()
        elif key.startswith("nighttheme:"):
            self.app.set_config("night_theme", arg)
            self.render()
        elif key == "save_preset":
            name = self._preset_entry.value()
            nm = self.app.save_preset(name)
            self._preset_entry.reset(self._preset_entry.placeholder)
            self._preset_entry.style()
            self._msg = f"已保存方案「{nm}」"
            self._msg_ok = True
            presets = self.c.get("presets") or []
            self._preset_page = (max(1, len(presets)) - 1) // self.LIST_ROWS
            self.render()
        elif key.startswith("preset_apply:"):
            i = int(key.split(":", 1)[1])
            presets = self.c.get("presets") or []
            nm = str(presets[i].get("name")) if 0 <= i < len(presets) else ""
            if self.app.apply_preset(i):
                self._msg = f"已应用方案「{nm}」"
                self._msg_ok = True
            self._clamp_pages()
            self.render()
        elif key.startswith("preset_del:"):
            i = int(key.split(":", 1)[1])
            if self.app.delete_preset(i):
                self._msg = "已删除方案"
                self._msg_ok = True
            self._clamp_pages()
            self.render()
        elif key.startswith("history:"):
            i = int(key.split(":", 1)[1])
            if self.app.restore_history(i):
                self._msg = "已回退到该版本外观"
                self._msg_ok = True
            self._clamp_pages()
            self.render()
        elif key.startswith("page:"):
            parts = key.split(":")
            which = parts[1] if len(parts) > 1 else ""
            delta = -1 if (len(parts) > 2 and parts[2] == "prev") else 1
            if which == "presets":
                self._preset_page = max(0, self._preset_page + delta)
            else:
                self._hist_page = max(0, self._hist_page + delta)
            self._clamp_pages()
            self.render()
        elif key == "export_cfg":
            ok, msg = self.app.export_config_dialog(self)
            if msg:
                self._msg = msg
                self._msg_ok = ok
            self.render()
        elif key == "import_cfg":
            ok, msg = self.app.import_config_dialog(self)
            if msg:
                self._msg = msg
                self._msg_ok = ok
            self._clamp_pages()
            self.render()
        elif key.startswith("hotkey_record:"):
            hid = int(key.split(":")[1])
            self._recording = hid
            self._record_hint = "请按下想使用的组合键…（Esc 取消）"
            self.app.set_hotkey_recording(True)
            self.bind_all("<KeyPress>", self._on_key_press)
            self.focus_set()
            self.render()
        elif key.startswith("hotkey_reset:"):
            hid = int(key.split(":")[1])
            default = "Ctrl+Alt+T" if hid == 1 else "Ctrl+Alt+C"
            ok, msg = self.app.apply_custom_hotkey(hid, default)
            self._record_hint = msg if ok else "恢复默认失败：" + msg
            self.render()
        elif key.startswith("layer:"):
            self.app.set_config("topmost", bool(int(key.split(":", 1)[1])))
            self.render()
        elif key == "pick_color":
            self.app.pick_color(arg, self)
            self.render()
        elif key == "reset_color":
            self.app.set_color(arg, None)
            self.render()
        elif key == "reset":
            now = time.time()
            if now < self._reset_armed_until:
                self._reset_armed_until = 0.0
                self.app.reset_all()
                self._preset_entry.reset(self._preset_entry.placeholder)
                self._msg = "已恢复默认设置"
                self._msg_ok = True
                self._clamp_pages()
            else:
                self._reset_armed_until = now + 3.0
                if self._reset_timer:
                    try:
                        self.after_cancel(self._reset_timer)
                    except Exception:
                        pass
                self._reset_timer = self.after(3100, self._disarm_reset)
            self.render()
        elif key == "exit":
            self.app.quit_app()

    def hide(self) -> None:
        if getattr(self, "_recording", None) is not None:
            self._stop_recording()
        super().hide()

    # ---- 快捷键录制 ----
    _TK_KEYMAP = {
        "space": "Space", "return": "Enter", "escape": "Esc", "tab": "Tab",
        "backspace": "Backspace", "delete": "Del", "insert": "Ins",
        "home": "Home", "end": "End", "prior": "PgUp", "next": "PgDn",
        "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    }

    def _stop_recording(self) -> None:
        try:
            self.unbind_all("<KeyPress>")
        except Exception:
            pass
        self.app.set_hotkey_recording(False)
        self._recording = None

    def _on_key_press(self, e) -> None:
        if self._recording is None:
            return
        keysym = str(e.keysym or "").lower()
        if keysym in ("escape", "esc"):
            self._record_hint = "已取消录制"
            self._stop_recording()
            self.render()
            return "break"
        # Tk 在 Windows 上的 state：Shift=0x4, Ctrl=0x8, Alt=0x20000
        state = int(e.state)
        mods = 0
        if state & 0x0004:
            mods |= 0x0004  # Shift
        if state & 0x0008:
            mods |= 0x0002  # Ctrl
        if state & 0x20000:
            mods |= 0x0001  # Alt
        if state & 0x00040000 or keysym in ("super_l", "super_r", "win_l", "win_r"):
            mods |= 0x0008  # Win
        if keysym in ("control_l", "control_r", "shift_l", "shift_r", "alt_l", "alt_r"):
            return "break"
        if not mods:
            self._record_hint = "请同时按下 Ctrl / Alt / Shift / Win 中的至少一个"
            self.render()
            return "break"
        if keysym.startswith("f") and keysym[1:].isdigit() and 1 <= int(keysym[1:]) <= 12:
            key = keysym.upper()
        elif len(keysym) == 1 and keysym.isalnum():
            key = keysym.upper()
        else:
            key = self._TK_KEYMAP.get(keysym)
        if not key:
            self._record_hint = f"这个键（{keysym}）暂不支持，请换一个普通键或功能键"
            self.render()
            return "break"
        combo = format_hotkey(mods, self._vk_for_key(key))
        ok, msg = self.app.apply_custom_hotkey(self._recording, combo)
        self._record_hint = msg
        self._stop_recording()
        self.render()
        return "break"

    def _vk_for_key(self, key: str) -> int:
        from core import _HOTKEY_KEYS
        if len(key) == 1 and "A" <= key <= "Z":
            return ord(key)
        if len(key) == 1 and "0" <= key <= "9":
            return ord(key)
        return _HOTKEY_KEYS.get(key.upper(), 0)

    def _disarm_reset(self) -> None:
        self._reset_armed_until = 0.0
        if self.winfo_exists():
            self.render()

    # ---- 卡片式排版基础（四页共用同一套骨架、边距与控件刻度） ----
    SIDE = 24.0            # 内容区左右边距（与标题栏、页签对齐）
    CARD_PAD_X = 16.0      # 卡片内左右边距
    CARD_HDR = 28.0        # 卡片标题行高度
    CARD_PAD_B = 8.0       # 卡片底部内边距
    CARD_GAP = 8.0         # 卡片间距
    ROW_TOGGLE = 32.0      # 单行开关行
    ROW_SLIDER = 38.0      # 滑杆行
    ROW_INLINE = 34.0      # 标签 + 分段控件行
    ROW_COLOR = 34.0       # 颜色行
    TOP_Y = 110.0
    _gap_extra = 0.0       # 统一页高时临时追加到每处卡片间距的补偿量（由 _layout 设置）

    def _gap(self) -> float:
        """卡片间距：基准 CARD_GAP + 统一页高时的均摊补偿（正常状态为 0）。"""
        return self.CARD_GAP + self._gap_extra

    def _ix(self) -> float:
        return self.SIDE + self.CARD_PAD_X

    def _ir(self) -> float:
        return self.lw - self.SIDE - self.CARD_PAD_X

    def _iw(self) -> float:
        return self.lw - 2.0 * (self.SIDE + self.CARD_PAD_X)

    def _card_box(self, content: Image.Image, y: float, h: float, title: str = "") -> float:
        """绘制一张圆角卡片及其标题行，返回卡片内容起始 y。"""
        self._card(content, self.SIDE, y, self.lw - 2.0 * self.SIDE, h)
        if title:
            self._section(content, self._ix(), y + self.CARD_HDR / 2.0 + 0.5, title)
        return y + self.CARD_HDR

    def _opt_chip(self, content: Image.Image, x: float, y: float, w: float, h: float, label: str,
                  sel: bool, key: str, arg: Any = None, r: float = 9.0, fs: float = 11.2) -> None:
        """卡片内的可选小方块（主题 / 字体 / 日期格式等）：选中强调描边 + 浅强调底。"""
        p = self.pal
        hov = (self._hover_key or ("", "")) == ("click", key)
        self.rr(content, x, y, w, h, r,
                fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                alpha=0.15 if sel else 0.92,
                outline=p["accent"] if sel else p["line"],
                outline_a=0.9 if sel else 0.75,
                outline_w=1.5 if sel else 1.0)
        self.text(content, label, "cnb" if sel else "cn", fs, x + w / 2.0, y + h / 2.0 + 0.5,
                  p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
        self.region(x, y, w, h, "click", key, arg)

    def _segmented(self, content: Image.Image, x: float, y: float, w: float, h: float,
                   options: list[tuple[Any, str]], current: Any, key_prefix: str,
                   font_size: float = 12.0) -> None:
        p = self.pal
        self.rr(content, x, y, w, h, 10, fill=p["surface2"], alpha=0.95, outline=p["line"],
                outline_a=0.85, outline_w=1.0)
        n = len(options)
        sw = w / n
        for i, (val, label) in enumerate(options):
            sx = x + i * sw
            sel = (val == current)
            hov = (self._hover_key or ("", "")) == ("click", f"{key_prefix}:{i}")
            if sel:
                self.rr(content, sx + 3, y + 3, sw - 6, h - 6, 8, fill=p["accent"], alpha=0.18,
                        outline=p["accent"], outline_a=0.45, outline_w=1.0)
            elif hov:
                self.rr(content, sx + 3, y + 3, sw - 6, h - 6, 8, fill=p["hover"], alpha=0.9)
            self.text(content, label, "cnb" if sel else "cn", font_size, sx + sw / 2.0, y + h / 2.0 + 0.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
            self.region(sx, y, sw, h, "click", f"{key_prefix}:{i}", val)

    def _draw_slider(self, content: Image.Image, x: float, y: float, w: float, value: int, lo: int, hi: int,
                     step: int, key: str) -> None:
        p = self.pal
        frac = max(0.0, min(1.0, (value - lo) / max(1.0, float(hi - lo))))
        active = self._hover_key == ("slider", key)
        self.rr(content, x, y - 2.0, w, 4.0, 2.0, fill=p["surface2"], alpha=1.0)
        if frac > 0.001:
            self.rr(content, x, y - 2.0, max(4.0, w * frac), 4.0, 2.0, fill=p["accent"], alpha=0.95)
        kx = x + w * frac
        _circle(content, self.px(kx), self.px(y), self.px(9.5 if active else 8.0), fill=p["accent"], fill_a=0.16)
        _circle(content, self.px(kx), self.px(y), self.px(6.2 if active else 5.6), fill=p["accent"], fill_a=1.0)
        _circle(content, self.px(kx), self.px(y), self.px(2.4), fill=p["on_accent"], fill_a=0.85)
        self.region(x - 12, y - 13, w + 24, 26, "slider", key, value,
                    tx0=self.m + self.pi(x), tx1=self.m + self.pi(x + w),
                    vmin=lo, vmax=hi, vstep=step)

    def _slider_row(self, content: Image.Image, p: dict, y: float, title: str, value_text: str,
                    value: int, lo: int, hi: int, step: int, key: str) -> None:
        ix, ir = self._ix(), self._ir()
        cy = y + 10.5
        self.text(content, title, "cn", 12.4, ix, cy, p["text"], 0.94)
        self.text(content, value_text, "monob", 11.8, ir, cy, p["accent"], 0.95, halign="right")
        self._draw_slider(content, ix + 8.0, y + 25.0, self._iw() - 16.0, int(value), lo, hi, step, key)

    def _color_row(self, content: Image.Image, p: dict, y: float, kind: str, label: str,
                   actual: str, custom: bool) -> None:
        """颜色设置行：名称 + 右侧对齐的「跟随 / 选择」按钮 + 色点。"""
        ix, ir = self._ix(), self._ir()
        cy = y + self.ROW_COLOR / 2.0
        self.text(content, label, "cn", 12.4, ix, cy, p["text"], 0.94)
        rcx = ir - 9.0
        _circle(content, self.px(rcx), self.px(cy), self.px(8.6), fill=actual, fill_a=1.0, outline="#FFFFFF",
                outline_a=0.4, outline_w=self.px(1.2))
        x_sel = ir - 18.0 - 8.0 - 48.0
        self._btn(content, x_sel, cy - 13.0, 48.0, 26.0, "选择", "pick_color", kind, kind="primary", r=8.0, fs=11.0)
        x_fol = x_sel - 6.0 - 44.0
        if custom:
            self._btn(content, x_fol, cy - 13.0, 44.0, 26.0, "跟随", "reset_color", kind, kind="secondary",
                      r=8.0, fs=11.0)
        else:
            self.rr(content, x_fol, cy - 13.0, 44.0, 26.0, 8.0, fill=p["surface2"], alpha=0.5,
                    outline=p["line"], outline_a=0.55, outline_w=1.0)
            self.text(content, "跟随", "cnb", 11.0, x_fol + 22.0, cy + 0.5, p["faint"], 0.7, halign="center")

    def _toggle_row(self, content: Image.Image, p: dict, y: float, h: float, title: str, desc: str,
                    key: str, on: bool, two_line: bool = False, label_w: float = 104.0) -> None:
        """统一开关行：标题 + 说明 + 右侧 34×18 开关；整行可点。"""
        hk = self._hover_key or ("", "")
        ix, ir, iw = self._ix(), self._ir(), self._iw()
        hov = hk == ("click", f"toggle:{key}")
        if hov:
            self.rr(content, ix - 6.0, y + 1.0, iw + 12.0, h - 2.0, 8.0, fill=p["hover"], alpha=0.6)
        cy = y + h / 2.0
        if two_line:
            self.text(content, title, "cn", 12.3, ix, cy - 8.5, p["text"], 0.95)
            self.text(content, desc, "cn", 9.9, ix, cy + 8.5, p["muted"], 0.82)
        else:
            self.text(content, title, "cn", 12.1, ix, cy + 0.5, p["text"], 0.95)
            if desc:
                self.text(content, desc, "cn", 9.9, ix + label_w, cy + 0.8, p["muted"], 0.82)
        self._toggle(content, ir - 34.0, cy, on, f"toggle:{key}", key)
        self.region(ix - 6.0, y, iw + 12.0, h, "click", f"toggle:{key}", key)

    def _pager(self, content: Image.Image, cy: float, which: str, page: int, total: int) -> None:
        """卡片标题行右侧的分页器：‹ 1/2 ›，右边缘与卡片内容右缘对齐。"""
        if total <= 1:
            return
        p = self.pal
        hk = self._hover_key or ("", "")
        ir = self._ir()
        pages = f"{page + 1}/{total}"
        tw = self.text_w(pages, "monob", 10.0)
        bw, bh = 22.0, 20.0
        nx = ir - bw
        px_ = nx - 6.0 - tw - 6.0 - bw
        self.text(content, pages, "monob", 10.0, (px_ + bw + nx) / 2.0, cy, p["muted"], 0.9, halign="center")
        for bx, enabled, direction, glyph in ((px_, page > 0, "prev", "‹"), (nx, page < total - 1, "next", "›")):
            hov = enabled and hk == ("click", f"page:{which}:{direction}")
            self.rr(content, bx, cy - bh / 2.0, bw, bh, 6.0, fill=p["hover"] if hov else p["surface2"],
                    alpha=0.95 if enabled else 0.4, outline=p["accent"] if hov else p["line"],
                    outline_a=0.75 if hov else 0.55, outline_w=1.0)
            self.text(content, glyph, "cnb", 12.5, bx + bw / 2.0, cy - 0.5,
                      p["accent"] if hov else (p["muted"] if enabled else p["faint"]), 0.95 if enabled else 0.45,
                      halign="center")
            if enabled:
                self.region(bx, cy - bh / 2.0, bw, bh, "click", f"page:{which}:{direction}")

    def _footer(self, content: Image.Image, Wl: float, p: dict, Hl: float) -> None:
        self._panel_footer(content, Hl - 44.0, hint="更改立即生效并自动保存 · 待办数据仅保存在本机")

    # ---- 各页布局（纯几何；渲染与高度计算共用同一份坐标） ----
    PAGE_NAMES = ["风格", "内容", "行为", "方案"]
    PAGE_DESCS = {
        "风格": "主题 · 字体 · 尺寸与位置",
        "内容": "时间 · 日期 · 提醒胶囊",
        "行为": "窗口层级 · 交互与提醒",
        "方案": "主题时段 · 外观方案 · 历史",
    }

    def _pos_preset(self) -> str:
        """当前选中的快捷预设（用于高亮）；手动拖动 / 滑杆后返回空串。"""
        preset = self.c.get("position_preset")
        if preset:
            return str(preset)
        pos = self.c.get("position")
        if not isinstance(pos, list) or len(pos) != 2:
            return "auto"
        fx, fy = self._clock_frac("x"), self._clock_frac("y")
        for code, tx, ty in (("br", 95, 95), ("bl", 5, 95), ("center", 50, 50), ("top", 50, 5)):
            if abs(fx - tx) <= 2 and abs(fy - ty) <= 2:
                return code
        return ""

    def _layout_style(self) -> dict:
        ix, iw = self._ix(), self._iw()
        out: dict[str, Any] = {}
        y = self.TOP_Y
        # 卡片 1：18 套横向主题（6 列 × 3 行）+ 3 套圆形主题（独立整行）
        # 圆形款名称较长，单独使用三等分宽按钮，避免被挤在普通主题的最后半行。
        th_cw = (iw - 5 * 6.0) / 6.0
        circle_y = y + self.CARD_HDR + 3 * 34.0 + 2 * 6.0 + 20.0
        h1 = self.CARD_HDR + 3 * 34.0 + 2 * 6.0 + 20.0 + 34.0 + self.CARD_PAD_B
        out["theme"] = (y, h1, th_cw)
        out["circle_row"] = circle_y
        y += h1 + self._gap()
        # 卡片 2：时钟字体（4 列 × 2 行）
        ft_cw = (iw - 3 * 6.0) / 4.0
        h2 = self.CARD_HDR + 2 * 30.0 + 5.0 + self.CARD_PAD_B
        out["font"] = (y, h2, ft_cw)
        y += h2 + self._gap()
        # 卡片 3：大小与不透明度（4 条滑杆）
        h3 = self.CARD_HDR + 4 * self.ROW_SLIDER + 6.0
        out["sliders"] = (y, h3)
        y += h3 + self._gap()
        # 卡片 4：文字与强调色
        h4 = self.CARD_HDR + 2 * self.ROW_COLOR + self.CARD_PAD_B
        out["colors"] = (y, h4)
        y += h4 + self._gap()
        # 卡片 5：时钟位置（多显示器时在卡内追加「显示器」分区）
        y5 = y
        yy = y5 + self.CARD_HDR
        out["pos_row"] = yy
        yy += 28.0 + 6.0
        out["pos_sliders"] = yy
        yy += 2 * self.ROW_SLIDER
        out["pos_hint"] = yy + 7.0
        yy += 14.0
        mons = list(getattr(self.app, "monitors", None) or [])
        out["mons"] = mons
        if len(mons) > 1:
            out["mon_div"] = yy + 6.0
            out["mon_title"] = yy + 21.0
            yy += 27.0
            cols = min(len(mons), 4)
            rows = (len(mons) + cols - 1) // cols
            out["mon_grid"] = (yy, cols, rows)
            yy += rows * 28.0 + (rows - 1) * 6.0
            out["mon_hint"] = yy + 11.0
            yy += 20.0
        bottom = yy + self.CARD_PAD_B
        out["pos"] = (y5, bottom - y5)
        out["bottom"] = bottom
        out["height"] = bottom + 54.0
        return out

    def _layout_content(self) -> dict:
        out: dict[str, Any] = {}
        y = self.TOP_Y
        # 卡片 1：时间与日期
        y1 = y
        yy = y1 + self.CARD_HDR
        out["seg24"] = (yy, 32.0)
        yy += 32.0 + 7.0
        out["fmt"] = (yy, 30.0)
        yy += 30.0 + 7.0
        out["tpl"] = (yy, 30.0)
        yy += 30.0
        out["ph_hint"] = yy + 8.0
        yy += 16.0
        out["preview"] = (yy + 2.0, 32.0)
        yy += 2.0 + 32.0
        h1 = (yy - y1) + self.CARD_PAD_B
        out["c1"] = (y1, h1)
        y = y1 + h1 + self._gap()
        # 卡片 2：日期样式
        y2 = y
        yy = y2 + self.CARD_HDR
        out["d_size"] = yy
        yy += self.ROW_SLIDER
        out["d_align"] = yy
        yy += self.ROW_INLINE
        out["d_font"] = yy
        yy += self.ROW_INLINE
        out["d_color"] = yy
        yy += self.ROW_COLOR
        out["d_alpha"] = yy
        yy += self.ROW_SLIDER
        out["d_pill"] = yy
        yy += 36.0
        h2 = (yy - y2) + 6.0
        out["c2"] = (y2, h2)
        y = y2 + h2 + self._gap()
        # 卡片 3：显示内容
        y3 = y
        yy = y3 + self.CARD_HDR
        out["show_rows"] = yy
        yy += 6 * self.ROW_TOGGLE
        h3 = (yy - y3) + self.CARD_PAD_B
        out["c3"] = (y3, h3)
        y = y3 + h3 + self._gap()
        # 卡片 4：提醒胶囊样式
        y4 = y
        yy = y4 + self.CARD_HDR
        out["badge_size"] = yy
        yy += self.ROW_SLIDER
        out["badge_alpha"] = yy
        yy += self.ROW_SLIDER
        out["badge_text_alpha"] = yy
        yy += self.ROW_SLIDER
        out["badge_hint"] = yy + 4.0
        yy += 14.0
        out["c4"] = (y4, (yy - y4) + self.CARD_PAD_B)
        y = y4 + out["c4"][1]
        out["bottom"] = y
        out["height"] = y + 54.0
        return out

    BEHAVIOR_ROWS = [
        ("click_through", "鼠标智能穿透", "开启：文件可拖过时钟，点击仅热区响应"),
        ("locked", "锁定位置", "固定当前位置，托盘可随时解锁"),
        ("fixed_mode", "完全固定", "整窗不响应点击与拖拽；可从托盘退出"),
        ("click_calendar", "点击日期打开日历", "点日期打开月历，可顺手添加待办"),
        ("click_timers", "点击时间打开定时器", "鼠标移到时间上点一下即可打开"),
        ("todo_sync_alarm", "待办默认同步闹钟", "新建待办默认同时创建闹钟"),
        ("autostart", "开机自启", "登录 Windows 后自动启动"),
        ("hotkeys_enabled", "全局快捷键", ""),
        ("fullscreen_pause", "全屏时节能暂停", "全屏时隐藏并停绘，退出后恢复"),
        ("remind_sound", "到点提示音", "定时与闹钟触发时播放提示音"),
    ]

    def _layout_behavior(self) -> dict:
        out: dict[str, Any] = {}
        y = self.TOP_Y
        # 卡片 1：窗口层级
        h1 = self.CARD_HDR + 2 * 42.0 + 6.0 + self.CARD_PAD_B
        out["c1"] = (y, h1)
        out["options"] = y + self.CARD_HDR
        y += h1 + self._gap()
        # 卡片 2：交互与提醒
        h2 = self.CARD_HDR + len(self.BEHAVIOR_ROWS) * self.ROW_TOGGLE + self.CARD_PAD_B
        out["c2"] = (y, h2)
        out["toggles"] = y + self.CARD_HDR
        y += h2 + self._gap()
        # 卡片 3：快捷键
        h3 = self.CARD_HDR + 2 * 36.0 + 14.0 + 6.0
        out["c3"] = (y, h3)
        out["hotkeys"] = y + self.CARD_HDR
        out["hk_hint"] = out["hotkeys"] + 72.0 + 8.0
        y += h3 + self._gap()
        # 卡片 4：定时与数据
        h4 = self.CARD_HDR + 2 * 40.0 + 6.0 + self.CARD_PAD_B
        out["c4"] = (y, h4)
        out["tools"] = y + self.CARD_HDR
        y += h4 + self._gap()
        # 卡片 5：重置与退出
        h5 = self.CARD_HDR + 34.0 + self.CARD_PAD_B
        out["c5"] = (y, h5)
        out["danger"] = y + self.CARD_HDR + 1.0
        y += h5
        out["bottom"] = y
        out["height"] = y + 54.0
        return out

    def _layout_profile(self) -> dict:
        presets = self.c.get("presets") or []
        hist = self.c.get("history") or []
        pn = max(1, (len(presets) + self.LIST_ROWS - 1) // self.LIST_ROWS)
        self._preset_page = max(0, min(pn - 1, self._preset_page))
        hn = max(1, (len(hist) + self.LIST_ROWS - 1) // self.LIST_ROWS)
        self._hist_page = max(0, min(hn - 1, self._hist_page))
        out: dict[str, Any] = {}
        y = self.TOP_Y
        # 卡片 1：主题时段
        y1 = y
        yy = y1 + self.CARD_HDR
        out["auto_row"] = yy
        yy += 40.0
        out["day_title"] = yy + 9.0
        yy += 18.0
        out["day_grid"] = yy
        yy += 100.0 + 6.0
        out["night_title"] = yy + 9.0
        yy += 18.0
        out["night_grid"] = yy
        yy += 100.0 + 4.0
        out["time_row"] = yy
        yy += 34.0
        out["time_hint"] = yy + 8.0
        yy += 16.0
        h1 = (yy - y1) + self.CARD_PAD_B
        out["c1"] = (y1, h1)
        y = y1 + h1 + self._gap()
        # 卡片 2：外观方案
        y2 = y
        yy = y2 + self.CARD_HDR
        out["save_row"] = yy + 1.0
        yy += 36.0 + 4.0
        p_start = self._preset_page * self.LIST_ROWS
        p_shown = min(self.LIST_ROWS, max(0, len(presets) - p_start))
        out["presets"] = (yy, p_shown, pn, p_start)
        # 列表区固定占满 LIST_ROWS 行：空列表 / 不足一页时高度也不跳动
        yy += self.LIST_ROWS * self.LIST_ROW_H - 4.0
        h2 = (yy - y2) + self.CARD_PAD_B
        out["c2"] = (y2, h2)
        y = y2 + h2 + self._gap()
        # 卡片 3：配置导入 / 导出
        h3 = self.CARD_HDR + 34.0 + self.CARD_PAD_B
        out["c3"] = (y, h3)
        out["imp_row"] = y + self.CARD_HDR + 1.0
        y += h3 + self._gap()
        # 卡片 4：外观历史
        y4 = y
        yy = y4 + self.CARD_HDR
        h_start = self._hist_page * self.LIST_ROWS
        h_shown = min(self.LIST_ROWS, max(0, len(hist) - h_start))
        out["history"] = (yy, h_shown, hn, h_start)
        yy += self.LIST_ROWS * self.LIST_ROW_H - 4.0
        out["hist_hint"] = yy + 11.0
        yy += 20.0
        h4 = (yy - y4) + self.CARD_PAD_B
        out["c4"] = (y4, h4)
        y = y4 + h4
        out["bottom"] = y
        out["height"] = y + 54.0
        return out

    # 四页统一基准高度：切页时面板不再上下跳动，高屏下 ui 缩放也保持一致。
    # 内容不足一页时把多余空间均匀分到卡片间距（每处最多 +GAP_SPREAD_MAX），
    # 迭代到收敛后仍有的零头再作为留白垫在底栏上方。
    BASE_H = 1026.0
    GAP_SPREAD_MAX = 16.0

    def _layout(self, tab: int) -> dict:
        self._gap_extra = 0.0
        lay = self._build_layout(tab)
        for _ in range(5):
            excess = self.BASE_H - float(lay["height"])
            if excess <= 0.5:
                break
            extra = min(self.GAP_SPREAD_MAX, self._gap_extra + excess / 6.0)
            if abs(extra - self._gap_extra) < 0.05:
                break
            self._gap_extra = extra
            lay = self._build_layout(tab)
        self._gap_extra = 0.0
        lay["fill"] = max(0.0, self.BASE_H - float(lay["height"]))
        lay["height"] = max(float(lay["height"]), self.BASE_H)
        return lay

    def _build_layout(self, tab: int) -> dict:
        if tab == 0:
            return self._layout_style()
        if tab == 1:
            return self._layout_content()
        if tab == 2:
            return self._layout_behavior()
        return self._layout_profile()

    def _page_height(self, tab: int) -> float:
        return float(self._layout(tab)["height"])

    # ---- 主渲染 ----
    def render(self) -> None:
        if not self.winfo_exists():
            return
        lay = self._layout(self.tab)
        self._lay = lay
        self.lh = float(lay["height"])
        # 根据工作区自适应缩放，避免小屏/高缩放下设置面板超出屏幕
        try:
            wl, wt, wr, wb = self.app.work
            avail_h = (wb - wt) / (self.lh + 2 * MARGIN_L)
            avail_w = (wr - wl) / (self.lw + 2 * MARGIN_L)
            self.ui = max(0.65, min(self.app.ui, avail_h, avail_w))
        except Exception:
            self.ui = self.app.ui
        self.m = int(round(MARGIN_L * self.ui))
        self.W = int(round(self.lw * self.ui))
        self.H = int(round(self.lh * self.ui))
        p = palette_for(self.c["theme"], self.c.get("accent_color"))
        self.pal = p
        self.regions = []
        self._placed = {}
        Wl, Hl = self.lw, self.lh
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))
        hk = self._hover_key or ("", "")

        # ---- 统一标题栏：设置 + 当前页说明 + 关闭 ----
        # 副标题用一句话说明当前页内容（页签名已在下方页签里高亮，不重复显示）。
        page_name = self.PAGE_NAMES[self.tab] if 0 <= self.tab < len(self.PAGE_NAMES) else ""
        self._panel_header(content, "设置", subtitle=self.PAGE_DESCS.get(page_name, ""))

        # ---- 页签（4 页，36 高，左右边缘与卡片对齐） ----
        tabs = self.PAGE_NAMES
        tx0, ty0, tw_all, th = self.SIDE, 64.0, Wl - 2.0 * self.SIDE, 36.0
        self.rr(content, tx0, ty0, tw_all, th, 11, fill=p["surface"], alpha=0.95, outline=p["line"],
                outline_a=0.85, outline_w=1.0)
        tab_w = tw_all / float(len(tabs))
        for i, label in enumerate(tabs):
            sx = tx0 + i * tab_w
            sel = (i == self.tab)
            hov = hk == ("click", f"tab:{i}")
            if sel:
                self.rr(content, sx + 3, ty0 + 3, tab_w - 6, th - 6, 8.5, fill=p["accent"], alpha=0.18,
                        outline=p["accent"], outline_a=0.45, outline_w=1.0)
            elif hov:
                self.rr(content, sx + 3, ty0 + 3, tab_w - 6, th - 6, 8.5, fill=p["hover"], alpha=0.85)
            self.text(content, label, "cnb" if sel else "cn", 12.5, sx + tab_w / 2, ty0 + th / 2 + 0.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
            self.region(sx, ty0, tab_w, th, "click", f"tab:{i}", i)

        if self.tab == 0:
            self._page_style(content, lay, p)
        elif self.tab == 1:
            self._page_content(content, lay, p)
        elif self.tab == 2:
            self._page_behavior(content, lay, p)
        else:
            self._page_profile(content, lay, p)

        # 统一底栏（左右边缘与卡片一致）
        self._footer(content, Wl, p, Hl)

        # 同步内嵌输入框：本页用到的放置显示，其余隐藏
        for e in self._entries:
            rect = self._placed.get(id(e))
            if rect is not None:
                e.style()
                e.place(*rect)
            else:
                e.hide()

        self._paint(content)

    # ---------- 页 1：风格 ----------
    def _clock_frac(self, axis: str) -> int:
        preset = self.c.get("position_preset")
        if preset in ("br", "bl", "center", "top"):
            return {"br": (95, 95), "bl": (5, 95), "center": (50, 50), "top": (50, 5)}[preset][0 if axis == "x" else 1]
        pos = self.c.get("position")
        wl, wt, wr, wb = self.app.work
        res = getattr(self.app, "result", None)
        size = (res.width if res else 800) if axis == "x" else (res.height if res else 400)
        span = max(1.0, float((wr - wl if axis == "x" else wb - wt) - size))
        if isinstance(pos, list) and len(pos) == 2:
            val = pos[0] if axis == "x" else pos[1]
            base = wl if axis == "x" else wt
            return max(0, min(100, int(round((val - base) / span * 100))))
        return 95

    def _page_style(self, content: Image.Image, lay: dict, p: dict) -> None:
        c = self.c
        hk = self._hover_key or ("", "")
        ix, ir, iw = self._ix(), self._ir(), self._iw()
        theme = c["theme"]

        # ---- 卡片 1：主题预设 ----
        y1, h1, cw = lay["theme"]
        body = self._card_box(content, y1, h1, "主题预设")
        for idx, tid in enumerate(THEME_ORDER[:18]):
            row, col = divmod(idx, 6)
            x, y = ix + col * (cw + 6.0), body + row * (34.0 + 6.0)
            meta = _META[tid]
            sel = tid == theme
            hov = hk == ("click", f"theme:{tid}")
            self.rr(content, x, y, cw, 34.0, 9.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.15 if sel else 0.92,
                    outline=p["accent"] if sel else p["line"],
                    outline_a=0.9 if sel else 0.75,
                    outline_w=1.5 if sel else 1.0)
            sw = meta["swatch"]
            self.rr(content, x + 7, y + 10.5, 15, 13, 4.0, fill=sw[0], alpha=1.0, outline="#FFFFFF",
                    outline_a=0.16, outline_w=1.0)
            self.text(content, "12", "bold", 6.4, x + 14.5, y + 17.2, sw[1], 0.95, halign="center")
            self.text(content, meta["name"], "cnb" if sel else "cn", 10.8, x + 27, y + 17.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96)
            self.region(x, y, cw, 34.0, "click", f"theme:{tid}", tid)

        # 圆形皮肤独立成行：按钮尺寸、色块、文字基线和选中描边保持一致。
        circle_ids = [tid for tid in THEME_ORDER if tid in ("classic", "ring", "retro")]
        self._section(content, ix, body + 124.0, "圆形皮肤", tracking=1.0, fs=10.2)
        ccw = (iw - 2 * 6.0) / 3.0
        cy = lay["circle_row"]
        for col, tid in enumerate(circle_ids):
            x = ix + col * (ccw + 6.0)
            meta = _META[tid]
            sel = tid == theme
            hov = hk == ("click", f"theme:{tid}")
            self.rr(content, x, cy, ccw, 34.0, 9.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.15 if sel else 0.92,
                    outline=p["accent"] if sel else p["line"],
                    outline_a=0.95 if sel else 0.75,
                    outline_w=1.6 if sel else 1.0)
            sw = meta["swatch"]
            self.rr(content, x + 9, cy + 8.0, 18, 18, 5.0, fill=sw[0], alpha=1.0,
                    outline=sw[2], outline_a=0.65, outline_w=1.0)
            self.text(content, "12", "bold", 7.0, x + 18.0, cy + 17.2, sw[1], 0.96, halign="center")
            self.text(content, meta["name"], "cnb" if sel else "cn", 11.2, x + 36, cy + 17.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.97)
            self.region(x, cy, ccw, 34.0, "click", f"theme:{tid}", tid)

        # ---- 卡片 2：时钟字体 ----
        y2, h2, fcw = lay["font"]
        body = self._card_box(content, y2, h2, "时钟字体")
        for i, (val, label) in enumerate(FONT_CHOICES):
            row, col = divmod(i, 4)
            sx, sy = ix + col * (fcw + 6.0), body + row * (30.0 + 5.0)
            sel = val == c["font"]
            hov = hk == ("click", f"font:{val}")
            self.rr(content, sx, sy, fcw, 30.0, 9.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.15 if sel else 0.92,
                    outline=p["accent"] if sel else p["line"],
                    outline_a=0.9 if sel else 0.75,
                    outline_w=1.5 if sel else 1.0)
            self.text(content, label, "cnb" if sel else "cn", 10.6, sx + 10, sy + 15.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96)
            sample_key = OVERRIDE_FONTS.get(val) or "semi"
            self.glyph(content, "88", sample_key, 11.5, sx + fcw - 9, sy + 15.5,
                       p["accent"] if sel else p["faint"], 0.95 if sel else 0.8, halign="right")
            self.region(sx, sy, fcw, 30.0, "click", f"font:{val}", val)

        # ---- 卡片 3：尺寸与不透明度 ----
        y3, h3 = lay["sliders"]
        body = self._card_box(content, y3, h3, "尺寸与不透明度")
        for i, (title, val, lo, hi, step, key, unit) in enumerate((
                ("时钟大小", int(c["size_pct"]), 30, 140, 5, "size_pct", "%"),
                ("整体不透明度", int(c["alpha"]), 30, 100, 1, "alpha", "%"),
                ("数字不透明度", int(c.get("fg_alpha", 100)), 30, 100, 1, "fg_alpha", "%"),
                ("背景不透明度", int(c.get("bg_alpha", 100)), 30, 100, 1, "bg_alpha", "%"),
        )):
            self._slider_row(content, p, body + i * self.ROW_SLIDER, title, f"{val}{unit}", val, lo, hi, step, key)

        # ---- 卡片 4：文字与强调色 ----
        y4, h4 = lay["colors"]
        body = self._card_box(content, y4, h4, "文字与强调色")
        self._color_row(content, p, body, "text", "数字颜色",
                        c["text_color"] or DEFAULT_TEXT.get(theme, "#FFFFFF"), bool(c["text_color"]))
        self._color_row(content, p, body + self.ROW_COLOR, "accent", "强调色",
                        c["accent_color"] or _META[theme]["accent"], bool(c["accent_color"]))

        # ---- 卡片 5：时钟位置（+ 多显示器分区） ----
        y5, h5 = lay["pos"]
        self._card_box(content, y5, h5, "时钟位置")
        cur_pos = self._pos_preset()
        items = (("auto", "自动", "pos_auto"), ("br", "右下", "pos_br"), ("bl", "左下", "pos_bl"),
                 ("center", "居中", "pos_center"), ("top", "顶部", "pos_top"))
        pw_ = (iw - 4 * 6.0) / 5.0
        py_ = lay["pos_row"]
        for i, (code, label, key) in enumerate(items):
            x = ix + i * (pw_ + 6.0)
            sel = code == cur_pos
            hov = hk == ("click", key)
            self.rr(content, x, py_, pw_, 28.0, 8.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.16 if sel else 0.92,
                    outline=p["accent"] if sel else p["line"],
                    outline_a=0.9 if sel else 0.75,
                    outline_w=1.4 if sel else 1.0)
            self.text(content, label, "cnb" if sel else "cn", 11.2, x + pw_ / 2.0, py_ + 14.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
            self.region(x, py_, pw_, 28.0, "click", key)

        vy = lay["pos_sliders"]
        self._slider_row(content, p, vy, "水平", f"{self._clock_frac('x')}%", self._clock_frac("x"), 0, 100, 1,
                         "clock_x")
        self._slider_row(content, p, vy + self.ROW_SLIDER, "垂直", f"{self._clock_frac('y')}%",
                         self._clock_frac("y"), 0, 100, 1, "clock_y")
        self.text(content, "预设位置随换肤 / 改尺寸自动重新对齐；手动滑杆或拖动即转自定义", "cn", 9.8,
                  ix, lay["pos_hint"], p["faint"], 0.9)

        mons = lay.get("mons") or []
        if len(mons) > 1:
            _line(content, self.px(ix), self.px(lay["mon_div"]), self.px(ir), self.px(lay["mon_div"]),
                  p["line"], 0.85, max(1, self.px(1.0)))
            self._section(content, ix, lay["mon_title"], "显示器", tracking=1.2, fs=10.5)
            my0, cols, rows = lay["mon_grid"]
            mgap = 6.0
            mcw = (iw - (cols - 1) * mgap) / cols
            cur_mid = getattr(self.app, "monitor_id", "")
            f_mon = font("cn", max(6, self.pi(10.4)))
            for i, m in enumerate(mons):
                row, col = divmod(i, cols)
                mx, my = ix + col * (mcw + mgap), my0 + row * (28.0 + mgap)
                sel = m["id"] == cur_mid
                hov = hk == ("click", f"monitor:{m['id']}")
                self.rr(content, mx, my, mcw, 28.0, 8.0,
                        fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                        alpha=0.16 if sel else 0.92,
                        outline=p["accent"] if sel else p["line"],
                        outline_a=0.9 if sel else 0.75,
                        outline_w=1.4 if sel else 1.0)
                label = _ellipsize(f_mon, f'{m["label"]}  {m["width"]}×{m["height"]}', self.px(mcw - 12))
                self.text(content, label, "cnb" if sel else "cn", 10.4, mx + mcw / 2.0, my + 14.5,
                          p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
                self.region(mx, my, mcw, 28.0, "click", f"monitor:{m['id']}", m["id"])
            self.text(content, "每台显示器分别记住时钟位置，切换后自动恢复", "cn", 9.8, ix, lay["mon_hint"],
                      p["faint"], 0.88)

    # ---------- 页 2：内容 ----------
    def _page_content(self, content: Image.Image, lay: dict, p: dict) -> None:
        c = self.c
        hk = self._hover_key or ("", "")
        ix, ir, iw = self._ix(), self._ir(), self._iw()

        # ---- 卡片 1：时间与日期 ----
        y1, h1 = lay["c1"]
        body = self._card_box(content, y1, h1, "时间与日期")
        sy, sh = lay["seg24"]
        self._segmented(content, ix, sy, iw, sh, [(True, "24 小时制"), (False, "12 小时制 · AM / PM")],
                        bool(c["use_24h"]), "use_24h", font_size=12.5)
        fy, fh = lay["fmt"]
        cw = (iw - 4 * 5.0) / 5.0
        for idx, (fmt, label, _example) in enumerate(DATE_FORMATS):
            self._opt_chip(content, ix + idx * (cw + 5.0), fy, cw, fh, label, c["date_format"] == fmt,
                           f"datefmt:{fmt}", fmt, r=9.0, fs=11.2)
        ty, th = lay["tpl"]
        if c["date_format"] == "custom":
            self._field_box(content, ix, ty, iw, th)
            self._sync_entry(self._tpl_entry, c["date_template"])
            self._place_entry(self._tpl_entry, ix, ty, iw, th)
        else:
            self.rr(content, ix, ty, iw, th, 9, fill=p["surface2"], alpha=0.5, outline=p["line"],
                    outline_a=0.55, outline_w=1.0)
            self.text(content, "日期模板 · 选择「自定义」后可编辑", "cn", 10.8, ix + 12, ty + th / 2 + 0.5,
                      p["faint"], 0.85)
        self.text(content, "占位符  {YYYY} {MM} {DD} {W} {WW} {E} {MMM} {LUNAR} {FEST} {DAYS}", "cn", 9.8,
                  ix, lay["ph_hint"], p["faint"], 0.88)

        # 日期示例：按当前格式 / 模板 / 星期 / 农历 / 字体 / 颜色 / 不透明度 / 底衬实时渲染
        sample = date(2026, 12, 15)
        pv = format_date(sample, c["date_format"], bool(c["show_lunar"]), bool(c["show_weekday"]),
                         c["date_template"])
        pvy, pvh = lay["preview"]
        self.rr(content, ix, pvy, iw, pvh, 9, fill=p["surface2"], alpha=0.7, outline=p["line"],
                outline_a=0.8, outline_w=1.0)
        self.text(content, "示例", "cn", 10.3, ix + 12, pvy + pvh / 2 + 0.5, p["faint"], 0.95)
        pkey = resolve_date_font(c, "cn", pv)
        fpv = font(pkey, max(6, self.pi(11.5)))
        pv = _ellipsize(fpv, pv, self.px(iw - 48.0 - 12.0))
        pcy = pvy + pvh / 2.0
        if c["date_pill"]:
            # r27：预览底衬跟随主题底衬样式（形状/配色/描边）——深色主题浅纱、浅色主题墨纱、复古米色釉面
            tw_pv = fpv.getlength(pv) / self.ui
            pal = _pill_palette(c["theme"], c["accent_color"] or _META[c["theme"]]["accent"])
            bx_pv, bw_pv = ix + 48 - 6.0, tw_pv + 12.0
            by_pv, bh_pv = pcy - 10.0, 20.0
            rad_pv = bh_pv / 2.0 if pal["shape"] == "pill" else float(pal["rad"])
            if pal["grad"]:
                pg_pv = gradient_rgb(max(2, int(self.px(bw_pv))), max(2, int(self.px(bh_pv))), pal["grad"], "v")
                paste_rounded(content, (self.px(bx_pv), self.px(by_pv), self.px(bw_pv), self.px(bh_pv)),
                              self.px(rad_pv), grad=pg_pv, a=pal["fill_a"],
                              outline=pal["outline"], outline_a=pal["outline_a"],
                              outline_w=max(1, int(round(self.px(pal["outline_w"])))))
            else:
                self.rr(content, bx_pv, by_pv, bw_pv, bh_pv, rad_pv, fill=pal["fill"],
                        alpha=pal["fill_a"] if pal["fill"] else 0.0,
                        outline=pal["outline"], outline_a=pal["outline_a"],
                        outline_w=pal["outline_w"])
            # r33：预览同款玻璃高光（顶缘受光 + 底部厚度内阴影），与时钟画面一致
            gl_pv = pal.get("gloss")
            if gl_pv:
                px0, py0 = int(self.px(bx_pv)), int(self.px(by_pv))
                pw0, ph0 = max(2, int(self.px(bw_pv)) - 2), max(2, int(self.px(bh_pv)) - 2)
                if pw0 >= 4 and ph0 >= 4:
                    rad_i = max(0, min(int(round(self.px(rad_pv))), pw0 // 2, ph0 // 2))
                    pm_ = rounded_mask(pw0, ph0, rad_i)
                    ga_pv, gh_pv, gp_pv = float(gl_pv[0]), float(gl_pv[1]), float(gl_pv[2])
                    for from_bot, colr, aa in ((False, "#FFFFFF", ga_pv), (True, "#000000", ga_pv * 0.56)):
                        hh0 = max(2, min(ph0, int(round(ph0 * gh_pv * 0.82))))
                        ramp0 = Image.linear_gradient("L").resize((1, hh0)).crop((0, 0, 1, hh0))
                        if from_bot:
                            lut0 = [int(round(255 * ((i / 255.0) ** gp_pv))) for i in range(256)]
                        else:
                            lut0 = [int(round(255 * (((255 - i) / 255.0) ** gp_pv))) for i in range(256)]
                        crop_m = pm_.crop((0, ph0 - hh0, pw0, ph0)) if from_bot else pm_.crop((0, 0, pw0, hh0))
                        ramp0 = ImageChops.multiply(ramp0.point(lut0).resize((pw0, hh0), Image.Resampling.BILINEAR),
                                                    crop_m)
                        composite_at(content, mask_layer(ramp0, colr, aa), px0 + 1,
                                     py0 + 1 + (ph0 - hh0 if from_bot else 0))
        da = 0.92 * max(0.06, min(1.0, float(c["date_alpha"]) / 100.0))
        render_text(content, pv, fpv, self.px(ix + 48), self.px(pcy), color=c["date_color"] or p["text"],
                    alpha=da, halign="left", valign="middle")

        # ---- 卡片 2：日期样式 ----
        y2, h2 = lay["c2"]
        body = self._card_box(content, y2, h2, "日期样式")
        self._slider_row(content, p, lay["d_size"], "日期大小", f"{int(c['date_size'])}%", int(c["date_size"]),
                         DATE_SIZE_MIN, DATE_SIZE_MAX, 5, "date_size")
        seg_x, seg_w = ix + 82.0, iw - 82.0
        ay = lay["d_align"]
        self.text(content, "日期位置", "cn", 12.4, ix, ay + 18.5, p["text"], 0.94)
        self._segmented(content, seg_x, ay + 3.0, seg_w, 30.0, list(DATE_ALIGN_CHOICES), c["date_align"],
                        "datealign", font_size=11.2)
        afy = lay["d_font"]
        self.text(content, "日期字体", "cn", 12.4, ix, afy + 18.5, p["text"], 0.94)
        self._segmented(content, seg_x, afy + 3.0, seg_w, 30.0, list(DATE_FONT_CHOICES), c["date_font"],
                        "datefont", font_size=10.2)
        self._color_row(content, p, lay["d_color"], "date", "日期颜色",
                        c["date_color"] or c["text_color"] or DEFAULT_TEXT.get(c["theme"], "#FFFFFF"),
                        bool(c["date_color"]))
        self._slider_row(content, p, lay["d_alpha"], "日期不透明度", f"{int(c['date_alpha'])}%",
                         int(c["date_alpha"]), 30, 100, 1, "date_alpha")
        self._toggle_row(content, p, lay["d_pill"], 42.0, "日期底衬胶囊",
                         "按主题材质在日期后垫一层半透明底衬", "date_pill",
                         bool(c["date_pill"]), two_line=True)

        # ---- 卡片 3：显示内容 ----
        y3, h3 = lay["c3"]
        body = self._card_box(content, y3, h3, "显示内容")
        rows = [
            ("show_seconds", "显示秒", "每秒刷新；关闭后仅分钟变化时重绘，更省电"),
            ("show_date", "显示日期", "在时钟中显示日期，可自定义格式与样式"),
            ("show_timer_badges", "显示提醒胶囊", "在日期下方显示倒计时、闹钟等任务胶囊"),
            ("show_weekday", "显示星期", "内置格式附加星期；模板中用 {W} / {WW}"),
            ("show_lunar", "显示农历", "附加农历月日，如「农历冬月初七」"),
            ("todo_entry_solid_always", "待办入口始终实色", "关：无待办时只留空心圆环加号；开：始终实底"),
        ]
        for i, (key, label, desc) in enumerate(rows):
            self._toggle_row(content, p, body + i * self.ROW_TOGGLE, self.ROW_TOGGLE, label, desc,
                             key, bool(c.get(key)), two_line=False,
                             label_w={"show_timer_badges": 84.0, "todo_entry_solid_always": 104.0}.get(key, 62.0))

        # ---- 卡片 4：提醒胶囊样式 ----
        y4, h4 = lay["c4"]
        self._card_box(content, y4, h4, "提醒胶囊样式")
        self._slider_row(content, p, lay["badge_size"], "胶囊大小", f"{int(c['timer_badge_size'])}%",
                         int(c["timer_badge_size"]), 70, 160, 5, "timer_badge_size")
        self._slider_row(content, p, lay["badge_alpha"], "胶囊底不透明度", f"{int(c['timer_badge_alpha'])}%",
                         int(c["timer_badge_alpha"]), 30, 100, 1, "timer_badge_alpha")
        self._slider_row(content, p, lay["badge_text_alpha"], "胶囊文字不透明度",
                         f"{int(c.get('timer_badge_text_alpha', 100))}%",
                         int(c.get("timer_badge_text_alpha", 100)), 30, 100, 1, "timer_badge_text_alpha")
        self.text(content, "底不透明度只管胶囊本体，文字不透明度只管数字与图标，互不牵连", "cn", 9.6,
                  ix, lay["badge_hint"], p["faint"], 0.9)


    # ---------- 页 3：行为 ----------
    def _page_behavior(self, content: Image.Image, lay: dict, p: dict) -> None:
        c = self.c
        hk = self._hover_key or ("", "")
        ix, ir, iw = self._ix(), self._ir(), self._iw()

        # ---- 卡片 1：窗口层级 ----
        y1, h1 = lay["c1"]
        self._card_box(content, y1, h1, "窗口层级")
        opts = [
            (False, "跟随桌面", "时钟贴在壁纸层，桌面图标浮在上方可点击，仅未遮挡处响应时钟"),
            (True, "置顶显示", "始终浮在所有窗口之上，随时可见"),
        ]
        for i, (val, title, desc) in enumerate(opts):
            oy = lay["options"] + i * 48.0
            oh = 42.0
            sel = bool(c["topmost"]) == val
            hov = hk == ("click", f"layer:{i}")
            self.rr(content, ix, oy, iw, oh, 9.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.15 if sel else 0.92,
                    outline=p["accent"] if sel else p["line"],
                    outline_a=0.9 if sel else 0.75,
                    outline_w=1.5 if sel else 1.0)
            _circle(content, self.px(ix + 20.0), self.px(oy + oh / 2.0), self.px(7.5), fill=p["bg"], fill_a=0.0,
                    outline=p["accent"] if sel else p["muted"], outline_a=0.95 if sel else 0.55,
                    outline_w=self.px(1.7))
            if sel:
                _circle(content, self.px(ix + 20.0), self.px(oy + oh / 2.0), self.px(3.4), fill=p["accent"],
                        fill_a=1.0)
            self.text(content, title, "cnb", 12.6, ix + 38.0, oy + oh / 2.0 - 8.0,
                      p["accent"] if sel else p["text"], 0.96)
            self.text(content, desc, "cn", 10.0, ix + 38.0, oy + oh / 2.0 + 8.5, p["muted"], 0.84)
            self.region(ix, oy, iw, oh, "click", f"layer:{i}", val)

        # ---- 卡片 2：交互与提醒 ----
        y2, h2 = lay["c2"]
        self._card_box(content, y2, h2, "交互与提醒")
        hl1, hl2 = self.app.hotkey_label(1), self.app.hotkey_label(2)
        for i, (key, label, desc) in enumerate(self.BEHAVIOR_ROWS):
            if key == "hotkeys_enabled":
                desc = f"待办 {hl1} · 设置 {hl2}"
            elif key == "click_through":
                # 说明随开关状态切换：开启 = 拖拽文件可穿过时钟（只当壁纸）、点击仅热区响应；
                # 关闭 = 时钟是普通窗口，文件拖过会被挡住，热区与交互照常响应。
                desc = ("开启：文件可拖过时钟，点击仅热区响应" if c.get("click_through", True)
                        else "关闭：文件拖过会被挡住，热区照常响应")
            self._toggle_row(content, p, lay["toggles"] + i * self.ROW_TOGGLE, self.ROW_TOGGLE,
                             label, desc, key, bool(c[key]), two_line=False, label_w=118.0)

        # ---- 卡片 3：快捷键 ----
        y3, h3 = lay["c3"]
        self._card_box(content, y3, h3, "快捷键（可自定义）")
        status = self.app.hotkey_state()
        combos = [(1, "待办清单", status[0] if len(status) > 0 else None),
                  (2, "外观设置", status[1] if len(status) > 1 else None)]
        for i, (hid, desc, ok) in enumerate(combos):
            ry = lay["hotkeys"] + i * 36.0
            cy = ry + 18.0
            self.text(content, desc, "cn", 12.0, ix, cy + 0.5, p["text"], 0.94)
            if ok is None:
                st_txt, st_col = "检测中", p["faint"]
            elif not c.get("hotkeys_enabled", True):
                st_txt, st_col = "已关闭", p["faint"]
            elif ok:
                st_txt, st_col = "生效", p["ok"]
            else:
                st_txt, st_col = "被占用", p["danger"]
            st_w = self.text_w(st_txt, "cn", 10.5)
            self.text(content, st_txt, "cn", 10.5, ir, cy + 0.5, st_col, 0.92, halign="right")
            dot_x = ir - st_w - 10.0
            _circle(content, self.px(dot_x), self.px(cy), self.px(3.0), fill=st_col, fill_a=0.95)
            x_def = dot_x - 4.0 - 8.0 - 46.0
            x_rec = x_def - 6.0 - 46.0
            x_box = x_rec - 6.0 - 110.0
            rec = self._recording == hid
            self.rr(content, x_box, cy - 13.0, 110.0, 26.0, 8.0,
                    fill=p["accent"] if rec else p["surface2"], alpha=0.95,
                    outline=p["accent"] if rec else p["line"], outline_a=0.95 if rec else 0.8, outline_w=1.0)
            self.text(content, "按下组合键…" if rec else self.app.hotkey_label(hid),
                      "cnb" if rec else "monob", 10.5, x_box + 55.0, cy + 0.5,
                      p["on_accent"] if rec else p["text"], 0.95, halign="center")
            self.region(x_box, cy - 13.0, 110.0, 26.0, "click", f"hotkey_record:{hid}")
            self._chip_btn(content, x_rec, cy - 13.0, "录制", f"hotkey_record:{hid}", h=26.0, w=46.0,
                           active=rec, fs=10.8)
            self._chip_btn(content, x_def, cy - 13.0, "默认", f"hotkey_reset:{hid}", h=26.0, w=46.0, fs=10.8)
        hint = self._record_hint or "点「录制」后按下组合键；支持 Ctrl / Alt / Shift / Win + 字母 / 数字 / F1–F12"
        f_hint = font("cn", max(6, self.pi(10.2)))
        hint = _ellipsize(f_hint, hint, self.px(iw))
        self.text(content, hint, "cn", 10.2, ix, lay["hk_hint"] + 0.5,
                  p["accent"] if self._record_hint else p["faint"], 0.92)

        # ---- 卡片 4：定时与数据 ----
        y4, h4 = lay["c4"]
        self._card_box(content, y4, h4, "定时与数据")
        ty = lay["tools"]
        h_status, h_busy = self.app.holiday_status()
        r1 = ty + 20.0
        self.text(content, "定时与闹钟", "cn", 12.2, ix, r1 - 8.0, p["text"], 0.95)
        self.text(content, "倒计时 / 闹钟 / 循环提醒", "cn", 9.9, ix, r1 + 8.5, p["muted"], 0.82)
        self._chip_btn(content, ir - 68.0, r1 - 14.0, "打开", "open_timers", h=28.0, w=68.0, fs=11.2)
        r2 = ty + 60.0
        self.text(content, "节假日数据", "cn", 12.2, ix, r2 - 8.0, p["text"], 0.95)
        f_st = font("cn", max(6, self.pi(9.9)))
        st_line = _ellipsize(f_st, h_status[:48], self.px(iw - 88.0 - 10.0))
        self.text(content, st_line, "cn", 9.9, ix, r2 + 8.5, p["muted"], 0.82)
        self._chip_btn(content, ir - 88.0, r2 - 14.0, "更新中…" if h_busy else "检查更新", "holiday_update",
                       h=28.0, w=88.0, fs=11.2)

        # ---- 卡片 5：重置与退出 ----
        y5, h5 = lay["c5"]
        self._card_box(content, y5, h5, "重置与退出")
        now = time.time()
        armed = now < self._reset_armed_until
        by = lay["danger"]
        bh = 32.0
        rw = 168.0 if armed else 140.0
        r_hov = hk == ("click", "reset")
        self.rr(content, ix, by, rw, bh, 9.0, fill=p["hover"] if r_hov else p["surface2"], alpha=0.95,
                outline=p["accent"] if armed else p["line"], outline_a=0.95 if armed else 0.8, outline_w=1.3 if armed else 1.0)
        self.text(content, "再次点击确认重置" if armed else "恢复默认设置", "cnb" if armed else "cn", 12.0,
                  ix + rw / 2.0, by + bh / 2.0 + 0.5,
                  p["accent"] if armed else (p["text"] if r_hov else p["muted"]), 0.95, halign="center")
        self.region(ix, by, rw, bh, "click", "reset")
        self._btn(content, ir - 118.0, by, 118.0, bh, "退出桌面时钟", "exit", kind="danger", r=9.0, fs=12.0)

    # ---------- 页 4：方案 ----------
    def _theme_mini_grid(self, content: Image.Image, p: dict, hk: tuple, y0: float, current: Any,
                         prefix: str) -> None:
        """18 套普通主题用 6 列紧凑网格，3 套圆形主题独占下一行。"""
        ix, iw = self._ix(), self._iw()
        cols, gap, chh = 6, 4.0, 22.0
        cw = (iw - (cols - 1) * gap) / cols
        for idx, tid in enumerate(THEME_ORDER[:18]):
            row, col = divmod(idx, cols)
            x = ix + col * (cw + gap)
            y = y0 + row * (chh + gap)
            sel = tid == current
            hov = hk == ("click", f"{prefix}:{tid}")
            self.rr(content, x, y, cw, chh, 6.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.16 if sel else 0.9, outline=p["accent"] if sel else p["line"],
                    outline_a=0.9 if sel else 0.72, outline_w=1.3 if sel else 1.0)
            sw = _META[tid]["swatch"]
            self.rr(content, x + 4.0, y + 7.0, 8.0, 8.0, 2.5, fill=sw[0], alpha=1.0, outline=sw[2],
                    outline_a=0.9, outline_w=1.0)
            self.text(content, _META[tid]["name"], "cnb" if sel else "cn", 8.6, x + 15.0, y + chh / 2.0 + 0.7,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96)
            self.region(x, y, cw, chh, "click", f"{prefix}:{tid}", tid)
        # 圆形主题保留完整名称，与风格页一样独占一行，避免七列布局下文字挤压。
        circle_ids = [tid for tid in THEME_ORDER if tid in ("classic", "ring", "retro")]
        ccw = (iw - 2 * gap) / 3.0
        cy = y0 + 3 * (chh + gap)
        for col, tid in enumerate(circle_ids):
            x = ix + col * (ccw + gap)
            sel = tid == current
            hov = hk == ("click", f"{prefix}:{tid}")
            self.rr(content, x, cy, ccw, chh, 6.0,
                    fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                    alpha=0.16 if sel else 0.9, outline=p["accent"] if sel else p["line"],
                    outline_a=0.9 if sel else 0.72, outline_w=1.3 if sel else 1.0)
            sw = _META[tid]["swatch"]
            self.rr(content, x + 5.0, cy + 6.0, 10.0, 10.0, 3.0, fill=sw[0], alpha=1.0,
                    outline=sw[2], outline_a=0.9, outline_w=1.0)
            self.text(content, _META[tid]["name"], "cnb" if sel else "cn", 9.4,
                      x + 21.0, cy + chh / 2.0 + 0.7,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96)
            self.region(x, cy, ccw, chh, "click", f"{prefix}:{tid}", tid)

    def _page_profile(self, content: Image.Image, lay: dict, p: dict) -> None:
        c = self.c
        hk = self._hover_key or ("", "")
        ix, ir, iw = self._ix(), self._ir(), self._iw()

        # ---- 卡片 1：主题时段 ----
        y1, h1 = lay["c1"]
        self._card_box(content, y1, h1, "主题时段")
        on = bool(c.get("auto_theme"))
        self._toggle_row(content, p, lay["auto_row"], 40.0, "按时间自动切换主题",
                         "日间用日间主题、夜间用夜间主题；手动换肤会自动关闭此项", "auto_theme", on,
                         two_line=True)
        self.text(content, "日间主题", "cn", 11.2, ix, lay["day_title"], p["text"], 0.92)
        self._theme_mini_grid(content, p, hk, lay["day_grid"], c.get("day_theme"), "daytheme")
        self.text(content, "夜间主题", "cn", 11.2, ix, lay["night_title"], p["text"], 0.92)
        self._theme_mini_grid(content, p, hk, lay["night_grid"], c.get("night_theme"), "nighttheme")

        # 时段输入：日间开始 / 夜间开始（内嵌输入框）+ 当前时段状态
        ty = lay["time_row"]
        tcy = ty + 17.0
        self.text(content, "日间开始", "cn", 11.2, ix, tcy, p["text"], 0.92)
        d_x = ix + 54.0
        self._field_box(content, d_x, ty + 3.0, 58.0, 28.0)
        self._sync_entry(self._day_entry, str(c.get("day_start", "07:00")))
        self._place_entry(self._day_entry, d_x, ty + 3.0, 58.0, 28.0)
        n_lx = d_x + 58.0 + 14.0
        self.text(content, "夜间开始", "cn", 11.2, n_lx, tcy, p["text"], 0.92)
        n_x = n_lx + 54.0
        self._field_box(content, n_x, ty + 3.0, 58.0, 28.0)
        self._sync_entry(self._night_entry, str(c.get("night_start", "19:00")))
        self._place_entry(self._night_entry, n_x, ty + 3.0, 58.0, 28.0)
        if on:
            day_now = is_day_period(datetime.now(), c)
            st_txt = "当前：日间时段" if day_now else "当前：夜间时段"
            st_col = p["ok"] if day_now else p["accent"]
        else:
            st_txt, st_col = "自动切换未开启", p["faint"]
        self.text(content, st_txt, "cn", 10.4, ir, tcy, st_col, 0.92, halign="right")
        self.text(content, "时间格式 HH:MM（24 小时制），支持跨午夜，例如 20:00 → 06:00", "cn", 9.8,
                  ix, lay["time_hint"], p["faint"], 0.88)

        # ---- 卡片 2：外观方案 ----
        y2, h2 = lay["c2"]
        self._card_box(content, y2, h2, "外观方案")
        presets = c.get("presets") or []
        rows_y, p_shown, pn, p_start = lay["presets"]
        self._pager(content, y2 + self.CARD_HDR / 2.0 + 0.5, "presets", self._preset_page, pn)
        sy = lay["save_row"]
        save_w = 112.0
        fw = iw - save_w - 8.0
        self._field_box(content, ix, sy, fw, 32.0)
        self._place_entry(self._preset_entry, ix, sy, fw, 32.0)
        self._btn(content, ir - save_w, sy, save_w, 32.0, "保存当前外观", "save_preset", kind="primary",
                  r=9.0, fs=11.8)
        if not p_shown:
            note = "还没有保存的方案：调好主题、字体与日期样式后，起个名字点「保存当前外观」。"
            f_note = font("cn", max(6, self.pi(10.5)))
            self.text(content, _ellipsize(f_note, note, self.px(iw - 4)), "cn", 10.5, ix,
                      rows_y + self.EMPTY_LIST_H / 2.0, p["faint"], 0.9)
        f_nm = font("cn", max(6, self.pi(11.8)))
        for r in range(p_shown):
            i = p_start + r
            item = presets[i]
            ry = rows_y + r * self.LIST_ROW_H
            self.rr(content, ix, ry, iw, 30.0, 8.0, fill=p["surface2"], alpha=0.72, outline=p["line"],
                    outline_a=0.75, outline_w=1.0)
            tid = str((item.get("snap") or {}).get("theme", "obsidian"))
            sw = _META.get(tid, _META["obsidian"])["swatch"]
            self.rr(content, ix + 9.0, ry + 9.0, 12.0, 12.0, 3.5, fill=sw[0], alpha=1.0, outline=sw[2],
                    outline_a=0.9, outline_w=1.0)
            nm = str(item.get("name") or f"方案 {i + 1}")
            nm = _ellipsize(f_nm, nm, self.px(iw - 96.0 - 6.0 - 28.0 - 8.0))
            self.text(content, nm, "cn", 11.8, ix + 28.0, ry + 15.5, p["text"], 0.94)
            self._chip_btn(content, ir - 96.0, ry + 3.0, "应用", f"preset_apply:{i}", h=24.0, w=46.0, fs=10.8)
            self._btn(content, ir - 44.0, ry + 3.0, 44.0, 24.0, "删除", f"preset_del:{i}", kind="danger",
                      r=7.0, fs=10.8)

        # ---- 卡片 3：配置导入 / 导出 ----
        y3, h3 = lay["c3"]
        self._card_box(content, y3, h3, "配置导入 / 导出")
        iy = lay["imp_row"]
        self._chip_btn(content, ix, iy, "导出配置", "export_cfg", h=30.0, w=98.0, fs=11.2)
        self._chip_btn(content, ix + 106.0, iy, "导入配置", "import_cfg", h=30.0, w=98.0, fs=11.2)
        mcol = (p["ok"] if self._msg_ok else p["danger"]) if self._msg else p["faint"]
        mtext = self._msg or "导出或导入外观与偏好（不含待办）"
        f_msg = font("cn", max(6, self.pi(10.2)))
        mtext = _ellipsize(f_msg, mtext, self.px(ir - (ix + 216.0) - 10.0))
        self.text(content, mtext, "cn", 10.2, ix + 216.0, iy + 15.5, mcol, 0.92)

        # ---- 卡片 4：外观历史 ----
        y4, h4 = lay["c4"]
        self._card_box(content, y4, h4, "外观历史")
        hist = c.get("history") or []
        hrows_y, h_shown, hn, h_start = lay["history"]
        self._pager(content, y4 + self.CARD_HDR / 2.0 + 0.5, "history", self._hist_page, hn)
        fmt_names = {k: l for k, l, _ex in DATE_FORMATS}
        if not h_shown:
            note = "修改外观后会自动记下最近 12 个版本，可在这里一键回退。"
            f_note = font("cn", max(6, self.pi(10.5)))
            self.text(content, _ellipsize(f_note, note, self.px(iw - 4)), "cn", 10.5, ix,
                      hrows_y + self.EMPTY_LIST_H / 2.0, p["faint"], 0.9)
        for r in range(h_shown):
            pos = h_start + r
            idx = len(hist) - 1 - pos  # 最新在前
            item = hist[idx]
            snap = item.get("snap") or {}
            ry = hrows_y + r * self.LIST_ROW_H
            h_hov = hk == ("click", f"history:{idx}")
            self.rr(content, ix, ry, iw, 30.0, 8.0, fill=p["hover"] if h_hov else p["surface2"],
                    alpha=0.95 if h_hov else 0.72, outline=p["accent"] if h_hov else p["line"],
                    outline_a=0.9 if h_hov else 0.75, outline_w=1.0)
            tid = str(snap.get("theme", "obsidian"))
            sw = _META.get(tid, _META["obsidian"])["swatch"]
            self.rr(content, ix + 9.0, ry + 9.0, 12.0, 12.0, 3.5, fill=sw[0], alpha=1.0, outline=sw[2],
                    outline_a=0.9, outline_w=1.0)
            ts = item.get("t") or 0
            try:
                tstr = time.strftime("%m-%d %H:%M", time.localtime(float(ts)))
            except Exception:
                tstr = "--"
            self.text(content, tstr, "monob", 10.0, ix + 28.0, ry + 15.5, p["muted"], 0.9)
            tname = _META.get(tid, _META["obsidian"])["name"]
            flabel = fmt_names.get(str(snap.get("date_format", "cn")), "中文")
            summary = f"{tname} · 日期{flabel} · {int(snap.get('size_pct', 100))}%"
            f_sum = font("cn", max(6, self.pi(11.0)))
            summary = _ellipsize(f_sum, summary, self.px(ir - 58.0 - (ix + 106.0)))
            self.text(content, summary, "cn", 11.0, ix + 106.0, ry + 15.5,
                      p["accent"] if h_hov else p["text"], 0.95)
            self.text(content, "回退", "cnb" if h_hov else "cn", 10.5, ir - 10.0, ry + 15.5,
                      p["accent"] if h_hov else p["faint"], 0.95, halign="right")
            self.region(ix, ry, iw, 30.0, "click", f"history:{idx}", idx)
        self.text(content, "点击任意一条即可回退到那次外观；回退本身不会新增历史记录", "cn", 10.0, ix,
                  lay["hist_hint"], p["faint"], 0.88)

# ---------------------------------------------------------------------------
# 内嵌输入框（带占位提示）
# ---------------------------------------------------------------------------
class _InlineEntry:
    """画布内嵌的单行输入框，带占位提示。

    占位提示只是一层“未输入”的视觉状态（active=True，淡色显示占位文字，value() 返回空串）。
    用户只要真正输入（按键 / 点击 / 粘贴 / 输入法上屏）就立刻退出占位状态并保留输入内容，
    不能只在 FocusIn 里清占位——否则焦点未变化时（例如面板刚打开、或刚添加完一条又接着输入）
    直接打字会被当成占位符而全部丢弃。
    """

    def __init__(self, owner: BasePanel, placeholder: str, on_commit: Optional[Callable[[str], None]] = None,
                 commit_on_blur: bool = True, on_submit: Optional[Callable[[], None]] = None):
        self.owner = owner
        self.placeholder = placeholder
        self.on_commit = on_commit
        self.on_submit = on_submit
        self.commit_on_blur = commit_on_blur
        self.active = False
        self._committing = False
        self._syncing = False
        self._last_committed: Optional[str] = None
        self.var = tk.StringVar(master=owner)
        self.font = tkfont.Font(owner, family="Microsoft YaHei UI", size=11)
        self.widget = tk.Entry(
            owner, textvariable=self.var, relief="flat", bd=0, highlightthickness=0,
            insertwidth=2, exportselection=False,
        )
        self.widget.configure(font=self.font)
        self.win = owner.canvas.create_window(0, 0, anchor="nw", window=self.widget)
        self.widget.bind("<FocusIn>", self._focus_in)
        self.widget.bind("<FocusOut>", self._focus_out)
        self.widget.bind("<Return>", self._on_return)
        self.widget.bind("<Escape>", lambda _e: owner.app.close_panel(owner))
        # 按键发生在 Entry 类绑定插入字符之前：先清掉占位文字，再让字符正常输入
        self.widget.bind("<KeyPress>", self._on_key)
        self.widget.bind("<Button-1>", self._on_click)
        self.var.trace_add("write", self._on_var_write)
        self.reset(placeholder)
        self.hide()

    # ---- 占位状态切换 ----
    def _set_var(self, text: str) -> None:
        self._syncing = True
        try:
            self.var.set(text)
        finally:
            self._syncing = False

    def _leave_placeholder(self) -> None:
        """退出占位状态但保留当前文字（改回正常文字颜色）。"""
        if not self.active:
            return
        self.active = False
        try:
            self.widget.configure(fg=self.owner.pal["text"])
        except Exception:
            pass

    def _clear_placeholder(self) -> None:
        """清掉占位文字并进入可输入状态。"""
        if not self.active:
            return
        self.active = False
        self._set_var("")
        try:
            self.widget.configure(fg=self.owner.pal["text"])
        except Exception:
            pass

    def append_text(self, text: str) -> None:
        """在末尾追加真实输入（用于焦点不在输入框时把键盘输入接回输入框）。"""
        if not text:
            return
        if self.active:
            self._clear_placeholder()
        self._set_var(self.var.get() + str(text))
        self._last_committed = None
        try:
            self.widget.configure(fg=self.owner.pal["text"])
            self.widget.icursor("end")
        except Exception:
            pass

    def backspace(self) -> None:
        """删除末尾一个字符；删空后回到占位提示。"""
        if self.active:
            return
        txt = self.var.get()
        if not txt:
            return
        txt = txt[:-1]
        if txt:
            self._set_var(txt)
            self._last_committed = None
            try:
                self.widget.icursor("end")
            except Exception:
                pass
        else:
            self.reset(self.placeholder)

    def _on_key(self, e=None) -> None:
        if not self.active:
            return
        ks = str(getattr(e, "keysym", "") or "")
        ch = str(getattr(e, "char", "") or "")
        state = int(getattr(e, "state", 0) or 0)
        ctrl = bool(state & 0x4)
        printable = bool(ch) and ch.isprintable() and not ctrl
        if printable or ks in ("BackSpace", "Delete") or (ctrl and ks.lower() in ("v", "x")):
            self._clear_placeholder()

    def _on_click(self, e=None) -> None:
        if self.active:
            self._clear_placeholder()

    def _on_var_write(self, *_args) -> None:
        # 兜底：粘贴 / 输入法上屏等不走普通 KeyPress 的输入一旦改写了内容，也算真实输入。
        # 此时占位文字可能还残留在内容里（例如直接 insert 在占位文字中间），
        # 用差异比对剔除占位文字，只保留用户真正输入的部分并退出占位状态。
        if self._syncing or not self.active:
            return
        new = self.var.get()
        if new == self.placeholder:
            return
        if self.placeholder:
            if self.placeholder in new:
                new = new.replace(self.placeholder, "", 1)
            elif new:
                sm = difflib.SequenceMatcher(None, self.placeholder, new)
                new = "".join(new[j1:j2] for tag, _i1, _i2, j1, j2 in sm.get_opcodes()
                              if tag in ("insert", "replace"))
        self.active = False
        self._syncing = True
        try:
            self.var.set(new)
        finally:
            self._syncing = False
        try:
            self.widget.configure(fg=self.owner.pal["text"])
            self.widget.icursor("end")
        except Exception:
            pass

    def _focus_in(self, _e=None) -> None:
        if self.active:
            self._clear_placeholder()
            try:
                self.widget.icursor(0)
            except Exception:
                pass
        else:
            try:
                self.widget.select_range(0, "end")
            except Exception:
                pass
        try:
            self.widget.configure(fg=self.owner.pal["text"])
        except Exception:
            pass

    def _focus_out(self, _e=None) -> None:
        if self._committing:
            return
        if not self.var.get().strip():
            self.reset(self.placeholder)
        if self.commit_on_blur and self.on_commit is not None:
            self._commit()

    def _on_return(self, _e=None):
        if self.on_submit is not None:
            self.on_submit()
        elif self.on_commit is not None:
            self._commit()
        return "break"

    def _commit(self) -> None:
        if self._committing or self.on_commit is None:
            return
        self._committing = True
        try:
            val = self.value()
            self._last_committed = val
            self.on_commit(val)
        finally:
            self._committing = False

    def flush(self) -> None:
        """在点击面板其它控件前提交尚未确认的输入（仅对失焦提交的输入框生效）。"""
        if (self.commit_on_blur and self.on_commit is not None and not self.active
                and self.value() != self._last_committed):
            self._commit()

    def reset(self, text: Optional[str] = None) -> None:
        if text is not None:
            self.placeholder = text
        self.active = True
        self._last_committed = None
        self._set_var(self.placeholder)
        try:
            self.widget.configure(fg=self.owner.pal.get("faint", "#777777"))
        except Exception:
            pass

    def set_text(self, text: str) -> None:
        self.active = False
        self._last_committed = text
        self._set_var(text)
        try:
            self.widget.configure(fg=self.owner.pal["text"])
            self.widget.icursor("end")
        except Exception:
            pass

    def value(self) -> str:
        return "" if self.active else self.var.get().strip()

    def style(self) -> None:
        p = self.owner.pal
        self.widget.configure(
            bg=p["field"], fg=p["faint"] if self.active else p["text"],
            insertbackground=p["accent"], selectbackground=p["accent"],
            selectforeground=p["on_accent"],
        )

    def place(self, x: float, y: float, w: float, h: float) -> None:
        o = self.owner
        o.canvas.coords(self.win, o.m + o.pi(x), o.m + o.pi(y))
        o.canvas.itemconfig(self.win, width=o.pi(w), height=o.pi(h), state="normal")
        o.canvas.tag_raise(self.win)

    def hide(self) -> None:
        try:
            self.owner.canvas.itemconfigure(self.win, state="hidden")
        except Exception:
            pass

    def destroy(self) -> None:
        try:
            self.widget.destroy()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 定时与闹钟面板
# ---------------------------------------------------------------------------
class TimerPanel(BasePanel):
    MODES = [("countdown", "倒计时"), ("alarm", "闹钟"), ("interval", "循环提醒")]
    REPEATS = [("once", "一次"), ("daily", "每天"), ("weekdays", "工作日"), ("weekly", "每周")]
    PRESETS = {
        "countdown": ["1", "3", "5", "10", "25", "45"],
        "alarm": ["07:00", "08:00", "12:00", "18:00", "22:00"],
        "interval": ["5", "15", "30", "45", "60"],
    }

    MAX_SECONDS = 10 * 365 * 86400.0   # 单条提醒最长约 10 年，避免极端输入造成时间溢出
    BASE_H = 664.0     # 模式/编辑态切换时的统一最小高度，避免面板上下跳动

    def __init__(self, app):
        super().__init__(app, 472.0, 640.0)
        self.store = app.timers
        self.mode = "countdown"
        self.repeat = "once"
        self.days = [0, 1, 2, 3, 4]
        self.scroll = 0.0
        self._scroll_max = 0.0
        # 「未完成」「已完成统计」两张卡片各自独立的滚轮滚动偏移（超出 3 行时启用）
        self._unfin_scroll = 0.0
        self._unfin_smax = 0.0
        self._done_scroll = 0.0
        self._done_smax = 0.0
        self._unfin_rect = None
        self._done_rect = None
        self._mouse_xy = None
        self._hint = ""
        self._hint_err = False
        # 正在调整的任务 id：顶部表单切换为“保存修改”，完成后回到新建模式
        self.editing: Optional[str] = None
        # 正在调整的倒计时是否支持双击胶囊在时钟上放大显示（每条独立开关）
        self.desk_show: bool = True
        self.value_field = _InlineEntry(self, self._mode_placeholder("countdown"), on_submit=self._submit)
        self.label_field = _InlineEntry(self, "名称（可留空）", on_submit=self._submit)
        # 兜底：窗口/画布意外拿到键盘焦点时，直接把键入的数字接回输入框，避免“打字没反应”
        self.bind("<KeyPress>", self._on_panel_key)
        self.render()

    @property
    def c(self) -> dict:
        return self.app.config.data

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.render()

    def on_wheel(self, delta: int) -> None:
        # 鼠标落在「未完成」或「已完成统计」卡片上时，优先滚动该卡片（仅当内容超过 3 行有可滚动空间）；
        # 卡片内按整行（40）滚动，其余区域维持原「进行中」列表的 24 步长
        xy = self._mouse_xy
        if xy is not None:
            for rect, smax_attr, scroll_attr in (
                (self._unfin_rect, "_unfin_smax", "_unfin_scroll"),
                (self._done_rect, "_done_smax", "_done_scroll"),
            ):
                if rect and rect[0] <= xy[0] <= rect[2] and rect[1] <= xy[1] <= rect[3] \
                        and getattr(self, smax_attr, 0.0) > 0.01:
                    cur = getattr(self, scroll_attr, 0.0)
                    step = 40.0 if delta > 0 else -40.0
                    setattr(self, scroll_attr, max(0.0, min(getattr(self, smax_attr), cur - step)))
                    self.render()
                    return
        self.scroll = max(0.0, min(self._scroll_max, self.scroll - (24.0 if delta > 0 else -24.0)))
        self.render()

    def on_drag_end(self) -> None:
        pass

    # ------------------------------------------------------------ 表单辅助
    @staticmethod
    def _mode_placeholder(mode: str) -> str:
        return {"alarm": "时间 HH:MM，如 07:30", "interval": "间隔分钟，如 15"}.get(mode, "分钟数，如 5 / 25")

    @staticmethod
    def _mode_hint(mode: str) -> str:
        return {
            "alarm": "到点弹出提醒窗；重复闹钟会在每次触发后自动安排下一次",
            "countdown": "支持小数分钟，例如 0.5；也可输入 90秒",
            "interval": "按固定间隔循环提醒：输入分钟数（不小于 1），如 15 或 每15分钟",
        }.get(mode, "")

    def _set_hint(self, text: str, error: bool = False) -> None:
        self._hint = text
        self._hint_err = bool(error)

    @staticmethod
    def _parse_duration(raw: str) -> Optional[float]:
        """把时长输入解析成秒数：支持小数分钟（0.5）、「分钟 / min」后缀与秒（90秒 / 1.5s）。无效返回 None。"""
        text = str(raw or "").translate(_FW_TRANS).strip().lower()
        if not text:
            return None
        for unit in ("分钟", "分", "mins", "min"):
            text = text.replace(unit, "")
        text = text.strip()
        if not text:
            return None
        try:
            if text.endswith(("秒", "s")):
                seconds = float(text[:-1].strip())
            else:
                seconds = float(text) * 60.0
        except ValueError:
            return None
        if not math.isfinite(seconds) or seconds <= 0:
            return None
        return seconds

    def _parse_form(self) -> tuple[Optional[dict], str]:
        """校验并解析顶部表单；成功返回 (字段, "")，失败返回 (None, 错误提示)。"""
        raw = self.value_field.value().strip()
        if self.mode == "alarm":
            norm = normalize_hhmm(raw)
            if norm is None:
                return None, "请输入有效时间，例如 07:30"
            return {"raw": norm}, ""
        if self.mode == "interval":
            # 循环提醒也接受「每 15 分钟 / 每隔 15 分钟」这类写法
            raw = raw.translate(_FW_TRANS).strip()
            for pre in ("每隔", "每"):
                if raw.startswith(pre):
                    raw = raw[len(pre):].strip()
                    break
        if not raw:
            return None, ("请输入分钟数，例如 5" if self.mode == "countdown" else "请输入间隔分钟数，例如 15")
        seconds = self._parse_duration(raw)
        if seconds is None:
            return None, "请输入大于 0 的分钟数（支持 0.5 或 90秒）"
        if seconds > self.MAX_SECONDS:
            return None, "时间太长啦，最多支持约 10 年"
        if self.mode == "interval":
            if seconds < 60.0:
                return None, "循环间隔至少 1 分钟"
            minutes = max(1, int(seconds / 60.0 + 0.5))
            return {"raw": str(minutes), "seconds": minutes * 60}, ""
        sec = max(1, int(round(seconds)))
        return {"raw": f"{sec}秒", "seconds": sec}, ""

    def _submit(self) -> None:
        if self.editing:
            self._save_edit()
        else:
            self._add()

    def _on_panel_key(self, e=None):
        """焦点不在输入框（在窗口/画布上）时，把键盘输入接回顶部表单。

        这样无论刚点了「循环提醒 / 闹钟」标签、预设、调整按钮，还是面板从后台恢复后
        系统焦点没有落进 Entry，用户直接敲数字 / 回车都能正常录入和提交。
        """
        if e is None:
            return None
        try:
            fw = self.focus_get()
        except Exception:
            fw = None
        if isinstance(fw, tk.Entry):
            return None
        ks = str(getattr(e, "keysym", "") or "")
        ch = str(getattr(e, "char", "") or "")
        if not ch and len(ks) == 1:
            ch = ks
        if ks.startswith("KP_") and len(ks) == 4 and ks[3].isdigit():
            ch = ks[3]
        state = int(getattr(e, "state", 0) or 0)
        ctrl = bool(state & 0x4)
        alt = bool(state & 0x20000)
        if ks in ("Return", "KP_Enter"):
            self._submit()
            return "break"
        if ks == "BackSpace":
            self._focus_value()
            self.value_field.backspace()
            return "break"
        if ctrl and ks.lower() == "v":
            self._focus_value()
            try:
                self.value_field.append_text(self.clipboard_get())
            except Exception:
                pass
            return "break"
        if ctrl or alt or ks in ("Escape", "Tab", "Shift_L", "Shift_R", "Control_L", "Control_R",
                                 "Alt_L", "Alt_R", "Caps_Lock", "Left", "Right", "Up", "Down",
                                 "Home", "End", "Prior", "Next", "Delete", "Insert"):
            return None
        if ch and ch.isprintable():
            self._focus_value()
            self.value_field.append_text(ch)
            return "break"
        return None

    def _focus_value(self) -> None:
        w = self.value_field.widget
        try:
            if self.winfo_exists() and self.winfo_ismapped():
                w.focus_force()
            else:
                w.focus_set()
        except Exception:
            try:
                w.focus_set()
            except Exception:
                pass

    def _select_all_value(self) -> None:
        """把焦点强制放到数值输入框并全选原值，直接键入即可替换。"""
        if not self.winfo_exists():
            return
        try:
            if self.winfo_ismapped():
                self.value_field.widget.focus_force()
            self.value_field.widget.select_range(0, "end")
            self.value_field.widget.icursor("end")
        except Exception:
            pass

    def _reset_form(self) -> None:
        """清空表单回到未输入状态（名称恢复占位提示）。"""
        self.value_field.reset(self._mode_placeholder(self.mode))
        self.label_field.reset(self.label_field.placeholder)

    def _drop_stale_edit(self) -> None:
        """正在调整的任务被删除 / 清除后，表单自动回到新建模式，避免“保存修改”指向不存在的任务。"""
        if self.editing and self.store.get(self.editing) is None:
            self.editing = None
            self._reset_form()
            self._set_hint("正在调整的任务已不存在，已回到新建提醒")

    # ------------------------------------------------------------ 事件
    def on_click(self, region: dict) -> None:
        key = str(region.get("key") or "")
        arg = region.get("arg")
        if key == "close":
            self.app.close_panel(self)
            return
        if key.startswith("mode:"):
            new_mode = str(arg)
            was_editing = bool(self.editing)
            if was_editing:
                # 切换模式即放弃当前调整，回到新建
                self.editing = None
                self.label_field.reset(self.label_field.placeholder)
            self.mode = new_mode
            self.value_field.reset(self._mode_placeholder(new_mode))
            self._set_hint("已取消调整，回到新建提醒" if was_editing else "")
            self.render()
            self._focus_value()
            return
        if key.startswith("preset:"):
            self.value_field.set_text(str(arg))
            if self._hint_err:
                self._set_hint("")
            self.render()
            self._focus_value()
            return
        if key.startswith("repeat:"):
            self.repeat = str(arg)
            if self._hint_err:
                self._set_hint("")
            self.render()
            self._focus_value()
            return
        if key.startswith("day:"):
            d = int(arg)
            self.days = [x for x in self.days if x != d] if d in self.days else self.days + [d]
            self.render()
            self._focus_value()
            return
        if key == "toggle:desk_show":
            self.desk_show = not self.desk_show
            self.render()
            return
        if key == "add":
            self._submit()
            return
        if key == "cancel_edit":
            self.cancel_edit()
            return
        if key.startswith("edit:") or key.startswith("reedit:"):
            self.begin_edit(str(arg))
            return
        if key.startswith("reuse:"):
            tid = str(arg)
            item = self.store.get(tid)
            if item and item.get("task_id"):
                self.app.detach_task_alarm(item["task_id"], tid)
            self.store.reuse(tid)
            self.app.on_timers_changed()
            self.render()
            return
        if key == "clear_done":
            doomed = [i for i in self.store.items if i.get("state") == "done"]
            self.store.clear_done()
            for i in doomed:
                if i.get("task_id"):
                    self.app.detach_task_alarm(i["task_id"], i.get("id"))
            self.app.on_timers_changed()
            self.render()
            return
        if key == "clear_unfinished":
            for item in list(self.store.unfinished_items()):
                if item.get("task_id"):
                    self.app.detach_task_alarm(item["task_id"], item.get("id"))
                self.store.delete(item["id"])
            self.app.on_timers_changed()
            self.render()
            return
        if key.startswith("dismiss:"):
            # 「提醒中」的行：关闭这次提醒，避免任务永远卡在待确认状态
            self.store.dismiss(str(arg))
            self.app.on_timers_changed()
            self.render()
            return
        if key.startswith("pause:"):
            item = self.store.get(str(arg))
            if item:
                if item.get("state") == "paused":
                    self.store.resume(str(arg))
                else:
                    self.store.pause(str(arg))
                self.app.on_timers_changed()
            self.render()
            return
        if key.startswith("sound:"):
            self.store.toggle_sound(str(arg))
            self.render()
            return
        if key.startswith("snooze:"):
            self.store.snooze(str(arg), 300)
            self.app.on_timers_changed()
            self.render()
            return
        if key.startswith("delete:"):
            tid = str(arg)
            item = self.store.get(tid)
            if item and item.get("task_id"):
                self.app.detach_task_alarm(item["task_id"], tid)
            self.store.delete(tid)
            if self.editing == tid:
                self.editing = None
                self._reset_form()
                self._set_hint("正在调整的任务已删除，已回到新建提醒")
                focus_back = True
            else:
                focus_back = False
            self.app.on_timers_changed()
            self.render()
            if focus_back:
                self._focus_value()

    def _add(self) -> None:
        parsed, err = self._parse_form()
        if parsed is None:
            self._set_hint(err, error=True)
            self.render()
            self._focus_value()
            return
        label = self.label_field.value() or {"countdown": "倒计时", "alarm": "闹钟", "interval": "循环提醒"}[self.mode]
        try:
            if self.mode == "alarm":
                item = self.store.add_alarm(parsed["raw"], label, self.repeat,
                                            self.days if self.repeat == "weekly" else None)
            elif self.mode == "countdown":
                item = self.store.add_countdown(int(parsed["seconds"]), label)
            else:
                item = self.store.add_interval(max(1, int(round(parsed["seconds"] / 60.0))), label)
        except (OverflowError, OSError, ValueError):
            item = None
        if not item:
            self._set_hint("添加失败，请检查输入后重试", error=True)
            self.render()
            self._focus_value()
            return
        self._set_hint("已添加，到点会在屏幕中央提醒")
        self._reset_form()
        self.app.on_timers_changed()
        self.render()
        self._focus_value()   # 连续添加：焦点留在输入框，可直接输入下一条

    # ------------------------------------------------------------ 调整已有任务
    @staticmethod
    def _item_value(item: dict) -> str:
        if item.get("kind") == "alarm":
            return str(item.get("time") or "08:00")
        sec = int(item.get("seconds") or 60)
        return f"{sec / 60:g}" if sec % 60 == 0 else f"{sec}秒"

    def begin_edit(self, tid: str) -> None:
        """把某条任务载入顶部表单进行设置调整；保存后按新设置重新计时。"""
        item = self.store.get(tid)
        if item is None:
            self._set_hint("这条任务已不存在", error=True)
            self.render()
            return
        self.editing = tid
        self._edit_prev_state = str(item.get("state") or "running")
        self.mode = str(item.get("kind") or "countdown")
        if self.mode not in ("countdown", "alarm", "interval"):
            self.mode = "countdown"
        self.repeat = str(item.get("repeat") or "once")
        self.days = list(item.get("days") or [])
        self.desk_show = bool(item.get("desk_show", True))
        self.value_field.set_text(self._item_value(item))
        self.label_field.set_text(str(item.get("label") or ""))
        state = self._edit_prev_state
        self._set_hint("未完成的任务已载入：保存修改后重新变为进行中" if state == "unfinished"
                       else "调整设置不会改变任务当前状态（暂停项在继续后按新时间计时）")
        self.render()
        # 输入框强制聚焦并全选原值，直接打字即可替换（不必先点输入框）
        self.after_idle(self._select_all_value)
        self.after(40, self._select_all_value)

    def cancel_edit(self) -> None:
        self.editing = None
        self._set_hint("已取消调整")
        self._reset_form()
        self.render()
        self._focus_value()

    def _save_edit(self) -> None:
        tid = self.editing
        if not tid:
            return
        parsed, err = self._parse_form()
        if parsed is None:
            self._set_hint(err, error=True)
            self.render()
            self._focus_value()
            return
        comment = self.label_field.value()
        repeat = self.repeat if self.mode == "alarm" else None
        days = self.days if self.mode == "alarm" and self.repeat == "weekly" else None
        try:
            item = self.store.edit(tid, parsed["raw"], repeat=repeat, days=days, label=comment or None,
                                   desk_show=self.desk_show if self.mode == "countdown" else None)
        except (OverflowError, OSError, ValueError):
            item = None
        if item is None:
            if self.store.get(tid) is None:
                self._drop_stale_edit()
                self._set_hint("这条任务已不存在，请重新选择", error=True)
            else:
                self._set_hint("保存失败，请检查输入后重试", error=True)
            self.render()
            self._focus_value()
            return
        was_unfinished = getattr(self, "_edit_prev_state", "") == "unfinished"
        self.editing = None
        self._set_hint("设置已更新，任务重新进入进行中" if was_unfinished else "设置已更新，任务状态保持不变")
        self._reset_form()
        self.app.on_timers_changed()
        self.render()
        self._focus_value()

    # ------------------------------------------------------------ 绘制
    def _seg(self, content, x: float, y: float, w: float, h: float, options, current, prefix: str) -> None:
        p = self.pal
        self.rr(content, x, y, w, h, 10, fill=p["surface2"], alpha=0.95, outline=p["line"], outline_a=0.85,
                outline_w=1.0)
        sw = w / len(options)
        for i, (val, label) in enumerate(options):
            sx = x + i * sw
            sel = val == current
            hov = (self._hover_key or ("", "")) == ("click", f"{prefix}:{i}")
            if sel:
                self.rr(content, sx + 3, y + 3, sw - 6, h - 6, 8, fill=p["accent"], alpha=0.18,
                        outline=p["accent"], outline_a=0.45, outline_w=1.0)
            elif hov:
                self.rr(content, sx + 3, y + 3, sw - 6, h - 6, 8, fill=p["hover"], alpha=0.9)
            self.text(content, label, "cnb" if sel else "cn", 12.2, sx + sw / 2, y + h / 2 + 0.5,
                      p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
            self.region(sx, y, sw, h, "click", f"{prefix}:{i}", val)

    def _row_btn(self, img, x: float, y: float, w: float, h: float, label: str, key: str, arg: Any,
                 danger: bool = False, register: bool = True) -> None:
        """列表行内的小按钮：统一 8 圆角、26 高与悬停样式。

        画在滚动列表位图（list_img）上时坐标是“列表内相对坐标”，必须传 register=False；
        对应的点击热区由渲染时按列表实际位置统一注册（并裁剪到可视带）。
        """
        p = self.pal
        hov = (self._hover_key or ("", "")) == ("click", key)
        self.rr(img, x, y, w, h, 8.0, fill=p["hover"] if hov else p["surface2"], alpha=0.95,
                outline=p["accent"] if (hov and not danger) else p["line"],
                outline_a=0.65 if (hov and not danger) else 0.8, outline_w=1.0)
        col = p["danger"] if (danger and hov) else (p["accent"] if hov else p["muted"])
        self.text(img, label, "cnb", 10.8, x + w / 2.0, y + h / 2.0 + 0.5, col, 0.95, halign="center")
        if register:
            self.region(x, y, w, h, "click", key, arg)

    def _form_layout(self, card_y: float, editing: bool) -> dict:
        """顶部「新建 / 调整」卡片的几何：卡片高度随模式、重复方式与编辑态变化。"""
        ix = self.PANEL_PAD + 16.0
        iw = 472.0 - 2.0 * ix
        body = card_y + 30.0
        row1 = body
        if editing:
            val_box = (ix, row1, iw - 72.0 - 112.0 - 16.0, 36.0)
            cancel_btn = (ix + val_box[2] + 8.0, row1, 72.0, 36.0)
            main_btn = (ix + iw - 112.0, row1, 112.0, 36.0)
        else:
            val_box = (ix, row1, iw - 112.0 - 8.0, 36.0)
            cancel_btn = None
            main_btn = (ix + iw - 112.0, row1, 112.0, 36.0)
        cur = row1 + 36.0 + 8.0
        presets_y = cur
        cur += 28.0
        repeat_y = days_y = desk_y = None
        if self.mode == "alarm":
            cur += 8.0
            repeat_y = cur
            cur += 28.0
            if self.repeat == "weekly":
                cur += 6.0
                days_y = cur
                cur += 28.0
        elif self.mode == "countdown" and editing:
            # 倒计时调整态：加入“桌面倒计时显示”独立开关
            cur += 6.0
            desk_y = cur
            cur += 28.0
        name_y = cur + 8.0
        hint_y = name_y + 36.0 + 8.0 + 7.0
        bottom = hint_y + 7.0 + 10.0
        return {
            "y": card_y, "h": bottom - card_y, "body": body,
            "val_box": val_box, "main_btn": main_btn, "cancel_btn": cancel_btn,
            "presets_y": presets_y, "repeat_y": repeat_y, "days_y": days_y, "desk_y": desk_y,
            "name_box": (ix, name_y, iw, 36.0), "hint_y": hint_y, "bottom": bottom,
        }

    def render(self) -> None:
        if not self.winfo_exists():
            return
        self._drop_stale_edit()
        p = palette_for(self.c["theme"], self.c.get("accent_color"))
        self.pal = p
        self.regions = []
        PAD = self.PANEL_PAD
        Wl = 472.0
        ix = PAD + 16.0
        ir = Wl - ix
        iw = ir - ix
        hk = self._hover_key or ("", "")
        active = self.store.active()
        done_items = self.store.done_items()
        unfin_items = self.store.unfinished_items()
        done_n = len(done_items)
        unfin_n = len(unfin_items)
        editing = bool(self.editing)
        cur_item = self.store.get(self.editing) if editing else None

        # ---- 卡片 A：新建 / 调整设置（几何先行，决定整窗高度） ----
        yA = 110.0
        form = self._form_layout(yA, editing)
        hA = form["h"]
        yB = yA + hA + 10.0
        list_top = yB + 30.0
        row_h = 58.0
        active_content_h = len(active) * row_h
        active_nat = max(64.0, active_content_h)
        u_rows = min(unfin_n, 3)
        unfin_card_h = 0.0 if not unfin_n else 30.0 + u_rows * 40.0 + 8.0
        d_rows = min(done_n, 3)
        done_card_h = 30.0 + (40.0 if not done_n else d_rows * 40.0) + 8.0
        self._unfin_rect = None
        self._done_rect = None
        # 高度：内容驱动，上限工作区 84%；超出只滚动进行中列表
        after_b = 10.0 + (unfin_card_h + 10.0 if unfin_n else 0.0) + done_card_h + 54.0
        max_h = max(560.0, 0.84 * (self.app.work_h / max(0.5, self.ui)))
        if active:
            avail = max_h - (list_top + 8.0 + after_b)
            visible_h = min(active_nat, max(116.0, avail))
            if visible_h < active_nat:
                # 滚动时只露出整行，避免卡片底部出现半截任务
                visible_h = max(row_h, math.floor(visible_h / row_h) * row_h)
        else:
            visible_h = active_nat
        self._scroll_max = max(0.0, active_content_h - visible_h)
        self.scroll = max(0.0, min(self._scroll_max, self.scroll))
        # 统一最小高度：切换模式 / 重复方式时表单高度不同，底部不再上下跳动；
        # 差额补给「进行中」列表区（空列表时提示文字垂直居中）。
        cardB_bottom = list_top + visible_h + 8.0
        yC = cardB_bottom + 10.0
        yD = (yC + unfin_card_h + 10.0) if unfin_n else (cardB_bottom + 10.0)
        bottom = yD + done_card_h
        Hl = bottom + 54.0
        if Hl < self.BASE_H:
            visible_h += self.BASE_H - Hl
            self._scroll_max = max(0.0, active_content_h - visible_h)
            self.scroll = max(0.0, min(self._scroll_max, self.scroll))
            cardB_bottom = list_top + visible_h + 8.0
            yC = cardB_bottom + 10.0
            yD = (yC + unfin_card_h + 10.0) if unfin_n else (cardB_bottom + 10.0)
            bottom = yD + done_card_h
            Hl = bottom + 54.0
        self.lw, self.lh = Wl, Hl
        self.W, self.H = self.pi(Wl), self.pi(Hl)
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))

        # ---- 顶栏 & 模式分段（与内容卡片同宽对齐） ----
        cnt = f"{len(active)} 进行 · {unfin_n} 未完成 · {done_n} 已完成"
        self._panel_header(content, "定时与闹钟", pill=cnt)
        self._seg(content, PAD, 64.0, Wl - 2.0 * PAD, 36.0, self.MODES, self.mode, "mode")

        # ---- 卡片 A：新建提醒 / 调整设置 ----
        self._card(content, PAD, yA, Wl - 2.0 * PAD, hA)
        self._section(content, ix, yA + 15.5, "调整设置" if editing else "新建提醒")
        if editing and cur_item is not None:
            lab = "正在调整：" + str(cur_item.get("label") or "提醒")
            f_lab = font("cn", max(6, self.pi(10.5)))
            lab = _ellipsize(f_lab, lab, self.px(iw - 150.0))
            self.text(content, lab, "cn", 10.5, ir, yA + 16.0, p["muted"], 0.9, halign="right")
        vb = form["val_box"]
        mb = form["main_btn"]
        cb = form["cancel_btn"]
        self.rr(content, vb[0], vb[1], vb[2], vb[3], 9, fill=p["field"], alpha=1.0,
                outline=p["line"], outline_a=0.9, outline_w=1.0)
        self._btn(content, mb[0], mb[1], mb[2], mb[3], "保存修改" if editing else "添加提醒", "add",
                  kind="primary", r=9.0, fs=12.0)
        if cb is not None:
            self._btn(content, cb[0], cb[1], cb[2], cb[3], "取消", "cancel_edit", r=9.0, fs=11.5)
        # 快捷块：等宽铺满卡片内宽
        presets = self.PRESETS[self.mode]
        n = len(presets)
        pw = (iw - (n - 1) * 6.0) / n
        for i, val in enumerate(presets):
            self._chip_btn(content, ix + i * (pw + 6.0), form["presets_y"], val, f"preset:{i}", val,
                           h=28.0, fs=11.0, w=pw)
        # 重复方式（闹钟）：4 等分铺满
        if form["repeat_y"] is not None:
            rw = (iw - 3.0 * 6.0) / 4.0
            ry_ = form["repeat_y"]
            for i, (val, label) in enumerate(self.REPEATS):
                rx = ix + i * (rw + 6.0)
                sel = self.repeat == val
                hov = hk == ("click", f"repeat:{i}")
                self.rr(content, rx, ry_, rw, 28.0, 8.0,
                        fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                        alpha=0.16 if sel else 0.92, outline=p["accent"] if sel else p["line"],
                        outline_a=0.9 if sel else 0.75, outline_w=1.4 if sel else 1.0)
                self.text(content, label, "cnb" if sel else "cn", 11.2, rx + rw / 2.0, ry_ + 14.5,
                          p["accent"] if sel else (p["text"] if hov else p["muted"]), 0.96, halign="center")
                self.region(rx, ry_, rw, 28.0, "click", f"repeat:{i}", val)
        # 星期（每周）：7 等分铺满
        if form["days_y"] is not None:
            dw = (iw - 6.0 * 4.0) / 7.0
            dy_ = form["days_y"]
            for d in range(7):
                dx = ix + d * (dw + 4.0)
                sel = d in self.days
                hov = hk == ("click", f"day:{d}")
                self.rr(content, dx, dy_, dw, 28.0, 8.0,
                        fill=p["accent"] if sel else (p["hover"] if hov else p["surface2"]),
                        alpha=0.88 if sel else 0.92, outline=p["accent"] if sel else p["line"],
                        outline_a=0.85 if sel else 0.75, outline_w=1.0)
                self.text(content, "周" + WEEK_CN[d], "cnb" if sel else "cn", 10.6, dx + dw / 2.0,
                          dy_ + 14.5, p["on_accent"] if sel else (p["text"] if hov else p["muted"]), 0.96,
                          halign="center")
                self.region(dx, dy_, dw, 28.0, "click", f"day:{d}", d)
        # 桌面倒计时显示开关（仅倒计时调整态）：每条倒计时独立决定是否可双击进入放大显示
        if form["desk_y"] is not None:
            dy_ = form["desk_y"]
            cy = dy_ + 14.0
            self.text(content, "桌面倒计时显示", "cn", 12.1, ix, cy + 0.5, p["text"], 0.95)
            self.text(content, "双击时钟上的该胶囊放大显示倒计时", "cn", 9.9, ix + 112.0, cy + 0.8,
                      p["muted"], 0.82)
            self._toggle(content, ir - 34.0, cy, self.desk_show, "toggle:desk_show", "desk_show")
            self.region(ix - 6.0, dy_, iw + 12.0, 28.0, "click", "toggle:desk_show", "desk_show")
        # 名称输入框：与上方整行同宽
        nb = form["name_box"]
        self.rr(content, nb[0], nb[1], nb[2], nb[3], 9, fill=p["field"], alpha=1.0,
                outline=p["line"], outline_a=0.9, outline_w=1.0)
        # 提示行：无自定义提示时显示当前模式的输入说明
        if self._hint:
            hint_txt = self._hint
            hcol = p["danger"] if self._hint_err else p["accent"]
        else:
            hint_txt = self._mode_hint(self.mode)
            hcol = p["faint"]
        f_hint = font("cn", max(6, self.pi(10.2)))
        self.text(content, _ellipsize(f_hint, hint_txt, self.px(iw)), "cn", 10.2, ix, form["hint_y"],
                  hcol, 0.9)

        # ---- 卡片 B：进行中 / 待确认 ----
        self._card(content, PAD, yB, Wl - 2.0 * PAD, cardB_bottom - yB)
        self._section(content, ix, yB + 15.5, f"进行中 / 待确认 ({len(active)})")
        if not active:
            self.text(content, "暂无进行中的定时任务，在上方添加一条吧", "cn", 11.8, Wl / 2.0,
                      list_top + 32.0, p["muted"], 0.85, halign="center")
        else:
            list_img = Image.new("RGBA", (self.W, max(1, self.pi(visible_h))), (0, 0, 0, 0))
            btn_specs = [("调整", "edit", 46.0), (None, "pause", 46.0), (None, "sound", 30.0),
                         ("延后", "snooze", 46.0), ("×", "delete", 28.0)]
            bx_start = ir - sum(w for _, _, w in btn_specs) - 6.0 * (len(btn_specs) - 1)
            y = -self.scroll
            for item in active:
                top = y
                if top + row_h > 0 and top < visible_h:
                    paused = item.get("state") == "paused"
                    ringing = item.get("state") == "ringing"
                    col = p["faint"] if paused else p["text"]
                    label = item.get("label") or "提醒"
                    f = font("cnb", self.pi(13))
                    self.text(list_img, _ellipsize(f, label, self.px(iw - 128.0)), "cnb", 13, ix, top + 16.5,
                              col, 0.95)
                    kd = item.get("kind")
                    if kd == "interval":
                        kind = "循环提醒"
                    elif kd == "alarm":
                        kind = "闹钟"
                        rep = REPEATS.get(item.get("repeat"), "")
                        if item.get("repeat") not in (None, "once", "interval") and rep:
                            kind += f" · {rep}"
                    elif kd == "countdown":
                        kind = "倒计时"
                    else:
                        kind = "提醒"
                    if ringing:
                        kind += " · 等待确认"
                    desc_max = bx_start - 10.0 - ix
                    self.text(list_img, _ellipsize(font("cn", self.pi(10.2)), kind, self.px(desc_max)), "cn",
                              10.2, ix, top + 41.0, p["accent"] if ringing else p["muted"], 0.86)
                    if item.get("kind") == "alarm" and item.get("target"):
                        try:
                            target = datetime.fromisoformat(str(item["target"]))
                            days = (target.date() - datetime.now().date()).days
                            prefix = "今天 " if days <= 0 else ("明天 " if days == 1 else f"{days}天后 ")
                            left = prefix + target.strftime("%H:%M")
                        except Exception:
                            left = format_left(self.store.remaining(item))
                    else:
                        left = format_left(self.store.remaining(item))
                    if paused:
                        left = "已暂停 " + left
                    if ringing:
                        left = "提醒中"
                    # 倒计时行保持等宽数字风格；只有中文（如超过 24 小时的「天」）换中文字体，
                    # 避免拉丁字体把中文画成豆腐块
                    left_key = "cn" if item.get("kind") == "alarm" else "monob"
                    lf = font(left_key, self.pi(12.5))
                    left_text = _ellipsize(lf, left, self.px(iw * 0.44))
                    if left_key == "monob":
                        self.text_mixed(list_img, left_text, "monob", 12.5, ir, top + 16.5,
                                        p["muted"] if paused else p["accent"], 0.95, halign="right")
                    else:
                        self.text(list_img, left_text, left_key, 12.5, ir, top + 16.5,
                                  p["muted"] if paused else p["accent"], 0.95, halign="right")
                    tid = item["id"]
                    bx = bx_start
                    for label_b, suffix, bw in btn_specs:
                        btn_key = f"{suffix}:{tid}"
                        if label_b is None:
                            if suffix == "pause":
                                if ringing:
                                    # 「提醒中」没有可暂停的状态：改成「关闭」，避免死按钮
                                    label_b = "关闭"
                                    btn_key = f"dismiss:{tid}"
                                else:
                                    label_b = "继续" if paused else "暂停"
                            elif suffix == "sound":
                                label_b = "铃" if item.get("sound") else "静"
                        self._row_btn(list_img, bx, top + 28.0, bw, 26.0, label_b, btn_key, tid,
                                      danger=(suffix == "delete"), register=False)
                        bx += bw + 6.0
                    _line(list_img, self.px(ix), self.px(top + row_h - 1.0), self.px(ir),
                          self.px(top + row_h - 1.0), p["line"], 0.5, max(1, self.px(1)))
                y += row_h
            composite_at(content, list_img, 0, self.pi(list_top))
            # 行内按钮热区（随滚动裁剪到可视带）
            band0, band1 = list_top, list_top + visible_h
            y = -self.scroll
            for item in active:
                top = y
                tid = item["id"]
                if top + row_h > 0 and top < visible_h:
                    ringing = item.get("state") == "ringing"
                    bx = bx_start
                    for _, suffix, bw in btn_specs:
                        by0 = max(band0, list_top + top + 28.0)
                        by1 = min(band1, list_top + top + 54.0)
                        if by1 - by0 >= 10:
                            btn_key = f"dismiss:{tid}" if (suffix == "pause" and ringing) else f"{suffix}:{tid}"
                            self.region(bx, by0, bw, by1 - by0, "click", btn_key, tid)
                        bx += bw + 6.0
                y += row_h
            if self._scroll_max > 0.01:
                track_top = list_top + 6.0
                track_h = visible_h - 12.0
                thumb_h = max(22.0, track_h * visible_h / active_content_h)
                ty_ = track_top + (track_h - thumb_h) * (self.scroll / self._scroll_max)
                self.rr(content, ir + 8.0, track_top, 3.0, track_h, 1.5, fill=p["line"], alpha=0.55)
                self.rr(content, ir + 8.0, ty_, 3.0, thumb_h, 1.5, fill=p["accent"], alpha=0.65)

        # ---- 卡片 C：未完成 · 等待重新设置（空则整张隐藏）；超出 3 行可滚轮滚动 ----
        self._unfin_smax = 0.0
        self._done_smax = 0.0
        if unfin_n:
            self._card(content, PAD, yC, Wl - 2.0 * PAD, unfin_card_h)
            self._section(content, ix, yC + 15.5, f"未完成 · 等待重新设置 ({unfin_n})")
            self._chip_btn(content, ir - 58.0, yC + 3.0, "清除", "clear_unfinished", h=24.0, fs=10.8, w=58.0)
            bodyC = yC + 30.0
            self._unfin_rect = (self.m + self.pi(PAD), self.m + self.pi(yC),
                                self.m + self.pi(Wl - PAD), self.m + self.pi(yC + unfin_card_h))
            u_content = unfin_n * 40.0
            u_vis = u_rows * 40.0
            self._unfin_smax = max(0.0, u_content - u_vis)
            self._unfin_scroll = max(0.0, min(self._unfin_smax, self._unfin_scroll))
            u_img = Image.new("RGBA", (self.W, max(1, self.pi(u_vis))), (0, 0, 0, 0))
            y = -self._unfin_scroll
            for item in unfin_items:
                if y + 40.0 > 0 and y < u_vis:
                    tid = item["id"]
                    if y > 0:
                        _line(u_img, self.px(ix), self.px(y - 0.5), self.px(ir), self.px(y - 0.5),
                              p["line"], 0.45, max(1, self.px(1)))
                    cy = y + 20.5
                    self.text(u_img, _ellipsize(font("cnb", self.pi(11.5)), item.get("label") or "提醒",
                                                self.px(112.0)), "cnb", 11.5, ix, cy, p["faint"], 0.9)
                    closed = str(item.get("closed_at") or "")[11:16]
                    self.text(u_img, _ellipsize(font("cn", self.pi(10.0)), f"关闭于 {closed} · 不再提醒",
                                                self.px(134.0)), "cn", 10.0, ix + 120.0, cy, p["faint"], 0.8)
                    self._row_btn(u_img, ir - 130.0, y + 7.0, 78.0, 26.0, "重新设置", f"reedit:{tid}", tid,
                                  register=False)
                    self._row_btn(u_img, ir - 46.0, y + 7.0, 46.0, 26.0, "删除", f"delete:{tid}", tid,
                                  danger=True, register=False)
                    # 按钮热区随滚动偏移裁剪到可视带
                    bx0 = ir - 130.0
                    for label_x, bw, key, danger in ((bx0, 78.0, f"reedit:{tid}", False),
                                                     (ir - 46.0, 46.0, f"delete:{tid}", True)):
                        by0 = max(0.0, y + 7.0)
                        by1 = min(u_vis, y + 33.0)
                        if by1 - by0 >= 10:
                            cx0 = self.m + self.pi(label_x)
                            cy0 = self.m + self.pi(bodyC + by0)
                            cx1 = self.m + self.pi(label_x + bw)
                            cy1 = self.m + self.pi(bodyC + by1)
                            self.regions.append({
                                "x0": cx0, "y0": cy0, "x1": cx1, "y1": cy1,
                                "kind": "click", "key": key, "arg": tid,
                            })
                y += 40.0
            composite_at(content, u_img, 0, self.pi(bodyC))
            if self._unfin_smax > 0.01:
                track_y0 = bodyC + 6.0
                track_h = u_vis - 12.0
                thumb_h = max(18.0, track_h * u_vis / u_content)
                thumb_y = track_y0 + (track_h - thumb_h) * (self._unfin_scroll / self._unfin_smax)
                self.rr(content, ir + 6.0, track_y0, 3.0, track_h, 1.5, fill=p["line"], alpha=0.5)
                self.rr(content, ir + 6.0, thumb_y, 3.0, thumb_h, 1.5, fill=p["accent"], alpha=0.65)

        # ---- 卡片 D：已完成统计；超出 3 行可滚轮滚动 ----
        self._card(content, PAD, yD, Wl - 2.0 * PAD, done_card_h)
        self._section(content, ix, yD + 15.5, f"已完成统计 ({done_n})")
        if done_n:
            self._chip_btn(content, ir - 58.0, yD + 3.0, "清除", "clear_done", h=24.0, fs=10.8, w=58.0)
        bodyD = yD + 30.0
        if done_n == 0:
            self.text(content, "点击提醒窗「完成」后，任务会记录在这里", "cn", 10.5, ix, bodyD + 20.5,
                      p["faint"], 0.85)
        else:
            self._done_rect = (self.m + self.pi(PAD), self.m + self.pi(yD),
                               self.m + self.pi(Wl - PAD), self.m + self.pi(yD + done_card_h))
            d_content = done_n * 40.0
            d_vis = d_rows * 40.0
            self._done_smax = max(0.0, d_content - d_vis)
            self._done_scroll = max(0.0, min(self._done_smax, self._done_scroll))
            d_img = Image.new("RGBA", (self.W, max(1, self.pi(d_vis))), (0, 0, 0, 0))
            y = -self._done_scroll
            for item in done_items:
                if y + 40.0 > 0 and y < d_vis:
                    tid = item["id"]
                    if y > 0:
                        _line(d_img, self.px(ix), self.px(y - 0.5), self.px(ir), self.px(y - 0.5),
                              p["line"], 0.45, max(1, self.px(1)))
                    cy = y + 20.5
                    kind = {"countdown": "倒计时", "alarm": "闹钟", "interval": "循环"}.get(
                        item.get("kind"), "提醒")
                    repeats = int(item.get("done_count") or 0)
                    self.text(d_img, _ellipsize(font("cnb", self.pi(11.5)), item.get("label") or "提醒",
                                                self.px(112.0)), "cnb", 11.5, ix, cy,
                              p["text"] if item.get("state") == "done" else p["muted"], 0.92)
                    when = str(item.get("completed_at") or "")[11:16]
                    stat = f"{kind} · {repeats} 次" + (f" · {when}" if when else "")
                    self.text(d_img, _ellipsize(font("cn", self.pi(10.0)), stat, self.px(134.0)), "cn", 10.0,
                              ix + 120.0, cy, p["faint"], 0.85)
                    self._row_btn(d_img, ir - 130.0, y + 7.0, 78.0, 26.0, "再来一次", f"reuse:{tid}", tid,
                                  register=False)
                    self._row_btn(d_img, ir - 46.0, y + 7.0, 46.0, 26.0, "删除", f"delete:{tid}", tid,
                                  danger=True, register=False)
                    bx0 = ir - 130.0
                    for label_x, bw, key in ((bx0, 78.0, f"reuse:{tid}"), (ir - 46.0, 46.0, f"delete:{tid}")):
                        by0 = max(0.0, y + 7.0)
                        by1 = min(d_vis, y + 33.0)
                        if by1 - by0 >= 10:
                            cx0 = self.m + self.pi(label_x)
                            cy0 = self.m + self.pi(bodyD + by0)
                            cx1 = self.m + self.pi(label_x + bw)
                            cy1 = self.m + self.pi(bodyD + by1)
                            self.regions.append({
                                "x0": cx0, "y0": cy0, "x1": cx1, "y1": cy1,
                                "kind": "click", "key": key, "arg": tid,
                            })
                y += 40.0
            composite_at(content, d_img, 0, self.pi(bodyD))
            if self._done_smax > 0.01:
                track_y0 = bodyD + 6.0
                track_h = d_vis - 12.0
                thumb_h = max(18.0, track_h * d_vis / d_content)
                thumb_y = track_y0 + (track_h - thumb_h) * (self._done_scroll / self._done_smax)
                self.rr(content, ir + 6.0, track_y0, 3.0, track_h, 1.5, fill=p["line"], alpha=0.5)
                self.rr(content, ir + 6.0, thumb_y, 3.0, thumb_h, 1.5, fill=p["accent"], alpha=0.65)

        # ---- 底栏 ----
        self._panel_footer(content, Hl - self.FOOTER_H,
                           hint="完成：一次性归档 · 重复进入下一周期 · 关闭只关本次")

        self._paint(content)
        self.value_field.style()
        self.label_field.style()
        self.value_field.place(vb[0] + 12, vb[1] + 6, vb[2] - 24, 24)
        self.label_field.place(nb[0] + 12, nb[1] + 6, nb[2] - 24, 24)

    def show_at(self, x: int, y: int, focus_widget=None) -> None:
        super().show_at(x, y, focus_widget=focus_widget)
        # 面板显示后系统焦点可能晚一拍才生效（例如从全屏恢复、从后台切回）：统一补一次强制聚焦，
        # 保证打开面板就能直接打字；不想打字时点一下其他地方即可。
        if self.winfo_exists():
            try:
                self.after(30, self._focus_value_force)
            except Exception:
                pass

    def _focus_value_force(self) -> None:
        if not self.winfo_exists() or not self.winfo_ismapped():
            return
        try:
            self.value_field.widget.focus_force()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 到点提醒窗
# ---------------------------------------------------------------------------
class ReminderPanel(BasePanel):
    def __init__(self, app, item: dict):
        super().__init__(app, 472.0, 152.0)
        self.item = dict(item)
        self._resolved = False
        self.render()

    @property
    def c(self) -> dict:
        return self.app.config.data

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.render()

    def hide(self) -> None:
        """Esc / 点 X / 被其它面板顶掉：都只算“关闭此次提醒”。"""
        if not self._resolved:
            self.app.timers.dismiss(self.item.get("id"))
            self.app.on_timers_changed()
            self._resolved = True
        super().hide()

    def on_click(self, region: dict) -> None:
        key = str(region.get("key") or "")
        tid = self.item.get("id")
        if key == "done":
            # 完成：任务真正结束，写入已完成统计区
            self.app.timers.finish(tid)
            self._resolved = True
            self.app.on_timers_changed()
            self.app.close_panel(self)
        elif key == "snooze":
            self.app.timers.snooze(tid, 300)
            self._resolved = True
            self.app.on_timers_changed()
            self.app.close_panel(self)
        else:
            # 关闭：只关这次提醒，不把任务标成完成
            self.app.close_panel(self)

    def render(self) -> None:
        if not self.winfo_exists():
            return
        p = palette_for(self.c["theme"], self.c.get("accent_color"))
        self.pal = p
        self.regions = []
        PAD = self.PANEL_PAD
        Wl, Hl = 472.0, 152.0
        self.lw, self.lh = Wl, Hl
        self.W, self.H = self.pi(Wl), self.pi(Hl)
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))
        hk = self._hover_key or ("", "")
        self.region(0, 0, Wl, 56, "drag", "drag")
        # 左侧铃铛（与标题栏垂直居中）
        cx, cy = PAD + 18.0, 28.0
        _circle(content, self.px(cx), self.px(cy), self.px(18.0), fill=p["accent"], fill_a=0.14)
        ImageDraw.Draw(content).arc(
            (self.px(cx - 9), self.px(cy - 9), self.px(cx + 9), self.px(cy + 9)),
            0, 180, fill=rgba(p["accent"], 1.0), width=max(2, self.pi(1.9)),
        )
        _line(content, self.px(cx - 10), self.px(cy + 7), self.px(cx + 10), self.px(cy + 7), p["accent"], 1.0, self.px(1.9))
        _circle(content, self.px(cx), self.px(cy + 10.5), self.px(2.2), fill=p["accent"], fill_a=1.0)
        # 标题 + 类型胶囊（右对齐在关闭按钮左侧）
        self.text(content, "时间到", "cnb", 20.0, 72.0, 28.0, p["text"], 0.98)
        kind = {"countdown": "倒计时结束", "alarm": "闹钟提醒", "interval": "循环提醒"}.get(
            self.item.get("kind"), "定时提醒")
        kw = self.text_w(kind, "cnb", 10.5) + 18.0
        ccx, ccy = Wl - PAD - 15.0, 28.0
        kx = ccx - 15.0 - 8.0 - kw
        self.rr(content, kx, ccy - 11.0, kw, 22.0, 11.0, fill=p["accent"], alpha=0.16,
                outline=p["accent"], outline_a=0.45, outline_w=1.0)
        self.text(content, kind, "cnb", 10.5, kx + kw / 2.0, ccy, p["accent"], 0.95, halign="center")
        # 提醒名称
        nx = 72.0 + self.text_w("时间到", "cnb", 20.0) + 10.0
        avail = max(30.0, kx - 10.0 - nx)
        f_nm = font("cn", max(6, self.pi(12.0)))
        self.text(content, _ellipsize(f_nm, str(self.item.get("label") or "提醒"), self.px(avail)), "cn", 12.0,
                  nx, 29.0, p["muted"], 0.9)
        # 关闭按钮
        if hk == ("click", "close"):
            self.rr(content, ccx - 15, ccy - 15, 30, 30, 9, fill=p["hover"], alpha=0.95)
        xc = p["text"] if hk == ("click", "close") else p["muted"]
        _line(content, self.px(ccx - 5), self.px(ccy - 5), self.px(ccx + 5), self.px(ccy + 5), xc, 0.9, self.px(1.7))
        _line(content, self.px(ccx - 5), self.px(ccy + 5), self.px(ccx + 5), self.px(ccy - 5), xc, 0.9, self.px(1.7))
        self.region(ccx - 16, ccy - 16, 32, 32, "click", "close")

        # 操作按钮：完成（主） / 稍后 5 分钟 / 关闭，统一 40 高
        by, bh = 74.0, 40.0
        specs = [(PAD, 160.0, "完成", "done", "primary"), (PAD + 170.0, 132.0, "稍后 5 分钟", "snooze", "secondary"),
                 (PAD + 312.0, 112.0, "关闭", "close", "secondary")]
        for x, w, label, key, kind_b in specs:
            self._btn(content, x, by, w, bh, label, key, kind=kind_b, r=11.0,
                      fs=12.5 if kind_b == "primary" else 12.0)
        self.text(content, "完成：确认本次（重复提醒继续下一周期）· 关闭：只关本次提醒", "cn", 10.5, Wl / 2.0, 134.0,
                  p["faint"], 0.88, halign="center")
        self._paint(content)
class CalendarPanel(BasePanel):
    """月历：左键查看下方详情，右键在某一天打开创建待办窗口。"""

    WIDTH = 380.0
    GRID_Y = 128.0
    CELL_H = 44.0
    DETAIL_Y = 416.0
    TODO_LINE = 20.0
    MAX_TODO_LINES = 3

    def __init__(self, app):
        today = date.today()
        super().__init__(app, self.WIDTH, 462.0)
        self.year, self.month = today.year, today.month
        self.selected = today
        self.ctx_date: Optional[date] = None
        self.follow_today = True
        self.render()

    @property
    def c(self) -> dict:
        return self.app.config.data

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.render()

    def on_date_changed(self, old=None, new=None) -> None:
        """跨天时实时刷新：跟随今天则跳到新的今天，否则仅更新今天高亮与节假日/待办。"""
        if not self.winfo_exists():
            return
        today = new or date.today()
        if self.follow_today:
            self.year, self.month, self.selected = today.year, today.month, today
            self.ctx_date = None
        self.render()

    def go_today(self) -> None:
        """回到当天：同时重置到当前年月并选中今天（修复翻月后无法退回今天的问题）。"""
        today = date.today()
        self.year, self.month, self.selected = today.year, today.month, today
        self.ctx_date = None
        self.follow_today = True
        self.render()

    def _shift_month(self, step: int) -> None:
        """按月翻动日历，step=-1 上一月，step=+1 下一月，自动跨年。"""
        y, m = self.year, self.month + step
        while m < 1:
            m += 12
            y -= 1
        while m > 12:
            m -= 12
            y += 1
        if y < 1 or y > 9999:
            return
        self.year, self.month = y, m
        self.ctx_date = None
        self.follow_today = False
        if (self.selected.year, self.selected.month) != (y, m):
            self.selected = date(y, m, 1)
        self.render()

    def on_wheel(self, delta: int) -> None:
        # 向上滚 → 上一月；向下滚 → 下一月
        if delta == 0:
            return
        if not self.winfo_exists():
            return
        self._shift_month(-1 if delta > 0 else 1)

    def on_click(self, region: dict) -> None:
        key = str(region.get("key") or "")
        if key == "close":
            self.app.close_panel(self)
        elif key == "prev":
            self._shift_month(-1)
        elif key == "next":
            self._shift_month(1)
        elif key == "today":
            self.go_today()
        elif key == "create_todo":
            day = self.ctx_date or self.selected
            self.ctx_date = day
            self.render()
            self.app.open_quick_todo(day, anchor_panel=self)
        elif key.startswith("day:"):
            try:
                day = date.fromisoformat(key.split(":", 1)[1])
            except ValueError:
                return
            # 左键只选中并在正下方显示日期 / 农历 / 节日 / 待办，不再直接弹窗
            self.selected = day
            self.ctx_date = None
            self.follow_today = (day == date.today())
            self.render()

    def on_right_click(self, region: dict) -> None:
        key = str(region.get("key") or "")
        if not key.startswith("day:"):
            return
        try:
            day = date.fromisoformat(key.split(":", 1)[1])
        except ValueError:
            return
        if (day.year, day.month) != (self.year, self.month):
            self.year, self.month = day.year, day.month
        self.selected = day
        self.ctx_date = day
        self.follow_today = (day == date.today())
        self.render()
        self.app.open_quick_todo(day, anchor_panel=self)

    def _chip(self, content, x: float, y: float, w: float, h: float, label: str, key: str) -> None:
        p = self.pal
        hov = self._hover_key == ("click", key)
        self.rr(content, x, y, w, h, 8, fill=p["hover"] if hov else p["surface2"], alpha=0.95,
                outline=p["line"], outline_a=0.9, outline_w=1.0)
        self.text(content, label, "cn", 11.5, x + w / 2, y + h / 2, p["accent"] if hov else p["muted"],
                  0.95, halign="center")
        self.region(x, y, w, h, "click", key)

    def render(self) -> None:
        if not self.winfo_exists():
            return
        p = palette_for(self.c["theme"], self.c.get("accent_color"))
        self.pal = p
        self.regions = []
        PAD = self.PANEL_PAD
        Wl = 380.0

        by_day = self.app.tasks.pending_by_day()
        self._by_day = by_day
        sel = self.selected
        info = holiday_day_info(sel)
        todo_items = by_day.get(sel, [])
        shown_todos = todo_items[:self.MAX_TODO_LINES]
        more_todos = max(0, len(todo_items) - len(shown_todos))
        show_btn = self.ctx_date == sel
        has_status = bool(info["text"])

        # ---- 先算高度：网格按实际周数、详情紧贴网格下方按需增高 ----
        first = date(self.year, self.month, 1)
        start = first.weekday()
        days = calendar.monthrange(self.year, self.month)[1]
        cells = start + days
        rows = max(1, (cells + 6) // 7)
        grid_y, cell_h = 128.0, 44.0
        grid_bottom = grid_y + rows * cell_h
        div_y = grid_bottom + 8.0
        det_y = div_y + 20.0
        cursor = det_y + 20.0
        status_cy = None
        if has_status or show_btn:
            status_cy = cursor + 14.0
            cursor += 30.0
        todo_line = 20.0
        n_todo_rows = len(shown_todos) + (1 if more_todos else 0)
        cursor += n_todo_rows * todo_line
        footer_sep = cursor + 10.0
        Hl = footer_sep + self.FOOTER_H
        self.lw, self.lh = Wl, Hl
        self.W, self.H = self.pi(Wl), self.pi(Hl)
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))
        hk = self._hover_key or ("", "")

        # ---- 顶栏：日历 + 年月 ----
        self._panel_header(content, "日历", subtitle=f"{self.year} 年 {self.month:02d} 月")

        # ---- 工具行（高 40）：今天 + 上/下月 ----
        ty = 70.0
        self._chip_btn(content, PAD, ty, "今天", "today", h=28.0, fs=11.0, w=54.0)
        self._chip_btn(content, Wl - PAD - 32.0 - 6.0 - 32.0, ty, "‹", "prev", h=28.0, fs=13.0, w=32.0)
        self._chip_btn(content, Wl - PAD - 32.0, ty, "›", "next", h=28.0, fs=13.0, w=32.0)

        # ---- 星期栏 ----
        gx = PAD
        cw = (Wl - PAD * 2) / 7.0
        for i, wd in enumerate("一二三四五六日"):
            self.text(content, wd, "cn", 11.0, gx + cw * (i + 0.5), 116.0,
                      p["accent"] if i >= 5 else p["muted"], 0.9, halign="center")

        # ---- 日期网格 ----
        today = date.today()
        for i in range(cells):
            row, col = divmod(i, 7)
            dnum = i - start + 1
            if not (1 <= dnum <= days):
                continue
            d = date(self.year, self.month, dnum)
            x0 = gx + cw * col
            y0 = grid_y + cell_h * row
            cx = x0 + cw / 2.0
            key = "day:" + d.isoformat()
            is_today = d == today
            is_sel = d == sel
            hov = hk == ("click", key)

            bx, by, bw, bh = x0 + 2.0, y0 + 2.0, cw - 4.0, cell_h - 4.0
            if is_sel:
                self.rr(content, bx, by, bw, bh, 10, fill=p["accent"], alpha=0.20,
                        outline=p["accent"], outline_a=0.55, outline_w=1.0)
            elif hov:
                self.rr(content, bx, by, bw, bh, 10, fill=p["hover"], alpha=0.9)
            elif is_today:
                self.rr(content, bx, by, bw, bh, 10, fill=p["accent"], alpha=0.08,
                        outline=p["accent"], outline_a=0.35, outline_w=1.0)

            label, tone, badge = holiday_calendar_label(d)
            num_y = y0 + 14.0
            num_cx = cx - 7.0 if badge else cx
            if is_sel or is_today:
                num_col = p["accent"]
            elif col >= 5:
                num_col = p["muted"]
            else:
                num_col = p["text"]
            self.text(content, str(dnum), "cnb" if (is_sel or is_today or badge) else "cn", 12.8,
                      num_cx, num_y, num_col, 0.98 if (is_sel or is_today) else 0.86, halign="center")

            if badge:
                if badge == "休":
                    bfill, bfg = p["accent"], p["on_accent"]
                else:
                    bfill, bfg = p["danger"], contrast_fg(p["danger"])
                self.rr(content, cx + 3.0, num_y - 6.5, 14.0, 12.5, 4.5, fill=bfill, alpha=1.0)
                self.text(content, badge, "cnb", 8.0, cx + 10.0, num_y - 0.2, bfg, 1.0, halign="center")

            if label:
                if tone == "off":
                    lcol, la, lkey = p["accent"], 0.95, "cnb"
                elif tone == "work":
                    lcol, la, lkey = p["danger"], 0.95, "cnb"
                else:
                    lcol, la, lkey = p["muted"], 0.9, "cn"
                f_lbl = font(lkey, max(6, int(round(self.px(8.6)))))
                self.text(content, _ellipsize(f_lbl, label, self.px(cw - 4.0)), lkey, 8.6, cx, y0 + 30.0,
                          lcol, la, halign="center")

            if by_day.get(d):
                self.rr(content, cx - 6.5, y0 + 39.0, 13.0, 2.4, 1.2, fill=p["accent"], alpha=0.95)

            self.region(x0 + 1, y0 + 1, cw - 2, cell_h - 2, "click", key)

        # ---- 分隔线 + 详情区 ----
        _line(content, self.px(PAD), self.px(div_y), self.px(Wl - PAD), self.px(div_y), p["line"], 0.85,
              max(1, self.px(1)))
        date_txt = f"{sel.year}年{sel.month}月{sel.day}日"
        self.text(content, date_txt, "cnb", 13.0, PAD, det_y, p["text"], 0.96)
        dw = self.text_w(date_txt, "cnb", 13.0)
        self.text(content, WEEKDAY_CN[sel.weekday()], "cn", 11.0, PAD + dw + 8, det_y + 0.5, p["muted"], 0.9)
        lunar = lunar_text(sel)
        if lunar:
            self.text(content, f"农历{lunar}", "cn", 10.6, Wl - PAD, det_y, p["muted"], 0.86, halign="right")

        btn_w, btn_h = 96.0, 28.0
        if status_cy is not None:
            rcy = status_cy
            if has_status:
                badge = info["badge"]
                tx = PAD
                if badge:
                    if badge == "休":
                        bfill, bfg = p["accent"], p["on_accent"]
                    else:
                        bfill, bfg = p["danger"], contrast_fg(p["danger"])
                    self.rr(content, PAD, rcy - 10, 28, 20, 6.5, fill=bfill, alpha=1.0)
                    self.text(content, badge, "cnb", 10.5, PAD + 14, rcy - 0.3, bfg, 1.0, halign="center")
                    tx = PAD + 36.0
                else:
                    _circle(content, self.px(PAD + 4.5), self.px(rcy), self.px(2.6), fill=p["accent"], fill_a=0.95)
                    tx = PAD + 14.0
                right = (Wl - PAD - btn_w - 8) if show_btn else (Wl - PAD)
                avail = max(40.0, right - tx)
                fkey = "cnb" if badge else "cn"
                f_info = font(fkey, max(6, int(round(self.px(11.0)))))
                stxt = _ellipsize(f_info, info["text"], self.px(avail))
                self.text(content, stxt, fkey, 11.0, tx, rcy, p["text"] if badge else p["muted"], 0.94)
            if show_btn:
                bx = Wl - PAD - btn_w
                self._btn(content, bx, rcy - btn_h / 2.0, btn_w, btn_h, "＋ 创建待办", "create_todo",
                          kind="primary", fs=11.2, r=9.0)

        # ---- 待办列表（最多 3 条，超出显示剩余数量） ----
        if shown_todos:
            f_todo = font("cn", max(6, int(round(self.px(11.0)))))
            for t in shown_todos:
                due = parse_due(t.get("due"))
                hm = due.strftime("%H:%M") if due else ""
                y = cursor + todo_line / 2.0
                _circle(content, self.px(PAD + 4.5), self.px(y), self.px(2.3), fill=p["accent"], fill_a=0.95)
                tx = PAD + 13.0
                if hm:
                    self.text(content, hm, "monob", 10.2, tx, y, p["accent"], 0.92)
                    tx += self.text_w(hm, "monob", 10.2) + 7.0
                avail = Wl - PAD - tx
                txt = _ellipsize(f_todo, str(t.get("text") or ""), self.px(max(40.0, avail)))
                self.text(content, txt, "cn", 11.0, tx, y, p["text"], 0.9)
                cursor += todo_line
        if more_todos:
            y = cursor + todo_line / 2.0
            self.text(content, f"… 还有 {more_todos} 项待办", "cn", 10.2, PAD + 13.0, y, p["muted"], 0.85)
            cursor += todo_line

        # ---- 底栏 ----
        self._panel_footer(content, footer_sep, hint="左键查看 · 右键添加待办")
        self._paint(content)


# ---------------------------------------------------------------------------
# 快速待办：在指定日期（默认今天）创建待办，可选同步闹钟
# ---------------------------------------------------------------------------
class QuickTodoPanel(BasePanel):
    """从日历点击日期进入：为那一天写一条待办，可选择同时创建闹钟。"""

    WEEKDAY_FULL = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    TIME_PRESETS = ["09:00", "12:00", "18:00", "20:00"]

    def __init__(self, app, day: date):
        self.day = day
        self.sync = bool(app.config.data.get("todo_sync_alarm", True))
        self._err = ""
        super().__init__(app, 380.0, 310.0)
        self.text_entry = _InlineEntry(self, "写下这一天要做的事，回车保存…",
                                       on_submit=self._submit, commit_on_blur=False)
        default_hm = self._default_time()
        # 给已经过去的日期补记待办时，同步闹钟没有意义：自动先关掉，仍可手动打开
        if self.sync:
            hm = parse_hm_input(default_hm)
            if hm is not None:
                target = datetime(day.year, day.month, day.day, hm[0], hm[1])
                if target <= datetime.now():
                    self.sync = False
        self.time_entry = _InlineEntry(self, default_hm,
                                       on_commit=lambda _v: self._submit(), commit_on_blur=False)
        self.time_entry.set_text(default_hm)
        self.render()

    def _default_time(self) -> str:
        now = datetime.now()
        if self.day == now.date():
            t = (now + timedelta(hours=1)).replace(second=0, microsecond=0)
            # 向下取整到 5 分钟刻度，便于阅读
            t = t.replace(minute=(t.minute // 5) * 5)
            if t <= now:
                t = (now + timedelta(minutes=5)).replace(second=0, microsecond=0)
            return t.strftime("%H:%M")
        return "09:00"

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.render()

    def on_click(self, region: dict) -> None:
        key = str(region.get("key") or "")
        arg = region.get("arg")
        if key in ("close", "cancel"):
            self.app.close_panel(self)
            return
        if key == "toggle:sync":
            self.sync = not self.sync
            self._err = ""
            self.app.set_config("todo_sync_alarm", self.sync, live=True)
            self.render()
            return
        if key.startswith("time:"):
            self.time_entry.set_text(str(arg))
            self._err = ""
            self.render()
            return
        if key == "add":
            self._submit()

    def _submit(self) -> None:
        if not self.winfo_exists():
            return
        text = self.text_entry.value().strip()
        if not text:
            self._err = "请先写下待办内容"
            self.render()
            try:
                self.text_entry.widget.focus_set()
            except Exception:
                pass
            return
        hm = parse_hm_input(self.time_entry.value() or self._default_time())
        if hm is None:
            self._err = "时间格式应为 09:30（24 小时制）"
        else:
            target = datetime(self.day.year, self.day.month, self.day.day, hm[0], hm[1])
            task, msg = self.app.create_task_todo(text, target, self.sync)
            if task is not None:
                self.app.dismiss_quick_todo()
                return
            self._err = msg or "创建失败"
        self.render()
        try:
            self.text_entry.widget.focus_set()
        except Exception:
            pass

    def _chip(self, content, x: float, y: float, w: float, h: float, label: str, key: str, arg=None) -> None:
        p = self.pal
        hov = self._hover_key == ("click", key)
        self.rr(content, x, y, w, h, 8, fill=p["hover"] if hov else p["surface2"], alpha=0.95,
                outline=p["line"], outline_a=0.8, outline_w=1.0)
        self.text(content, label, "cn", 10.6, x + w / 2, y + h / 2, p["accent"] if hov else p["muted"],
                  0.95, halign="center")
        self.region(x, y, w, h, "click", key, arg)

    def render(self) -> None:
        if not self.winfo_exists():
            return
        p = palette_for(self.app.config.data["theme"], self.app.config.data.get("accent_color"))
        self.pal = p
        self.regions = []
        PAD = self.PANEL_PAD
        Wl = 380.0
        sep_y = 250.0
        Hl = sep_y + 60.0
        self.lw, self.lh = Wl, Hl
        self.W, self.H = self.pi(Wl), self.pi(Hl)
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))
        hk = self._hover_key or ("", "")
        # 整窗空白处都可以按住拖动（输入框与按钮会覆盖在它上面）
        self.region(0, 0, Wl, Hl, "drag", "drag")
        now = datetime.now()
        tag = (f"{self.day.year:04d}-{self.day.month:02d}-{self.day.day:02d} "
               f"{self.WEEKDAY_FULL[self.day.weekday()]}")
        if self.day == now.date():
            tag = "今天 · " + tag
        elif self.day == now.date() + timedelta(days=1):
            tag = "明天 · " + tag
        elif self.day == now.date() - timedelta(days=1):
            tag = "昨天 · " + tag
        self._panel_header(content, "添加待办", subtitle=tag)

        # 待办内容输入框（40 高）
        self.rr(content, PAD, 68, Wl - PAD * 2, 40, 10, fill=p["field"], alpha=1.0,
                outline=p["accent"], outline_a=0.75, outline_w=max(1, self.px(1.2)))

        # 提醒时间行（36 高）
        self.text(content, "提醒时间", "cn", 12.0, PAD, 142.0, p["text"], 0.94)
        self.rr(content, 84, 124, 74, 36, 10, fill=p["field"], alpha=1.0,
                outline=p["line"], outline_a=0.9, outline_w=1.0)
        for i, val in enumerate(self.TIME_PRESETS):
            self._chip_btn(content, 166 + i * 48, 126, val, f"time:{val}", val, h=32.0, fs=10.8, w=43.0)

        # 同步闹钟开关行（48 高）
        if hk == ("click", "toggle:sync"):
            self.rr(content, 14, 174, Wl - 28, 48, 10, fill=p["hover"], alpha=0.55)
        self.text(content, "同步到闹钟", "cn", 12.5, PAD, 198, p["text"], 0.95)
        self.text(content, "到点弹出提醒窗并加入定时列表", "cn", 10.2, PAD + 82, 199, p["muted"], 0.82)
        self._toggle(content, Wl - PAD - 34, 198, self.sync, "toggle:sync")
        self.region(14, 174, Wl - 28, 48, "click", "toggle:sync")

        hint = self._err or "开启同步会同时创建闹钟；关闭则仅在待办里记录日期与时间"
        self.text(content, hint, "cn", 10.6, PAD, 238, p["danger"] if self._err else p["faint"], 0.92)

        # 底栏操作：取消 + 添加待办（右对齐，36 高）
        _line(content, self.px(PAD), self.px(sep_y), self.px(Wl - PAD), self.px(sep_y), p["line"], 0.85,
              max(1, self.px(1.0)))
        by, bh = sep_y + 12.0, self.BTN_H
        add_w = 112.0
        ax = Wl - PAD - add_w
        self._btn(content, ax, by, add_w, bh, "添加待办", "add", kind="primary", fs=12.5)
        self._btn(content, ax - 8 - 96.0, by, 96.0, bh, "取消", "cancel", fs=12.0)

        self._paint(content)
        self.text_entry.style()
        self.time_entry.style()
        self.text_entry.place(PAD + 14, 74, Wl - PAD * 2 - 28, 28)
        self.time_entry.place(96, 130, 52, 24)

    def on_date_changed(self, old=None, new=None) -> None:
        """跨天时刷新“今天 / 明天 / 昨天”标签；已过期则自动关闭同步闹钟。"""
        if not self.winfo_exists():
            return
        if self.sync:
            hm = parse_hm_input(self.time_entry.value() or self._default_time())
            if hm is not None:
                target = datetime(self.day.year, self.day.month, self.day.day, hm[0], hm[1])
                if target <= datetime.now():
                    self.sync = False
        self.render()

    def show_at(self, x: int, y: int, focus_widget=None) -> None:
        super().show_at(x, y, focus_widget=self.text_entry.widget)
        # 连续开关小窗时偶发系统焦点未落到输入框：映射完成后补一次强制聚焦，保证可以直接打字与 Esc 关闭
        try:
            self.after(30, self._focus_entry)
        except Exception:
            pass

    def _focus_entry(self) -> None:
        if not self.winfo_exists() or not self.winfo_ismapped():
            return
        try:
            self.text_entry.widget.focus_force()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 待办提醒：为某一条待办设置日期时间与联动闹钟
# ---------------------------------------------------------------------------
class TaskAlarmPanel(BasePanel):
    """点击待办文字后打开：编辑该条待办的日期、时间与是否同步为闹钟。"""

    TIME_PRESETS = ["09:00", "12:00", "18:00", "20:00"]
    DATE_SHORTCUTS = [("今天", 0), ("明天", 1), ("后天", 2)]

    def __init__(self, app, task_id: str):
        self.task_id = task_id
        task = app.tasks.get(task_id) or {}
        self.task_text = str(task.get("text") or "")
        self._has_schedule = bool(task.get("due") or task.get("alarm_id"))
        due = parse_due(task.get("due"))
        now = datetime.now()
        self.sync = bool(task.get("alarm") and task.get("alarm_id") and app.timers.get(task.get("alarm_id"))) or (
            not self._has_schedule and bool(app.config.data.get("todo_sync_alarm", True)))
        if due is None:
            base = now + timedelta(hours=1)
            due = base.replace(second=0, microsecond=0, minute=(base.minute // 5) * 5)
            if due <= now:
                due = (now + timedelta(minutes=5)).replace(second=0, microsecond=0)
        self._err = ""
        super().__init__(app, 380.0, 344.0)
        self.date_entry = _InlineEntry(self, "2026-12-16", on_commit=lambda _v: self._save(), commit_on_blur=False)
        self.time_entry = _InlineEntry(self, "09:00", on_commit=lambda _v: self._save(), commit_on_blur=False)
        self.date_entry.set_text(due.strftime("%Y-%m-%d"))
        self.time_entry.set_text(due.strftime("%H:%M"))
        self.render()

    def on_hover_changed(self, key, region: Optional[dict]) -> None:
        self.render()

    def on_click(self, region: dict) -> None:
        key = str(region.get("key") or "")
        arg = region.get("arg")
        if key in ("close", "cancel"):
            self.app.close_task_alarm()
            return
        if key == "toggle:sync":
            self.sync = not self.sync
            self._err = ""
            self.render()
            return
        if key.startswith("date:"):
            try:
                off = int(arg)
            except (TypeError, ValueError):
                off = 0
            d = datetime.now().date() + timedelta(days=off)
            self.date_entry.set_text(d.strftime("%Y-%m-%d"))
            self._err = ""
            self.render()
            return
        if key.startswith("time:"):
            self.time_entry.set_text(str(arg))
            self._err = ""
            self.render()
            return
        if key == "save":
            self._save()
            return
        if key == "clear":
            self._clear()

    def _save(self) -> None:
        if not self.winfo_exists():
            return
        dt, err = parse_due_input(self.date_entry.value(), self.time_entry.value())
        if dt is None:
            self._err = err
        else:
            ok, msg = self.app.set_task_schedule(self.task_id, dt, self.sync)
            if ok:
                self.app.close_task_alarm()
                return
            self._err = msg or "保存失败"
        self.render()

    def _clear(self) -> None:
        self.app.clear_task_schedule(self.task_id)
        self.app.close_task_alarm()

    def _summary(self) -> str:
        task = self.app.tasks.get(self.task_id)
        if not task:
            return ""
        due_txt = format_due(task.get("due")) if task.get("due") else ""
        if not due_txt:
            return "尚未设置提醒 · 填写日期与时间后点击保存"
        if task.get("alarm") and task.get("alarm_id") and self.app.timers.get(task.get("alarm_id")):
            return f"当前：{due_txt} · 闹钟已开启"
        return f"当前：{due_txt} · 仅记录时间（未同步闹钟）"

    def render(self) -> None:
        if not self.winfo_exists():
            return
        p = palette_for(self.app.config.data["theme"], self.app.config.data.get("accent_color"))
        self.pal = p
        self.regions = []
        PAD = self.PANEL_PAD
        Wl = 380.0
        sep_y = 284.0
        Hl = sep_y + 60.0
        self.lw, self.lh = Wl, Hl
        self.W, self.H = self.pi(Wl), self.pi(Hl)
        content = Image.new("RGBA", (self.W, self.H), rgba(p["bg"], 1.0))
        hk = self._hover_key or ("", "")
        self._panel_header(content, "提醒设置")

        # 待办文本（只读条）
        self.rr(content, PAD, 68, Wl - PAD * 2, 36, 10, fill=p["surface"], alpha=0.92,
                outline=p["line"], outline_a=0.85, outline_w=1.0)
        self.rr(content, PAD + 6, 76, 3.0, 20, 1.5, fill=p["accent"], alpha=0.9)
        ftxt = font("cnb", max(6, self.pi(12.5)))
        self.text(content, _ellipsize(ftxt, self.task_text or "（待办）", self.px(Wl - PAD * 2 - 30)), "cnb", 12.5,
                  PAD + 18, 86, p["text"], 0.95)

        # 日期行（36 高）
        self.text(content, "日期", "cn", 12.0, PAD, 132.0, p["text"], 0.94)
        self.rr(content, 68, 114, 124, 36, 10, fill=p["field"], alpha=1.0,
                outline=p["line"], outline_a=0.9, outline_w=1.0)
        for i, (label, off) in enumerate(self.DATE_SHORTCUTS):
            self._chip_btn(content, 202 + i * 52, 116, label, f"date:{off}", off, h=32.0, fs=11.0, w=46.0)

        # 时间行（36 高）
        self.text(content, "时间", "cn", 12.0, PAD, 176.0, p["text"], 0.94)
        self.rr(content, 68, 158, 76, 36, 10, fill=p["field"], alpha=1.0,
                outline=p["line"], outline_a=0.9, outline_w=1.0)
        for i, val in enumerate(self.TIME_PRESETS):
            self._chip_btn(content, 152 + i * 52, 160, val, f"time:{val}", val, h=32.0, fs=10.8, w=48.0)

        # 同步闹钟开关行（48 高）
        if hk == ("click", "toggle:sync"):
            self.rr(content, 14, 202, Wl - 28, 48, 10, fill=p["hover"], alpha=0.55)
        self.text(content, "同步到闹钟", "cn", 12.5, PAD, 226, p["text"], 0.95)
        self.text(content, "到点提醒并显示在定时与闹钟列表", "cn", 10.2, PAD + 82, 227, p["muted"], 0.82)
        self._toggle(content, Wl - PAD - 34, 226, self.sync, "toggle:sync")
        self.region(14, 202, Wl - 28, 48, "click", "toggle:sync")

        info = self._err or self._summary()
        self.text(content, info, "cn", 10.6, PAD, 268, p["danger"] if self._err else p["faint"], 0.92)

        # 底栏操作：清除提醒（左）+ 取消 / 保存（右对齐）
        _line(content, self.px(PAD), self.px(sep_y), self.px(Wl - PAD), self.px(sep_y), p["line"], 0.85,
              max(1, self.px(1.0)))
        by, bh = sep_y + 12.0, self.BTN_H
        if self._has_schedule:
            self._btn(content, PAD, by, 96.0, bh, "清除提醒", "clear", kind="ghost", fs=11.5)
        sw = 112.0
        sx = Wl - PAD - sw
        self._btn(content, sx, by, sw, bh, "保存", "save", kind="primary", fs=12.5)
        self._btn(content, sx - 8 - 96.0, by, 96.0, bh, "取消", "cancel", fs=12.0)

        self._paint(content)
        self.date_entry.style()
        self.time_entry.style()
        self.date_entry.place(80, 120, 100, 24)
        self.time_entry.place(80, 164, 52, 24)

    def show_at(self, x: int, y: int, focus_widget=None) -> None:
        super().show_at(x, y, focus_widget=self.date_entry.widget)
