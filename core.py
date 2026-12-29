# -*- coding: utf-8 -*-
"""DeskClock 核心层：配置、待办存储、日期/农历格式化、Win32 能力封装。

不依赖 tkinter，可单独导入做单元测试。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import queue
import re
import socket
import sys
import threading
import time
import uuid
import winreg
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional

from dc_meta import (
    DATE_ALIGN_KEYS, DATE_FONT_KEYS, DATE_SIZE_DEFAULT, DATE_SIZE_MAX, DATE_SIZE_MIN,
    FONT_KEYS, THEME_META, theme_meta,
)
from dc_paths import APP_DIR, RES_DIR

# 源码运行时 BASE_DIR 即项目目录；打包后为 exe 所在目录（data/ 随之落在这里）
BASE_DIR = APP_DIR
_VENDOR = RES_DIR / "vendor"
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

DATA_DIR = Path(os.environ.get("DESKCLOCK_DATA_DIR") or (BASE_DIR / "data"))
CONFIG_PATH = DATA_DIR / "config.json"
TASKS_PATH = DATA_DIR / "tasks.json"
TIMERS_PATH = DATA_DIR / "timers.json"
LOG_PATH = DATA_DIR / "deskclock.log"

APP_TITLE = "桌面时钟 DeskClock"
HOTKEY_TASKS_LABEL = "Ctrl+Alt+T"
HOTKEY_SETTINGS_LABEL = "Ctrl+Alt+C"
HOTKEY_DEFAULTS = {1: HOTKEY_TASKS_LABEL, 2: HOTKEY_SETTINGS_LABEL}

# 日期自定义模板
DATE_TEMPLATE_DEFAULT = "{YYYY}-{MM}-{DD} {WW}"
DATE_TEMPLATE_MAX = 48

# “外观方案 / 历史 / 导入导出”共享的外观字段（顺序固定，便于比较与展示）
APPEARANCE_KEYS = (
    "theme", "font", "size_pct", "alpha", "fg_alpha", "bg_alpha", "text_color", "accent_color", "card",
    "show_seconds", "use_24h", "show_date", "show_timer_badges", "show_weekday", "show_lunar",
    "date_format", "date_template", "date_size", "date_align", "date_font",
    "date_color", "date_alpha", "date_pill", "timer_badge_size", "timer_badge_alpha",
    "timer_badge_text_alpha", "todo_entry_solid_always",
)

# 按主题分别记忆的“皮肤样式”字段：切换主题时这些字段会先保存到旧主题、切回时再恢复。
# 覆盖风格页的全部样式（字体 / 大小 / 三项透明度 / 数字颜色 / 强调色 / 翻页牌）与日期样式（效果），
# 每套皮肤的修改各自保留；内容显示项（秒 / 24 小时 / 日期格式模板等）是全局偏好，不随主题记忆。
THEME_STYLE_KEYS = (
    "font", "size_pct", "alpha", "fg_alpha", "bg_alpha", "text_color", "accent_color", "card",
    "date_size", "date_align", "date_font", "date_color", "date_alpha", "date_pill",
)

HISTORY_LIMIT = 12
PRESET_LIMIT = 12
PRESET_NAME_MAX = 16

# 可自定义的按键名 -> 虚拟键码（只收录适合做全局热键的键）
_HOTKEY_KEYS = {
    "BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "SHIFT": 0x10, "CTRL": 0x11, "ALT": 0x12,
    "PAUSE": 0x13, "CAPSLOCK": 0x14, "ESC": 0x1B, "SPACE": 0x20, "PGUP": 0x21, "PGDN": 0x22,
    "END": 0x23, "HOME": 0x24, "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28,
    "INS": 0x2D, "DEL": 0x2E,
    "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34, "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
}
for _i in range(1, 13):
    _HOTKEY_KEYS[f"F{_i}"] = 0x6F + _i


def parse_hotkey(text: Any) -> Optional[tuple[int, int]]:
    """把 "Ctrl+Alt+T" 解析为 (mods, vk)；无效返回 None。"""
    if not isinstance(text, str):
        return None
    tokens = [t.strip().upper() for t in text.split("+") if t.strip()]
    if not tokens:
        return None
    mods = 0
    key = None
    for token in tokens:
        if token in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif token == "ALT":
            mods |= MOD_ALT
        elif token == "SHIFT":
            mods |= 0x0004  # MOD_SHIFT
        elif token in ("WIN", "SUPER", "META"):
            mods |= 0x0008  # MOD_WIN
        elif len(token) == 1 and "A" <= token <= "Z":
            key = ord(token)
        else:
            key = _HOTKEY_KEYS.get(token)
            if key is None:
                return None
    if key is None or not mods:
        return None
    return mods, key


def format_hotkey(mods: int, vk: int) -> str:
    parts = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & 0x0004:
        parts.append("Shift")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & 0x0008:
        parts.append("Win")
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        parts.append(chr(vk))
    elif 0x70 <= vk <= 0x7B:
        parts.append(f"F{vk - 0x6F}")
    else:
        rev = {v: k for k, v in _HOTKEY_KEYS.items()}
        parts.append(rev.get(vk, f"#{vk}").title())
    return "+".join(parts)


# ---------------------------------------------------------------------------
# Win32 常量与函数声明
# ---------------------------------------------------------------------------
IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    WS_POPUP = 0x80000000
    WS_CHILD = 0x40000000
    WS_CAPTION = 0x00C00000
    WS_THICKFRAME = 0x00040000
    WS_MAXIMIZE = 0x01000000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    WS_EX_LAYERED = 0x00080000
    WS_EX_NOACTIVATE = 0x08000000
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020
    SWP_NOOWNERZORDER = 0x0200
    HWND_TOP = 0
    GW_HWNDPREV = 3
    GW_HWNDNEXT = 2
    SWP_NOREDRAW = 0x0008
    SPI_GETWORKAREA = 0x0030
    WM_HOTKEY = 0x0312
    WM_QUIT = 0x0012
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_NOREPEAT = 0x4000
    ERROR_ALREADY_EXISTS = 183
    LWA_ALPHA = 0x00000002

    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowPos.argtypes = [
        wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wt.BOOL
    user32.WindowFromPoint.argtypes = [wt.POINT]
    user32.WindowFromPoint.restype = wt.HWND
    user32.GetParent.argtypes = [wt.HWND]
    user32.GetParent.restype = wt.HWND
    user32.SetParent.argtypes = [wt.HWND, wt.HWND]
    user32.SetParent.restype = wt.HWND
    user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD]
    user32.SetLayeredWindowAttributes.restype = wt.BOOL
    user32.RedrawWindow.argtypes = [wt.HWND, ctypes.c_void_p, wt.HRGN, wt.UINT]
    user32.RedrawWindow.restype = wt.BOOL
    user32.GetShellWindow.argtypes = []
    user32.GetShellWindow.restype = wt.HWND
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
    user32.GetWindow.restype = wt.HWND
    user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user32.GetAncestor.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
    user32.IsIconic.argtypes = [wt.HWND]
    user32.IsIconic.restype = wt.BOOL
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetWindowRect.restype = wt.BOOL
    user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user32.MonitorFromWindow.restype = wt.HANDLE
    user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
    user32.GetMonitorInfoW.restype = wt.BOOL
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    user32.RegisterHotKey.restype = wt.BOOL
    user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel32.GetCurrentThreadId.restype = wt.DWORD
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    # 桌面图标避让：读取资源管理器桌面 SysListView32 的图标矩形 + 窗口区域挖洞
    user32.FindWindowExW.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowExW.restype = wt.HWND
    user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
    user32.ClientToScreen.restype = wt.BOOL
    user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
    user32.SetWindowRgn.restype = ctypes.c_int
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
    user32.EnumWindows.restype = wt.BOOL
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.VirtualAllocEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD]
    kernel32.VirtualAllocEx.restype = ctypes.c_void_p
    kernel32.VirtualFreeEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
    kernel32.VirtualFreeEx.restype = wt.BOOL
    kernel32.WriteProcessMemory.argtypes = [
        wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.WriteProcessMemory.restype = wt.BOOL
    kernel32.ReadProcessMemory.argtypes = [
        wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.ReadProcessMemory.restype = wt.BOOL
    gdi32.CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.CreateRectRgn.restype = wt.HRGN
    gdi32.CombineRgn.argtypes = [wt.HRGN, wt.HRGN, wt.HRGN, ctypes.c_int]
    gdi32.CombineRgn.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteObject.restype = wt.BOOL
    user32.CallWindowProcW.argtypes = [ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostMessageW.restype = wt.BOOL


# ---------------------------------------------------------------------------
# 把时钟真正“钉”在桌面：Win+D / 显示桌面会对所有顶层窗口发最小化或隐藏消息，
# 单纯靠 250ms 巡检事后恢复会被反复收起。这里在窗口过程层面拦掉这些消息。
# ---------------------------------------------------------------------------
_WM_SYSCOMMAND = 0x0112
_SC_MINIMIZE = 0xF020
_WM_WINDOWPOSCHANGING = 0x0046
_WM_SHOWWINDOW = 0x0018
_WM_SIZE = 0x0005
_SIZE_MINIMIZED = 1
_SWP_HIDEWINDOW = 0x0080
_SWP_SHOWWINDOW = 0x0040
_GWLP_WNDPROC = -4
_WM_APP = 0x8000  # 自定义“异步恢复窗口”消息（WM_APP 以上由应用自定义）


class _WINDOWPOS(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND), ("hwndInsertAfter", wt.HWND),
        ("x", ctypes.c_int), ("y", ctypes.c_int), ("cx", ctypes.c_int), ("cy", ctypes.c_int),
        ("flags", ctypes.c_uint),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_pin_old: dict[int, int] = {}
_pin_hwnds: dict[int, int] = {}  # 内部包装窗口句柄 -> 安装钩子的顶层 Tk 窗口句柄
_pin_callbacks: dict[int, object] = {}
_pin_allow_hide = [False]


def set_pin_allow_hide(allow: bool) -> None:
    """托盘主动「隐藏时钟」时临时放行隐藏消息，其余时间一律拦截。"""
    _pin_allow_hide[0] = bool(allow)


def _request_pin_restore(hwnd) -> None:
    """异步请求还原被系统最小化的时钟窗口（去重，避免在窗口过程内重入）。

    旧实现直接在 WM_SIZE(SIZE_MINIMIZED) 里同步 ShowWindow(SW_RESTORE)：
    在窗口过程内部重入显示/还原，Win+D 最小化动画期间会与系统反复拉扯导致抖动。
    这里只投递一条自定义消息，等当前消息处理完、回到消息循环后再还原窗口；
    同一窗口已有待处理请求时不重复投递。
    """
    try:
        h = int(hwnd or 0)
        if not h:
            return
        if user32.IsWindowVisible(h) and not user32.IsIconic(h):
            return
        if h in _pin_restore_pending:
            return
        _pin_restore_pending.add(h)
        if not user32.PostMessageW(h, _WM_APP + 0x51, 0, 0):
            _pin_restore_pending.discard(h)
    except Exception:
        logging.debug("_request_pin_restore failed", exc_info=True)


_pin_restore_pending: set[int] = set()


def _pinned_window_proc(hwnd, msg, wp, lp):
    # 子类化的是 Tk 的内部包装窗口，“包装窗口 -> 顶层窗口”的映射由 pin_window_visible 记录。
    hw = int(hwnd or 0)
    old = _pin_old.get(_pin_hwnds.get(hw, hw), 0)
    if not old:
        return 0
    try:
        if msg == _WM_APP + 0x51:
            _pin_restore_pending.discard(hw)
            try:
                if not _pin_allow_hide[0] and user32.IsIconic(hw):
                    user32.ShowWindow(hw, 9)  # SW_RESTORE
            except Exception:
                pass
            return 0
        if not _pin_allow_hide[0]:
            if msg == _WM_SYSCOMMAND and (int(wp) & 0xFFF0) == _SC_MINIMIZE:
                return 0
            if msg == _WM_WINDOWPOSCHANGING:
                pos = ctypes.cast(lp, ctypes.POINTER(_WINDOWPOS))
                if pos and pos.contents.flags & _SWP_HIDEWINDOW:
                    pos.contents.flags = (pos.contents.flags & ~_SWP_HIDEWINDOW) | _SWP_SHOWWINDOW
            if msg == _WM_SHOWWINDOW and not int(wp):
                return 0
            if msg == _WM_SIZE and int(wp) == _SIZE_MINIMIZED:
                # ShowWindow(SW_MINIMIZE) 不走 SYSCOMMAND。旧实现在这里同步调用
                # ShowWindow(SW_RESTORE)，在窗口过程内重入显示/还原，Win+D 最小化动画
                # 期间会与系统反复拉扯产生抖动；改为投递一次异步恢复请求（去重），
                # 让当前消息先正常返回，再在下一轮消息循环里还原窗口。
                _request_pin_restore(hwnd)
                return 0
    except Exception:
        pass
    return int(user32.CallWindowProcW(old, hwnd, msg, wp, lp))


def pin_window_visible(hwnd: int) -> bool:
    """安装窗口过程钩子，使 Win+D 无法把该窗口最小化 / 隐藏。"""
    if not IS_WINDOWS or not hwnd:
        return False
    h = int(hwnd)
    # 传入的是 Tk 的内部包装窗口（TkTopLevel 的父窗口）：真正的顶层窗口是 GetParent(包装窗口)
    # 或包装窗口本身；钩子装在顶层窗口上才会收到 WM_SYSCOMMAND / WM_WINDOWPOSCHANGING。
    target = h
    try:
        if get_window_class(h) == "TkChild":
            parent = int(user32.GetParent(h) or 0)
            if parent:
                target = parent
    except Exception:
        target = h
    if target in _pin_old:
        _pin_hwnds[h] = target
        return True
    try:
        old = int(user32.GetWindowLongPtrW(target, _GWLP_WNDPROC))
        if not old:
            return False
        cb = _WNDPROC(_pinned_window_proc)
        ptr = ctypes.cast(cb, ctypes.c_void_p).value
        if not user32.SetWindowLongPtrW(target, _GWLP_WNDPROC, ptr):
            return False
        _pin_old[target] = old
        _pin_hwnds[h] = target
        _pin_callbacks[target] = cb
        return True
    except Exception:
        logging.debug("pin_window_visible failed", exc_info=True)
        return False


def set_dpi_awareness() -> None:
    """必须在创建任何 Tk 窗口之前调用，避免 150% 缩放下位图被系统二次拉伸。"""
    if not IS_WINDOWS:
        return
    try:
        # PER_MONITOR_AWARE_V2 = -4
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_dpi_scale() -> float:
    if not IS_WINDOWS:
        return 1.0
    try:
        dpi = int(user32.GetDpiForSystem())
        if dpi > 0:
            return max(1.0, min(3.0, dpi / 96.0))
    except Exception:
        pass
    return 1.0


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def get_work_area() -> tuple[int, int, int, int]:
    """返回主屏工作区 (left, top, right, bottom)，物理像素。"""
    if IS_WINDOWS:
        rc = _RECT()
        try:
            if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rc), 0) and rc.right > rc.left:
                return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
        except Exception:
            pass
        return 0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
    return 0, 0, 1920, 1080


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", ctypes.c_wchar * 32),
    ]


def list_monitors() -> list[dict[str, Any]]:
    """枚举当前所有显示器，主屏排第一，其余按坐标从左到右排序。

    返回项：{"id": 设备名, "label": "主屏"/"副屏 1", "primary": bool,
             "rect": (l, t, r, b), "work": (l, t, r, b), "width": int, "height": int}
    """
    raw: list[dict[str, Any]] = []
    if IS_WINDOWS:
        try:
            @ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)
            def _cb(hmon, _hdc, _lprc, _lparam):
                mi = _MONITORINFOEXW()
                mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
                try:
                    if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        rect = (int(mi.rcMonitor.left), int(mi.rcMonitor.top),
                                int(mi.rcMonitor.right), int(mi.rcMonitor.bottom))
                        work = (int(mi.rcWork.left), int(mi.rcWork.top),
                                int(mi.rcWork.right), int(mi.rcWork.bottom))
                        if work[2] <= work[0] or work[3] <= work[1]:
                            work = rect
                        dev = (mi.szDevice or "").strip() or f"display{len(raw) + 1}"
                        raw.append({
                            "id": dev, "primary": bool(mi.dwFlags & 1),
                            "rect": rect, "work": work,
                        })
                except Exception:
                    logging.debug("monitor info failed", exc_info=True)
                return True

            user32.EnumDisplayMonitors(None, None, _cb, 0)
        except Exception:
            logging.debug("EnumDisplayMonitors failed", exc_info=True)
    if not raw:
        w, h = (int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))) if IS_WINDOWS else (1920, 1080)
        raw = [{"id": "primary", "primary": True, "rect": (0, 0, w, h), "work": get_work_area()}]

    raw.sort(key=lambda m: (0 if m["primary"] else 1, m["rect"][0], m["rect"][1]))
    result: list[dict[str, Any]] = []
    secondary = 0
    for m in raw:
        if m["primary"]:
            label = "主屏"
        else:
            secondary += 1
            label = f"副屏 {secondary}"
        r = m["rect"]
        result.append({
            "id": m["id"], "label": label, "primary": bool(m["primary"]),
            "rect": m["rect"], "work": m["work"],
            "width": r[2] - r[0], "height": r[3] - r[1],
        })
    # 设备名去重，避免极端情况下两个条目同 id 导致切换失效
    seen: set[str] = set()
    for i, m in enumerate(result):
        if m["id"] in seen:
            m["id"] = f"{m['id']}#{i}"
        seen.add(m["id"])
    return result


def get_cursor_pos() -> tuple[int, int]:
    if IS_WINDOWS:
        pt = wt.POINT()
        try:
            if user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y)
        except Exception:
            pass
    return 0, 0


def left_button_down() -> bool:
    """鼠标左键当前是否按下（用于识别桌面图标拖动，不依赖本进程窗口焦点）。"""
    if not IS_WINDOWS:
        return False
    try:
        return bool(user32.GetAsyncKeyState(0x01) & 0x8000)
    except Exception:
        return False


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


def is_foreground_fullscreen(exclude: tuple[int, ...] = ()) -> bool:
    """前台窗口是否为真正的全屏应用（游戏/视频/演示/全屏浏览器等）。

    注意：任务栏自动隐藏时，普通最大化窗口同样铺满整块屏幕；如果只按尺寸判断，
    用户每次最大化/切换普通窗口都会误判为全屏，导致时钟反复收起、弹出（闪烁）。
    因此额外要求：窗口不是带标题栏/边框的标准最大化窗口，且没有超出显示器边界
    （标准最大化窗口的四边会比显示器多出约 8px 的透明缩放边框）。
    """
    if not IS_WINDOWS:
        return False
    try:
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return False
        root = int(user32.GetAncestor(hwnd, 2) or hwnd)  # GA_ROOT
        excl = {int(x) for x in exclude}
        if hwnd in excl or root in excl:
            return False
        target = root
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(target, cls, 128)
        if cls.value in (
            "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
            "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow_WASDK",
            "MultitaskingViewFrame", "ForegroundStaging",
            # Win+D / 显示桌面后前台会落到桌面外壳与图标列表上：它们铺满整屏但不是全屏应用，
            # 不能因此误判为“前台全屏”把时钟暂停藏起来
            "SHELLDLL_DefView", "SysListView32", "FolderView", "DV2ControlHost",
        ):
            return False
        # 沿父链上溯：任何一级属于桌面外壳（Progman / WorkerW / 桌面图标列表）都不算全屏应用
        try:
            shell = int(user32.GetShellWindow() or 0)
            p = target
            for _ in range(10):
                if not p:
                    break
                if shell and p == shell:
                    return False
                pc = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(p, pc, 128)
                if pc.value in ("Progman", "WorkerW", "SHELLDLL_DefView", "SysListView32"):
                    return False
                p = int(user32.GetParent(p) or 0)
        except Exception:
            pass
        if not user32.IsWindowVisible(target) or user32.IsIconic(target):
            return False
        style = int(user32.GetWindowLongPtrW(target, GWL_STYLE))
        # 标准窗口（带标题栏/可缩放边框）即使被最大化铺满屏幕也不算全屏
        if (style & WS_CAPTION) == WS_CAPTION or (style & WS_THICKFRAME):
            return False
        ex = int(user32.GetWindowLongPtrW(target, GWL_EXSTYLE))
        # 工具窗口 / 不可激活 / 透明浮层（输入法、悬浮球、桌面增强等）不算全屏应用
        if ex & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT):
            return False
        rc = wt.RECT()
        if not user32.GetWindowRect(target, ctypes.byref(rc)):
            return False
        w, h = rc.right - rc.left, rc.bottom - rc.top
        if w < 600 or h < 400:
            return False
        monitor = user32.MonitorFromWindow(target, 2)  # MONITOR_DEFAULTTONEAREST
        if not monitor:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(mi)):
            return False
        ml, mt, mr, mb = mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom
        mw, mh = mr - ml, mb - mt
        # 超出显示器边界（标准最大化窗口的隐形边框）→ 不是全屏
        if rc.left < ml - 6 or rc.top < mt - 6 or rc.right > mr + 6 or rc.bottom > mb + 6:
            return False
        # 允许 8 像素误差；覆盖显示器 97% 以上视为全屏
        return (abs(w - mw) <= 8 and abs(h - mh) <= 8) or (w >= mw * 0.97 and h >= mh * 0.97)
    except Exception:
        logging.debug("fullscreen detection failed", exc_info=True)
        return False


def get_wrapper_hwnd(widget) -> int:
    """Tk 在 Windows 上的顶层包装窗口句柄（winfo_id 沿 GetParent 一路爬到顶层）。

    旧实现只上溯一层，取不到父窗口时回退到 winfo_id 本身；而 winfo_id 通常是
    Toplevel 的内部子窗口（TkChild）——把工具窗口样式 / HWND_TOPMOST 设到子窗口上
    完全无效，导致面板与提醒窗口不能可靠压到其它应用窗口之上。这里改为循环上溯，
    保证拿到真正的顶层窗口（TkTopLevel）。
    """
    if IS_WINDOWS:
        try:
            h = int(widget.winfo_id())
            my_pid = os.getpid()
            for _ in range(6):
                parent = int(user32.GetParent(h) or 0)
                if not parent:
                    break
                # 只上溯到本进程的窗口：TkTopLevel 的 GetParent 可能返回系统桌面窗口
                # (#32769 / Desktop)，继续上溯会把句柄误换成桌面窗口，导致后续的
                # 样式设置与 SetParent 全部作用在错误句柄上。
                if get_window_pid(parent) != my_pid:
                    break
                h = parent
            return h
        except Exception:
            return int(widget.winfo_id())
    return int(widget.winfo_id())


def get_root_window_at(x: int, y: int) -> int:
    """屏幕坐标 (x, y) 处最上层可见窗口的根窗口句柄；没有窗口时返回 0。

    WindowFromPoint 会跳过鼠标穿透（WS_EX_TRANSPARENT / 颜色键透明）的窗口，
    因此当时钟处于穿透态时，这里得到的是它下方真正会接收点击的窗口。
    """
    if not IS_WINDOWS:
        return 0
    try:
        pt = wt.POINT(int(x), int(y))
        h = int(user32.WindowFromPoint(pt) or 0)
        if not h:
            return 0
        root = int(user32.GetAncestor(h, 2) or 0)  # GA_ROOT
        return root or h
    except Exception:
        return 0


def get_window_class(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        if user32.GetClassNameW(hwnd, buf, 128):
            return buf.value
        return ""
    except Exception:
        return ""


def get_window_pid(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    try:
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def is_shell_window(hwnd: int) -> bool:
    """桌面 / 任务栏 / 系统外壳等“桌面层”窗口（不含普通应用窗口）。"""
    return get_window_class(hwnd) in _DESKTOP_IGNORE_CLASSES


def is_window_above(hwnd: int, ref_hwnd: int) -> bool:
    """hwnd 是否在 z 序上位于 ref_hwnd 之上。

    同时从 hwnd 向下（GW_HWNDNEXT）、从 ref_hwnd 向上（GW_HWNDPREV）交替步进：
    两者在 z 序链上无论相距多远，都会在较短的一侧先相遇或先走到链尾。
    桌面层时钟紧贴 Progman，旧实现从时钟一路向上走完整条 z 序链（上百次 GetWindow）
    才能确认“桌面宿主不在时钟之上”，现在 1–2 次调用即可判定。
    """
    if not IS_WINDOWS or not hwnd or not ref_hwnd or int(hwnd) == int(ref_hwnd):
        return False
    try:
        down = int(user32.GetWindow(int(hwnd), GW_HWNDNEXT) or 0)
        up = int(user32.GetWindow(int(ref_hwnd), GW_HWNDPREV) or 0)
        guard = 0
        while guard < 512:
            guard += 1
            if down == int(ref_hwnd) or up == int(hwnd):
                return True
            if not down or not up:
                return False
            down = int(user32.GetWindow(down, GW_HWNDNEXT) or 0)
            up = int(user32.GetWindow(up, GW_HWNDPREV) or 0)
    except Exception:
        pass
    return False


def set_window_ex_style(hwnd: int, add: int = 0, remove: int = 0, refresh: bool = True) -> None:
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        new_style = (style | add) & ~remove
        if new_style == style:
            # 扩展样式没有变化就不调用 SetWindowPos：频繁的 SWP_FRAMECHANGED
            # 会带来整窗重算与闪烁，是悬停/刷新时“窗口抖动”的来源之一。
            return
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_style)
        if refresh:
            # SWP_NOREDRAW：样式变化只需要 DWM 重新合成，不需要整窗重绘，避免悬停/穿透切换时闪一下
            user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_NOREDRAW,
            )
    except Exception:
        logging.debug("set_window_ex_style failed", exc_info=True)


def make_tool_window(widget, no_activate: bool = False) -> int:
    """隐藏任务栏与 Alt+Tab 图标，返回包装窗口句柄。"""
    hwnd = get_wrapper_hwnd(widget)
    add = WS_EX_TOOLWINDOW
    remove = WS_EX_APPWINDOW
    if no_activate:
        add |= WS_EX_NOACTIVATE
    set_window_ex_style(hwnd, add=add, remove=remove)
    return hwnd


def bring_to_front(hwnd: int) -> None:
    """强制把面板放到最上层（比仅用 Tk -topmost 更可靠）。"""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        # 激活窗口，否则鼠标事件可能仍被上一个前台窗口接收
        user32.SetForegroundWindow(hwnd)
        user32.SetWindowPos(
            hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        logging.debug("bring_to_front failed", exc_info=True)


def set_click_through(hwnd: int, enabled: bool) -> None:
    """开启后整个窗口对鼠标透明；关闭后恢复接收鼠标事件。"""
    if enabled:
        set_window_ex_style(hwnd, add=WS_EX_TRANSPARENT)
    else:
        set_window_ex_style(hwnd, remove=WS_EX_TRANSPARENT)


def clear_topmost(hwnd: int) -> None:
    """显式清除 WS_EX_TOPMOST（Tk 的 -topmost False 有时不会立刻生效）。

    注意：HWND_NOTOPMOST 会把“非置顶窗口”直接提到所有普通窗口之上，
    因此只有窗口确实处于置顶状态时才调用，避免无谓的先提顶再沉底。
    """
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        if not (style & WS_EX_TOPMOST):
            return
        user32.SetWindowPos(
            hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0,  # HWND_NOTOPMOST
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER,
        )
    except Exception:
        logging.debug("clear_topmost failed", exc_info=True)


# 落在时钟下方但属于“桌面/系统外壳”的窗口类，不算普通应用窗口
_DESKTOP_IGNORE_CLASSES = frozenset({
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Button", "SysShadow",
    "tooltips_class32", "TaskListThumbnailWnd", "ForegroundStaging", "MultitaskingViewFrame",
})


def _window_below_is_real(h) -> bool:
    """判断 h 是否是时钟下方一个“真正的”应用窗口（会挡住桌面挂件的那种）。

    工具窗口（WS_EX_TOOLWINDOW）通常是桌面小工具/浮动面板，例如另一个桌面时钟、
    系统浮层等，它们和本程序一样处于桌面层，不能算作“时钟跑到了应用窗口上方”；
    最小化窗口（IsIconic）同样被忽略。
    """
    try:
        if not user32.IsWindowVisible(h) or user32.IsIconic(h):
            return False
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(h, cls, 128)
        if cls.value in _DESKTOP_IGNORE_CLASSES:
            return False
        ex = int(user32.GetWindowLongPtrW(h, GWL_EXSTYLE))
        if ex & WS_EX_TOOLWINDOW:
            return False
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value == os.getpid():
            return False  # 自己的面板/菜单不算
        rc = wt.RECT()
        if not user32.GetWindowRect(h, ctypes.byref(rc)):
            return False
        w, hh = rc.right - rc.left, rc.bottom - rc.top
        if w < 60 or hh < 30:
            return False
        # 完全在虚拟屏幕之外（例如 -32000 的隐藏/最小化窗口）不算
        if rc.right <= -10000 or rc.bottom <= -10000 or rc.left >= 32000 or rc.top >= 32000:
            return False
        return True
    except Exception:
        return False


def wallpaper_attach_layout() -> tuple[int, int, bool]:
    """返回（父窗口、图标层、是否 RaisedDesktop）。

    Win11 24H2 的 RaisedDesktop 中，DefView 与壁纸 WorkerW 都是 Progman 的子窗口。
    此时挂件必须作为 **Progman 的分层子窗口** 插在 DefView 与 WorkerW 之间；
    直接挂到 WorkerW 虽然 GetParent/IsWindowVisible 都正常，实际却不会参与合成。
    """
    if not IS_WINDOWS:
        return 0, 0, False
    try:
        progman = int(user32.FindWindowW("Progman", None) or 0)
        defview = int(user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None) or 0) if progman else 0
        if progman and defview:
            return progman, defview, True
        host = wallpaper_host_window()
        return (host, 0, False) if host else (0, 0, False)
    except Exception:
        return 0, 0, False


def wallpaper_colorkey_required(hwnd: int) -> bool:
    """当前挂件是否必须使用 SetLayeredWindowAttributes/颜色键绘制。

    RaisedDesktop 的 Progman 带 WS_EX_NOREDIRECTIONBITMAP，UpdateLayeredWindow
    返回成功也不保证像素被合成；此模式改用 Tk PhotoImage + 颜色键分层绘制。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        parent = int(user32.GetParent(hwnd) or 0)
        progman = int(user32.FindWindowW("Progman", None) or 0)
        return bool(parent and progman and parent == progman
                    and user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None))
    except Exception:
        return False


