# -*- coding: utf-8 -*-
"""桌面壁纸预合成：让颜色键分层窗口也能正确显示半透明与抗锯齿边缘。

Win11 24H2 RaisedDesktop 下挂件只能以“颜色键”分层子窗口呈现（参见
``core.wallpaper_colorkey_required``）：颜色键只有 1-bit 透明——与键色不同的像素
一律不透明。若直接把 RGBA 画面叠到键色（黑）底上，半透明投影、辉光、抗锯齿
边缘会被量化成硬边/黑边。

这里的做法：取窗口下方**真实显示中的壁纸**（优先用 PrintWindow 从壁纸宿主
WorkerW 实时抓取，可兼容动态壁纸 / 第三方壁纸软件；抓不到时退回读取系统
TranscodedWallpaper 按显示方式还原），把时钟 RGBA 画面与壁纸在离屏预合成，
只把 alpha 低于阈值的像素留给键色。这样半透明和抗锯齿颜色在合成时已经烘焙进
RGB，壁纸层观感与置顶逐像素透明（UpdateLayeredWindow）一致。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import math
import os
import time
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops

log = logging.getLogger("deskclock.wallpaper")

IS_WINDOWS = os.name == "nt"

# 低于该 alpha（0–255）的像素交给颜色键透明：1–2/255 的极淡余晖肉眼不可见，
# 保留为不透明反而会露出比壁纸亮/暗一级的方块。
ALPHA_CUTOFF = 3

# 壁纸抓取缓存：动态壁纸连续变化，几秒刷新一次即可（抓取一帧约 20–35ms）。
CAPTURE_TTL = 3.0

_CANVAS_CACHE: dict = {}
_SRC_CACHE: dict = {}
_CAP: dict = {"key": None, "t": 0.0, "img": None}
_DIB: dict = {}

if IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
            ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    _user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    _user32.FindWindowW.restype = wt.HWND
    _user32.FindWindowExW.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
    _user32.FindWindowExW.restype = wt.HWND
    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL
    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.GetWindowRect.restype = wt.BOOL
    _user32.GetDC.argtypes = [wt.HWND]
    _user32.GetDC.restype = wt.HDC
    _user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    _user32.PrintWindow.restype = wt.BOOL
    _gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    _gdi32.CreateCompatibleDC.restype = wt.HDC
    _gdi32.DeleteDC.argtypes = [wt.HDC]
    _gdi32.DeleteDC.restype = wt.BOOL
    _gdi32.CreateDIBSection.argtypes = [
        wt.HDC, ctypes.POINTER(_BITMAPINFO), wt.UINT,
        ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wt.HBITMAP
    _gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    _gdi32.SelectObject.restype = wt.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    _gdi32.DeleteObject.restype = wt.BOOL


def _win_metrics() -> Optional[tuple[int, int, int, int, int, int]]:
    """返回 (虚拟屏 left, top, width, height, 主屏宽, 主屏高)；非 Windows 返回 None。"""
    if not IS_WINDOWS:
        return None
    try:
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass
        vl = int(_user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vt = int(_user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw, vh = int(_user32.GetSystemMetrics(78)), int(_user32.GetSystemMetrics(79))
        pw, ph = int(_user32.GetSystemMetrics(0)), int(_user32.GetSystemMetrics(1))
        if vw <= 0 or vh <= 0:
            return None
        return vl, vt, vw, vh, pw, ph
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 一、实时抓取：PrintWindow 壁纸宿主（WorkerW 只画壁纸，不含图标与时钟）
# ---------------------------------------------------------------------------
def _find_wallpaper_host() -> int:
    """找只负责画壁纸的 WorkerW（不含 SHELLDLL_DefView 图标列表）。"""
    if not IS_WINDOWS:
        return 0
    try:
        progman = int(_user32.FindWindowW("Progman", None) or 0)
        if progman:
            child = int(_user32.FindWindowExW(progman, 0, "WorkerW", None) or 0)
            while child:
                if (not int(_user32.FindWindowExW(child, 0, "SHELLDLL_DefView", None) or 0)
                        and _user32.IsWindowVisible(child)):
                    return child
                child = int(_user32.FindWindowExW(progman, child, "WorkerW", None) or 0)
        # 兜底：顶层 WorkerW 中不含 DefView 且可见的那个（部分 Win10 结构）
        found: list[int] = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def _cb(hw, _lp):
            if _user32.IsWindowVisible(hw):
                cb = ctypes.create_unicode_buffer(32)
                _user32.GetClassNameW(hw, cb, 32)
                if cb.value == "WorkerW" and not int(_user32.FindWindowExW(hw, 0, "SHELLDLL_DefView", None) or 0):
                    found.append(int(hw))
                    return False
            return True

        _user32.EnumWindows(ctypes.cast(_cb, ctypes.c_void_p), 0)
        return found[0] if found else 0
    except Exception:
        return 0


def _dib_for(w: int, h: int):
    """复用一块 w×h 的 32 位 DIB（自顶向下），返回 (memdc, bits_ptr, buf_len)。"""
    if _DIB.get("size") != (w, h):
        _free_dib()
        screen = _user32.GetDC(None)
        mem = _gdi32.CreateCompatibleDC(screen)
        _user32.ReleaseDC(None, screen)
        if not mem:
            return None
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # 负高度：自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits:
            _gdi32.DeleteDC(mem)
            return None
        old = _gdi32.SelectObject(mem, hbmp)
        _DIB.update(size=(w, h), mem=mem, bmp=hbmp, old=old, bits=bits.value)
    return _DIB["mem"], _DIB["bits"]


def _free_dib() -> None:
    try:
        if _DIB.get("mem"):
            if _DIB.get("old"):
                _gdi32.SelectObject(_DIB["mem"], _DIB["old"])
            if _DIB.get("bmp"):
                _gdi32.DeleteObject(_DIB["bmp"])
            _gdi32.DeleteDC(_DIB["mem"])
    except Exception:
        pass
    _DIB.clear()


def _printwindow_region(host: int, x: int, y: int, w: int, h: int) -> Optional[Image.Image]:
    try:
        rc = wt.RECT()
        if not _user32.GetWindowRect(host, ctypes.byref(rc)):
            return None
        ww, wh = rc.right - rc.left, rc.bottom - rc.top
        if ww <= 0 or wh <= 0 or ww > 8192 or wh > 8192:
            return None
        sx, sy = int(x) - rc.left, int(y) - rc.top
        if sx < 0 or sy < 0 or sx + w > ww or sy + h > wh:
            return None
        got = _dib_for(ww, wh)
        if not got:
            return None
        mem, bits = got
        ok = _user32.PrintWindow(host, mem, 2)  # PW_RENDERFULLCONTENT
        if not ok:
            ok = _user32.PrintWindow(host, mem, 0)
        if not ok:
            return None
        n = ww * wh * 4
        buf = (ctypes.c_char * n).from_address(bits)
        # 直接从 DIB 内存取视图（不整屏拷贝），只复制所需的小矩形
        full = Image.frombuffer("RGB", (ww, wh), buf, "raw", "BGRX", 0, 1)
        region = full.crop((sx, sy, sx + w, sy + h)).copy()
        # 全黑说明抓取失败（未合成 / 窗口不可绘制），交给文件模型兜底
        if ImageChops.difference(region, Image.new("RGB", region.size, (0, 0, 0))).getbbox() is None:
            return None
        return region
    except Exception:
        log.debug("PrintWindow wallpaper capture failed", exc_info=True)
        return None


def _capture_region(x: int, y: int, w: int, h: int) -> Optional[Image.Image]:
    if os.environ.get("DESKCLOCK_NO_WALLPAPER_CAPTURE"):
        return None
    host = _find_wallpaper_host()
    if not host:
        return None
    key = (host, int(x), int(y), int(w), int(h))
    now = time.monotonic()
    if _CAP.get("key") == key and _CAP.get("img") is not None and (now - float(_CAP.get("t") or 0)) < CAPTURE_TTL:
        return _CAP["img"]
    img = _printwindow_region(host, int(x), int(y), int(w), int(h))
    if img is None:
        return None
    _CAP.update(key=key, t=now, img=img)
    return img


# ---------------------------------------------------------------------------
# 二、文件模型：读取系统壁纸文件按显示方式还原（抓不到实时壁纸时兜底）
# ---------------------------------------------------------------------------
def _reg_value(root, subkey: str, name: str) -> Optional[str]:
    try:
        import winreg
        with winreg.OpenKey(root, subkey) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except Exception:
        return None


def _parse_color(text: Optional[str], default=(0, 0, 0)) -> tuple[int, int, int]:
    try:
        parts = [int(p) for p in str(text or "").replace(",", " ").split()[:3]]
        if len(parts) == 3:
            return max(0, min(255, parts[0])), max(0, min(255, parts[1])), max(0, min(255, parts[2]))
    except Exception:
        pass
    return default


def _desktop_info() -> dict:
    """读取当前壁纸路径、显示方式、平铺开关与桌面底色。"""
    info = {"style": 10, "tile": False, "bg": (0, 0, 0), "wallpaper": None}
    if not IS_WINDOWS:
        return info
    try:
        import winreg
        desk = r"Control Panel\Desktop"
        style = _reg_value(winreg.HKEY_CURRENT_USER, desk, "WallpaperStyle")
        tile = _reg_value(winreg.HKEY_CURRENT_USER, desk, "TileWallpaper")
        wp = _reg_value(winreg.HKEY_CURRENT_USER, desk, "Wallpaper")
        bg = _reg_value(winreg.HKEY_CURRENT_USER, r"Control Panel\Colors", "Background")
        if style is not None:
            try:
                info["style"] = int(str(style).strip() or 10)
            except Exception:
                info["style"] = 10
        info["tile"] = str(tile or "0").strip() == "1"
        info["bg"] = _parse_color(bg, (0, 0, 0))
        if wp:
            wp = os.path.expandvars(str(wp).strip().strip('"'))
            if wp and os.path.isfile(wp):
                info["wallpaper"] = wp
    except Exception:
        log.debug("read desktop wallpaper info failed", exc_info=True)
    return info


def _themes_dir() -> Path:
    appdata = os.environ.get("APPDATA") or ""
    return Path(appdata) / "Microsoft" / "Windows" / "Themes"


def _transcoded_path() -> Optional[Path]:
    """系统转码后的当前壁纸（与主题、幻灯片同步，尺寸等于主屏适配结果）。"""
    try:
        p = _themes_dir() / "TranscodedWallpaper"
        if p.is_file() and p.stat().st_size > 0:
            return p
        cached = _themes_dir() / "CachedFiles"
        if cached.is_dir():
            for c in sorted(cached.iterdir()):
                if c.is_file() and c.suffix.lower() in (".jpg", ".jpeg", ".png", ".bmp"):
                    return c
    except Exception:
        pass
    return None


def _open_source(path: Optional[Path]) -> Optional[Image.Image]:
    if path is None:
        return None
    try:
        st = path.stat()
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
        hit = _SRC_CACHE.get("key")
        if hit == key and _SRC_CACHE.get("img") is not None:
            return _SRC_CACHE["img"]
        with Image.open(path) as im:
            img = im.convert("RGB")
        _SRC_CACHE.clear()
        _SRC_CACHE["key"] = key
        _SRC_CACHE["img"] = img
        return img
    except Exception:
        log.debug("open wallpaper source failed: %s", path, exc_info=True)
        return None


def _fit_cover(src: Image.Image, tw: int, th: int) -> Image.Image:
    iw, ih = src.size
    scale = max(tw / max(1, iw), th / max(1, ih))
    nw, nh = max(tw, int(math.ceil(iw * scale))), max(th, int(math.ceil(ih * scale)))
    img = src.resize((nw, nh), Image.Resampling.LANCZOS)
    l = (nw - tw) // 2
    t = (nh - th) // 2
    return img.crop((l, t, l + tw, t + th))


def _fit_contain(src: Image.Image, tw: int, th: int, bg: tuple[int, int, int]) -> Image.Image:
    iw, ih = src.size
    scale = min(tw / max(1, iw), th / max(1, ih))
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    img = src.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (tw, th), bg)
    canvas.paste(img, ((tw - nw) // 2, (th - nh) // 2))
    return canvas


def _paint_canvas(src: Image.Image, tw: int, th: int, style: int, tile: bool,
                  bg: tuple[int, int, int]) -> Image.Image:
    """按 Windows 桌面显示方式把壁纸铺满 tw×th 画布。"""
    if tile:
        canvas = Image.new("RGB", (tw, th), bg)
        iw, ih = src.size
        if iw > 0 and ih > 0:
            for y in range(0, th, ih):
                for x in range(0, tw, iw):
                    canvas.paste(src, (x, y))
        return canvas
    if style == 2:  # 拉伸
        return src.resize((tw, th), Image.Resampling.LANCZOS)
    if style == 6:  # 适应
        return _fit_contain(src, tw, th, bg)
    if style in (10, 22):  # 填充 / 跨屏（跨屏在多屏时按整块虚拟屏填充近似）
        return _fit_cover(src, tw, th)
    # 居中（0）及其它未知值：原尺寸居中，超出裁切
    canvas = Image.new("RGB", (tw, th), bg)
    iw, ih = src.size
    canvas.paste(src, ((tw - iw) // 2, (th - ih) // 2))
    return canvas


def _desktop_canvas() -> Optional[tuple[Image.Image, int, int]]:
    """返回 (虚拟屏幕范围的壁纸 RGB 图, left, top)；不可用时返回 None。"""
    m = _win_metrics()
    if m is None:
        return None
    vl, vt, vw, vh, pw, ph = m
    info = _desktop_info()
    single = (abs(vw - pw) <= 2 and abs(vh - ph) <= 2 and vl == 0 and vt == 0)
    transcoded = _transcoded_path() if single else None
    wp_path = Path(info["wallpaper"]) if info.get("wallpaper") else None
    src_path = transcoded or wp_path or (_transcoded_path() if not single else None)
    src = _open_source(src_path)
    if src is None:
        if info["bg"] == (0, 0, 0):
            return None
        # 纯色壁纸：直接返回桌面底色画布
    try:
        mtime = int(src_path.stat().st_mtime_ns) if src_path is not None else 0
    except Exception:
        mtime = 0
    key = (str(src_path) if src_path else "", mtime, info["style"], bool(info["tile"]), info["bg"],
           vl, vt, vw, vh)
    if _CANVAS_CACHE.get("key") == key and _CANVAS_CACHE.get("img") is not None:
        return _CANVAS_CACHE["img"]
    try:
        if src is None:
            canvas = Image.new("RGB", (vw, vh), info["bg"])
        else:
            canvas = _paint_canvas(src, vw, vh, int(info["style"]), bool(info["tile"]), info["bg"])
    except Exception:
        log.debug("build wallpaper canvas failed", exc_info=True)
        return None
    _CANVAS_CACHE.clear()
    _CANVAS_CACHE["key"] = key
    _CANVAS_CACHE["img"] = (canvas, vl, vt)
    return canvas, vl, vt


def _model_region(x: int, y: int, w: int, h: int) -> Optional[Image.Image]:
    if w <= 0 or h <= 0:
        return None
    try:
        got = _desktop_canvas()
        if got is None:
            return None
        canvas, vl, vt = got
        cw, ch = canvas.size
        out = Image.new("RGB", (w, h), (0, 0, 0))
        sx0, sy0 = max(int(x), vl), max(int(y), vt)
        sx1, sy1 = min(int(x) + w, vl + cw), min(int(y) + h, vt + ch)
        if sx1 <= sx0 or sy1 <= sy0:
            return None
        piece = canvas.crop((sx0 - vl, sy0 - vt, sx1 - vl, sy1 - vt))
        out.paste(piece, (sx0 - int(x), sy0 - int(y)))
        return out
    except Exception:
        log.debug("_model_region failed", exc_info=True)
        return None


def wallpaper_region(x: int, y: int, w: int, h: int) -> Optional[Image.Image]:
    """取屏幕矩形 (x, y, w, h) 下方的真实壁纸 RGB 图；拿不到时返回 None。

    先尝试从壁纸宿主实时抓取（兼容动态 / 第三方壁纸），失败再退回壁纸文件模型。
    """
    if w <= 0 or h <= 0:
        return None
    img = _capture_region(int(x), int(y), int(w), int(h))
    if img is not None:
        return img
    return _model_region(int(x), int(y), int(w), int(h))


def clear_cache() -> None:
    """测试或壁纸切换后丢弃缓存。"""
    _CANVAS_CACHE.clear()
    _SRC_CACHE.clear()
    _CAP.update(key=None, t=0.0, img=None)
    _free_dib()


def composite_on_wallpaper(img: Image.Image, x: int, y: int, key_rgb: tuple[int, int, int] = (0, 0, 0),
                           cutoff: int = ALPHA_CUTOFF) -> Optional[Image.Image]:
    """把 RGBA 画面与窗口下方壁纸预合成，返回可直接交给颜色键窗口的 RGB 图。

    - alpha ≥ cutoff 的像素：输出“壁纸 + 画面”的真实混合色（半透明阴影、辉光、
      抗锯齿边缘因此保留正确颜色，不会再出现黑边/硬边）；
    - alpha < cutoff 的像素：输出键色（完全透明，透出真实壁纸）；
    - 若拿不到壁纸，返回 None，由调用方回退到旧的黑底 paste 方案。
    """
    if img is None:
        return None
    try:
        if img.mode != "RGBA":
            img = img.convert("RGBA")
        w, h = img.size
        wall = wallpaper_region(int(x), int(y), w, h)
        if wall is None:
            return None
        comp = Image.alpha_composite(wall.convert("RGBA"), img).convert("RGB")
        a = img.getchannel("A")
        mask = a.point(lambda v: 255 if v >= cutoff else 0)
        # 颜色键碰撞保底：仅当不透明像素的合成色恰好等于键色时才抬 1 级（红通道），
        # 避免“黑壁纸 + 黑画面”被误判为透明；不做全局 lighter，防止给所有近黑像素
        # 染上一层红晕（在半透明阴影边缘表现为偏红的脏边）。
        key = tuple(key_rgb[:3])
        if key == (0, 0, 0):
            pix = comp.load()
            mask_data = mask.load()
            for yy in range(h):
                for xx in range(w):
                    if mask_data[xx, yy] and pix[xx, yy] == (0, 0, 0):
                        pix[xx, yy] = (1, 0, 0)
        out = Image.new("RGB", (w, h), key_rgb)
        out.paste(comp, (0, 0), mask)
        return out
    except Exception:
        log.debug("composite_on_wallpaper failed", exc_info=True)
        return None
