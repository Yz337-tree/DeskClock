# -*- coding: utf-8 -*-
"""Win32 逐像素透明分层窗口（UpdateLayeredWindow）封装。

Tk 的 ``-transparentcolor`` 只能做“颜色键”透明：半透明阴影 / 抗锯齿边缘
与键色混合后会变成不透明深色描边，在桌面上表现为一圈黑边。这里改用
``WS_EX_LAYERED`` + ``UpdateLayeredWindow`` 直接提交预乘 alpha 的 32 位位图，
让阴影、圆角和发光都能真正渐变到透明，边缘平滑且没有色边。

仅依赖 ctypes + Pillow；非 Windows 或失败时返回 False，调用方可回退到旧渲染路径。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
from typing import Optional

from PIL import Image, ImageChops

log = logging.getLogger("deskclock.layer")

IS_WINDOWS = os.name == "nt"

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_NOREDRAW = 0x0008

if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
            ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
            ("SourceConstantAlpha", ctypes.c_byte), ("AlphaFormat", ctypes.c_byte),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wt.LONG), ("y", wt.LONG)]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", wt.LONG), ("cy", wt.LONG)]

    _user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowPos.argtypes = [
        wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    _user32.SetWindowPos.restype = wt.BOOL
    _user32.GetDC.argtypes = [wt.HWND]
    _user32.GetDC.restype = wt.HDC
    _user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.UpdateLayeredWindow.argtypes = [
        wt.HWND, wt.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
        wt.HDC, ctypes.POINTER(_POINT), wt.COLORREF, ctypes.POINTER(_BLENDFUNCTION), wt.DWORD,
    ]
    _user32.UpdateLayeredWindow.restype = wt.BOOL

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


def ensure_layered_style(hwnd: int) -> bool:
    """确保窗口带 WS_EX_LAYERED（不改动其它扩展样式）。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        style = int(_user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        if style & WS_EX_LAYERED:
            return True
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
        _user32.SetWindowPos(
            hwnd, 0, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return True
    except Exception:
        log.debug("ensure_layered_style failed", exc_info=True)
        return False


def reset_layered_for_update(hwnd: int) -> bool:
    """从 SetLayeredWindowAttributes 切回 UpdateLayeredWindow。

    微软要求调用过 SetLayeredWindowAttributes 后，先清除再重设 WS_EX_LAYERED，
    否则后续 UpdateLayeredWindow 会以 ERROR_INVALID_PARAMETER 失败。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        style = int(_user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style & ~WS_EX_LAYERED)
        _user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
        _user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        return True
    except Exception:
        log.debug("reset_layered_for_update failed", exc_info=True)
        return False


def _premultiplied_bgra(img: Image.Image, alpha: float, shield: bool) -> Optional[bytes]:
    """把 RGBA 图转成预乘 alpha 的 BGRA 字节流。

    shield=True 时把完全透明像素的 alpha 抬到 1/255（肉眼不可见），
    这样整块窗口矩形都能接收鼠标事件，保持与旧颜色键窗口一致的点击/拖动热区。
    """
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    w, h = img.size
    if w <= 0 or h <= 0:
        return None
    r, g, b, a = img.split()
    alpha = max(0.0, min(1.0, float(alpha)))
    if alpha < 0.999:
        a = a.point(lambda v: int(v * alpha + 0.5))
    if shield:
        a_out = a.point(lambda v: 1 if v == 0 else v)
    else:
        a_out = a
    rp = ImageChops.multiply(r, a)
    gp = ImageChops.multiply(g, a)
    bp = ImageChops.multiply(b, a)
    return Image.merge("RGBA", (rp, gp, bp, a_out)).tobytes("raw", "BGRA")


def _raw_premultiplied_bgra(img: Image.Image, shield: bool) -> Optional[bytes]:
    """把**已经是预乘 alpha** 的 RGBA 图直接转成 BGRA 字节流（不再乘一次 alpha）。"""
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    w, h = img.size
    if w <= 0 or h <= 0:
        return None
    r, g, b, a = img.split()
    if shield:
        a = a.point(lambda v: 1 if v == 0 else v)
    return Image.merge("RGBA", (r, g, b, a)).tobytes("raw", "BGRA")


class _Surface:
    """复用的 GDI 承载面：屏幕 DC + 内存 DC + DIBSection，避免每帧创建/销毁内核对象。"""

    def __init__(self) -> None:
        self.hdc_screen = None
        self.hdc_mem = None
        self.hbmp = None
        self.old_obj = None
        self.bits = ctypes.c_void_p()
        self.w = 0
        self.h = 0

    def ensure(self, w: int, h: int) -> bool:
        if self.hdc_screen is None:
            self.hdc_screen = _user32.GetDC(None)
            if not self.hdc_screen:
                return False
        if self.hdc_mem is None:
            self.hdc_mem = _gdi32.CreateCompatibleDC(self.hdc_screen)
            if not self.hdc_mem:
                return False
        if self.hbmp is not None and self.w == w and self.h == h and self.bits:
            return True
        self.release_bitmap()
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # 负高度 = 自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(self.hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits:
            if hbmp:
                _gdi32.DeleteObject(hbmp)
            return False
        old = _gdi32.SelectObject(self.hdc_mem, hbmp)
        self.hbmp = hbmp
        self.old_obj = old
        self.bits = bits
        self.w = w
        self.h = h
        return True

    def release_bitmap(self) -> None:
        try:
            if self.hdc_mem and self.old_obj:
                _gdi32.SelectObject(self.hdc_mem, self.old_obj)
        except Exception:
            pass
        try:
            if self.hbmp:
                _gdi32.DeleteObject(self.hbmp)
        except Exception:
            pass
        self.hbmp = None
        self.old_obj = None
        self.bits = ctypes.c_void_p()
        self.w = 0
        self.h = 0

    def close(self) -> None:
        self.release_bitmap()
        try:
            if self.hdc_mem:
                _gdi32.DeleteDC(self.hdc_mem)
        except Exception:
            pass
        try:
            if self.hdc_screen:
                _user32.ReleaseDC(None, self.hdc_screen)
        except Exception:
            pass
        self.hdc_mem = None
        self.hdc_screen = None


_SURFACE = _Surface()


def update_layered_window(hwnd: int, image: Image.Image, x: int, y: int,
                          alpha: float = 1.0, shield: bool = True,
                          premultiplied: bool = False) -> bool:
    """把 RGBA 图像以逐像素透明方式提交到窗口（x, y 为屏幕坐标）。

    成功后窗口内容完全由该位图决定；调用方不要再对该窗口调用 Tk 的
    ``-alpha`` / ``-transparentcolor``（会重置分层属性，清掉位图）。
    ``premultiplied=True`` 表示 image 的 RGB 已按 alpha 预乘（例如由
    PrintWindow 抓取的图标层），直接提交而不再做第二次预乘。
    GDI 承载面（内存 DC + DIBSection）按尺寸复用，连续翻页/秒刷新不再反复创建内核对象。
    """
    if not IS_WINDOWS or not hwnd or image is None:
        return False
    if not ensure_layered_style(hwnd):
        return False
    if premultiplied:
        data = _raw_premultiplied_bgra(image, shield)
    else:
        data = _premultiplied_bgra(image, alpha, shield)
    if not data:
        return False
    w, h = image.size
    try:
        if not _SURFACE.ensure(w, h):
            return False
        ctypes.memmove(_SURFACE.bits, data, len(data))
        pt_dst = _POINT(int(x), int(y))
        size = _SIZE(w, h)
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        ok = _user32.UpdateLayeredWindow(
            hwnd, _SURFACE.hdc_screen, ctypes.byref(pt_dst), ctypes.byref(size),
            _SURFACE.hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA,
        )
        if not ok:
            log.debug("UpdateLayeredWindow failed err=%s", ctypes.get_last_error())
        return bool(ok)
    except Exception:
        log.debug("update_layered_window failed", exc_info=True)
        return False