def is_wallpaper_child(hwnd: int) -> bool:
    """是否已成为 Progman / WorkerW 的真实子窗口。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        parent = int(user32.GetParent(hwnd) or 0)
        style = int(user32.GetWindowLongPtrW(hwnd, GWL_STYLE) or 0)
        return bool(parent and style & WS_CHILD and get_window_class(parent) in ("Progman", "WorkerW"))
    except Exception:
        return False


def send_to_desktop_layer(hwnd: int, force: bool = False) -> bool:
    """把挂件插到桌面宿主（Progman）正上方，处于“壁纸之上、普通窗口之下”的桌面层。

    不使用 SetParent 做成 Progman / WorkerW 的子窗口：RaisedDesktop 的子窗口
    无法用 UpdateLayeredWindow（会被 WS_EX_NOREDIRECTIONBITMAP 吞掉），颜色键
    子窗口又有 1-bit 透明、双重 alpha、PrintWindow 自引用等无法根治的问题。
    顶层分层窗口（WS_POPUP + ULW 逐像素透明）+ z 序贴在 Progman 正上方既保留
    完整抗锯齿/半透明质量，也保证普通应用窗口天然盖在时钟之上、Tk 原生事件可用。
    桌面图标避让由应用层（窗口区域挖洞 + 图标叠层）负责，见 deskclock._sync_icon_holes。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        # 兼容历史状态：若窗口仍是 Progman / WorkerW 子窗口，先恢复为普通顶层窗口。
        if is_wallpaper_child(hwnd):
            detach_from_desktop_layer(hwnd)
        # 桌面宿主（Progman / 承载图标的 WorkerW）当前压在时钟上方：说明桌面被
        # “提到前台”（Win11 24H2 RaisedDesktop 在点击桌面 / 拖拽图标 / Win+D 时会把
        # 桌面临时升到 z 序顶部）。此时绝不能把时钟再顶回桌面上方：那样会盖住桌面
        # 自己的框选、拖动影像与图标，而且与系统反复争抢 z 序造成抖动。保持不动，
        # 时钟就自然位于桌面内容之下，像壁纸一样被图标/框选/拖动影像覆盖。
        if desktop_host_above(hwnd):
            return False
        if is_on_desktop_layer(hwnd) and not force:
            # force=True 用于拖动进行中：即使仍算“桌面层”，也要重新插到紧贴 Progman 的
            # 最底部，让桌面自己的拖动影像 / 落点高亮窗口压在时钟之上（壁纸观感）。
            return True
        progman = int(user32.FindWindowW("Progman", None) or 0)
        if not progman:
            return False
        above = int(user32.GetWindow(progman, GW_HWNDPREV) or 0)
        # 桌面处于 z 序顶部（above == 0）时，绝不能退回 HWND_TOP：那会把时钟抬到
        # 所有普通窗口之上（旧实现导致 Win+D / 点击桌面时时钟瞬间跳到最前的“抖动”）。
        # 这里用 Progman 本身作为锚点，把时钟插到桌面宿主正上方、仍低于其它窗口。
        anchor = above if above else progman
        if above == int(hwnd):
            return True
        user32.SetWindowPos(
            hwnd, anchor, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_NOREDRAW,
        )
        return True
    except Exception:
        logging.debug("send_to_desktop_layer failed", exc_info=True)
        return False


