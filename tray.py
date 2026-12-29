# -*- coding: utf-8 -*-
"""系统托盘图标（纯 ctypes，无 pywin32 依赖）。

左键单击：开关待办面板；双击：开关设置面板；右键：完整操作菜单。
菜单命令通过 queue.Queue 投递给主线程，避免跨线程操作 Tk。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import queue
import threading
import time
from typing import Any, Callable, Optional

from dc_paths import RES_DIR

log = logging.getLogger("deskclock.tray")

if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    for _fn, _restype in (
        (user32.LoadImageW, wt.HICON),
        (user32.LoadIconW, wt.HICON),
        (user32.CreateWindowExW, wt.HWND),
        (user32.CreatePopupMenu, wt.HMENU),
        (kernel32.GetModuleHandleW, wt.HINSTANCE),
        (user32.DefWindowProcW, ctypes.c_ssize_t),
        (user32.GetForegroundWindow, wt.HWND),
    ):
        _fn.restype = _restype
else:
    user32 = shell32 = kernel32 = ole32 = None

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_STATE, NIF_INFO = 0x1, 0x2, 0x4, 0x8, 0x10
WM_RBUTTONUP, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0205, 0x0202, 0x0203
WM_COMMAND, WM_CLOSE, WM_DESTROY, WM_NULL, WM_APP_TRAY = 0x0111, 0x0010, 0x0002, 0x0000, 0x8001
WM_APP_TIP, WM_APP_NOTIFY = 0x8002, 0x8003
WM_TIMER = 0x0113
# 托盘左键单击 / 双击的区分窗口：单击先等这么久，确认不是双击再执行
TRAY_CLICK_TIMER = 1
TRAY_SINGLE_DELAY_MS = 260
MF_STRING, MF_SEPARATOR, MF_CHECKED, MF_DISABLED, MF_POPUP = 0x0, 0x0800, 0x0008, 0x0002, 0x0010
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
THEME_CMD_BASE = 500

MENU_ITEMS = [
    (100, "待办清单"),
    (101, "定时与闹钟"),
    (102, "外观设置"),
    (109, "日历"),
    (110, "解锁以便拖动"),
    (111, "恢复穿透并锁定"),
    (103, "开机自启动"),
    (104, "全局快捷键"),
    (105, "锁定位置"),
    (113, "完全固定（不响应鼠标）"),
    (106, "显示 / 隐藏时钟"),
    (107, "重置时钟位置"),
    (112, "回到右下角"),
    (108, "退出桌面时钟"),
]
CHECKABLE = {103: "autostart", 104: "hotkeys", 105: "locked", 113: "fixed_mode", 106: "visible"}

COMMANDS = {
    100: "toggle-tasks", 101: "toggle-timers", 102: "toggle-settings", 109: "toggle-calendar",
    110: "unlock-drag", 111: "relock", 103: "toggle-autostart", 104: "toggle-hotkeys",
    105: "toggle-locked", 113: "toggle-fixed", 106: "toggle-visible", 107: "reset-position", 112: "dock-br", 108: "quit",
}


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_byte * 8),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uTimeout", wt.UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wt.HICON),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HCURSOR),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


if user32 is not None:
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    user32.CreateWindowExW.restype = wt.HWND
    user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.LoadImageW.restype = wt.HICON
    user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
    user32.LoadIconW.restype = wt.HICON
    user32.DestroyIcon.argtypes = [wt.HICON]
    user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    user32.TrackPopupMenuEx.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    user32.AttachThreadInput.restype = wt.BOOL
    kernel32.GetCurrentThreadId.restype = wt.DWORD
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
    user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wt.BOOL


class TrayIcon:
    """在独立 Win32 消息线程中维护托盘图标；所有 UI 动作通过命令队列回传。"""

    def __init__(self, commands: "queue.Queue", icon_path: Optional[str] = None,
                 state_provider: Optional[Callable[[], dict[str, Any]]] = None,
                 tooltip_provider: Optional[Callable[[], str]] = None,
                 foreground_provider: Optional[Callable[[], int]] = None):
        self.commands = commands
        self.foreground_provider = foreground_provider
        self.icon_path = str(icon_path or RES_DIR / "assets" / "deskclock.ico")
        self.state_provider = state_provider or (lambda: {})
        self.tooltip_provider = tooltip_provider or (lambda: "桌面时钟")
        self._thread: Optional[threading.Thread] = None
        self._hwnd = 0
        self._hicon = 0
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._lock = threading.RLock()
        self._wndproc_ref = None
        self._menu_themes: list[str] = []
        self._pending_tip: Optional[str] = None
        self._pending_notify: Optional[tuple[str, str]] = None
        self._last_tip = ""
        # 单击 / 双击区分：左键抬起先挂起，确认不是双击再切换待办面板
        self._pending_click: Optional[str] = None
        self._dblclk_at = 0.0
        self.available = False
        if user32 is not None:
            try:
                self._thread = threading.Thread(target=self._run, daemon=True, name="DeskClockTray")
                self._thread.start()
                self._ready.wait(timeout=2.0)
                self.available = bool(self._hwnd)
            except Exception:
                log.warning("托盘初始化失败", exc_info=True)

    # ------------------------------------------------------------------ 线程
    def _make_data(self, flags: int, tip: str = "") -> _NOTIFYICONDATAW:
        data = _NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = flags
        data.uCallbackMessage = WM_APP_TRAY
        data.hIcon = self._hicon
        if tip:
            data.szTip = tip[:127]
        return data

    def _notify(self, action: int, data: _NOTIFYICONDATAW) -> bool:
        try:
            return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))
        except Exception:
            log.debug("Shell_NotifyIcon failed", exc_info=True)
            return False

    def _tip(self) -> str:
        try:
            return str(self.tooltip_provider() or "桌面时钟")[:127]
        except Exception:
            return "桌面时钟"

    def _emit(self, cmd: str) -> None:
        try:
            self.commands.put(("tray", cmd))
        except Exception:
            pass

    def _show_menu(self) -> None:
        try:
            state = dict(self.state_provider() or {})
            hmenu = user32.CreatePopupMenu()
            if not hmenu:
                return
            user32.AppendMenuW(hmenu, MF_STRING | MF_DISABLED, 0, "桌面时钟  ·  DeskClock")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

            # 快速切换主题（子菜单，当前主题打勾）
            self._menu_themes = []
            themes = list(state.get("themes") or [])
            if themes:
                hsub = user32.CreatePopupMenu()
                for tid, tname in themes:
                    flags = MF_STRING | (MF_CHECKED if tid == state.get("theme") else 0)
                    user32.AppendMenuW(hsub, flags, THEME_CMD_BASE + len(self._menu_themes), tname)
                    self._menu_themes.append(tid)
                if hsub:
                    user32.AppendMenuW(hmenu, MF_STRING | MF_POPUP, int(hsub), "快速切换主题")
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

            layout = [
                100, 101, 109, 102, "sep",
                110, 111, 105, 113, 112, 107, "sep",
                106, 103, 104, "sep",
                108,
            ]
            labels = dict(MENU_ITEMS)
            for mid in layout:
                if mid == "sep":
                    user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    continue
                flags = MF_STRING
                if mid in CHECKABLE and state.get(CHECKABLE[mid]):
                    flags |= MF_CHECKED
                label = labels.get(mid, str(mid))
                if mid == 111 and state.get("relock_label"):
                    label = str(state.get("relock_label"))
                user32.AppendMenuW(hmenu, flags, mid, label)
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self._hwnd)
            selected = int(user32.TrackPopupMenuEx(
                hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, self._hwnd, None) or 0)
            user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
            user32.DestroyMenu(hmenu)
            if selected:
                if THEME_CMD_BASE <= selected < THEME_CMD_BASE + len(self._menu_themes):
                    self._emit(f"theme:{self._menu_themes[selected - THEME_CMD_BASE]}")
                else:
                    command = COMMANDS.get(selected)
                    if command:
                        self._emit(command)
            fg = None
            try:
                fg = int(self.foreground_provider() or 0) if self.foreground_provider else 0
                if fg:
                    user32.SetForegroundWindow(fg)
            except Exception:
                pass
        except Exception:
            log.warning("托盘菜单显示失败", exc_info=True)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_APP_TRAY:
                event = int(lparam) & 0xFFFF
                if event == WM_RBUTTONUP:
                    self._show_menu()
                elif event == WM_LBUTTONUP:
                    self._on_tray_up(hwnd)
                elif event == WM_LBUTTONDBLCLK:
                    self._on_tray_dblclk(hwnd)
            elif msg == WM_TIMER and int(wparam) == TRAY_CLICK_TIMER:
                self._on_tray_timer(hwnd)
            elif msg == WM_APP_TIP:
                self._apply_pending_tip()
                return 0
            elif msg == WM_APP_NOTIFY:
                self._apply_pending_notify()
                return 0
            elif msg == WM_COMMAND:
                mid = int(wparam) & 0xFFFF
                command = COMMANDS.get(mid)
                if command:
                    self._emit(command)
                return 0
            elif msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                if self._hicon:
                    self._notify(NIM_DELETE, self._make_data(NIF_MESSAGE | NIF_ICON | NIF_TIP, self._tip()))
                    try:
                        user32.DestroyIcon(self._hicon)
                    except Exception:
                        pass
                    self._hicon = 0
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.warning("托盘消息处理异常 msg=%s", msg, exc_info=True)
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam) or 0)

    # ------------------------------------------------------------------ 左键单击 / 双击
    def _on_tray_up(self, hwnd) -> None:
        """左键抬起：先挂起一小段时间，确认不是双击再切换待办面板。"""
        if self._dblclk_at and (time.monotonic() - self._dblclk_at) < 1.0:
            # 双击后系统还会补一次抬起，忽略即可（避免待办面板开一次又关一次）
            self._dblclk_at = 0.0
            return
        self._pending_click = "toggle-tasks"
        try:
            if user32.SetTimer(hwnd, TRAY_CLICK_TIMER, TRAY_SINGLE_DELAY_MS, None):
                return
        except Exception:
            log.debug("设置托盘单击定时器失败", exc_info=True)
        # 定时器不可用：退化为立即执行
        self._pending_click = None
        self._emit("toggle-tasks")

    def _on_tray_dblclk(self, hwnd) -> None:
        """左键双击：取消尚未执行的单击，只打开设置面板。"""
        self._dblclk_at = time.monotonic()
        self._pending_click = None
        try:
            user32.KillTimer(hwnd, TRAY_CLICK_TIMER)
        except Exception:
            log.debug("取消托盘单击定时器失败", exc_info=True)
        self._emit("toggle-settings")

    def _on_tray_timer(self, hwnd) -> None:
        """单击等待窗口结束：执行挂起的动作。"""
        try:
            user32.KillTimer(hwnd, TRAY_CLICK_TIMER)
        except Exception:
            pass
        action = self._pending_click
        self._pending_click = None
        if action:
            self._emit(action)

    def _run(self) -> None:
        try:
            ole32.OleInitialize(None)
        except Exception:
            pass
        try:
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"DeskClockTray_{os.getpid()}_{id(self)}"
            proto = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
            self._wndproc_ref = proto(self._wndproc)  # 保活，避免回调被 GC
            wc = _WNDCLASSW()
            wc.style = 0
            wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p).value
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            if not user32.RegisterClassW(ctypes.byref(wc)):
                log.warning("注册托盘窗口类失败 err=%s", ctypes.get_last_error())
                return
            # HWND_MESSAGE = -3：消息窗口，不可见、不占任务栏
            hwnd = user32.CreateWindowExW(0, cls_name, "DeskClockTray", 0, 0, 0, 0, 0,
                                          ctypes.c_void_p(-3), None, hinst, None)
            if not hwnd:
                log.warning("创建托盘消息窗口失败")
                return
            self._hwnd = int(hwnd)
            self._hicon = int(user32.LoadImageW(None, self.icon_path, 1, 32, 32, 0x10) or 0)
            if not self._hicon:
                self._hicon = int(user32.LoadIconW(None, 32512) or 0)  # 退化为系统默认图标
            data = self._make_data(NIF_MESSAGE | NIF_ICON | NIF_TIP, self._tip())
            if not self._notify(NIM_ADD, data):
                log.warning("添加托盘图标失败 err=%s", ctypes.get_last_error())
            else:
                self._ready.set()
                self._apply_pending_tip()
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            log.warning("托盘线程异常", exc_info=True)
        finally:
            self._ready.set()

    # ------------------------------------------------------------------ 外部调用
    def _apply_pending_tip(self) -> None:
        """在托盘线程内更新提示文字（Shell_NotifyIcon 只由托盘线程调用）。"""
        with self._lock:
            tip = self._pending_tip
            self._pending_tip = None
        if tip is None or not self._hwnd or not self._hicon:
            return
        if tip == self._last_tip:
            return
        try:
            if self._notify(NIM_MODIFY, self._make_data(NIF_TIP, tip[:127])):
                self._last_tip = tip[:127]
        except Exception:
            log.debug("托盘提示更新失败", exc_info=True)

    def _apply_pending_notify(self) -> None:
        with self._lock:
            payload = self._pending_notify
            self._pending_notify = None
        if payload is None or not self._hwnd or not self._hicon:
            return
        title, text = payload
        try:
            data = self._make_data(NIF_INFO | NIF_TIP, self._last_tip or self._tip())
            data.szInfoTitle = str(title)[:63]
            data.szInfo = str(text)[:255]
            data.uTimeout = 6000
            data.dwInfoFlags = 0
            self._notify(NIM_MODIFY, data)
        except Exception:
            log.debug("托盘气泡通知失败", exc_info=True)

    def set_tooltip(self, text: str) -> None:
        """主线程调用：只投递到托盘线程，不跨线程调用 Shell_NotifyIcon。"""
        try:
            tip = str(text)[:127]
        except Exception:
            return
        with self._lock:
            self._pending_tip = tip
            hwnd = self._hwnd
        if hwnd and self.available:
            try:
                user32.PostMessageW(hwnd, WM_APP_TIP, 0, 0)
            except Exception:
                pass

    def notify(self, title: str, text: str) -> None:
        try:
            payload = (str(title), str(text))
        except Exception:
            return
        with self._lock:
            self._pending_notify = payload
            hwnd = self._hwnd
        if hwnd and self.available:
            try:
                user32.PostMessageW(hwnd, WM_APP_NOTIFY, 0, 0)
            except Exception:
                pass

    def stop(self) -> None:
        if not self._thread or not self._hwnd:
            return
        try:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass
        self._thread.join(timeout=2.0)
        self.available = False
        self._hwnd = 0