def detach_from_desktop_layer(hwnd: int) -> bool:
    """把挂件从壁纸 WorkerW 摘回顶层窗口（切回置顶 / 正常窗口层级时用）。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        parent = int(user32.GetParent(hwnd) or 0)
        if parent and get_window_class(parent) in ("Progman", "WorkerW"):
            # 先恢复为普通顶层窗口样式（去掉 WS_CHILD），再解除父子关系
            style = int(user32.GetWindowLongPtrW(hwnd, GWL_STYLE) or 0)
            if style & WS_CHILD:
                user32.SetWindowLongPtrW(hwnd, GWL_STYLE, (style & ~WS_CHILD) | WS_POPUP)
            set_pin_allow_hide(True)
            try:
                user32.SetParent(hwnd, None)
            finally:
                set_pin_allow_hide(False)
            user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
            # 恢复为独立顶层窗口后，放回 Progman 之上，避免被桌面宿主遮挡
            return True
        return True
    except Exception:
        logging.debug("detach_from_desktop_layer failed", exc_info=True)
        return False


_HOST_CACHE: dict[str, Any] = {"t": 0.0, "hwnd": 0}


def desktop_host_window() -> int:
    """当前承载桌面壁纸 / 图标的顶层窗口：挂有 SHELLDLL_DefView 的 Progman，否则找 WorkerW。

    结果带 1.5 秒缓存：桌面宿主（Progman / WorkerW）只在 explorer 重启等极少数情况下
    变化，而层级巡检每秒要查询多次，旧实现每次都要 FindWindow + FindWindowEx，
    高 DPI 或多显示器环境下是后台 CPU 的稳定开销。
    """
    if not IS_WINDOWS:
        return 0
    try:
        now = time.monotonic()
        cached = int(_HOST_CACHE.get("hwnd") or 0)
        if cached and now - float(_HOST_CACHE.get("t") or 0.0) < 1.5:
            if user32.IsWindow(cached):
                return cached
        progman = int(user32.FindWindowW("Progman", None) or 0)
        if progman and user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None):
            _HOST_CACHE.update(t=now, hwnd=progman)
            return progman
        found: list[int] = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def _cb(hw, _lp):
            c = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hw, c, 64)
            if c.value == "WorkerW" and user32.FindWindowExW(hw, 0, "SHELLDLL_DefView", None):
                found.append(int(hw))
                return False
            return True

        user32.EnumWindows(ctypes.cast(_cb, ctypes.c_void_p), 0)
        result = found[0] if found else progman
        _HOST_CACHE.update(t=now, hwnd=result)
        return result
    except Exception:
        return 0


def wallpaper_host_window() -> int:
    """壁纸宿主 WorkerW：SetParent 的目标，让挂件真正位于壁纸之上、桌面图标之下。

    Windows 10/11 的桌面由 Progman 承载：图标列表是 SHELLDLL_DefView，壁纸画在
    另一个 WorkerW 里（通常是 Progman 的不含 DefView 的 WorkerW 子窗口）。把挂件
    SetParent 到壁纸 WorkerW 后，图标列表天然压在其上、Win+D 也不再单独影响挂件，
    从根本上消除抖动与“图标穿过时钟”的穿帮。
    """
    if not IS_WINDOWS:
        return 0
    try:
        progman = int(user32.FindWindowW("Progman", None) or 0)
        if progman:
            child = int(user32.FindWindowExW(progman, 0, None, None) or 0)
            while child:
                if get_window_class(child) == "WorkerW" and not int(
                    user32.FindWindowExW(child, 0, "SHELLDLL_DefView", None) or 0
                ):
                    return child
                child = int(user32.FindWindowExW(progman, child, None, None) or 0)
        # 兜底：枚举顶层 WorkerW，找不含 DefView 且可见的那个（Win10 早期结构）
        found: list[int] = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def _cb(hw, _lp):
            if (get_window_class(hw) == "WorkerW" and not int(
                    user32.FindWindowExW(hw, 0, "SHELLDLL_DefView", None) or 0)
                    and user32.IsWindowVisible(hw)):
                found.append(int(hw))
                return False
            return True

        user32.EnumWindows(ctypes.cast(_cb, ctypes.c_void_p), 0)
        return found[0] if found else 0
    except Exception:
        logging.debug("wallpaper_host_window failed", exc_info=True)
        return 0


def desktop_host_above(hwnd: int) -> bool:
    """桌面宿主窗口（Progman / 承载图标的 WorkerW）是否压在 hwnd 之上。

    Win+D / 显示桌面会把桌面窗口临时提到 z 序最上面：处在桌面层的时钟既不会收到
    最小化消息、IsWindowVisible 也仍为 True，却会被整块桌面盖住，看起来像被“收进后台”。
    这里专门识别这种状态，供恢复逻辑把时钟重新插回桌面上方。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        # 已成为 Progman / WorkerW 子窗口：桌面 z 序变化不会盖住挂件。
        if is_wallpaper_child(hwnd):
            return False
        host = desktop_host_window()
        if not host or host == int(hwnd):
            return False
        return is_window_above(host, hwnd)
    except Exception:
        return False


def is_on_desktop_layer(hwnd: int) -> bool:
    """窗口是否处于桌面层：z 序上位于所有可见普通窗口之下（允许被最小化窗口隔开）。

    旧实现要求窗口紧贴在 Progman 之上；只要有别的窗口（最小化窗口、其他桌面
    小工具）插到两者之间就会判定失效，于是每次轮询都重新 SetWindowPos，
    既浪费又会让时钟在 z 序里来回跳动。
    另外：Win+D 会把桌面宿主（Progman）提到时钟上方把时钟盖住，此时虽然时钟下方
    没有普通窗口，也不在“可见的桌面层”，必须判为 False 让调用方重新贴回桌面上方。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        # 已 SetParent 到壁纸宿主：即处于桌面层（壁纸之上、图标之下）。
        # 只有确实存在父窗口时才去查壁纸宿主：绝大多数情况 parent=0，可省掉一整轮
        # FindWindow / 子窗口枚举（层级巡检每秒多次调用）。
        parent = int(user32.GetParent(hwnd) or 0)
        if parent:
            host = wallpaper_host_window()
            if host and parent == int(host):
                return True
        if desktop_host_above(hwnd):
            return False
        h = int(user32.GetWindow(hwnd, GW_HWNDNEXT) or 0)  # 下方相邻窗口
        progman = int(user32.FindWindowW("Progman", None) or 0)
        guard = 0
        while h and guard < 512:
            guard += 1
            if h == progman:
                return True
            if _window_below_is_real(h):
                return False
            h = int(user32.GetWindow(h, GW_HWNDNEXT) or 0)
        # 走到 z 序末尾都没遇到会遮挡的普通窗口：视为已在桌面层
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 桌面图标避让：跟随桌面时，时钟位于壁纸层，桌面图标与点击都优先给桌面
# ---------------------------------------------------------------------------
_LVM_GETITEMCOUNT = 0x1004
_LVM_GETITEMRECT = 0x100E
_LVIR_BOUNDS = 0
_RGN_DIFF = 4
_PROCESS_VM_ACCESS = 0x0008 | 0x0010 | 0x0020 | 0x0400  # VM_OPERATION | VM_READ | VM_WRITE | QUERY_INFORMATION
_MEM_COMMIT = 0x1000
_MEM_RESERVE = 0x2000
_MEM_RELEASE = 0x8000
_PAGE_READWRITE = 0x04
_ICON_CACHE: dict[str, Any] = {"lv": 0, "t": 0.0, "rects": []}


def _desktop_listview() -> int:
    """返回桌面图标列表（SysListView32 / FolderView）的窗口句柄，找不到返回 0。"""
    if not IS_WINDOWS:
        return 0
    try:
        progman = int(user32.FindWindowW("Progman", None) or 0)
        if not progman:
            return 0
        defview = int(user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None) or 0)
        if not defview:
            found: list[int] = []

            @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
            def _cb(hw, _lp):
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hw, cls, 64)
                if cls.value == "WorkerW":
                    d = int(user32.FindWindowExW(hw, 0, "SHELLDLL_DefView", None) or 0)
                    if d:
                        found.append(d)
                        return False
                return True

            user32.EnumWindows(ctypes.cast(_cb, ctypes.c_void_p), 0)
            defview = found[0] if found else 0
        if not defview:
            return 0
        lv = int(user32.FindWindowExW(defview, 0, "SysListView32", "FolderView") or 0)
        if not lv:
            lv = int(user32.FindWindowExW(defview, 0, "SysListView32", None) or 0)
        return lv
    except Exception:
        logging.debug("desktop listview lookup failed", exc_info=True)
        return 0


def invalidate_desktop_icon_cache() -> None:
    """让下一次 desktop_icon_rects 立即重新读取桌面图标位置（图标拖动/放下后调用）。"""
    _ICON_CACHE["t"] = 0.0


def desktop_icon_rects(inflate: int = 3, max_age: float = 0.30) -> list[tuple[int, int, int, int]]:
    """桌面图标（含文字标签）在屏幕坐标下的矩形列表；带短缓存避免频繁跨进程读取。

    通过 LVM_GETITEMRECT(LVIR_BOUNDS) 读取资源管理器桌面列表视图的每个图标包围盒，
    坐标转换到屏幕后按 inflate 像素略微外扩，保证标签与抗锯齿边缘都不被遮挡。
    """
    if not IS_WINDOWS:
        return []
    now = time.monotonic()
    cache = _ICON_CACHE
    if cache["lv"] and now - float(cache["t"]) < max_age and user32.IsWindow(cache["lv"]):
        return list(cache["rects"])
    lv = _desktop_listview()
    rects: list[tuple[int, int, int, int]] = []
    if lv and user32.IsWindowVisible(lv):
        hproc = 0
        remote = None
        try:
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(lv, ctypes.byref(pid))
            hproc = int(kernel32.OpenProcess(_PROCESS_VM_ACCESS, False, int(pid.value)) or 0)
            if hproc:
                count = int(user32.SendMessageW(lv, _LVM_GETITEMCOUNT, 0, 0))
                if 0 < count <= 4096:
                    remote = kernel32.VirtualAllocEx(hproc, None, 64, _MEM_COMMIT | _MEM_RESERVE, _PAGE_READWRITE)
                    if remote:
                        written = ctypes.c_size_t(0)
                        read = ctypes.c_size_t(0)
                        for i in range(count):
                            r = wt.RECT(_LVIR_BOUNDS, 0, 0, 0)
                            if not kernel32.WriteProcessMemory(hproc, remote, ctypes.byref(r), ctypes.sizeof(r),
                                                               ctypes.byref(written)):
                                break
                            if not user32.SendMessageW(lv, _LVM_GETITEMRECT, i, int(remote)):
                                continue
                            if not kernel32.ReadProcessMemory(hproc, remote, ctypes.byref(r), ctypes.sizeof(r),
                                                              ctypes.byref(read)):
                                continue
                            l, t, rr, b = int(r.left), int(r.top), int(r.right), int(r.bottom)
                            if rr - l <= 1 or b - t <= 1:
                                continue
                            p1 = wt.POINT(l, t)
                            p2 = wt.POINT(rr, b)
                            user32.ClientToScreen(lv, ctypes.byref(p1))
                            user32.ClientToScreen(lv, ctypes.byref(p2))
                            rects.append((p1.x - inflate, p1.y - inflate, p2.x + inflate, p2.y + inflate))
        except Exception:
            logging.debug("desktop icon rects failed", exc_info=True)
        finally:
            try:
                if remote:
                    kernel32.VirtualFreeEx(hproc, remote, 0, _MEM_RELEASE)
            except Exception:
                pass
            try:
                if hproc:
                    kernel32.CloseHandle(hproc)
            except Exception:
                pass
    cache.update(lv=lv, t=now, rects=rects)
    return list(rects)


def is_desktop_list_at(x: int, y: int) -> bool:
    """屏幕坐标 (x, y) 处最上层窗口是否属于桌面图标列表（SysListView32 / SHELLDLL_DefView）。

    桌面层模式下时钟窗口会把图标矩形挖成空洞，因此空洞内命中的是桌面列表视图；
    这里用于让时钟的悬停/热区逻辑识别“该点属于桌面图标，不属于时钟”。
    """
    if not IS_WINDOWS:
        return False
    try:
        pt = wt.POINT(int(x), int(y))
        h = int(user32.WindowFromPoint(pt) or 0)
        for _ in range(5):
            if not h:
                return False
            cls = get_window_class(h)
            if cls in ("SysListView32", "SHELLDLL_DefView"):
                return True
            if cls == "Progman":
                return False
            h = int(user32.GetParent(h) or 0)
    except Exception:
        pass
    return False


def set_window_icon_holes(hwnd: int, win_x: int, win_y: int, win_w: int, win_h: int,
                          holes: list[tuple[int, int, int, int]]) -> bool:
    """把桌面图标矩形从窗口区域中挖掉（SetWindowRgn）：图标保持可见，点击也优先落到图标上。

    holes 为屏幕坐标；为空时清除窗口区域恢复完整矩形。成功时区域句柄归系统所有。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        if not holes or win_w <= 0 or win_h <= 0:
            return bool(user32.SetWindowRgn(hwnd, None, True))
        full = gdi32.CreateRectRgn(0, 0, int(win_w), int(win_h))
        if not full:
            return False
        any_hole = False
        for (l, t, r, b) in holes:
            x0 = max(0, int(l) - int(win_x))
            y0 = max(0, int(t) - int(win_y))
            x1 = min(int(win_w), int(r) - int(win_x))
            y1 = min(int(win_h), int(b) - int(win_y))
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            hole = gdi32.CreateRectRgn(x0, y0, x1, y1)
            if hole:
                gdi32.CombineRgn(full, full, hole, _RGN_DIFF)
                gdi32.DeleteObject(hole)
                any_hole = True
        if not any_hole:
            gdi32.DeleteObject(full)
            return bool(user32.SetWindowRgn(hwnd, None, True))
        ok = bool(user32.SetWindowRgn(hwnd, full, True))
        if not ok:
            gdi32.DeleteObject(full)
        return ok
    except Exception:
        logging.debug("set_window_icon_holes failed", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# 图标叠层（Overlay）：桌面层模式下让时钟视觉上位于图标之下、点击仍优先图标
#
# Windows 不允许普通（GDI / 分层）窗口真正插到壁纸与桌面图标之间——图标列表
# （SHELLDLL_DefView / SysListView32）是资源管理器窗口的子窗口，位于它下面的
# 自建窗口不会被合成显示。因此这里改用“视觉等价”的做法：
#   1. 主时钟窗口在图标矩形处用窗口区域留出点击通道（点击 / 右键 / 拖拽都直接
#      落到桌面图标上），视觉上该处被裁掉；
#   2. 另建一个点击穿透的叠层窗口压在时钟正上方，只在与图标相交的矩形内绘制
#      “时钟像素 + 图标层像素”的合成结果（图标层由 PrintWindow 从桌面列表视图
#      实时抓取，含图标、标签、选中高亮）。
# 两者叠加后：时钟画面连续完整，桌面图标像浮在时钟上方；点击图标走资源管理器
# 原生逻辑，点击其余时钟区域由时钟响应。
# ---------------------------------------------------------------------------
_OVERLAY_CLASS_NAME = "DeskClockIconOverlay"
_OVERLAY_CLASS_OK = False
_OVERLAY_PROC_REF: Any = None


def _ensure_overlay_class() -> bool:
    """注册叠层窗口类（进程内只注册一次），并补齐相关 Win32 函数声明。"""
    global _OVERLAY_CLASS_OK, _OVERLAY_PROC_REF
    if not IS_WINDOWS:
        return False
    if _OVERLAY_CLASS_OK:
        return True
    try:
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        user32.RegisterClassExW.restype = wt.ATOM
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
        ]
        user32.CreateWindowExW.restype = wt.HWND
        user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wt.BOOL
        user32.DestroyWindow.argtypes = [wt.HWND]
        user32.DestroyWindow.restype = wt.BOOL
        user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
        user32.PrintWindow.restype = wt.BOOL
        kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wt.HMODULE
        gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
        gdi32.CreateCompatibleDC.restype = wt.HDC
        gdi32.DeleteDC.argtypes = [wt.HDC]
        gdi32.DeleteDC.restype = wt.BOOL
        gdi32.CreateDIBSection.argtypes = [
            wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wt.HBITMAP
        gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        gdi32.SelectObject.restype = wt.HGDIOBJ
        gdi32.SetViewportOrgEx.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        gdi32.SetViewportOrgEx.restype = wt.BOOL

        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)(
            lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l)
        )
        _OVERLAY_PROC_REF = proc

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON), ("hCursor", wt.HCURSOR), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON),
            ]

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.lpszClassName = _OVERLAY_CLASS_NAME
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        _OVERLAY_CLASS_OK = bool(atom)
        return _OVERLAY_CLASS_OK
    except Exception:
        logging.debug("register overlay class failed", exc_info=True)
        return False


def create_icon_overlay(x: int, y: int, w: int, h: int) -> int:
    """创建点击穿透的图标叠层窗口（初始隐藏）；失败返回 0。"""
    if not IS_WINDOWS or w <= 0 or h <= 0:
        return 0
    if not _ensure_overlay_class():
        return 0
    try:
        hinst = kernel32.GetModuleHandleW(None)
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        hwnd = int(user32.CreateWindowExW(
            ex, _OVERLAY_CLASS_NAME, "DeskClockIconOverlay", WS_POPUP,
            int(x), int(y), int(w), int(h), 0, 0, hinst, None,
        ) or 0)
        return hwnd
    except Exception:
        logging.debug("create_icon_overlay failed", exc_info=True)
        return 0


def show_icon_overlay(hwnd: int, show: bool) -> None:
    """显示（不激活）/ 隐藏叠层窗口。"""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32.ShowWindow(hwnd, 4 if show else 0)  # SW_SHOWNOACTIVATE / SW_HIDE
    except Exception:
        logging.debug("show_icon_overlay failed", exc_info=True)


def destroy_icon_overlay(hwnd: int) -> None:
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32.DestroyWindow(hwnd)
    except Exception:
        logging.debug("destroy_icon_overlay failed", exc_info=True)


def place_icon_overlay(main_hwnd: int, overlay_hwnd: int) -> bool:
    """把叠层窗口插到主时钟窗口正上方（z 序紧邻，不激活、不重绘）。"""
    if not IS_WINDOWS or not main_hwnd or not overlay_hwnd:
        return False
    try:
        above = int(user32.GetWindow(main_hwnd, GW_HWNDPREV) or 0)
        return bool(user32.SetWindowPos(
            overlay_hwnd, above, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_NOREDRAW,
        ))
    except Exception:
        logging.debug("place_icon_overlay failed", exc_info=True)
        return False


def is_icon_overlay_above(main_hwnd: int, overlay_hwnd: int) -> bool:
    """叠层窗口是否正好贴在主时钟窗口上方。"""
    if not IS_WINDOWS or not main_hwnd or not overlay_hwnd:
        return False
    try:
        return int(user32.GetWindow(main_hwnd, GW_HWNDPREV) or 0) == int(overlay_hwnd)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Win11 24H2 “显示桌面（Win+D）”判定与临时抬升
#
# 24H2 起桌面由单个顶层窗口 Progman 承载，Win+D 会把整个 Progman 子树提到
# 非置顶窗口层的最顶部：插在 Progman 正上方的桌面层窗口会被整块盖住（时钟
# 看似“消失”，或与系统的显示/还原动作反复拉扯产生抖动）。
# 这里采用 Rainmeter 4.5.22 的同款做法：
#   1. 常驻一个隐藏的探测窗（HWND_BOTTOM）；显示桌面时它会被系统压在桌面
#      宿主之下——用 FindWindowEx(0, host, ...) 能从上到下找到它即表示
#      “桌面被提到了最顶部”（普通点击桌面 / 框选不会触发）；
#   2. 显示桌面期间把时钟临时插到置顶窗口带的最底部（仍高于被抬起的桌面），
#      这样清屏时时钟像壁纸一样保持可见、不闪动；
#   3. 退出显示桌面后把时钟放回紧贴 Progman 正上方的桌面层。
# ---------------------------------------------------------------------------
_SD_PROBE_CLASS = "DeskClockShowDesktopProbe"
_SD_PROBE_TITLE = "DeskClockSdProbe"
_SD_PROBE_HWND = 0
_SD_PROBE_PROC_REF: Any = None
_SD_PROBE_CLASS_OK = False
_SWP_NOSENDCHANGING = 0x0400
_ZPOS_FLAGS = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER | _SWP_NOSENDCHANGING
_HWND_BOTTOM = 1
_HWND_NOTOPMOST = -2
_HWND_TOPMOST = -1


def _ensure_sd_probe_class() -> bool:
    """注册显示桌面探测窗的窗口类（进程内只注册一次）。"""
    global _SD_PROBE_CLASS_OK, _SD_PROBE_PROC_REF
    if not IS_WINDOWS:
        return False
    if _SD_PROBE_CLASS_OK:
        return True
    try:
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassW.argtypes = [ctypes.c_void_p]
        user32.RegisterClassW.restype = wt.ATOM
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
        ]
        user32.CreateWindowExW.restype = wt.HWND
        user32.DestroyWindow.argtypes = [wt.HWND]
        user32.DestroyWindow.restype = wt.BOOL
        kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wt.HMODULE

        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)(
            lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l)
        )
        _SD_PROBE_PROC_REF = proc

        class _WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wt.UINT), ("lpfnWndProc", ctypes.c_void_p), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
            ]

        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.lpszClassName = _SD_PROBE_CLASS
        atom = user32.RegisterClassW(ctypes.byref(wc))
        _SD_PROBE_CLASS_OK = bool(atom)
        return _SD_PROBE_CLASS_OK
    except Exception:
        logging.debug("register sd probe class failed", exc_info=True)
        return False


def create_showdesktop_probe() -> int:
    """创建并显示桌面探测窗（隐藏、不可激活、置 z 序最底），返回句柄；失败返回 0。"""
    global _SD_PROBE_HWND
    if not IS_WINDOWS:
        return 0
    if _SD_PROBE_HWND:
        try:
            if user32.IsWindow(_SD_PROBE_HWND):
                return _SD_PROBE_HWND
        except Exception:
            pass
        _SD_PROBE_HWND = 0
    if not _ensure_sd_probe_class():
        return 0
    try:
        hinst = kernel32.GetModuleHandleW(None)
        style = WS_POPUP | 0x08000000  # WS_POPUP | WS_DISABLED
        hwnd = int(user32.CreateWindowExW(
            WS_EX_TOOLWINDOW, _SD_PROBE_CLASS, _SD_PROBE_TITLE, style,
            0, 0, 0, 0, 0, 0, hinst, None,
        ) or 0)
        if hwnd:
            _SD_PROBE_HWND = hwnd
            user32.SetWindowPos(hwnd, _HWND_BOTTOM, 0, 0, 0, 0, _ZPOS_FLAGS)
        return hwnd
    except Exception:
        logging.debug("create_showdesktop_probe failed", exc_info=True)
        return 0


def destroy_showdesktop_probe() -> None:
    global _SD_PROBE_HWND
    if not IS_WINDOWS or not _SD_PROBE_HWND:
        return
    try:
        user32.DestroyWindow(_SD_PROBE_HWND)
    except Exception:
        pass
    _SD_PROBE_HWND = 0


def is_show_desktop_raised() -> bool:
    """系统当前是否处于“显示桌面（Win+D）”状态：桌面宿主被提到 z 序最顶部。

    判定方式与 Rainmeter 一致：探测窗平时位于桌面宿主之下/之上关系固定，一旦系统
    执行显示桌面，桌面宿主被提到最顶部，探测窗必然排在桌面宿主之后（下方），
    `FindWindowEx(0, host, ...)` 就能找到它。普通点击桌面、框选、拖拽图标
    （RaisedDesktop）不会改变这一关系，因此不会误判。
    """
    if not IS_WINDOWS:
        return False
    try:
        host = desktop_host_window()
        if not host or not user32.IsWindowVisible(host):
            return False
        probe = _SD_PROBE_HWND
        if not probe or not user32.IsWindow(probe):
            probe = create_showdesktop_probe()
        if not probe:
            return False
        # 重新钉到最底：不影响系统正在进行的显示桌面动画，只保证判定基准稳定
        return bool(user32.FindWindowExW(0, host, _SD_PROBE_CLASS, _SD_PROBE_TITLE))
    except Exception:
        return False


def raise_window_above_raised_desktop(hwnd: int) -> bool:
    """显示桌面期间把窗口临时插到置顶窗口带的最底部（仍高于被抬起的桌面）。

    系统把整个桌面子树（Progman）提到非置顶窗口层最顶部后，普通桌面层窗口会被
    盖住。此时把目标窗口插到“桌面宿主上方最靠后的那个置顶窗口”之后：窗口自动
    获得 WS_EX_TOPMOST，位置在系统任务栏等置顶窗口之下、被抬起的桌面之上，
    清屏时稳定可见，且不会压住任务栏与其它置顶窗口。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        host = desktop_host_window()
        if host:
            h = int(user32.GetWindow(host, GW_HWNDPREV) or 0)
            guard = 0
            while h and guard < 512:
                guard += 1
                ex = int(user32.GetWindowLongPtrW(h, GWL_EXSTYLE) or 0)
                # 显示桌面期间前方的置顶窗口可能正随动画创建/销毁，或属于受保护 / 高完整性
                # 进程（如 Tobii EyeX、输入法、硬件监控），以它为锚点的 SetWindowPos 会被
                # 系统拒绝（ERROR_ACCESS_DENIED）。逐个跳过，改用更靠上的置顶窗口（任务栏等）
                # 兜底，避免整次抬升失败、时钟被 Win+D 盖住。
                if ex & WS_EX_TOPMOST:
                    if user32.SetWindowPos(hwnd, h, 0, 0, 0, 0, _ZPOS_FLAGS):
                        return True
                h = int(user32.GetWindow(h, GW_HWNDPREV) or 0)
        ok = bool(user32.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _ZPOS_FLAGS))
        if not ok:
            # 失败时恢复原样（不带置顶），让调用方按未抬升处理。
            try:
                user32.SetWindowPos(hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, _ZPOS_FLAGS)
            except Exception:
                pass
        return ok
    except Exception:
        logging.debug("raise_window_above_raised_desktop failed", exc_info=True)
        return False


def is_window_topmost(hwnd: int) -> bool:
    """窗口当前是否带 WS_EX_TOPMOST。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) or 0) & WS_EX_TOPMOST)
    except Exception:
        return False


def lower_window_from_raised_desktop(hwnd: int) -> bool:
    """退出显示桌面后：清掉临时置顶并放回紧贴桌面宿主正上方的桌面层。

    用 HWND_NOTOPMOST 清掉临时置顶会把窗口提到普通窗口最上方，因此紧接着必须
    插回桌面层（桌面宿主正上方）；两步在同一次调用里完成，避免出现“跑到所有
    普通窗口之上”的中间帧。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        if is_window_topmost(hwnd):
            # HWND_NOTOPMOST 之后立即插回桌面层，不让置顶带残留
            user32.SetWindowPos(hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, _ZPOS_FLAGS)
        return send_to_desktop_layer(hwnd, force=True)
    except Exception:
        logging.debug("lower_window_from_raised_desktop failed", exc_info=True)
        return False


def capture_desktop_icons(x0: int, y0: int, x1: int, y1: int) -> Optional[tuple[Any, int, int]]:
    """抓取桌面图标列表视图在屏幕区域 (x0,y0)-(x1,y1) 的画面。

    通过 PrintWindow 让资源管理器把图标、文字标签与选中高亮画到 32 位 DIB 里，
    得到**预乘 alpha** 的 RGBA 图像（透明处为 0，图标/标签保留抗锯齿边缘）。
    返回 (PIL.Image, 实际左上角屏幕 x, 实际左上角屏幕 y)；失败返回 None。
    区域会自动裁剪到列表视图窗口范围内。
    """
    if not IS_WINDOWS:
        return None
    try:
        from PIL import Image
    except Exception:
        return None
    lv = _desktop_listview()
    if not lv or not user32.IsWindowVisible(lv):
        return None
    try:
        rc = wt.RECT()
        if not user32.GetWindowRect(lv, ctypes.byref(rc)):
            return None
        cx0, cy0 = max(int(x0), int(rc.left)), max(int(y0), int(rc.top))
        cx1, cy1 = min(int(x1), int(rc.right)), min(int(y1), int(rc.bottom))
        w, h = cx1 - cx0, cy1 - cy0
        if w < 1 or h < 1:
            return None

        class _BMIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
            ]

        bmi = _BMIH()
        bmi.biSize = ctypes.sizeof(_BMIH)
        bmi.biWidth = w
        bmi.biHeight = -h  # 负高度 = 自上而下
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bits = ctypes.c_void_p()
        hdc = gdi32.CreateCompatibleDC(None)
        if not hdc:
            return None
        hbmp = None
        old = None
        try:
            hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            if not hbmp or not bits:
                return None
            old = gdi32.SelectObject(hdc, hbmp)
            # 把窗口坐标平移到目标区域左上角，PrintWindow 只绘制该子区域
            gdi32.SetViewportOrgEx(hdc, -(cx0 - int(rc.left)), -(cy0 - int(rc.top)), None)
            ctypes.memset(bits, 0, w * h * 4)
            if not user32.PrintWindow(lv, hdc, 0):
                return None
            buf = ctypes.string_at(bits, w * h * 4)
            img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).copy()
            return img, cx0, cy0
        finally:
            try:
                if old:
                    gdi32.SelectObject(hdc, old)
            except Exception:
                pass
            try:
                if hbmp:
                    gdi32.DeleteObject(hbmp)
            except Exception:
                pass
            try:
                gdi32.DeleteDC(hdc)
            except Exception:
                pass
    except Exception:
        logging.debug("capture_desktop_icons failed", exc_info=True)
        return None


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------
def setup_logging() -> logging.Logger:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger()
    if getattr(logger, "_deskclock_ready", False):
        return logger
    logger.setLevel(logging.INFO)
    fh = RotatingFileHandler(LOG_PATH, maxBytes=256 * 1024, backupCount=1, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(fh)
    logger._deskclock_ready = True  # type: ignore[attr-defined]
    return logger


# ---------------------------------------------------------------------------
# 日期 / 时间 / 农历
# ---------------------------------------------------------------------------
WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
WEEKDAY_CN_SHORT = ["一", "二", "三", "四", "五", "六", "日"]
WEEKDAY_EN = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
WEEKDAY_FULL_EN = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
MONTH_EN = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
MONTH_FULL_EN = [
    "JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE",
    "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER",
]
_LUNAR_MONTHS = ["", "正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月"]
_LUNAR_DAYS = [
    "", "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
]

# 模板可用的节日（公历 + 农历）
_FIXED_FESTIVALS = {
    (1, 1): "元旦", (2, 14): "情人节", (3, 8): "妇女节", (4, 1): "愚人节",
    (5, 1): "劳动节", (6, 1): "儿童节", (10, 1): "国庆节",
    (12, 24): "平安夜", (12, 25): "圣诞节",
}
_LUNAR_FESTIVALS = {
    (1, 1): "春节", (1, 15): "元宵节", (5, 5): "端午节", (7, 7): "七夕",
    (8, 15): "中秋节", (9, 9): "重阳节", (12, 8): "腊八节",
}
_FESTIVAL_CACHE: dict[date, tuple[str, int]] = {}
_TEMPLATE_TOKEN_RE = re.compile(r"\{([A-Za-z_]+)\}")
_HM_RE = re.compile(r"^(\d{1,2})\s*[:：]\s*(\d{1,2})$")


def lunar_text(d: date) -> str:
    """农历月日，例如 冬月初七；转换库不可用时回退为空字符串。"""
    try:
        from lunardate import LunarDate  # vendored 轻量库
        ld = LunarDate.from_solar_date(d.year, d.month, d.day)
        month = ("闰" if ld.isLeapMonth else "") + _LUNAR_MONTHS[ld.month]
        return month + _LUNAR_DAYS[ld.day]
    except Exception:
        return ""


def _festival_name(d: date) -> str:
    name = _FIXED_FESTIVALS.get((d.month, d.day))
    if name:
        return name
    try:
        from lunardate import LunarDate
        ld = LunarDate.from_solar_date(d.year, d.month, d.day)
        if not ld.isLeapMonth:
            return _LUNAR_FESTIVALS.get((ld.month, ld.day), "")
    except Exception:
        pass
    return ""


def next_festival(d: date) -> tuple[str, int]:
    """从 d 起（含当天）最近的一个节日，返回 (名称, 还有多少天)。按日期缓存。"""
    cached = _FESTIVAL_CACHE.get(d)
    if cached is not None:
        return cached
    found: tuple[str, int] = ("元旦", 0)
    try:
        for off in range(0, 400):
            x = d + timedelta(days=off)
            name = _festival_name(x)
            if name:
                found = (name, off)
                break
        else:
            off = (date(d.year + 1, 1, 1) - d).days
            found = ("元旦", off)
    except Exception:
        found = ("元旦", 0)
    if len(_FESTIVAL_CACHE) > 96:
        _FESTIVAL_CACHE.clear()
    _FESTIVAL_CACHE[d] = found
    return found


def format_date_template(d: date, template: str, use_lunar: bool = False) -> str:
    """渲染自定义日期模板。

    可用占位符：{YYYY} {YY} {MM} {M} {DD} {D} {W} {WW} {E} {MMM} {MMMM}
               {LUNAR} {FEST}（下一个节日）{DAYS}（距下一个节日天数）
    """
    tpl = str(template or "").strip() or DATE_TEMPLATE_DEFAULT
    wd = d.weekday()
    lt = lunar_text(d)
    fest, days = next_festival(d)
    mapping = {
        "YYYY": f"{d.year:04d}", "YY": f"{d.year % 100:02d}",
        "MM": f"{d.month:02d}", "M": str(d.month),
        "DD": f"{d.day:02d}", "D": str(d.day),
        "W": WEEKDAY_CN_SHORT[wd], "WW": WEEKDAY_CN[wd],
        "E": WEEKDAY_EN[wd], "MMM": MONTH_EN[d.month - 1], "MMMM": MONTH_FULL_EN[d.month - 1],
        "LUNAR": f"农历{lt}" if lt else "", "FEST": fest, "DAYS": str(days),
    }

    def _sub(m: re.Match) -> str:
        key = m.group(1).upper()
        return mapping.get(key, m.group(0))

    s = _TEMPLATE_TOKEN_RE.sub(_sub, tpl)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    if use_lunar and lt and "{LUNAR" not in tpl.upper():
        s = (s + f" · 农历{lt}") if s else f"农历{lt}"
    return s or DATE_TEMPLATE_DEFAULT


def format_date(d: date, fmt: str = "cn", use_lunar: bool = False, show_weekday: bool = True,
                template: str = "") -> str:
    """内置格式：cn / dot / slash / en；custom 使用 template；show_weekday 控制是否显示星期。"""
    if fmt == "custom":
        return format_date_template(d, template, use_lunar)
    if fmt not in ("cn", "dot", "slash", "en"):
        fmt = "cn"
    wd = d.weekday()
    if fmt == "cn":
        s = f"{d.year}年{d.month}月{d.day}日" + (f" {WEEKDAY_CN[wd]}" if show_weekday else "")
    elif fmt == "dot":
        s = f"{d.year}.{d.month:02d}.{d.day:02d}" + (f" · {WEEKDAY_CN[wd]}" if show_weekday else "")
    elif fmt == "slash":
        s = f"{d.year}/{d.month:02d}/{d.day:02d}" + (f" · {WEEKDAY_CN[wd]}" if show_weekday else "")
    else:
        s = (f"{WEEKDAY_EN[wd]} · " if show_weekday else "") + f"{d.day:02d} {MONTH_EN[d.month - 1]} {d.year}"
    if use_lunar:
        lt = lunar_text(d)
        if lt:
            s += f" · 农历{lt}"
    return s


def _clean_template(value: Any) -> str:
    if not isinstance(value, str):
        return DATE_TEMPLATE_DEFAULT
    s = re.sub(r"[\x00-\x1f]", " ", value)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()[:DATE_TEMPLATE_MAX]
    return s or DATE_TEMPLATE_DEFAULT


def normalize_hm(value: Any, default: str = "07:00") -> str:
    """把 "7:5" / "07：05" 规范为 "07:05"；无效返回 default。"""
    if isinstance(value, str):
        m = _HM_RE.match(value.strip())
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return f"{hh:02d}:{mm:02d}"
    return default


def hm_minutes(value: Any, default: str = "07:00") -> int:
    s = normalize_hm(value, default)
    return int(s[:2]) * 60 + int(s[3:5])


def theme_for_time(now: datetime, c: dict[str, Any]) -> str:
    """按当前时间与配置推算应使用的主题（未开启自动切换时返回当前主题）。"""
    cur = c.get("theme", "obsidian")
    if cur not in THEME_META:
        cur = "obsidian"
    if not c.get("auto_theme"):
        return cur
    ds = hm_minutes(c.get("day_start"), "07:00")
    ns = hm_minutes(c.get("night_start"), "19:00")
    m = now.hour * 60 + now.minute
    if ds == ns:
        is_day = True
    elif ds < ns:
        is_day = ds <= m < ns
    else:  # 跨午夜，例如 20:00 → 06:00
        is_day = (m >= ds) or (m < ns)
    day_t = c.get("day_theme") if c.get("day_theme") in THEME_META else "frosted"
    night_t = c.get("night_theme") if c.get("night_theme") in THEME_META else "obsidian"
    return day_t if is_day else night_t


def is_day_period(now: datetime, c: dict[str, Any]) -> bool:
    """当前是否处于日间时段（用于面板提示）。"""
    ds = hm_minutes(c.get("day_start"), "07:00")
    ns = hm_minutes(c.get("night_start"), "19:00")
    m = now.hour * 60 + now.minute
    if ds == ns:
        return True
    if ds < ns:
        return ds <= m < ns
    return (m >= ds) or (m < ns)


def time_parts(dt: datetime, use_24h: bool = True) -> dict[str, str]:
    """返回用于渲染的时间片段。12 小时制下小时仍补零（02:48），更接近钟表观感。"""
    if use_24h:
        hh = f"{dt.hour:02d}"
        meridiem = ""
    else:
        hh = f"{(dt.hour % 12) or 12:02d}"
        meridiem = "AM" if dt.hour < 12 else "PM"
    return {
        "hh": hh,
        "mm": f"{dt.minute:02d}",
        "ss": f"{dt.second:02d}",
        "hm": f"{hh}:{dt.minute:02d}",
        "hms": f"{hh}:{dt.minute:02d}:{dt.second:02d}",
        "meridiem": meridiem,
    }


def day_progress(dt: datetime) -> float:
    return (dt.hour * 3600 + dt.minute * 60 + dt.second + dt.microsecond / 1e6) / 86400.0


def day_of_year(d: date) -> int:
    return d.timetuple().tm_yday


def days_in_year(d: date) -> int:
    return 366 if (d.year % 4 == 0 and (d.year % 100 != 0 or d.year % 400 == 0)) else 365


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
def default_config() -> dict[str, Any]:
    meta = theme_meta("obsidian")
    return {
        "version": 1,
        "theme": "obsidian",
        "font": "auto",
        "size_pct": 100,
        "alpha": meta["alpha"],
        "fg_alpha": meta.get("fg_alpha", 100),
        "bg_alpha": meta.get("bg_alpha", 100),
        "text_color": None,
        "accent_color": None,
        "card": "auto",
        "show_seconds": True,
        "use_24h": True,
        "show_date": True,
        "show_timer_badges": True,
        "todo_entry_solid_always": False,
        "timer_badge_size": 100,
        "timer_badge_alpha": 100,
        "timer_badge_text_alpha": 100,
        "show_weekday": True,
        "show_lunar": False,
        "date_format": "cn",
        "date_template": DATE_TEMPLATE_DEFAULT,
        "date_size": DATE_SIZE_DEFAULT,
        "date_align": "auto",
        "date_font": "auto",
        "date_color": None,
        "date_alpha": 100,
        "date_pill": False,
        "topmost": False,
        "click_through": True,
        "fixed_mode": False,
        "click_calendar": True,
        "click_timers": True,
        "todo_sync_alarm": True,
        "locked": False,
        "autostart": False,
        "hotkeys_enabled": True,
        "hotkey_tasks": HOTKEY_DEFAULTS[1],
        "hotkey_settings": HOTKEY_DEFAULTS[2],
        "fullscreen_pause": True,
        "remind_sound": True,
        "position": None,
        "position_preset": None,
        "monitor": "",
        "monitor_positions": {},
        "auto_theme": False,
        "day_theme": "frosted",
        "night_theme": "obsidian",
        "day_start": "07:00",
        "night_start": "19:00",
        "presets": [],
        "history": [],
        "theme_styles": {},
    }


def _clamp_int(value: Any, lo: int, hi: int, fallback: int) -> int:
    try:
        v = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, v))


def _valid_hex(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) == 7 and s.startswith("#"):
        try:
            int(s[1:], 16)
            return s.upper()
        except ValueError:
            return None
    return None


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "none")
    return bool(default)


def _clean_monitor_id(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f]", "", value).strip()[:64]


POSITION_PRESET_KEYS = ("auto", "br", "bl", "center", "top")


def _clean_pos(value: Any) -> Optional[list[int]]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return [int(value[0]), int(value[1])]
        except (TypeError, ValueError):
            return None
    return None


_BOOL_KEYS = (
    "show_seconds", "use_24h", "show_date", "show_timer_badges", "todo_entry_solid_always", "show_lunar", "show_weekday",
    "date_pill", "topmost", "click_through", "fixed_mode", "click_calendar", "click_timers",
    "todo_sync_alarm", "locked",
    "autostart", "hotkeys_enabled", "fullscreen_pause", "remind_sound", "auto_theme",
)


def _sanitize_into(raw: dict[str, Any], d: dict[str, Any]) -> None:
    """把 raw 中的字段校验后写入 d（缺失字段沿用 d 当前值；不处理 presets/history）。"""
    theme = raw.get("theme", d["theme"])
    if theme not in THEME_META:
        theme = "obsidian"
    d["theme"] = theme
    font = raw.get("font", d["font"])
    d["font"] = font if font in FONT_KEYS else "auto"
    d["size_pct"] = _clamp_int(raw.get("size_pct", d["size_pct"]), 30, 140, 100)
    d["alpha"] = _clamp_int(raw.get("alpha", d["alpha"]), 30, 100, theme_meta(theme)["alpha"])
    d["fg_alpha"] = _clamp_int(raw.get("fg_alpha", d["fg_alpha"]), 30, 100, theme_meta(theme).get("fg_alpha", 100))
    d["bg_alpha"] = _clamp_int(raw.get("bg_alpha", d["bg_alpha"]), 30, 100, theme_meta(theme).get("bg_alpha", 100))
    d["text_color"] = _valid_hex(raw.get("text_color", d["text_color"]))
    d["accent_color"] = _valid_hex(raw.get("accent_color", d["accent_color"]))
    card = raw.get("card", d["card"])
    d["card"] = card if card in ("auto", "on", "off") else "auto"
    for key in _BOOL_KEYS:
        d[key] = _as_bool(raw.get(key, d[key]), d[key])
    # 兼容过渡版本：当时 date_click_todo 会强制关闭 click_calendar；现统一恢复为「点击日期打开日历」
    if _as_bool(raw.get("date_click_todo"), False) and not _as_bool(raw.get("click_calendar"), False):
        d["click_calendar"] = True
    for key, hid in (("hotkey_tasks", 1), ("hotkey_settings", 2)):
        combo = raw.get(key, d[key])
        d[key] = combo if parse_hotkey(combo) else HOTKEY_DEFAULTS[hid]
    fmt = raw.get("date_format", d["date_format"])
    d["date_format"] = fmt if fmt in ("cn", "dot", "slash", "en", "custom") else "cn"
    d["date_template"] = _clean_template(raw.get("date_template", d["date_template"]))
    d["date_size"] = _clamp_int(raw.get("date_size", d["date_size"]), DATE_SIZE_MIN, DATE_SIZE_MAX, DATE_SIZE_DEFAULT)
    align = raw.get("date_align", d["date_align"])
    d["date_align"] = align if align in DATE_ALIGN_KEYS else "auto"
    dfont = raw.get("date_font", d["date_font"])
    d["date_font"] = dfont if dfont in DATE_FONT_KEYS else "auto"
    d["date_color"] = _valid_hex(raw.get("date_color", d["date_color"]))
    d["date_alpha"] = _clamp_int(raw.get("date_alpha", d["date_alpha"]), 30, 100, 100)
    d["timer_badge_size"] = _clamp_int(raw.get("timer_badge_size", d["timer_badge_size"]), 70, 160, 100)
    d["timer_badge_alpha"] = _clamp_int(raw.get("timer_badge_alpha", d["timer_badge_alpha"]), 30, 100, 100)
    d["timer_badge_text_alpha"] = _clamp_int(raw.get("timer_badge_text_alpha", d.get("timer_badge_text_alpha", 100)),
                                             30, 100, 100)
    d["position"] = _clean_pos(raw.get("position"))
    preset = raw.get("position_preset", d.get("position_preset"))
    d["position_preset"] = preset if preset in POSITION_PRESET_KEYS else None

    d["monitor"] = _clean_monitor_id(raw.get("monitor", d["monitor"]))
    mp_raw = raw.get("monitor_positions", d["monitor_positions"])
    mp: dict[str, list[int]] = {}
    if isinstance(mp_raw, dict):
        for k, v in list(mp_raw.items())[:24]:
            mid = _clean_monitor_id(k if isinstance(k, str) else str(k))
            pos = _clean_pos(v)
            if mid and pos:
                mp[mid] = pos
    d["monitor_positions"] = mp

    day_t = raw.get("day_theme", d["day_theme"])
    d["day_theme"] = day_t if day_t in THEME_META else "frosted"
    night_t = raw.get("night_theme", d["night_theme"])
    d["night_theme"] = night_t if night_t in THEME_META else "obsidian"
    d["day_start"] = normalize_hm(raw.get("day_start", d["day_start"]), "07:00")
    d["night_start"] = normalize_hm(raw.get("night_start", d["night_start"]), "19:00")


def theme_style_defaults(theme_id: str) -> dict[str, Any]:
    """主题推荐（默认）皮肤样式。"""
    meta = theme_meta(theme_id) if theme_id in THEME_META else theme_meta("obsidian")
    return {
        "font": "auto",
        "size_pct": 100,
        "alpha": meta["alpha"],
        "fg_alpha": meta.get("fg_alpha", 100),
        "bg_alpha": meta.get("bg_alpha", 100),
        "text_color": None,
        "accent_color": None,
        "card": "auto",
        "date_size": DATE_SIZE_DEFAULT,
        "date_align": "auto",
        "date_font": "auto",
        "date_color": None,
        "date_alpha": 100,
        "date_pill": False,
    }


def clean_theme_style(theme_id: str, raw: Any) -> Optional[dict[str, Any]]:
    """校验某个主题记住的皮肤样式；非法返回 None。"""
    if theme_id not in THEME_META or not isinstance(raw, dict):
        return None
    base = theme_style_defaults(theme_id)
    font = raw.get("font", base["font"])
    card = raw.get("card", "auto")
    align = raw.get("date_align", "auto")
    dfont = raw.get("date_font", "auto")
    out = {
        "font": font if font in FONT_KEYS else "auto",
        "size_pct": _clamp_int(raw.get("size_pct", base["size_pct"]), 30, 140, base["size_pct"]),
        "alpha": _clamp_int(raw.get("alpha", base["alpha"]), 30, 100, base["alpha"]),
        "fg_alpha": _clamp_int(raw.get("fg_alpha", base["fg_alpha"]), 30, 100, base["fg_alpha"]),
        "bg_alpha": _clamp_int(raw.get("bg_alpha", base["bg_alpha"]), 30, 100, base["bg_alpha"]),
        "text_color": _valid_hex(raw.get("text_color")),
        "accent_color": _valid_hex(raw.get("accent_color")),
        "card": card if card in ("auto", "on", "off") else "auto",
        "date_size": _clamp_int(raw.get("date_size", base["date_size"]), DATE_SIZE_MIN, DATE_SIZE_MAX, base["date_size"]),
        "date_align": align if align in DATE_ALIGN_KEYS else "auto",
        "date_font": dfont if dfont in DATE_FONT_KEYS else "auto",
        "date_color": _valid_hex(raw.get("date_color")),
        "date_alpha": _clamp_int(raw.get("date_alpha", base["date_alpha"]), 30, 100, base["date_alpha"]),
        "date_pill": _as_bool(raw.get("date_pill", base["date_pill"]), base["date_pill"]),
    }
    return out


def clean_appearance_snapshot(snap: Any) -> Optional[dict[str, Any]]:
    """校验并规范化外观快照；非法返回 None。"""
    if not isinstance(snap, dict):
        return None
    base = default_config()
    merged = {k: snap.get(k, base[k]) for k in APPEARANCE_KEYS}
    sd = default_config()
    _sanitize_into(merged, sd)
    return {k: sd[k] for k in APPEARANCE_KEYS}


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Config:
    """外观与行为配置；所有修改通过属性直接写 data，再调用 save()。"""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else CONFIG_PATH
        self.data: dict[str, Any] = default_config()
        self.load()

    def load(self) -> None:
        base = default_config()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                base.update(raw)
        except FileNotFoundError:
            pass
        except Exception:
            logging.warning("读取配置失败，已使用默认值", exc_info=True)
        self.data = self._sanitize(base)

    @staticmethod
    def _sanitize(raw: dict[str, Any]) -> dict[str, Any]:
        d = default_config()
        _sanitize_into(raw, d)
        # 外观方案
        presets: list[dict[str, Any]] = []
        praw = raw.get("presets")
        if isinstance(praw, (list, tuple)):
            for item in praw:
                if len(presets) >= PRESET_LIMIT:
                    break
                if not isinstance(item, dict):
                    continue
                name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip()[:PRESET_NAME_MAX]
                snap = clean_appearance_snapshot(item.get("snap"))
                if not name or snap is None:
                    continue
                if any(p["name"] == name for p in presets):
                    continue
                presets.append({"name": name, "snap": snap})
        d["presets"] = presets
        # 外观修改历史（保留最近 HISTORY_LIMIT 条）
        hist: list[dict[str, Any]] = []
        hraw = raw.get("history")
        if isinstance(hraw, (list, tuple)):
            for item in list(hraw)[-HISTORY_LIMIT * 2:]:
                if not isinstance(item, dict):
                    continue
                snap = clean_appearance_snapshot(item.get("snap"))
                if snap is None:
                    continue
                try:
                    ts = float(item.get("t") or 0.0)
                except (TypeError, ValueError):
                    ts = 0.0
                hist.append({"t": ts, "snap": snap})
        d["history"] = hist[-HISTORY_LIMIT:]
        # 按主题记忆的皮肤样式
        styles: dict[str, dict[str, Any]] = {}
        sraw = raw.get("theme_styles")
        if isinstance(sraw, dict):
            for tid, val in sraw.items():
                if not isinstance(tid, str) or tid not in THEME_META:
                    continue
                st = clean_theme_style(tid, val)
                if st is not None:
                    styles[tid] = st
        d["theme_styles"] = styles
        return d

    def save(self) -> None:
        try:
            atomic_write_json(self.path, self.data)
        except Exception:
            logging.warning("保存配置失败", exc_info=True)

    def appearance_snapshot(self) -> dict[str, Any]:
        return {k: self.data.get(k) for k in APPEARANCE_KEYS}

    def current_theme_style(self) -> dict[str, Any]:
        """当前主题的皮肤样式字段快照（字体 / 透明度 / 文字颜色 / 翻页牌）。"""
        return {k: self.data.get(k) for k in THEME_STYLE_KEYS}

    def remember_theme_style(self, theme_id: Optional[str] = None) -> None:
        """把当前皮肤样式记到指定主题（默认当前主题）名下，切回该主题时恢复。"""
        tid = theme_id if theme_id is not None else self.data.get("theme")
        if tid not in THEME_META:
            return
        styles = self.data.get("theme_styles")
        if not isinstance(styles, dict):
            styles = {}
            self.data["theme_styles"] = styles
        st = clean_theme_style(tid, self.current_theme_style())
        if st is not None:
            styles[tid] = st

    def apply_appearance(self, snap: Any) -> bool:
        clean = clean_appearance_snapshot(snap)
        if clean is None:
            return False
        old = self.data.get("theme")
        if old in THEME_META and clean.get("theme") != old:
            self.remember_theme_style(old)
        self.data.update(clean)
        if clean.get("theme") in THEME_META:
            self.remember_theme_style(clean["theme"])
        return True

    def apply_theme(self, theme_id: str, reset_position: bool = True, keep_style: bool = False) -> None:
        """切换主题：优先恢复该主题上次修改并记住的样式，否则载入主题推荐样式。

        记住的样式覆盖风格页全部字段（字体 / 大小 / 三项透明度 / 数字颜色 / 强调色 /
        翻页牌）与日期样式（效果），每套皮肤各自保留。keep_style=True（按时段自动换肤）
        时若目标主题没有历史样式则保留当前样式，不把用户自定义重置为主题默认。
        """
        if theme_id not in THEME_META:
            return
        old = self.data.get("theme")
        if old == theme_id:
            if reset_position and not self.data.get("position_preset"):
                self.data["position"] = None
            return
        # 离开旧主题前先保存它的皮肤样式，之后切回时原样恢复
        if old in THEME_META:
            self.remember_theme_style(old)
        self.data["theme"] = theme_id
        styles = self.data.get("theme_styles")
        saved = clean_theme_style(theme_id, styles.get(theme_id)) if isinstance(styles, dict) else None
        if saved is not None:
            self.data.update(saved)
        elif not keep_style:
            self.data.update(theme_style_defaults(theme_id))
        if reset_position and not self.data.get("position_preset"):
            self.data["position"] = None

    def reset(self) -> None:
        """恢复默认设置（保留待办数据、外观方案与历史记录）。"""
        keep = {k: bool(self.data.get(k)) for k in ("autostart", "hotkeys_enabled", "fullscreen_pause", "remind_sound")}
        presets = list(self.data.get("presets") or [])
        history = list(self.data.get("history") or [])
        self.data = default_config()
        self.data.update(keep)
        self.data["presets"] = presets
        self.data["history"] = history
        self.save()

    @property
    def accent(self) -> str:
        return self.data.get("accent_color") or theme_meta(self.data["theme"])["accent"]

    def appearance_key(self) -> tuple:
        """用于判断是否需要重绘时钟的签名。"""
        d = self.data
        return (
            d["theme"], d["font"], d["size_pct"], d["alpha"], d.get("fg_alpha", 100), d.get("bg_alpha", 100),
            d["text_color"], d["accent_color"],
            d["card"], d["show_seconds"], d["use_24h"], d["show_date"], d["show_weekday"], d["show_lunar"],
            d["date_format"], d["date_template"], d["date_size"], d["date_align"], d["date_font"],
            d["date_color"], d["date_alpha"], d["date_pill"],
            bool(d.get("todo_entry_solid_always", False)),
        )


# ---------------------------------------------------------------------------
# 待办到期时间 / 提醒输入解析
# ---------------------------------------------------------------------------
def clean_due(value: Any) -> Optional[str]:
    """规范化待办到期时间（本地 naive ISO，精确到秒）；非法返回 None。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt.isoformat(timespec="seconds")


def parse_due(value: Any) -> Optional[datetime]:
    s = clean_due(value)
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def format_due(value: Any, now: Optional[datetime] = None) -> str:
    """待办到期时间的紧凑显示：今天 09:00 / 明天 09:00 / 12-24 09:00。"""
    dt = parse_due(value)
    if dt is None:
        return ""
    now = now or datetime.now()
    hm = dt.strftime("%H:%M")
    days = (dt.date() - now.date()).days
    if days == 0:
        return f"今天 {hm}"
    if days == 1:
        return f"明天 {hm}"
    if days == -1:
        return f"昨天 {hm}"
    if dt.year == now.year:
        return f"{dt.month:02d}-{dt.day:02d} {hm}"
    return f"{dt.year}-{dt.month:02d}-{dt.day:02d} {hm}"


_DATE_INPUT_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_MD_INPUT_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})$")
_HM_INPUT_RE = re.compile(r"^(\d{1,2})[:：](\d{1,2})$")


def parse_hm_input(text: Any) -> Optional[tuple[int, int]]:
    m = _HM_INPUT_RE.match(str(text or "").strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mi <= 59:
        return h, mi
    return None


def parse_date_input(text: Any, now: Optional[datetime] = None) -> Optional[date]:
    """解析日期输入：2026-12-16 / 2026/12/16 / 12-16 / 20261216 / 今天 / 明天 / 后天。"""
    now = now or datetime.now()
    s = str(text or "").strip()
    if not s:
        return None
    s = s.replace("年", "-").replace("月", "-").replace("日", "").replace("号", "").strip()
    low = s.lower()
    if low in ("今天", "today", "t"):
        return now.date()
    if low in ("明天", "tomorrow"):
        return now.date() + timedelta(days=1)
    if low == "后天":
        return now.date() + timedelta(days=2)
    try:
        m = _DATE_INPUT_RE.match(s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _MD_INPUT_RE.match(s)
        if m:
            d = date(now.year, int(m.group(1)), int(m.group(2)))
            # 省略年份的日期若已过去很久（超过 60 天），按“明年的这一天”理解
            if (now.date() - d).days > 60:
                try:
                    d = d.replace(year=d.year + 1)
                except ValueError:
                    pass
            return d
        if re.fullmatch(r"\d{8}", s):
            return date(int(s[:4]), int(s[4:6]), int(s[6:]))
    except ValueError:
        return None
    return None


def parse_due_input(date_text: Any, time_text: Any, now: Optional[datetime] = None) -> tuple[Optional[datetime], str]:
    """解析日期 + 时间输入，返回 (datetime, 错误提示)；成功时错误提示为空字符串。"""
    now = now or datetime.now()
    d = parse_date_input(date_text, now)
    if d is None:
        return None, "日期格式应为 2026-12-16（可输入 12-16、今天、明天、后天）"
    raw_t = str(time_text or "").strip()
    hm = parse_hm_input(raw_t if raw_t else "09:00")
    if hm is None:
        return None, "时间格式应为 09:30（24 小时制）"
    return datetime(d.year, d.month, d.day, hm[0], hm[1]), ""


# ---------------------------------------------------------------------------
# 待办存储
# ---------------------------------------------------------------------------
class TaskStore:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else TASKS_PATH
        self.tasks: list[dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = raw.get("tasks", []) if isinstance(raw, dict) else []
            cleaned = []
            for t in items:
                if not isinstance(t, dict):
                    continue
                text = str(t.get("text", "")).strip()
                if not text:
                    continue
                cleaned.append({
                    "id": str(t.get("id") or uuid.uuid4().hex[:10]),
                    "text": text[:300],
                    "done": bool(t.get("done", False)),
                    "star": bool(t.get("star", False)),
                    "created": float(t.get("created") or time.time()),
                    "done_at": t.get("done_at") if t.get("done_at") is not None else None,
                    "due": clean_due(t.get("due")),
                    "alarm": bool(t.get("alarm", False)),
                    "alarm_id": str(t.get("alarm_id")) if t.get("alarm_id") else None,
                })
            self.tasks = cleaned
        except FileNotFoundError:
            self.tasks = []
        except Exception:
            logging.warning("读取待办失败，已忽略损坏文件", exc_info=True)
            self.tasks = []

    def save(self) -> None:
        try:
            atomic_write_json(self.path, {"version": 1, "tasks": self.tasks})
        except Exception:
            logging.warning("保存待办失败", exc_info=True)

    def pending(self) -> list[dict[str, Any]]:
        """界面顺序：星标优先，其次按创建时间倒序（新任务在最上方）。"""
        items = [t for t in self.tasks if not t["done"]]
        items.sort(key=lambda t: (0 if t["star"] else 1, -float(t["created"])))
        return items

    def done(self) -> list[dict[str, Any]]:
        items = [t for t in self.tasks if t["done"]]
        items.sort(key=lambda t: -float(t.get("done_at") or 0))
        return items

    def pending_count(self) -> int:
        return sum(1 for t in self.tasks if not t["done"])

    def done_count(self) -> int:
        return sum(1 for t in self.tasks if t["done"])

    def pending_by_day(self) -> dict[date, list[dict[str, Any]]]:
        """未完成待办按到期日期分组，组内按时间先后排序（供日历格与详情使用）。"""
        out: dict[date, list[dict[str, Any]]] = {}
        for t in self.tasks:
            if t.get("done"):
                continue
            due = parse_due(t.get("due"))
            if due is None:
                continue
            out.setdefault(due.date(), []).append(t)
        for items in out.values():
            items.sort(key=lambda t: (
                parse_due(t.get("due")) or datetime.max,
                -float(t.get("created") or 0),
            ))
        return out

    def get(self, task_id: str) -> Optional[dict[str, Any]]:
        for t in self.tasks:
            if t["id"] == task_id:
                return t
        return None

    def add(self, text: str, star: bool = False, due: Any = None, alarm: bool = False) -> Optional[dict[str, Any]]:
        text = " ".join(str(text).split()).strip()
        if not text:
            return None
        task = {
            "id": uuid.uuid4().hex[:10],
            "text": text[:120],
            "done": False,
            "star": bool(star),
            "created": time.time(),
            "done_at": None,
            "due": clean_due(due),
            "alarm": bool(alarm),
            "alarm_id": None,
        }
        self.tasks.append(task)
        self.save()
        return task

    def set_schedule(self, task_id: str, due: Any = None, alarm: bool = False,
                     alarm_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """设置待办的日期时间与联动闹钟标记（不落盘闹钟本身，由调用方维护 TimerStore）。"""
        t = self.get(task_id)
        if not t:
            return None
        t["due"] = clean_due(due)
        t["alarm"] = bool(alarm)
        t["alarm_id"] = str(alarm_id) if alarm_id else None
        self.save()
        return t

    def clear_alarm_link(self, task_id: str) -> Optional[dict[str, Any]]:
        """解除联动闹钟（保留日期时间），用于完成待办时取消即将到来的响铃。"""
        t = self.get(task_id)
        if not t:
            return None
        t["alarm"] = False
        t["alarm_id"] = None
        self.save()
        return t

    def toggle_done(self, task_id: str) -> Optional[dict[str, Any]]:
        t = self.get(task_id)
        if not t:
            return None
        t["done"] = not t["done"]
        t["done_at"] = time.time() if t["done"] else None
        self.save()
        return t

    def toggle_star(self, task_id: str) -> Optional[dict[str, Any]]:
        t = self.get(task_id)
        if not t:
            return None
        t["star"] = not t["star"]
        self.save()
        return t

    def delete(self, task_id: str) -> Optional[tuple[dict[str, Any], int]]:
        for i, t in enumerate(self.tasks):
            if t["id"] == task_id:
                item = self.tasks.pop(i)
                self.save()
                return item, i
        return None

    def restore(self, task: dict[str, Any], index: Optional[int] = None) -> None:
        if any(t["id"] == task["id"] for t in self.tasks):
            return
        if index is None or index < 0 or index > len(self.tasks):
            self.tasks.append(task)
        else:
            self.tasks.insert(index, task)
        self.save()

    def clear_done(self) -> list[dict[str, Any]]:
        removed = [t for t in self.tasks if t["done"]]
        if removed:
            self.tasks = [t for t in self.tasks if not t["done"]]
            self.save()
        return removed


# ---------------------------------------------------------------------------
# 开机自启（仅用户级 HKCU，用户主动开启才写入）
# ---------------------------------------------------------------------------
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "DeskClockWidget"


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        # 打包后的 exe 直接作为开机启动命令
        return f'"{sys.executable}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    interp = pyw if pyw.exists() else exe
    return f'"{interp}" "{BASE_DIR / "deskclock.py"}"'


def is_autostart_enabled() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _RUN_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enabled: bool) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, _startup_command())
            else:
                try:
                    winreg.DeleteValue(key, _RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        logging.warning("写入开机自启失败", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# 全局快捷键线程
# ---------------------------------------------------------------------------
class HotkeyThread(threading.Thread):
    """在独立线程注册全局快捷键，通过 out_queue 投递 ('hotkey', id)。"""

    def __init__(self, bindings: list[tuple[int, int, int, str]], out_queue: "queue.Queue"):
        super().__init__(daemon=True, name="DeskClockHotkeys")
        self.bindings = bindings
        self.out = out_queue
        self.status: dict[int, bool] = {}
        self.ready = threading.Event()
        self._tid: Optional[int] = None

    def run(self) -> None:
        if not IS_WINDOWS:
            self.ready.set()
            return
        self._tid = int(kernel32.GetCurrentThreadId())
        msg = wt.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        for hid, mods, vk, _label in self.bindings:
            ok = bool(user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk))
            self.status[hid] = ok
            if not ok:
                logging.warning("快捷键注册失败 id=%s err=%s", hid, ctypes.get_last_error())
        self.ready.set()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    self.out.put(("hotkey", int(msg.wParam)))
        finally:
            for hid, *_ in self.bindings:
                try:
                    user32.UnregisterHotKey(None, hid)
                except Exception:
                    pass

    def stop(self, wait: bool = True) -> None:
        if IS_WINDOWS and self._tid:
            try:
                user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if wait and self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=1.0)


# ---------------------------------------------------------------------------
# 单实例：命名互斥体 + 本地 UDP 唤出已有实例的设置面板
# ---------------------------------------------------------------------------
class SingleInstance:
    MUTEX_NAME = "Local\\DeskClockWidget_Singleton_v1"
    PORT = 47653

    def __init__(self, enabled: bool = True):
        self.enabled = enabled and IS_WINDOWS
        self.handle = None
        self.already_running = False
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        if self.enabled:
            try:
                h = kernel32.CreateMutexW(None, False, self.MUTEX_NAME)
                err = ctypes.get_last_error()
                self.handle = h
                self.already_running = err == ERROR_ALREADY_EXISTS
            except Exception:
                self.enabled = False

    def signal_existing(self, message: str = "open-settings") -> bool:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.4)
            s.sendto(message.encode("ascii"), ("127.0.0.1", self.PORT))
            s.close()
            return True
        except OSError:
            return False

    def start_listener(self, out_queue: "queue.Queue") -> bool:
        if not self.enabled:
            return False
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", self.PORT))
            s.settimeout(0.5)
            self._sock = s
        except OSError:
            logging.info("单实例信号端口不可用，仍可正常使用")
            return False

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    data, _ = s.recvfrom(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                msg = data.decode("ascii", "ignore").strip()
                if msg in (
                    "open-settings", "open-tasks", "open-timers",
                    "toggle-settings", "toggle-tasks", "toggle-timers",
                ):
                    out_queue.put(("ui", msg))
            try:
                s.close()
            except OSError:
                pass

        threading.Thread(target=loop, daemon=True, name="DeskClockSignal").start()
        return True

    def close(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self.handle:
            try:
                kernel32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None
