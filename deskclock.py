# -*- coding: utf-8 -*-
"""桌面时钟 DeskClock 主程序。

轻量 Windows 桌面时钟：墨影三联巨幕（默认，呼应原壁纸时钟）+ 21 套可调风格、
右下角常驻小加号待办入口、全局快捷键、系统托盘替代方案（重启启动器唤出设置）。
仅依赖 Python 标准库 + Pillow + 可选 vendored lunardate。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import queue
import re
import sys
import time
import tkinter as tk
import tkinter.colorchooser as colorchooser
import tkinter.filedialog as filedialog
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageTk

from clock_themes import RenderResult, render_clock, render_countdown_display, render_focus_clock
from core import (
    APP_TITLE, DATA_DIR, HISTORY_LIMIT, HOTKEY_DEFAULTS,
    PRESET_LIMIT, PRESET_NAME_MAX, Config, HotkeyThread, SingleInstance, TaskStore, WS_EX_NOACTIVATE,
    WS_EX_APPWINDOW, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT, atomic_write_json, bring_to_front,
    capture_desktop_icons, clear_topmost,
    clean_theme_style, theme_style_defaults,
    create_icon_overlay, desktop_host_above, desktop_icon_rects, destroy_icon_overlay, detach_from_desktop_layer,
    format_date,
    get_cursor_pos, get_dpi_scale, get_root_window_at, get_window_pid, get_work_area,
    get_wrapper_hwnd, gdi32, GW_HWNDPREV, invalidate_desktop_icon_cache, is_autostart_enabled,
    is_desktop_list_at, is_foreground_fullscreen, left_button_down,
    is_icon_overlay_above, is_on_desktop_layer,
    create_showdesktop_probe, destroy_showdesktop_probe, is_show_desktop_raised,
    raise_window_above_raised_desktop, lower_window_from_raised_desktop, is_window_topmost,
    is_shell_window, is_window_above, list_monitors, make_tool_window, parse_hotkey,
    pin_window_visible, place_icon_overlay, send_to_desktop_layer, set_autostart, set_dpi_awareness,
    set_pin_allow_hide, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOOWNERZORDER, SWP_NOREDRAW, SWP_NOSIZE,
    set_window_ex_style, set_window_icon_holes, setup_logging, show_icon_overlay, theme_for_time, time_parts,
    user32,
)
from dc_gfx import draw_tracked, font, mask_layer, paste_rounded, render_text, rgb, tracked_width
from dc_layer import reset_layered_for_update, update_layered_window
from dc_meta import THEME_META, THEME_ORDER, palette_for
import holiday_feed
import holidays
from panels import (
    KEY_COLOR, CalendarPanel, QuickTodoPanel, ReminderPanel, SettingsPanel, TaskAlarmPanel, TaskPanel, TimerPanel,
)
from timers import TimerStore, format_left
from tray import TrayIcon

log = logging.getLogger("deskclock")


def _double_click_delay_ms() -> int:
    """取系统双击间隔 + 少量余量，作为单击延迟确认窗口（毫秒）。

    只有“单击与双击动作不同”的区域（定时胶囊、时间热区与时钟空白）才需要等待；
    待办入口 / 日期沿用旧版逻辑，松手立即生效。
    """
    try:
        return max(220, int(user32.GetDoubleClickTime()) + 30)
    except Exception:
        return 520


def _double_click_distance() -> int:
    """系统双击判定允许的最大像素距离；超过它就算“点了两个地方”而不是双击。"""
    try:
        return max(6, int(user32.GetSystemMetrics(37)))  # SM_CXDOUBLECLK
    except Exception:
        return 6


def _overlay_capture_key(img: Image.Image) -> int:
    """抓图内容指纹（尺寸 + 四角与中心采样），用于判断两帧图标层画面是否基本相同。"""
    try:
        raw = img.tobytes()
        n = len(raw)
        if n <= 8192:
            return hash((img.size, raw))
        mid = max(0, n // 2 - 1024)
        return hash((img.size, raw[:4096], raw[mid:mid + 2048], raw[-4096:]))
    except Exception:
        return 0


def _set_clock_cursor(app, cur: str) -> None:
    """同步主画布与输入代理画布的光标形状（悬停手型 / 拖动四向 / 默认）。

    穿透模式下真正接收鼠标事件的是输入代理窗口，只改主画布光标用户看不到手型反馈，
    因此所有光标切换都通过这里一起设置。
    """
    for attr in ("canvas", "_proxy_canvas"):
        cv = getattr(app, attr, None)
        if cv is None:
            continue
        try:
            cv.config(cursor=cur)
        except Exception:
            pass


def _focus_icon_mask(kind: str, iw: float, ih: float, sw: float) -> Image.Image:
    """专注大屏右下角两枚裸图标的抗锯齿蒙版（4× 超采样 + LANCZOS 缩回）。

    kind="switch"：⇄ 切换样式（上箭右、下箭左，单侧箭翼，与参考图一致）；
    kind="collapse"：四角括号（四个 L 形角，臂朝内），表示退出专注大屏。
    """
    ss = 4
    gw = max(8, int(round((iw + sw * 2.0 + 4.0) * ss)))
    gh = max(8, int(round((ih + sw * 2.0 + 4.0) * ss)))
    m = Image.new("L", (gw, gh), 0)
    dr = ImageDraw.Draw(m)
    ox = (gw - iw * ss) / 2.0
    oy = (gh - ih * ss) / 2.0
    w_px = max(1, int(round(sw * ss)))
    r = w_px / 2.0
    if kind == "switch":
        W_, H_ = iw * ss, ih * ss
        y1 = oy + H_ * 0.231
        y2 = oy + H_ * 0.692
        x0, x1 = ox, ox + W_
        wing = min(W_ * 0.34, H_ * 0.30)
        for (xa, ya, xb, yb) in ((x0, y1, x1, y1), (x1, y1, x1 - wing, y1 - wing),
                                 (x0, y2, x1, y2), (x0, y2, x0 + wing, y2 + wing)):
            dr.line([(xa, ya), (xb, yb)], fill=255, width=w_px)
            for px_, py_ in ((xa, ya), (xb, yb)):
                dr.ellipse((px_ - r * 0.55, py_ - r * 0.55, px_ + r * 0.55, py_ + r * 0.55), fill=255)
    else:
        # 四角括号：四个 L 形角（臂朝内、拐角外圆内方，与参考图一致）
        W_, H_ = iw * ss, ih * ss
        arm = min(W_, H_) * 0.36
        for sx, sy in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)):
            gx = ox + (W_ if sx else 0.0)
            gy = oy + (H_ if sy else 0.0)
            ix_ = -1.0 if sx else 1.0
            iy_ = -1.0 if sy else 1.0
            # 线中心线内缩半个线宽，使线外缘正好落在图标外接框上
            px0 = gx + ix_ * r
            py0 = gy + iy_ * r
            # 竖臂（沿 y 向内）与横臂（沿 x 向内）；拐角用 r 半径小圆补圆
            dr.line([(px0, py0), (px0, py0 + iy_ * arm)], fill=255, width=w_px)
            dr.line([(px0, py0), (px0 + ix_ * arm, py0)], fill=255, width=w_px)
            dr.ellipse((px0 - r, py0 - r, px0 + r, py0 + r), fill=255)
            dr.ellipse((px0 + ix_ * arm - r, py0 - r, px0 + ix_ * arm + r, py0 + r), fill=255)
            dr.ellipse((px0 - r, py0 + iy_ * arm - r, px0 + r, py0 + iy_ * arm + r), fill=255)

    return m.resize((max(2, int(round(gw / ss))), max(2, int(round(gh / ss)))), Image.Resampling.LANCZOS)


class DeskClockApp:
    def __init__(self, open_panel: Optional[str] = None, single: Optional[SingleInstance] = None):
        set_dpi_awareness()
        self.single = single
        self.ui = get_dpi_scale()
        self.work = get_work_area()
        self.work_w = self.work[2] - self.work[0]
        self.work_h = self.work[3] - self.work[1]
        self.monitors: list[dict] = list_monitors()
        self._monitor_sig = self._monitor_signature(self.monitors)
        self._monitor_work_sig = self._monitor_work_signature(self.monitors)
        self.monitor_id = self.monitors[0]["id"]
        self.monitor_index = 0

        self.config = Config()
        self._apply_monitor(self._resolve_monitor(self.config.data.get("monitor")))
        self.tasks = TaskStore()
        self.timers = TimerStore()
        # 以注册表中的真实状态为准
        reg_auto = is_autostart_enabled()
        if reg_auto != bool(self.config.data.get("autostart")):
            self.config.data["autostart"] = reg_auto
            self.config.save()

        self.q: "queue.Queue" = queue.Queue()
        self.hover = False
        self.zone_hover: Optional[str] = None
        self._drag = None
        self._drag_pos = None
        self.result: Optional[RenderResult] = None
        self.photo = None
        self._img_item = None
        self._hwnd: Optional[int] = None
        # 鼠标穿透模式下的不可见输入代理窗口：与主时钟同位置、仅交互热区有窗口区域，
        # 点击按下瞬间就由系统路由到热区，不再依赖轮询抢时间摘 WS_EX_TRANSPARENT。
        self._proxy_win = None
        self._proxy_canvas = None
        self._proxy_hwnd: int = 0
        self._proxy_sig: object = None
        self._proxy_geom: Optional[tuple[int, int, int, int]] = None
        # 代理窗口当前是否处于显示态 / 扩展样式是否已对齐：用于巡检快速跳过重复同步
        self._proxy_shown = False
        self._proxy_style_ok = False
        # 上一轮 _sync_icon_holes 时桌面是否被提到前台：由前→后回落时失效图标缓存
        self._holes_desktop_front: Optional[bool] = None
        self._last_tray_poll = 0.0
        self._clock_job = None
        self._tick_job = None
        self._save_job = None
        self._last_sig = None
        self._quitting = False
        self._hotkey_notified = False
        self._fullscreen_paused = False
        self._fullscreen_check = 0.0
        self._fs_pending = False
        self._fs_since = 0.0
        self._timer_check = 0.0
        self._monitor_check = 0.0
        self._last_alpha: Optional[int] = None
        self._tk_alpha: Optional[int] = None
        self._canvas_size: Optional[tuple[int, int]] = None
        self._geom: Optional[tuple[int, int, int, int]] = None
        self._holes_sig: object = ()
        # 桌面图标叠层：主窗口在图标处留出点击通道，叠层窗口把“时钟 + 图标层”合成显示在图标处
        self._holes: list[tuple[int, int, int, int]] = []
        self._overlay_hwnd = 0
        self._overlay_visible = False
        self._overlay_src = None
        self._overlay_alpha = 100
        self._overlay_xy = (0, 0)
        self._overlay_icon_cache: dict = {"img": None, "box": None, "ox": 0, "oy": 0, "t": 0.0,
                                          "key": None, "checked": 0.0}
        # 叠层图标抓取节流：目标区域画面没变时，抓图间隔从 0.25s 放慢到 1.2s；
        # 桌面列表视图重绘 / 位置变化 / 拖拽松手 / 切换层级时缓存被主动失效，立即重新抓取。
        self._overlay_icon_next_check = 0.0
        self._overlay_done: object = None
        # 桌面图标拖动：系统拖拽影像（SysDragImage）天然绘制在所有普通窗口之上，
        # 跟随桌面模式不再给时钟开透明洞（开洞会让拖动影像 / 壁纸背景穿过时钟出现“穿透”），
        # 只做拖动过程中的避让区刷新与叠层同步；固定模式整窗 WS_EX_TRANSPARENT 可穿透拖动。
        self._icon_drag: Optional[dict] = None
        self._icon_drag_hole: Optional[tuple[int, int, int, int]] = None
        self._icon_drag_btn = False
        # 外部拖拽（从资源管理器 / 浏览器 / 其它窗口拖文件、图片等经过时钟）：
        # 按下点不在时钟也不在桌面图标列表、左键按住移动超过阈值时判定。期间时钟只当壁纸：
        # 隐藏输入代理并让主窗整窗鼠标穿透，拖拽与落点直接穿透到下方窗口 / 桌面，拖拽结束恢复。
        self._ext_drag = False
        self._ext_drag_btn = False
        self._ext_drag_state: Optional[dict] = None
        # 翻页主题动效：上一帧显示的数字组 / 当前翻页动画状态 / 帧定时器
        self._flip_shown: Optional[list[str]] = None
        self._flip_anim: Optional[dict] = None
        self._flip_job = None
        # 倒计时替换显示：非 None 时时钟界面被该倒计时放大显示替代，双击空白 / 到点恢复
        self._countdown_display_id: Optional[str] = None
        # 专注大屏模式：双击时钟空白进入纯黑专注屏，翻页/圆盘点击切换，右下角图标胶囊收缩退出
        self._focus_mode = False
        self._focus_win = None
        self._focus_canvas = None
        self._focus_photo = None
        self._focus_job = None
        self._focus_key_job = None
        self._focus_style = "flip"
        self._focus_collapse_rect = None
        self._focus_switch_rect = None
        # 专注大屏翻页主题的动效状态（与主时钟的 _flip_shown/_flip_anim 相互独立）
        self._focus_flip_shown: Optional[list[str]] = None
        self._focus_flip_anim: Optional[dict] = None
        self._focus_flip_job = None
        # 专注大屏整屏静态底图（纯黑 + 日历 + 提示 + 收缩按钮）缓存，翻页每一帧只重画时钟区域
        self._focus_base_key = None
        self._focus_base_photo = None
        self._focus_clock_item = None
        self._focus_clock_photo = None
        self._focus_clock_rect: Optional[tuple[int, int, int, int]] = None
        # 专注大屏翻页局部更新块（画布项与 PhotoImage 按牌位复用）
        self._focus_patch_items: list = []
        self._focus_patch_photos: list = []
        self._restore_panels: list[str] = []
        self._pending_reminders: list[dict] = []
        # Win+D / 显示桌面会把普通工具窗一起最小化；时钟固定显示，巡检时自动恢复
        self._last_showdesktop_restore = 0.0
        # 当前是否处于 Win+D 显示桌面状态：期间不恢复、不与系统对抗，退出时恢复一次，消除抖动
        self._sd_state = False
        # Win+D 显示桌面期间是否已把时钟临时抬到置顶带底部（高于被抬起的桌面）
        self._sd_raised = False
        self._hidden_by_user = False
        # 主动隐藏的代次：防止延迟放行钩子把后续的隐藏也一并放行
        self._pin_hide_gen = 0
        # 显示桌面（Win+D）临时抬升标记：抬升期间按“桌面在前”处理、不挖洞不叠层，
        # 退出显示桌面后再清掉临时置顶并放回桌面层
        if not hasattr(self, "_sd_raised"):
            self._sd_raised = False
        # 临时解锁拖动会话：保存解锁前的持久配置，重锁 / 退出时原样还原
        self._drag_session: Optional[dict] = None
        self._press: Optional[dict] = None
        # 单击 / 双击区分：release 后延迟确认单击，若双击窗口内出现第二次按下则取消单击
        self._click_job = None
        self._suppress_click = False
        self._pending_action: Optional[tuple] = None
        # 上一次按下的屏幕坐标 / 时刻：用于判断新的按下是“双击”还是“点了另一个地方”
        self._last_press_xy: Optional[tuple] = None
        self._last_press_t: Optional[float] = None
        self._today = date.today()
        # 节假日 / 调休数据自动更新：后台线程拉取，主线程轮询结果并刷新日历与设置页
        self._holiday_year = self._today.year
        self._holiday_job = None
        self._holiday_busy = False
        self._holiday_msg = ""
        self._holiday_msg_until = 0.0
        self._holiday_last: Optional[dict] = None
        self._ulw_ok = False
        self._tray_state_cache: dict = {}
        self._tray_tip_cache = "桌面时钟"

        # 主窗口即时钟窗口：无边框、透明键色、不占任务栏
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_TITLE)
        self.root.overrideredirect(True)
        self.root.configure(bg=KEY_COLOR)
        # 不使用 Tk 的 -transparentcolor：它会调用 SetLayeredWindowAttributes，
        # 使随后基于 UpdateLayeredWindow 的逐像素透明提交失败（ERROR_INVALID_PARAMETER）。
        # 时钟优先走逐像素透明路径；仅当该路径不可用时才在回退分支里启用颜色键。
        self._key_color_set = False
        self.root.attributes("-topmost", bool(self.config.data["topmost"]))
        self.root.report_callback_exception = self._tk_exception

        self.canvas = tk.Canvas(self.root, bg=KEY_COLOR, highlightthickness=0, bd=0, takefocus=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Motion>", self._on_clock_motion)
        self.canvas.bind("<Leave>", self._on_clock_leave)
        self.canvas.bind("<Button-1>", self._on_clock_press)
        self.canvas.bind("<B1-Motion>", self._on_clock_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_clock_release)
        self.canvas.bind("<Button-3>", self._on_clock_menu)
        self.canvas.bind("<Double-Button-1>", self._on_clock_double)
        self.canvas.bind("<Double-ButtonRelease-1>", self._on_clock_double_release)

        # 面板按需创建：首次打开时才构建，降低常驻内存
        self.task_panel: Optional[TaskPanel] = None
        self.settings_panel: Optional[SettingsPanel] = None
        self.timer_panel: Optional[TimerPanel] = None
        self.reminder_panel: Optional[ReminderPanel] = None
        self.calendar_panel: Optional[CalendarPanel] = None
        self.quick_todo_panel: Optional[QuickTodoPanel] = None
        self.task_alarm_panel: Optional[TaskAlarmPanel] = None

        # 全局快捷键线程（可在设置/托盘里随时开关）
        self.hotkeys: Optional[HotkeyThread] = None
        self._hotkey_notified = False
        if self.config.data.get("hotkeys_enabled", True):
            self._start_hotkeys()

        if self.single is not None:
            self.single.start_listener(self.q)

        # 系统托盘：左键待办、双击设置、右键完整菜单。
        # 托盘线程绝不直接触碰 Tk / 数据存储：state_provider 与 tooltip_provider 只返回
        # 主线程维护好的缓存快照，避免跨线程调用 Tk 造成偶发闪退。
        self._tray_state_cache = self._compute_tray_state()
        self._tray_tip_cache = self._compute_tray_tooltip()
        self.tray = TrayIcon(
            self.q,
            state_provider=self._tray_state_snapshot,
            tooltip_provider=self._tray_tip_snapshot,
        )

        # 首次绘制并显示时钟
        self._render_clock(first=True)
        self._reschedule_tick()
        self.root.after(90, self._poll_queue)
        self.root.after(70, self._poll_cursor)
        self.root.after(140, self._watch_layer)
        self.root.after(120, self._watch_hotkeys)
        self.root.after(280, self._prewarm_ui)
        self.root.after(2500, self._holiday_auto_check)
        if open_panel == "tasks":
            self.root.after(320, self.open_tasks)
        elif open_panel == "settings":
            self.root.after(320, self.open_settings)
        elif open_panel == "timers":
            self.root.after(320, self.open_timers)

    # ------------------------------------------------------------------ 日志
    def _tk_exception(self, exc, val, tb) -> None:
        log.error("Tk 回调异常", exc_info=(exc, val, tb))

    # ------------------------------------------------------------------ 托盘状态
    def hotkey_label(self, hid: int) -> str:
        key = "hotkey_tasks" if hid == 1 else "hotkey_settings"
        return str(self.config.data.get(key) or HOTKEY_DEFAULTS.get(hid, ""))

    def _start_hotkeys(self) -> None:
        if self.hotkeys is not None and self.hotkeys.is_alive():
            return
        bindings = []
        for hid in (1, 2):
            parsed = parse_hotkey(self.hotkey_label(hid))
            if parsed is None:
                parsed = parse_hotkey(HOTKEY_DEFAULTS[hid])
            mods, vk = parsed
            bindings.append((hid, mods, vk, self.hotkey_label(hid)))
        self.hotkeys = HotkeyThread(bindings, self.q)
        self._hotkey_notified = False
        self.hotkeys.start()

    def apply_custom_hotkey(self, hid: int, combo: str) -> tuple[bool, str]:
        parsed = parse_hotkey(combo)
        if parsed is None:
            return False, "组合键无效，请包含 Ctrl / Alt / Shift / Win 和一个普通键"
        other = 2 if hid == 1 else 1
        if self.hotkey_label(other).replace(" ", "").upper() == str(combo).replace(" ", "").upper():
            return False, "这个组合已分配给另一个功能"
        key = "hotkey_tasks" if hid == 1 else "hotkey_settings"
        old = self.hotkey_label(hid)
        self.config.data[key] = combo
        was_enabled = bool(self.config.data.get("hotkeys_enabled", True))
        if self.hotkeys is not None:
            try:
                self.hotkeys.stop()
            except Exception:
                log.debug("停止旧快捷键失败", exc_info=True)
            self.hotkeys = None
        if was_enabled:
            self._start_hotkeys()
            ready = self.hotkeys is not None and self.hotkeys.ready.wait(timeout=1.0)
            if ready and not self.hotkeys.status.get(hid, False):
                self.config.data[key] = old
                if self.hotkeys is not None:
                    self.hotkeys.stop()
                    self.hotkeys = None
                self._start_hotkeys()
                return False, "该组合被系统或其它程序占用，已保留原设置"
        self.save_config()
        self.on_timers_changed()
        return True, f"已设为 {combo}"

    def set_hotkey_recording(self, active: bool) -> None:
        """录制组合键期间暂停全局热键，避免录制时触发面板。"""
        if active:
            if self.hotkeys is not None:
                try:
                    self.hotkeys.stop()
                except Exception:
                    pass
                self.hotkeys = None
        elif self.config.data.get("hotkeys_enabled", True):
            self._start_hotkeys()

    def _compute_tray_state(self) -> dict:
        """只在主线程调用：采集托盘菜单需要的状态快照。"""
        c = self.config.data
        try:
            visible = bool(self.root.winfo_ismapped())
        except Exception:
            visible = False
        sess = self._drag_session
        relock_label = "恢复穿透并锁定"
        if sess is not None and not sess.get("click_through"):
            relock_label = "恢复并锁定位置"
        return {
            "autostart": bool(c.get("autostart")),
            "hotkeys": bool(c.get("hotkeys_enabled", True)),
            "locked": bool(c.get("locked")),
            "fixed_mode": bool(c.get("fixed_mode", False)),
            "click_through": bool(c.get("click_through")),
            "drag_session": sess is not None,
            "relock_label": relock_label,
            "visible": visible,
            "hotkeys_available": bool(c.get("hotkeys_enabled", True)),
            "theme": c.get("theme"),
            "themes": [(tid, THEME_META[tid]["name"]) for tid in THEME_ORDER],
        }

    def _tray_state_snapshot(self) -> dict:
        """托盘线程读取的只读快照，不接触 Tk。"""
        snap = self._tray_state_cache
        out = dict(snap)
        themes = snap.get("themes")
        out["themes"] = list(themes) if themes else []
        return out

    def _compute_tray_tooltip(self) -> str:
        if self._fullscreen_paused:
            return "桌面时钟 · 全屏中已暂停"
        n = self.tasks.pending_count()
        parts = [f"桌面时钟 · {n} 项待办"]
        try:
            nxt = self.timers.next_summary()
        except Exception:
            nxt = None
        if nxt:
            item, left = nxt
            parts.append(f"{item.get('label') or '提醒'} {format_left(left)}")
        return " · ".join(parts)[:120]

    def _tray_tip_snapshot(self) -> str:
        return self._tray_tip_cache

    def _sync_tray(self, force_state: bool = False) -> None:
        """主线程统一刷新托盘状态与提示：只有内容变化才通知托盘线程。"""
        if self._quitting:
            return
        try:
            state = self._compute_tray_state()
            if force_state or state != self._tray_state_cache:
                self._tray_state_cache = state
            tip = self._compute_tray_tooltip()
            if tip != self._tray_tip_cache:
                self._tray_tip_cache = tip
                self.tray.set_tooltip(tip)
        except Exception:
            log.debug("sync tray failed", exc_info=True)

    # 兼容旧调用点：始终在主线程调用
    def _tray_state(self) -> dict:
        return self._compute_tray_state()

    def _tray_tooltip(self) -> str:
        return self._compute_tray_tooltip()

    # ------------------------------------------------------------------ 显示器
    @staticmethod
    def _monitor_signature(mons: list[dict]) -> tuple:
        """显示器几何签名（数量/设备/边界）。只有它变化才需要重新排版与渲染。"""
        return tuple((m.get("id"), tuple(m.get("rect") or ())) for m in mons)

    @staticmethod
    def _monitor_work_signature(mons: list[dict]) -> tuple:
        return tuple((m.get("id"), tuple(m.get("work") or ())) for m in mons)

    def _resolve_monitor(self, mid) -> str:
        for m in self.monitors:
            if m["id"] == mid:
                return m["id"]
        return self.monitors[0]["id"]

    def _apply_monitor(self, mid: str) -> None:
        chosen = None
        for i, m in enumerate(self.monitors):
            if m["id"] == mid:
                chosen = (i, m)
                break
        if chosen is None:
            self.monitor_index = 0
            self.monitor_id = self.monitors[0]["id"]
            m = self.monitors[0]
        else:
            self.monitor_index, m = chosen
            self.monitor_id = m["id"]
        self.work = tuple(int(v) for v in m["work"])
        self.work_w = self.work[2] - self.work[0]
        self.work_h = self.work[3] - self.work[1]

    def refresh_monitors(self, force: bool = False) -> bool:
        """重新枚举显示器。

        只有显示器布局（数量/设备/边界）变化时才返回 True 触发重排与重绘；
        仅工作区变化（如自动隐藏任务栏临时展开、桌面整理工具）只静默更新工作区
        边界，避免时钟位置被反复夹紧、抖动。
        """
        try:
            mons = list_monitors()
        except Exception:
            return False
        geom_sig = self._monitor_signature(mons)
        work_sig = self._monitor_work_signature(mons)
        if not force and geom_sig == self._monitor_sig and work_sig == self._monitor_work_sig:
            return False
        layout_changed = bool(force or geom_sig != self._monitor_sig or len(mons) != len(self.monitors))
        self.monitors = mons
        self._monitor_sig = geom_sig
        self._monitor_work_sig = work_sig
        mid = self.monitor_id if any(m["id"] == self.monitor_id for m in mons) else mons[0]["id"]
        self._apply_monitor(mid)
        if self.config.data.get("monitor") != mid:
            self.config.data["monitor"] = mid
        return layout_changed

    def switch_monitor(self, mid: str) -> None:
        """把时钟移到另一台显示器：当前屏的位置被记住，切换后恢复目标屏上次的位置。"""
        if not any(m["id"] == mid for m in self.monitors) or mid == self.monitor_id:
            return
        c = self.config.data
        mp = c.setdefault("monitor_positions", {})
        pos = c.get("position")
        if isinstance(pos, list) and len(pos) == 2:
            mp[self.monitor_id] = [int(pos[0]), int(pos[1])]
        else:
            mp.pop(self.monitor_id, None)
        saved = mp.get(mid)
        c["monitor"] = mid
        c["position"] = [int(saved[0]), int(saved[1])] if isinstance(saved, list) and len(saved) == 2 else None
        self._apply_monitor(mid)
        self.hover = False
        self.zone_hover = None
        self._update_clock_mouse_style()
        self.save_config()
        if not self._fullscreen_paused:
            try:
                self.root.deiconify()
            except Exception:
                pass
            self._apply_layer()
            self._render_clock()
            self._reschedule_tick()
        self._refresh_aux_panels()

    # 快捷位置预设（与设置面板「自动 / 右下 / 左下 / 居中 / 顶部」一一对应）：
    # 以工作区可用余量的百分比定位，时钟尺寸或屏幕变化后仍自动落在合适位置。
    POSITION_PRESETS = {"br": (0.95, 0.95), "bl": (0.05, 0.95), "center": (0.5, 0.5), "top": (0.5, 0.05)}

    def _position_presets(self) -> dict:
        return getattr(self, "POSITION_PRESETS", None) or DeskClockApp.POSITION_PRESETS

    def _preset_clock_pos(self, name: str, w: int, h: int) -> Optional[tuple[int, int]]:
        """按预设名计算当前工作区与尺寸下的时钟坐标；非预设名返回 None。"""
        pt = (getattr(self, "POSITION_PRESETS", None) or DeskClockApp.POSITION_PRESETS).get(name)
        if pt is None:
            return None
        wl, wt, wr, wb = self.work
        fx, fy = pt
        px = wl + int(round((wr - wl - w) * fx))
        py = wt + int(round((wb - wt - h) * fy))
        return self._clamp_clock_pos(px, py, w, h)

    def _save_position(self, pos: Optional[list[int]], keep_preset: bool = False) -> None:
        """写入当前位置，同时同步到当前显示器的位置记忆；手动定位会清掉快捷预设。"""
        c = self.config.data
        mp = c.setdefault("monitor_positions", {})
        if not keep_preset:
            c["position_preset"] = None if pos is not None else c.get("position_preset")
        if pos is None:
            c["position"] = None
            c["position_preset"] = None
            mp.pop(self.monitor_id, None)
        else:
            p = [int(pos[0]), int(pos[1])]
            c["position"] = p
            mp[self.monitor_id] = p

    # ------------------------------------------------------------------ 外观历史 / 方案
    def _record_history(self) -> None:
        try:
            snap = self.config.appearance_snapshot()
            hist = self.config.data.setdefault("history", [])
            if hist and hist[-1].get("snap") == snap:
                return
            hist.append({"t": time.time(), "snap": snap})
            del hist[:-HISTORY_LIMIT]
        except Exception:
            log.debug("record history failed", exc_info=True)

    def _set_topmost_flag(self, value: bool) -> None:
        """只在置顶状态真正变化时调用 Tk 的 -topmost，避免无谓的 z 序抖动。"""
        value = bool(value)
        try:
            if bool(self.root.attributes("-topmost")) == value:
                return
        except Exception:
            pass
        try:
            self.root.attributes("-topmost", value)
        except Exception:
            pass

    def _after_appearance_change(self, record: bool = True) -> None:
        """外观快照写入配置后的统一收尾：刷新层级/透明度/面板与时钟。"""
        c = self.config.data
        self.hover = False
        self.zone_hover = None
        self._set_topmost_flag(bool(c.get("topmost")))
        self._apply_layer()
        self._update_clock_mouse_style()
        if record:
            self.save_config()
        else:
            self.config.save()
        if not self._fullscreen_paused:
            self._render_clock()
            self._reschedule_tick()
        self._refresh_aux_panels()
        sp = self.settings_panel
        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
            try:
                sp.render()
            except Exception:
                log.debug("settings render failed", exc_info=True)

    def apply_appearance(self, snap: dict, record: bool = True) -> bool:
        if not self.config.apply_appearance(snap):
            return False
        self._after_appearance_change(record=record)
        return True

    def save_preset(self, name: str = "") -> str:
        nm = re.sub(r"\s+", " ", str(name or "")).strip()[:PRESET_NAME_MAX]
        presets = self.config.data.setdefault("presets", [])
        if not nm:
            existing = {p.get("name") for p in presets}
            i = len(presets) + 1
            while f"方案 {i}" in existing:
                i += 1
            nm = f"方案 {i}"
        snap = self.config.appearance_snapshot()
        for p in presets:
            if p.get("name") == nm:
                p["snap"] = snap
                break
        else:
            if len(presets) >= PRESET_LIMIT:
                presets.pop(0)
            presets.append({"name": nm, "snap": snap})
        self.config.save()
        return nm

    def apply_preset(self, index: int) -> bool:
        presets = self.config.data.get("presets") or []
        if not isinstance(index, int) or not (0 <= index < len(presets)):
            return False
        return self.apply_appearance(presets[index].get("snap") or {})

    def delete_preset(self, index: int) -> bool:
        presets = self.config.data.get("presets") or []
        if not isinstance(index, int) or not (0 <= index < len(presets)):
            return False
        presets.pop(index)
        self.config.save()
        return True

    def restore_history(self, index: int) -> bool:
        hist = self.config.data.get("history") or []
        if not isinstance(index, int) or not (0 <= index < len(hist)):
            return False
        snap = hist[index].get("snap") or {}
        ok = self.config.apply_appearance(snap)
        if not ok:
            return False
        self._after_appearance_change(record=False)
        return True

    # ------------------------------------------------------------------ 导入 / 导出
    def export_config_to(self, path: str) -> bool:
        try:
            payload = {"app": "DeskClock", "version": 1, "config": self.config.data}
            atomic_write_json(Path(path), payload)
            try:
                self.tray.notify("桌面时钟 · 已导出", str(path))
            except Exception:
                pass
            return True
        except Exception:
            log.warning("导出配置失败", exc_info=True)
            return False

    def import_config_from(self, path: str) -> tuple[bool, str]:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("config"), dict):
                raw = raw["config"]
            if not isinstance(raw, dict):
                return False, "文件内容不是有效的配置"
            raw = dict(raw)
            raw["autostart"] = is_autostart_enabled()
            if "presets" not in raw:
                raw["presets"] = list(self.config.data.get("presets") or [])
            if "history" not in raw:
                raw["history"] = list(self.config.data.get("history") or [])
            self.config.data = Config._sanitize(raw)
            self._apply_runtime_config()
            return True, "已导入配置"
        except Exception as exc:
            log.warning("导入配置失败", exc_info=True)
            return False, f"导入失败：{exc}"

    def export_config_dialog(self, parent=None) -> tuple[bool, str]:
        try:
            path = filedialog.asksaveasfilename(
                parent=parent or self.root, title="导出配置", defaultextension=".json",
                initialfile="deskclock-config.json", filetypes=[("JSON 配置文件", "*.json"), ("所有文件", "*.*")],
            )
        except Exception:
            path = ""
        if not path:
            return False, ""
        ok = self.export_config_to(path)
        return ok, ("已导出配置" if ok else "导出失败，请检查保存路径是否可写")

    def import_config_dialog(self, parent=None) -> tuple[bool, str]:
        try:
            path = filedialog.askopenfilename(
                parent=parent or self.root, title="导入配置",
                filetypes=[("JSON 配置文件", "*.json"), ("所有文件", "*.*")],
            )
        except Exception:
            path = ""
        if not path:
            return False, ""
        return self.import_config_from(path)

    def _reload_hotkeys(self) -> None:
        if self.hotkeys is not None:
            try:
                self.hotkeys.stop()
            except Exception:
                log.debug("停止快捷键失败", exc_info=True)
            self.hotkeys = None
        self._hotkey_notified = False
        if self.config.data.get("hotkeys_enabled", True):
            self._start_hotkeys()

    def _apply_runtime_config(self) -> None:
        """导入配置后，把整套设置同步到运行中的窗口、热键、显示器与面板。"""
        c = self.config.data
        self.refresh_monitors(force=True)
        mid = self._resolve_monitor(c.get("monitor"))
        self._apply_monitor(mid)
        self.hover = False
        self.zone_hover = None
        self._reload_hotkeys()
        self._after_appearance_change(record=True)
        self._sync_tray(force_state=True)

    # ------------------------------------------------------------------ 自动主题
    def _apply_scheduled_theme(self, now: Optional[datetime] = None) -> bool:
        """按“主题时段”自动切换；恢复目标主题记住的样式，无记忆则保留当前自定义样式。"""
        c = self.config.data
        if not c.get("auto_theme"):
            return False
        now = now or datetime.now()
        desired = theme_for_time(now, c)
        if desired == c.get("theme"):
            return False
        self.config.apply_theme(desired, reset_position=False, keep_style=True)
        self.config.save()
        if not self._fullscreen_paused:
            self._render_clock()
            self._reschedule_tick()
        self._refresh_aux_panels()
        log.info("按时段自动切换主题 -> %s", desired)
        return True

    def _prewarm_ui(self) -> None:
        """空闲时预生成设置面板的字体预览字形，首次打开“风格”页不再逐张测量字体。"""
        try:
            from dc_gfx import OVERRIDE_FONTS as _OF, glyph_preview
            from dc_meta import FONT_CHOICES as _FC
            pal = palette_for(self.config.data["theme"], self.config.data.get("accent_color"))
            px = max(6, int(round(12.5 * self.ui)))
            for val, _label in _FC:
                sk = _OF.get(val) or "semi"
                glyph_preview("88", sk, px, pal["faint"], 0.8)
                glyph_preview("88", sk, px, pal["accent"], 0.95)
        except Exception:
            log.debug("prewarm failed", exc_info=True)

    # ------------------------------------------------------------------ 位置
    def clamp_panel_pos(self, x: int, y: int, w: int, h: int, allow_partial: bool = False) -> tuple[int, int]:
        wl, wt, wr, wb = self.work
        if allow_partial:
            x = max(wl - w + 140, min(wr - 140, x))
            y = max(wt, min(wb - 56, y))
            return int(x), int(y)
        mx = 8
        if w > (wr - wl) - 16:
            x = wl
        else:
            x = max(wl + mx, min(wr - w - mx, x))
        if h > (wb - wt) - 16:
            y = wt
        else:
            y = max(wt + mx, min(wb - h - mx, y))
        return int(x), int(y)

    def _clamp_clock_pos(self, x: int, y: int, w: int, h: int) -> tuple[int, int]:
        wl, wt, wr, wb = self.work
        x = max(wl, min(max(wl, wr - w), x))
        y = max(wt, min(max(wt, wb - h), y))
        return int(x), int(y)

    def _overlay_dock(self) -> bool:
        """任务栏/Dock 是否浮在工作区之上（工作区几乎等于整屏，如自动隐藏任务栏或第三方 Dock）。"""
        try:
            screen_h = int(ctypes.windll.user32.GetSystemMetrics(1))
        except Exception:
            return False
        return screen_h > 0 and self.work_h >= screen_h * 0.985

    def _default_clock_pos(self, res: RenderResult) -> tuple[int, int]:
        wl, wt, wr, wb = self.work
        w, h = res.width, res.height
        overlay = self._overlay_dock()
        if res.anchor == "right":
            x = wr - int(round(self.work_w * 0.045)) - w
            y = wb - int(round(self.work_h * (0.085 if overlay else 0.05))) - h
        else:
            x = wl + (self.work_w - w) // 2
            y = wb - int(round(self.work_h * (0.118 if overlay else 0.06))) - h
        return self._clamp_clock_pos(x, y, w, h)

    # ------------------------------------------------------------------ 时钟渲染
    def _timer_briefs(self, ensure_id: Optional[str] = None) -> tuple:
        """时钟上“日期下方”的定时 / 闹钟小图标摘要：((kind, text, paused, id), ...)，最多 3 个。

        倒计时 text 为实时剩余（04:59 / 1:02:33 / 2天 05:12），闹钟为下一次触发时刻 HH:MM；
        active() 已按剩余时间升序，最紧迫的排前面。暂停项用弱化样式显示。
        ensure_id 不为空时保证该任务一定出现在摘要里：倒计时替换显示时，正在显示的
        那一枚不能被更紧迫的其它项挤出前 3 名，否则用户无法双击它恢复原时钟。
        """
        try:
            items = self.timers.active()
        except Exception:
            return ()
        briefs = []
        for it in items[:3]:
            kind = str(it.get("kind") or "")
            paused = it.get("state") == "paused"
            if kind in ("countdown", "interval"):
                text = format_left(self.timers.remaining(it))
            else:
                text = str(it.get("time") or "").strip() or format_left(self.timers.remaining(it))
            if text:
                briefs.append((kind, text, bool(paused), str(it.get("id") or "")))
        if ensure_id and str(ensure_id) not in [str(b[3]) for b in briefs]:
            item = self.timers.get(str(ensure_id))
            if item is not None:
                kind = str(item.get("kind") or "")
                paused = item.get("state") == "paused"
                if kind in ("countdown", "interval"):
                    text = format_left(self.timers.remaining(item))
                else:
                    text = str(item.get("time") or "").strip() or format_left(self.timers.remaining(item))
                if text:
                    briefs = briefs[:2] + [(kind, text, bool(paused), str(ensure_id))]
        return tuple(briefs)

    def _has_running_timers(self) -> bool:
        try:
            return any(i.get("state") in ("running", "ringing") for i in self.timers.items)
        except Exception:
            return False

    def _valid_countdown_display(self) -> Optional[str]:
        """当前“倒计时替换显示”仍然有效时返回其 id，否则返回 None。

        进行中 / 已暂停 / 到点待确认（ringing）都保持倒计时画面：到点后画面停在
        00:00:00（标签显示“时间到”），等用户在提醒窗点「完成 / 关闭 / 稍后」或到别处
        改了这条任务后再恢复原时钟，避免到点瞬间画面无过渡地跳回当前时间。
        任务被删除 / 已完成 / 被关闭 / 改为非倒计时，或关闭了「桌面倒计时显示
        （desk_show）」开关时视为失效：调用方清空 `_countdown_display_id` 并恢复原时钟。
        """
        cd_id = self._countdown_display_id
        if not cd_id:
            return None
        try:
            item = self.timers.get(cd_id)
        except Exception:
            return None
        if item is None or item.get("kind") != "countdown":
            return None
        if item.get("state") not in ("running", "paused", "ringing"):
            return None
        if not item.get("desk_show", True):
            return None
        return cd_id

    def _drop_invalid_countdown_display(self) -> bool:
        """倒计时替换显示已失效时清空状态；返回 True 表示确实清掉了。"""
        if self._countdown_display_id and self._valid_countdown_display() is None:
            self._countdown_display_id = None
            return True
        return False

    def _clock_signature(self, now: datetime) -> tuple:
        c = self.config.data
        # 倒计时替换显示：剩余秒数每秒变化，必须参与签名保证实时刷新（即使未开启秒针）
        cd_id = self._valid_countdown_display()
        if cd_id and not self._focus_mode:
            item = self.timers.get(cd_id)
            if item is not None:
                stamp = (now.year, now.month, now.day, now.hour, now.minute, now.second)
                return ("countdown", cd_id, item.get("state"), stamp, self.config.appearance_key(), bool(self.hover),
                        int(self.tasks.pending_count()), int(self.timers.remaining(item, now)),
                        self._timer_briefs(ensure_id=cd_id))
        if c.get("show_seconds"):
            stamp = (now.year, now.month, now.day, now.hour, now.minute, now.second)
        else:
            stamp = (now.year, now.month, now.day, now.hour, now.minute)
        return stamp + (self.config.appearance_key(), bool(self.hover), int(self.tasks.pending_count()),
                        self._timer_briefs())

    def _clock_alpha(self) -> int:
        from core import _clamp_int
        return _clamp_int(self.config.data.get("alpha"), 30, 100, 96)

    def _apply_alpha(self) -> None:
        """回退路径：用 Tk 的 -alpha 应用不透明度（30%–100%）。"""
        if self._ulw_ok:
            # 逐像素透明路径把整体不透明度直接烘焙进位图，不能再调用 -alpha：
            # 那会重置分层窗口属性并清掉已提交的位图。
            return
        try:
            alpha = self._clock_alpha()
            if self._tk_alpha == alpha:
                # 颜色键 + 整窗 alpha 的组合只在数值变化时才需要重新下发；
                # 每秒重复 SetLayeredWindowAttributes 会让 DWM 整窗重绘，闪烁且浪费。
                return
            self._tk_alpha = alpha
            self._last_alpha = alpha
            self.root.attributes("-alpha", alpha / 100.0)
        except Exception:
            log.debug("apply alpha failed", exc_info=True)

    def _flip_pairs(self, now: datetime) -> list[str]:
        c = self.config.data
        parts = time_parts(now, bool(c.get("use_24h", True)))
        return [parts["hh"], parts["mm"]] + ([parts["ss"]] if c.get("show_seconds") else [])

    def _schedule_flip_frame(self) -> None:
        if self._quitting:
            return
        if self._flip_job is not None:
            try:
                self.root.after_cancel(self._flip_job)
            except Exception:
                pass
        self._flip_job = self.root.after(18, self._flip_next_frame)

    def _flip_next_frame(self) -> None:
        self._flip_job = None
        if self._quitting:
            return
        anim = self._flip_anim
        if anim is None:
            return
        try:
            self._render_clock(now=anim["now"])
        except Exception:
            log.debug("翻页动效帧失败", exc_info=True)
            self._flip_anim = None

    def _render_clock(self, first: bool = False, now: Optional[datetime] = None) -> None:
        if self._quitting:
            return
        if self._focus_mode:
            # 专注大屏期间主时钟已让位隐藏，画面由 _focus_tick 独立渲染，不再重绘主窗口
            return
        # 倒计时被删除 / 完成 / 关闭了「桌面倒计时显示」开关：立即退出替换显示，恢复原时钟
        # （到点进入 ringing 不算失效：画面继续停在 00:00:00，等提醒被处理后再恢复）
        self._drop_invalid_countdown_display()
        now = now or datetime.now()
        c = self.config.data
        alpha = self._clock_alpha()
        # 翻页主题：数字变化时生成一小段翻页动画（旧数字翻下 → 新数字展开），其余主题不受影响。
        flip_arg = None
        # 悬停 / 交互态切换时渲染的是同一时刻的静态帧（数字未变），若上一秒的翻页动画
        # 仍在进行中，直接跳过：避免悬停切换把半截翻页片当成最终帧画出来造成“鬼影”。
        if c.get("theme") == "flip" and not self._countdown_display_id and not self._focus_mode:
            pairs = self._flip_pairs(now)
            anim = self._flip_anim
            if anim is not None and anim.get("cur") == pairs:
                t = (time.monotonic() - anim["t0"]) / anim["dur"]
                if t >= 1.0:
                    self._flip_anim = None
                    self._flip_shown = pairs
                else:
                    flip_arg = (anim["prev"], max(0.0, min(0.999, t)))
                    self._schedule_flip_frame()
            else:
                if anim is not None:
                    self._flip_anim = None
                if (not first and self._flip_shown is not None and tuple(self._flip_shown) != tuple(pairs)
                        and not self._drag):
                    self._flip_anim = {"prev": tuple(self._flip_shown), "cur": list(pairs), "now": now,
                                       "t0": time.monotonic(), "dur": 0.30}
                    flip_arg = (self._flip_anim["prev"], 0.0)
                    self._schedule_flip_frame()
                else:
                    self._flip_shown = pairs
        else:
            self._flip_anim = None
            self._flip_shown = None
        cd_id = self._countdown_display_id
        if cd_id and not self._focus_mode:
            item = self.timers.get(cd_id)
            if item is not None and item.get("state") in ("running", "paused", "ringing"):
                left = self.timers.remaining(item, now)
                total = float(item.get("seconds") or 0)
                label = item.get("label") or "倒计时"
                if item.get("state") == "ringing":
                    # 到点待确认：画面停在 00:00:00 并标注“时间到”，等提醒被处理后（完成 /
                    # 关闭 → 任务离开 ringing；稍后 → 重新计时）再恢复原时钟或继续倒数
                    left = 0.0
                    label = f"{label} · 时间到"
                theme = c.get("theme")
                if theme in ("classic", "retro"):
                    # 圆形指针皮肤没有“数字时间”，沿用秒表指针样式呈现剩余时长
                    res = render_countdown_display(c, now, label, left, total,
                                                   self.work_w, self.work_h, self.ui,
                                                   count=self.tasks.pending_count(), hover=bool(self.hover),
                                                   timer_briefs=self._timer_briefs(ensure_id=cd_id))
                else:
                    # 其余皮肤：保留原界面与构图，仅把时间数字原位替换成剩余时长
                    res = render_clock(c, now, self.work_w, self.work_h, self.ui,
                                       task_count=self.tasks.pending_count(), hover=bool(self.hover),
                                       timer_briefs=self._timer_briefs(ensure_id=cd_id),
                                       countdown={"label": label, "left": left, "total": total})
            else:
                # 倒计时已被删除 / 完成（done）/ 关闭（unfinished）：自然恢复原时钟界面
                self._countdown_display_id = None
                res = render_clock(c, now, self.work_w, self.work_h, self.ui,
                                   task_count=self.tasks.pending_count(), hover=bool(self.hover),
                                   flip_anim=flip_arg, timer_briefs=self._timer_briefs())
        else:
            res = render_clock(c, now, self.work_w, self.work_h, self.ui, task_count=self.tasks.pending_count(),
                               hover=bool(self.hover), flip_anim=flip_arg, timer_briefs=self._timer_briefs())
        self.result = res
        img = res.img
        W, H = res.width, res.height
        if self._canvas_size != (W, H):
            self._canvas_size = (W, H)
            self.canvas.config(width=W, height=H)
        pos = c.get("position")
        preset = c.get("position_preset")
        if self._drag and self._drag_pos is not None:
            # 拖动过程中保持当前位置，不能被每秒的刷新拉回旧配置坐标
            x, y = self._drag_pos
        elif preset in (getattr(self, "POSITION_PRESETS", None) or DeskClockApp.POSITION_PRESETS):
            # 快捷预设：每帧按当前画布尺寸重新对齐（换肤 / 改大小 / 换分辨率后仍居中或贴边）
            x, y = self._preset_clock_pos(preset, W, H)
            c["position"] = [int(x), int(y)]
            mp = c.get("monitor_positions")
            if isinstance(mp, dict):
                mp[self.monitor_id] = [int(x), int(y)]
        elif preset == "auto":
            x, y = self._default_clock_pos(res)
            c["position"] = [int(x), int(y)]
            mp = c.get("monitor_positions")
            if isinstance(mp, dict):
                mp[self.monitor_id] = [int(x), int(y)]
        elif isinstance(pos, list) and len(pos) == 2:
            x, y = self._clamp_clock_pos(int(pos[0]), int(pos[1]), W, H)
        else:
            x, y = self._default_clock_pos(res)
        self._win_pos = (x, y)
        geom = (W, H, int(x), int(y))
        if first or self._geom != geom:
            # 仅在尺寸或位置真正变化时才调用 wm geometry：
            # 每秒/每次悬停都设置一次会引发多余的 SetWindowPos 与重绘抖动。
            self._geom = geom
            self.root.geometry(f"{W}x{H}+{int(x)}+{int(y)}")
        if first:
            # 先保持隐藏拿到包装句柄并提交首帧位图，再显示窗口，避免启动/恢复时闪出实色底
            self.root.update_idletasks()
            self._hwnd = make_tool_window(self.root, no_activate=True)
            # 从窗口消息层拦截 Win+D 的最小化 / 隐藏，时钟始终钉在桌面
            pin_window_visible(self._hwnd)
            # 显示桌面（Win+D）判定用的隐藏探测窗：置于 z 序最底，随进程常驻
            create_showdesktop_probe()
            self._update_clock_mouse_style()
        # 统一使用逐像素透明（ULW）：顶层窗口 + 桌面层 z 序，阴影/圆角/发光真正渐变透明。
        # 不再走“Progman 颜色键子窗口 + 壁纸预合成”：那条路径的 1-bit 透明、双重 -alpha、
        # PrintWindow 自引用重影无法根治，且子窗口会吞掉 Tk 原生鼠标事件。
        pushed = False
        if self._hwnd:
            try:
                pushed = update_layered_window(self._hwnd, img, int(x), int(y), alpha / 100.0)
            except Exception:
                log.debug("逐像素透明提交失败，回退颜色键渲染", exc_info=True)
                pushed = False
        if first:
            if not pushed and not self._key_color_set:
                try:
                    self.root.attributes("-transparentcolor", KEY_COLOR)
                    self._key_color_set = True
                except Exception:
                    pass
            try:
                self.root.deiconify()
                self.root.update_idletasks()
            except Exception:
                log.debug("deiconify failed", exc_info=True)
            self._apply_layer()
            if pushed:
                # 映射后层级/样式可能被系统重算，再提交一次确保内容与位置一致
                try:
                    pushed = update_layered_window(self._hwnd, img, int(x), int(y), alpha / 100.0) or pushed
                except Exception:
                    pass
            sync_proxy = getattr(self, "_sync_input_proxy", None)
            if callable(sync_proxy):
                try:
                    sync_proxy()
                except Exception:
                    pass
        if pushed:
            if not self._ulw_ok:
                self._ulw_ok = True
                if self._img_item is not None:
                    try:
                        self.canvas.delete(self._img_item)
                    except Exception:
                        pass
                    self._img_item = None
                self.photo = None
            self._last_alpha = alpha
        else:
            # 极端回退路径：ULW 不可用时才启用颜色键透明 + Tk PhotoImage（无壁纸预合成，
            # 避免自引用重影；半透明边缘在这种兜底模式下不可避免会被量化）。
            self._ulw_ok = False
            if not self._key_color_set:
                try:
                    self.root.attributes("-transparentcolor", KEY_COLOR)
                    self._key_color_set = True
                except Exception:
                    pass
            base = Image.new("RGB", img.size, rgb(KEY_COLOR))
            base.paste(img, (0, 0), img)
            self.photo = ImageTk.PhotoImage(base)
            if self._img_item is None:
                self._img_item = self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
            else:
                self.canvas.itemconfig(self._img_item, image=self.photo)
            self._last_alpha = None
            self._apply_alpha()
        res.img = None  # 释放离屏大图，仅保留尺寸/热区等轻量信息
        self._last_sig = self._clock_signature(now)
        self._overlay_src = img
        self._overlay_alpha = alpha
        self._overlay_xy = (int(x), int(y))
        self._sync_icon_holes()
        if not self._holes:
            self._overlay_src = None
        self._refresh_overlay()
        sync_proxy = getattr(self, "_sync_input_proxy", None)
        if callable(sync_proxy):
            try:
                sync_proxy()
            except Exception:
                log.debug("同步输入代理窗口失败", exc_info=True)

    def _on_wallpaper(self) -> bool:
        """时钟当前是否处于“跟随桌面”的桌面层（非置顶，且 z 序位于桌面宿主正上方）。"""
        if not self._hwnd:
            return False
        try:
            if self.config.data.get("topmost"):
                return False
            return bool(is_on_desktop_layer(self._hwnd))
        except Exception:
            return False

    def _apply_layer(self) -> None:
        """按配置摆放窗口层级：置顶显示，或贴着桌面层（壁纸之上、普通窗口之下）。"""
        if not self._hwnd:
            return
        topmost = bool(self.config.data.get("topmost"))
        if topmost:
            self._sd_raised = False
            # 历史遗留：若仍是 Progman / WorkerW 子窗口，先摘回顶层窗口
            detach_from_desktop_layer(self._hwnd)
            try:
                self.root.attributes("-topmost", True)
            except Exception:
                pass
            if self._key_color_set:
                # 清掉 Tk 的 SLWA 属性，再重置 layered 样式，恢复 ULW 逐像素透明。
                try:
                    self.root.attributes("-transparentcolor", "")
                    self.root.attributes("-alpha", 1.0)
                except Exception:
                    pass
                self._key_color_set = False
                self._ulw_ok = False
                self._last_alpha = None
                self._tk_alpha = None
                reset_layered_for_update(self._hwnd)
            if self._overlay_hwnd:
                self._hide_overlay()
        elif getattr(self, "_sd_raised", False):
            # Win+D 显示桌面期间时钟被临时抬到置顶带底部（高于被抬起的桌面）：
            # 这里不能清掉置顶、也不能再插回被抬起的桌面下方，保持现状等退出显示桌面再还原。
            self._hide_overlay()
        else:
            clear_topmost(self._hwnd)
            if not desktop_host_above(self._hwnd):
                send_to_desktop_layer(self._hwnd)
            # 桌面层（z 序贴 Progman 正上方）：图标叠层与点击通道由 _sync_icon_holes / _refresh_overlay 维护
            if self._overlay_hwnd and self._overlay_visible:
                place_icon_overlay(self._hwnd, self._overlay_hwnd)
        self._sync_icon_holes()

    def _desktop_in_front(self) -> bool:
        """桌面宿主（Progman / 承载图标的 WorkerW）当前是否压在时钟上方（桌面被提到前台）。

        Win11 24H2 的 RaisedDesktop 在点击桌面、框选、拖拽桌面图标时会把桌面临时升到
        z 序顶部（Win+D 显示桌面同理）。此时时钟位于桌面内容之下，应当像壁纸一样保持
        完整画面：不挖图标洞、不叠图标层、不与系统争抢 z 序，桌面自己的图标、框选与
        拖动影像会自然画在时钟之上。置顶显示时不存在该状态。
        """
        if not self._hwnd or self.config.data.get("topmost"):
            return False
        try:
            if getattr(self, "_sd_raised", False):
                return True
            return bool(desktop_host_above(self._hwnd))
        except Exception:
            return False

    def _sync_icon_holes(self) -> None:
        """桌面层模式下把桌面图标矩形从时钟窗口区域中留出点击通道。

        图标与标签保持完整显示在时钟之上，点击也优先落到桌面图标上；只有未被图标
        覆盖的时钟区域才响应悬停、点击、拖动与右键菜单。窗口区域只是“点击通道”，
        视觉上该矩形由图标叠层窗口补齐（见 _refresh_overlay），所以时钟画面连续、
        不会被图标切出缺口。置顶 / 解锁拖动 / 全屏暂停 / 窗口隐藏时恢复完整矩形。
        桌面被提到前台（点击 / 框选 / 拖拽桌面图标 / Win+D）时同样恢复完整矩形：
        时钟整块留在桌面之下，像壁纸背景一样被图标、框选与拖动影像自然覆盖。
        只有区域真正变化时才调用 SetWindowRgn，避免重绘抖动。
        """
        if not self._hwnd:
            return
        c = self.config.data
        desktop_front = False
        if not c.get("topmost"):
            try:
                desktop_front = bool(desktop_host_above(self._hwnd))
            except Exception:
                desktop_front = False
        # 桌面从“被提到前台（Win+D / 点击桌面 / 拖拽图标）”回落到桌面层：期间图标缓存被
        # 主动失效以省掉无谓的跨进程读取，回落后立刻重新读取，避免图标叠层继续用旧位置。
        prev_front = getattr(self, "_holes_desktop_front", None)
        if prev_front is True and not desktop_front:
            try:
                invalidate_desktop_icon_cache()
            except Exception:
                pass
        self._holes_desktop_front = bool(desktop_front)
        active = (
            not c.get("topmost") and not self._drag and not self._fullscreen_paused
            and bool(self.root.winfo_ismapped()) and not desktop_front
            and not getattr(self, "_sd_raised", False)
        )
        target: Optional[tuple] = None
        holes: list[tuple[int, int, int, int]] = []
        if active:
            size = self._canvas_size
            if size and size[0] > 0 and size[1] > 0:
                w, h = int(size[0]), int(size[1])
                if self._drag_pos is not None:
                    x, y = int(self._drag_pos[0]), int(self._drag_pos[1])
                else:
                    x, y = int(self.root.winfo_x()), int(self.root.winfo_y())
                for (l, t, r, b) in desktop_icon_rects(inflate=4, max_age=0.80):
                    if r <= x or l >= x + w or b <= y or t >= y + h:
                        continue
                    cl, ct, cr, cb = max(l, x), max(t, y), min(r, x + w), min(b, y + h)
                    if cr - cl < 2 or cb - ct < 2:
                        continue
                    holes.append((cl, ct, cr, cb))
                # 兜底：桌面未被提到前台（不触发 RaisedDesktop）时，拖动桌面图标仍沿用旧的
                # “光标处临时透明通道”，保证拖动影像可见；桌面在前时不开洞，整窗保持完整。
                if self._icon_drag_hole is not None and not desktop_front:
                    holes.append(self._icon_drag_hole)
                if holes:
                    target = (x, y, w, h, tuple(holes))
        self._holes = holes
        changed = target != self._holes_sig
        if changed:
            self._holes_sig = target
            try:
                if target is None:
                    set_window_icon_holes(self._hwnd, 0, 0, 0, 0, [])
                else:
                    hx, hy, hw, hh, holes_t = target
                    set_window_icon_holes(self._hwnd, hx, hy, hw, hh, list(holes_t))
            except Exception:
                log.debug("更新图标避让区域失败", exc_info=True)
            if target is None:
                self._overlay_src = None
                self._hide_overlay()
        # 只有图标洞真正变化时才需要重算输入代理窗口区域（洞内点击必须留给桌面图标）；
        # 桌面在前导致时钟整体收回时，也交给下一次显式同步隐藏代理窗口，这里不空转。
        if changed:
            sync_proxy = getattr(self, "_sync_input_proxy", None)
            if callable(sync_proxy):
                try:
                    sync_proxy()
                except Exception:
                    log.debug("同步输入代理窗口失败", exc_info=True)

    def _hide_overlay(self) -> None:
        """隐藏图标叠层窗口（时钟窗口区域恢复为完整矩形，或进入置顶 / 拖动 / 暂停）。"""
        if self._overlay_hwnd and self._overlay_visible:
            try:
                show_icon_overlay(self._overlay_hwnd, False)
            except Exception:
                log.debug("隐藏图标叠层失败", exc_info=True)
        self._overlay_visible = False
        self._overlay_done = None

    def _refresh_overlay(self) -> None:
        """把“时钟像素 + 桌面图标层像素”合成后提交到点击穿透的叠层窗口。

        叠层窗口只在与图标相交的矩形内有内容，其余全透明；它压在时钟窗口正上方、
        处于桌面层，因此看起来就是图标浮在完整连续的时钟之上。图标层由 PrintWindow
        从桌面列表视图实时抓取（含标签与选中高亮），带短缓存避免频繁跨进程绘制。
        """
        src = self._overlay_src
        if not (self._ulw_ok and self._hwnd and src is not None and self._holes):
            self._hide_overlay()
            return
        try:
            # 桌面宿主压在时钟上方（点击桌面 / 框选 / 拖拽图标 / Win+D）：桌面自己的图标、
            # 框选与拖动影像本来就在时钟之上，不再叠图标层，也不与系统争抢 z 序。
            if self._desktop_in_front():
                self._hide_overlay()
                return
            # 兜底：桌面未被提到前台时，拖动图标经过时钟不叠图标层（露出桌面上的拖动影像），
            # 与其相交的图标块也暂时让开
            drag_hole = self._icon_drag_hole
            if drag_hole is not None:
                dl, dt, dr, db = drag_hole
                icon_holes = [
                    h for h in self._holes
                    if h != drag_hole and not (h[0] < dr and dl < h[2] and h[1] < db and dt < h[3])
                ]
            else:
                icon_holes = list(self._holes)
            if not icon_holes:
                self._hide_overlay()
                return
            w, h = src.size
            x, y = self._overlay_xy
            box = (
                min(r[0] for r in icon_holes), min(r[1] for r in icon_holes),
                max(r[2] for r in icon_holes), max(r[3] for r in icon_holes),
            )
            bx0, by0, bx1, by1 = box
            bw, bh = bx1 - bx0, by1 - by0
            if not self._overlay_hwnd:
                self._overlay_hwnd = create_icon_overlay(bx0, by0, bw, bh)
                if not self._overlay_hwnd:
                    return
            cap = self._overlay_icon_cache
            now = time.monotonic()
            icon_img = None
            ox = oy = 0
            # 抓图档期（自适应节流）：同一区域连续多次抓到的画面都一样时，间隔从 0.25s
            # 逐级放慢到 3.0s；区域像素一变（选中态、图标名称编辑、新图标出现）立刻回到
            # 0.25s 的敏锐间隔。PrintWindow 每次 15–20ms，是最主要的后台开销来源。
            interval = float(cap.get("interval", 0.25) or 0.25)
            same_box = cap.get("img") is not None and cap.get("box") == box
            next_check = float(getattr(self, "_overlay_icon_next_check", 0.0) or 0.0)
            # 画面稳定时按档期抓图（间隔从 0.25s 逐级放慢到 3.0s）；到点才重新抓一次
            # PrintWindow 校验像素是否变化，仍无变化则继续沿用旧档期。
            if same_box and (now - float(cap.get("t", 0.0)) < interval or now < next_check):
                icon_img, ox, oy = cap["img"], int(cap["ox"]), int(cap["oy"])
            else:
                got = capture_desktop_icons(box[0], box[1], box[2], box[3])
                if got is None:
                    cap.update(img=None, box=None, t=0.0, key=None, interval=0.25)
                else:
                    img_new, ox_new, oy_new = got
                    key_new = _overlay_capture_key(img_new)
                    if same_box and key_new == cap.get("key"):
                        same_hits = int(cap.get("same_hits", 0)) + 1
                        interval = min(3.0, 0.25 * (1.6 ** min(same_hits, 7)))
                        # 画面完全一致：保留上一份 PIL 图，避免每次抓图都替换对象导致
                        # 下面 sig 里的 cap["img"] 变化、无谓触发一次整块重新合成与 ULW 提交。
                        old_img = cap.get("img")
                        if old_img is not None and old_img.size == img_new.size:
                            img_new = old_img
                    else:
                        same_hits = 0
                        interval = 0.25
                    cap.update(img=img_new, box=box, ox=ox_new, oy=oy_new, t=now, key=key_new,
                               same_hits=same_hits, interval=interval)
                    self._overlay_icon_next_check = now + interval
                    icon_img, ox, oy = img_new, ox_new, oy_new
            if icon_img is None:
                # 抓不到图标层（例如桌面图标被第三方程序接管）：退回单纯的“点击通道”，时钟完整显示
                self._hide_overlay()
                return
            # 画面、图标层、点击通道都没变化时跳过重复合成与提交，避免叠层区域无谓闪烁。
            # 用像素指纹 cap["key"] 而不是抓图时间戳：重新抓图但画面一致时 sig 不变，
            # 不会因为时间戳刷新而每次都重新合成整块叠层并提交 ULW。
            sig = (src, box, tuple(icon_holes), int(self._overlay_alpha), cap.get("key"),
                   cap.get("img"), drag_hole)
            if (sig == self._overlay_done and self._overlay_visible
                    and is_icon_overlay_above(self._hwnd, self._overlay_hwnd)):
                return
            alpha = max(0.0, min(1.0, self._overlay_alpha / 100.0))
            overlay = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            for (l, t, r, b) in icon_holes:
                crop = src.crop((l - x, t - y, r - x, b - y))
                cr, cg, cb, ca = crop.split()
                if alpha < 0.999:
                    ca = ca.point(lambda v: int(v * alpha + 0.5))
                # 时钟像素转为预乘 alpha（叠层位图整体按预乘提交）
                cpm_r = ImageChops.multiply(cr, ca)
                cpm_g = ImageChops.multiply(cg, ca)
                cpm_b = ImageChops.multiply(cb, ca)
                # 图标层：PrintWindow 输出本身即预乘 alpha；按“图标 OVER 时钟”合成
                iw, ih = r - l, b - t
                icon = icon_img.crop((l - ox, t - oy, l - ox + iw, t - oy + ih))
                ir, ig, ib, ia = icon.split()
                inv = ImageChops.invert(ia)
                out_r = ImageChops.add(ir, ImageChops.multiply(cpm_r, inv))
                out_g = ImageChops.add(ig, ImageChops.multiply(cpm_g, inv))
                out_b = ImageChops.add(ib, ImageChops.multiply(cpm_b, inv))
                out_a = ImageChops.add(ia, ImageChops.multiply(ca, inv))
                overlay.paste(Image.merge("RGBA", (out_r, out_g, out_b, out_a)), (l - bx0, t - by0))
            ok = update_layered_window(self._overlay_hwnd, overlay, bx0, by0, 1.0,
                                       shield=False, premultiplied=True)
            if not ok:
                self._hide_overlay()
                return
            if not is_icon_overlay_above(self._hwnd, self._overlay_hwnd):
                # 绝不在此处把时钟沉底 / 顶回桌面层：桌面在前时已提前返回；
                # 其余情况交给 _keep_desktop_layer 统一按状态机处理，避免与 Win+D 对抗。
                place_icon_overlay(self._hwnd, self._overlay_hwnd)
            if not self._overlay_visible:
                show_icon_overlay(self._overlay_hwnd, True)
                self._overlay_visible = True
            self._overlay_done = sig
        except Exception:
            log.debug("刷新图标叠层失败", exc_info=True)
            self._hide_overlay()

    def _in_show_desktop(self) -> bool:
        """判断当前是否处于 Win+D 显示桌面状态。

        判定信号：
        - Win11 24H2+：系统把桌面宿主整棵子树提到非置顶 z 序顶部（探测窗被压在桌面
          宿主之后即可确认），与普通点击桌面 / 框选 / 拖拽图标区分开，不误触发；
        - 旧系统：Win+D 直接把窗口最小化或隐藏（IsIconic / IsWindowVisible=False）。
        """
        if not self._hwnd:
            return False
        try:
            if bool(user32.IsIconic(int(self._hwnd))):
                return True
            if not bool(user32.IsWindowVisible(int(self._hwnd))):
                return True
        except Exception:
            pass
        try:
            return bool(is_show_desktop_raised())
        except Exception:
            return False

    def _restore_from_show_desktop(self) -> None:
        """退出显示桌面 / 桌面从“被提到前台”回落：确认层级并重建叠层。

        区分两种情况，避免不必要的整窗重绘与闪动：
        - 时钟确实被系统最小化 / 隐藏（旧系统 Win+D 会收起窗口）：完整恢复显示并重提位图；
        - 时钟一直可见、只是桌面从 z 序顶部回落到桌面层（Win11 RaisedDesktop 常态）：
          只确认层级、清叠层缓存并刷新图标叠层，不整窗重绘。
        """
        if not self._hwnd:
            return
        try:
            was_iconic = bool(user32.IsIconic(int(self._hwnd)))
            was_hidden = not bool(user32.IsWindowVisible(int(self._hwnd)))
            if was_iconic or was_hidden:
                self._restore_clock_layer()
                return
            if getattr(self, "_sd_raised", False):
                self._sd_raised = False
                lower_window_from_raised_desktop(self._hwnd)
            self._apply_layer()
            self._overlay_done = None
            # 桌面在前期间 _sync_icon_holes 会清空叠层源以省内存；桌面回落后若图标洞恢复
            # 但没有可用画面源，就重绘一帧把图标叠层立刻补回来，不等下一秒定时刷新。
            if self._overlay_src is None and self.result is not None:
                self._geom = None
                self._render_clock()
            self._sync_icon_holes()
            self._refresh_overlay()
            sync_proxy = getattr(self, "_sync_input_proxy", None)
            if callable(sync_proxy):
                sync_proxy()
        except Exception:
            log.debug("恢复时钟显示失败", exc_info=True)

    def _restore_clock_layer(self) -> None:
        """把主时钟从隐藏 / 暂停 / 专注大屏统一恢复回桌面层。

        旧实现各恢复点（专注大屏退出、全屏暂停结束、托盘重新显示、重锁）各自拼一套
        deiconify/apply/render 调用，容易漏掉隐藏图标叠层、清空几何缓存或重置状态，
        导致退出全屏后时钟层残留旧叠层或位置错乱。这里收口成一次完整恢复。
        """
        if not self._hwnd:
            return
        try:
            self._sd_state = False
            self._sd_raised = False
            self._pin_hide_gen = getattr(self, "_pin_hide_gen", 0) + 1
            set_pin_allow_hide(False)
            # 图标叠层是独立顶层窗口，不随主窗 withdraw 隐藏，必须先藏起来，
            # 否则退出专注大屏 / 全屏暂停后会在桌面残留旧画面。
            hide_overlay = getattr(self, "_hide_overlay", None)
            if callable(hide_overlay):
                hide_overlay()
            self._geom = None
            self._overlay_done = None
            self._invalidate_icon_caches()
            self.root.deiconify()
            self.root.update_idletasks()
            self._apply_layer()
            self._render_clock()
            self._apply_layer()
            self._sync_icon_holes()
            self._refresh_overlay()
            if not getattr(self, "_ext_drag", False):
                sync_proxy = getattr(self, "_sync_input_proxy", None)
                if callable(sync_proxy):
                    sync_proxy()
            self._reschedule_tick()
        except Exception:
            log.debug("恢复时钟到桌面层失败", exc_info=True)

    def _keep_visible_on_show_desktop(self) -> None:
        """Win+D / 显示桌面状态机：进入显示桌面时不干预，退出时恢复一次。

        旧实现每 0.35 秒发现时钟被最小化 / 隐藏就立刻还原，与系统的显示桌面状态反复对抗，
        表现为清屏时时钟来回闪烁、抖动。改为只在状态切换（桌面 → 恢复）时处理一次。
        主动「隐藏时钟」（root.withdraw）或全屏暂停时不干预。
        """
        if (self._quitting or self._fullscreen_paused or self._hidden_by_user
                or self._focus_mode or not self._hwnd):
            return
        sd = self._in_show_desktop()
        if sd == self._sd_state:
            # 显示桌面期间系统可能把新出现的置顶窗口插到临时抬升的时钟之上（如任务栏
            # 通知区浮层），但时钟本身不需要重复抬升：这里的 SetWindowPos 只在状态切换
            # 时执行一次，清屏全程零 z 序操作，彻底消除 Win+D 抖动。
            return
        self._sd_state = sd
        if sd:
            # 进入显示桌面：把时钟从桌面层临时插到置顶窗口带底部（仍高于被抬起的桌面），
            # 清屏时像壁纸一样稳定可见；用户主动置顶的时钟本就高于被抬起的桌面，无需处理。
            if not self.config.data.get("topmost") and not getattr(self, "_sd_raised", False):
                ok = raise_window_above_raised_desktop(self._hwnd)
                if ok:
                    self._sd_raised = True
                    self._overlay_done = None
                    self._hide_overlay()
                    self._sync_icon_holes()
        else:
            if getattr(self, "_sd_raised", False):
                self._sd_raised = False
                # 退出显示桌面：清掉临时置顶并立刻插回紧贴桌面宿主正上方的桌面层
                lower_window_from_raised_desktop(self._hwnd)
                self._overlay_done = None
            self._restore_from_show_desktop()

    def _keep_desktop_layer(self) -> bool:
        """桌面层模式下，如果时钟跑到了普通窗口上面，就贴回桌面层。

        桌面宿主压在时钟上方（Win+D 显示桌面 / 点击桌面 / 拖拽桌面图标时系统把桌面
        提到前台）属于正常状态：此时时钟就在桌面内容之下，像壁纸一样被图标、框选与
        拖动影像覆盖，绝不抢 z 序，等系统把桌面回落后再由本方法确认层级。
        """
        if (not self._hwnd or self.config.data.get("topmost") or self._drag
                or self._fullscreen_paused or getattr(self, "_sd_raised", False)
                or not self.root.winfo_ismapped()):
            return False
        # 桌面在前：保持不动（不 SetWindowPos、不 ShowWindow），彻底消除 Win+D 抖动
        if desktop_host_above(self._hwnd):
            return False
        changed = False
        if not is_on_desktop_layer(self._hwnd):
            clear_topmost(self._hwnd)
            changed = send_to_desktop_layer(self._hwnd)
            if changed:
                self._overlay_done = None
        if (self._overlay_hwnd and self._overlay_visible
                and not is_icon_overlay_above(self._hwnd, self._overlay_hwnd)):
            place_icon_overlay(self._hwnd, self._overlay_hwnd)
            self._overlay_done = None
            changed = True
        return changed

    def _watch_layer(self) -> None:
        """轻量层级巡检：比每秒一次的秒针刷新更及时，避免时钟被临时提到应用窗口之上。"""
        if self._quitting:
            return
        # 全屏暂停 / 专注大屏 / 用户隐藏期间时钟不在桌面层，无需做层级、图标洞与叠层巡检；
        # 降频到 1 秒只是保留一个极轻的唤醒点，资源占用几乎为零（按秒轮询由 _poll_cursor 负责）。
        if (getattr(self, "_fullscreen_paused", False) or getattr(self, "_focus_mode", False)
                or getattr(self, "_hidden_by_user", False)):
            self.root.after(1000, self._watch_layer)
            return
        try:
            self._keep_visible_on_show_desktop()
            self._keep_desktop_layer()
            self._sync_icon_holes()
            self._refresh_overlay()
            # 外部拖拽经过时钟期间（只当壁纸）不重建输入代理窗口，也不更改样式：
            # 期间主窗整窗穿透、代理隐藏，松手时 _set_ext_drag(False) 统一恢复。
            if not getattr(self, "_ext_drag", False):
                sync_proxy = getattr(self, "_sync_input_proxy", None)
                if callable(sync_proxy):
                    sync_proxy()
        except Exception:
            log.debug("layer guard failed", exc_info=True)
        if not self._quitting:
            # 120ms 高频巡检：Win+D 一旦把时钟收起，立刻贴回桌面
            self.root.after(120, self._watch_layer)

    def _reschedule_tick(self) -> None:
        if self._quitting:
            return
        if self._tick_job is not None:
            try:
                self.root.after_cancel(self._tick_job)
            except Exception:
                pass
            self._tick_job = None
        now = datetime.now()
        # 有正在运行的定时 / 闹钟时即使不显示秒也按秒刷新：日期下方的倒计时小图标要实时走
        if self.config.data.get("show_seconds") or self._has_running_timers():
            frac = now.microsecond / 1_000_000.0
            delay = int(round((1.0 - frac) * 1000)) + 12
            delay = max(40, min(1100, delay))
        else:
            remain = 60 - now.second - now.microsecond / 1_000_000.0
            delay = int(remain * 1000) + 35
        self._tick_job = self.root.after(delay, self._tick)

    def _tick(self) -> None:
        self._tick_job = None
        if self._quitting:
            return
        try:
            now = datetime.now()
            today = now.date()
            if today != self._today:
                self._on_date_changed(self._today, today)
            self._keep_visible_on_show_desktop()
            self._keep_desktop_layer()
            self._poll_holiday_updates()
            self._apply_scheduled_theme(now)
            if self._clock_signature(now) != self._last_sig:
                self._render_clock(now=now)
        except Exception:
            log.exception("时钟刷新失败")
        finally:
            self._reschedule_tick()

    # ------------------------------------------------------------------ 节假日数据更新
    def holiday_status(self) -> tuple[str, bool]:
        """设置页「节假日数据」卡片的状态文案与是否正在更新。"""
        busy = bool(self._holiday_busy or holiday_feed.is_busy())
        info = holidays.holiday_data_info()
        years = info["covered_years"]
        if years:
            if len(years) > 1 and years[-1] - years[0] == len(years) - 1:
                ytxt = f"{years[0]}–{years[-1]}"
            else:
                ytxt = "/".join(str(y) for y in years)
        else:
            ytxt = "—"
        if busy:
            return "正在从 holiday-cn 镜像检查更新…", True
        if self._holiday_msg and time.time() < self._holiday_msg_until:
            return self._holiday_msg, False
        updated = info.get("updated") or ""
        if updated:
            try:
                stamp = datetime.fromisoformat(updated).strftime("%m-%d %H:%M")
            except Exception:
                stamp = updated[:16]
            return f"已更新 {stamp} · 覆盖 {ytxt}", False
        return f"内置 {ytxt} · 启动后自动联网检查", False

    def check_holiday_update(self, manual: bool = False) -> bool:
        """发起节假日数据检查；manual=True 时忽略缓存有效期强制联网。"""
        if self._quitting:
            return False
        year = self._today.year
        years = [year, year + 1]
        if not manual and not holiday_feed.needs_check(years):
            return False
        if self._holiday_busy or holiday_feed.is_busy():
            return False
        self._holiday_busy = True
        self._holiday_msg = ""
        self._holiday_msg_until = 0.0
        try:
            started = holiday_feed.sync_async(years, force=bool(manual))
        except Exception:
            log.debug("启动节假日更新失败", exc_info=True)
            started = False
        if not started:
            self._holiday_busy = False
        return bool(started)

    def _holiday_auto_check(self) -> None:
        self._holiday_job = None
        if self._quitting:
            return
        try:
            self.check_holiday_update(manual=False)
        except Exception:
            log.debug("自动检查节假日失败", exc_info=True)

    def _refresh_holiday_views(self) -> None:
        for p in (self.calendar_panel, self.quick_todo_panel):
            if p is None:
                continue
            try:
                if p.winfo_exists() and p.winfo_ismapped():
                    p.render()
            except Exception:
                log.debug("刷新日历面板失败", exc_info=True)

    def _poll_holiday_updates(self) -> None:
        events = holiday_feed.poll_events()
        if not events:
            return
        for ev in events:
            self._holiday_busy = False
            self._holiday_last = ev
            upd = [int(y) for y in (ev.get("updated_years") or [])]
            miss = [int(y) for y in (ev.get("missing_years") or [])]
            fail = [int(y) for y in (ev.get("failed_years") or [])]
            if upd:
                msg = "已更新 " + "/".join(str(y) for y in upd) + " 年节假日数据"
            elif fail:
                msg = "更新失败，已使用本地数据"
            elif miss:
                msg = "/".join(str(y) for y in miss) + " 年放假安排待公布"
            else:
                msg = "节假日数据已是最新"
            self._holiday_msg = msg
            self._holiday_msg_until = time.time() + 10.0
            log.info("节假日数据检查完成：%s（更新 %s，未公布 %s，失败 %s）", msg, upd, miss, fail)
            if upd:
                self._refresh_holiday_views()
        sp = self.settings_panel
        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
            try:
                sp.render()
            except Exception:
                log.debug("刷新设置面板失败", exc_info=True)

    def _on_date_changed(self, old: date, new: date) -> None:
        """跨天 / 系统日期变化：日期、农历、星期、节日与节假日状态立即刷新。"""
        self._today = new
        log.info("日期已更新：%s -> %s", old.isoformat(), new.isoformat())
        if new.year != old.year:
            # 跨年：重新检查新一年与下一年的放假安排
            self._holiday_year = new.year
            try:
                if self._holiday_job is not None:
                    self.root.after_cancel(self._holiday_job)
            except Exception:
                pass
            self._holiday_job = self.root.after(600, self._holiday_auto_check)
        for p in (self.task_panel, self.timer_panel, self.reminder_panel, self.calendar_panel,
                  self.quick_todo_panel, self.task_alarm_panel):
            if p is None:
                continue
            try:
                if not p.winfo_exists() or not p.winfo_ismapped():
                    continue
                hook = getattr(p, "on_date_changed", None)
                if callable(hook):
                    hook(old, new)
                else:
                    p.render()
            except Exception:
                log.debug("日期变化刷新面板失败", exc_info=True)
        # 时钟本体：签名里含日期，_tick 会紧接着重绘；这里同步刷新托盘提示
        self._sync_tray(force_state=True)

    def _request_clock_refresh(self, delay_ms: int = 22) -> None:
        if self._clock_job is not None:
            try:
                self.root.after_cancel(self._clock_job)
            except Exception:
                pass
        self._clock_job = self.root.after(delay_ms, self._do_requested_refresh)

    def _do_requested_refresh(self) -> None:
        self._clock_job = None
        if self._quitting:
            return
        today = date.today()
        if today != self._today:
            self._on_date_changed(self._today, today)
        self._render_clock()
        self._reschedule_tick()

    # ------------------------------------------------------------------ 时钟鼠标交互
    def _in_hotspot(self, ex: int, ey: int) -> bool:
        if not self.result or self.config.data.get("fixed_mode", False):
            return False
        hx, hy, hw, hh = self.result.hotspot
        return hx <= ex <= hx + hw and hy <= ey <= hy + hh

    def _clock_hit(self, ex: int, ey: int) -> tuple[bool, Optional[str]]:
        """返回 (待办入口悬停, 点击热区)；定时胶囊/齿轮优先于右下角待办入口。"""
        zone = self._zone_at(ex, ey)
        if zone and str(zone).startswith("timer"):
            return False, zone
        inside = self._in_hotspot(ex, ey)
        return (inside, None if inside else zone)

    def _update_clock_mouse_style(self) -> None:
        if not self._hwnd:
            return
        c = self.config.data
        # 拖动桌面图标 / 外部拖拽（文件、图片等经过时钟）期间强制穿透：
        # 时钟只当壁纸，拖拽事件与落点始终交给下方窗口或桌面，不拦截、不抢焦点。
        icon_drag = getattr(self, "_icon_drag", None)
        # 拖动桌面图标经过时钟时同样只在「鼠标智能穿透」开启时整窗穿透；关闭穿透后时钟
        # 保持普通窗口，拖动中的图标 / 文件会被挡住，不能放置在时钟上方。
        dragging_icon = bool(icon_drag and icon_drag.get("active")) and bool(c.get("click_through", True))
        # 外部拖拽「只当壁纸」仅在「鼠标智能穿透」开启时生效；关闭穿透后时钟是普通可接收鼠标
        # 事件的窗口，拖拽文件经过时钟会被它挡住（上面不再能拖过文件），热区与交互照常响应。
        ext_drag = bool(getattr(self, "_ext_drag", False)) and bool(c.get("click_through", True))
        # 无论是否穿透都保留 WS_EX_NOACTIVATE：点击时钟/日期热区只处理事件，
        # 不会激活窗口、也不会被系统提到其它普通窗口之上（“偶发跑到上层”的主因之一）。
        # 穿透模式下主窗口始终整窗透明，交互热区由同位置的不可见输入代理窗口接管
        # （见 _sync_input_proxy）：点击在按下瞬间就由系统路由到热区，不依赖轮询抢时间。
        if c.get("fixed_mode", False) or c.get("click_through") or dragging_icon or ext_drag:
            set_window_ex_style(
                self._hwnd, add=WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT, remove=0, refresh=True,
            )
        else:
            set_window_ex_style(
                self._hwnd, add=WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, remove=WS_EX_TRANSPARENT, refresh=True,
            )
        sync = getattr(self, "_sync_input_proxy", None)
        if callable(sync):
            try:
                sync()
            except Exception:
                log.debug("同步输入代理窗口失败", exc_info=True)

    # ------------------------------------------------------------------ 穿透模式输入代理窗口
    def _input_proxy_layout(self) -> Optional[tuple]:
        """计算输入代理窗口布局：(热区矩形列表, 图标避让洞列表, w, h, x, y)。

        窗口内坐标（相对时钟窗口左上角）。仅鼠标穿透模式下生效：主窗口整窗带
        WS_EX_TRANSPARENT（系统命中测试直接跳过），点击会穿透到下方窗口；代理窗口
        与主时钟同位置、紧贴在主窗口正下方，窗口区域只保留交互热区（时间 / 日期 /
        定时胶囊 / 待办入口），于是点击在按下瞬间就由系统路由到热区，不需要靠轮询
        抢在按下前摘掉 WS_EX_TRANSPARENT。热区以外的像素不在区域里，点击照常透传
        到桌面。非穿透 / 完全固定 / 拖动 / 全屏暂停 / 专注大屏 / 隐藏时返回 None。
        拖动桌面图标或外部拖拽（文件、图片经过时钟）期间同样返回 None：隐藏代理窗口，
        拖拽与落点直接穿透到下方窗口 / 桌面，时钟只当壁纸。外部拖拽只在「鼠标智能穿透」
        开启时才会进入该状态；关闭穿透后时钟不再让拖拽穿过，热区与交互照常响应。
        """
        c = self.config.data
        icon_drag = getattr(self, "_icon_drag", None)
        dragging_icon = bool(icon_drag and icon_drag.get("active"))
        if (not c.get("click_through", True) or c.get("fixed_mode", False) or self._drag
                or self._fullscreen_paused or self._focus_mode or getattr(self, "_hidden_by_user", False)
                or dragging_icon or bool(getattr(self, "_ext_drag", False))):
            return None
        res = self.result
        if res is None or not self._hwnd:
            return None
        try:
            if not self.root.winfo_ismapped():
                return None
            w, h = int(res.width), int(res.height)
        except Exception:
            return None
        if w <= 0 or h <= 0:
            return None
        zones = getattr(res, "zones", None) or {}
        raw: list[tuple[float, float, float, float]] = []
        if c.get("click_timers", True):
            for key, r in zones.items():
                if str(key).startswith("timer") and r and len(r) >= 4:
                    raw.append((float(r[0]), float(r[1]), float(r[0]) + float(r[2]), float(r[1]) + float(r[3])))
            t = zones.get("time")
            if t and len(t) >= 4:
                raw.append((float(t[0]), float(t[1]), float(t[0]) + float(t[2]), float(t[1]) + float(t[3])))
        if c.get("click_calendar", True):
            d = zones.get("date")
            if d and len(d) >= 4:
                raw.append((float(d[0]), float(d[1]), float(d[0]) + float(d[2]), float(d[1]) + float(d[3])))
        hs = getattr(res, "hotspot", None)
        if hs and len(hs) >= 4 and hs[2] > 0 and hs[3] > 0:
            raw.append((float(hs[0]), float(hs[1]), float(hs[0]) + float(hs[2]), float(hs[1]) + float(hs[3])))
        rects: list[tuple[int, int, int, int]] = []
        for (l, t, r, b) in raw:
            l, t = max(0.0, l), max(0.0, t)
            r, b = min(float(w), r), min(float(h), b)
            if r - l < 2.0 or b - t < 2.0:
                continue
            rects.append((int(l), int(t), int(r + 0.999), int(b + 0.999)))
        if not rects:
            return None
        if self._drag and self._drag_pos is not None:
            x, y = int(self._drag_pos[0]), int(self._drag_pos[1])
        elif getattr(self, "_win_pos", None):
            x, y = int(self._win_pos[0]), int(self._win_pos[1])
        else:
            try:
                x, y = int(self.root.winfo_x()), int(self.root.winfo_y())
            except Exception:
                return None
        holes: list[tuple[int, int, int, int]] = []
        for (l, t, r, b) in (self._holes or ()):
            x0, y0 = max(0, int(l) - x), max(0, int(t) - y)
            x1, y1 = min(w, int(r) - x), min(h, int(b) - y)
            if x1 - x0 >= 2 and y1 - y0 >= 2:
                holes.append((x0, y0, x1, y1))
        return rects, holes, w, h, x, y

    def _ensure_input_proxy(self) -> bool:
        """懒创建不可见输入代理窗口（黑色、alpha≈0、无边框、不激活、不占任务栏）。"""
        win = getattr(self, "_proxy_win", None)
        if win is not None and getattr(self, "_proxy_hwnd", 0):
            try:
                if win.winfo_exists():
                    return True
            except Exception:
                pass
        try:
            win = tk.Toplevel(self.root)
            win.withdraw()
            win.overrideredirect(True)
            win.configure(bg="#000000")
            # 不能设成 -alpha 0：完全透明的分层窗口会被系统命中测试直接跳过；
            # 1/255（Tk 侧 0.004 量化到字节 1）肉眼不可见，但点击可以稳定命中热区。
            win.attributes("-alpha", 0.004)
            cv = tk.Canvas(win, bg="#000000", highlightthickness=0, bd=0, takefocus=0)
            cv.pack(fill="both", expand=True)
            cv.bind("<Button-1>", self._on_clock_press)
            cv.bind("<B1-Motion>", self._on_clock_drag)
            cv.bind("<ButtonRelease-1>", self._on_clock_release)
            cv.bind("<Double-Button-1>", self._on_clock_double)
            cv.bind("<Double-ButtonRelease-1>", self._on_clock_double_release)
            win.update_idletasks()
            win.deiconify()
            win.update_idletasks()
            hwnd = int(get_wrapper_hwnd(win) or 0)
            if not hwnd:
                win.destroy()
                return False
            set_window_ex_style(hwnd, add=WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
                                remove=WS_EX_APPWINDOW | WS_EX_TRANSPARENT, refresh=True)
            try:
                pin_window_visible(hwnd)
            except Exception:
                pass
            self._proxy_win = win
            self._proxy_canvas = cv
            self._proxy_hwnd = hwnd
            self._proxy_geom = None
            self._proxy_sig = None
            self._proxy_shown = False
            self._proxy_style_ok = False
            self._proxy_style_hwnd = 0
            _set_clock_cursor(self, "hand2" if (getattr(self, "hover", False)
                                                or getattr(self, "zone_hover", None)) else "")
            return True
        except Exception:
            log.debug("创建输入代理窗口失败", exc_info=True)
            self._proxy_win = None
            self._proxy_canvas = None
            self._proxy_hwnd = 0
            return False

    def _apply_input_proxy_region(self, rects, holes) -> None:
        """把热区矩形合并成代理窗口区域，再挖掉桌面图标避让区（区域外点击透传）。"""
        hwnd = int(getattr(self, "_proxy_hwnd", 0) or 0)
        if not hwnd:
            return
        acc = None
        handed = False
        try:
            for (l, t, r, b) in rects:
                if r - l < 2 or b - t < 2:
                    continue
                part = gdi32.CreateRectRgn(int(l), int(t), int(r), int(b))
                if not part:
                    continue
                if acc is None:
                    acc = part
                else:
                    gdi32.CombineRgn(acc, acc, part, 2)  # RGN_OR
                    gdi32.DeleteObject(part)
            if acc is None:
                return
            for (l, t, r, b) in holes:
                part = gdi32.CreateRectRgn(int(l), int(t), int(r), int(b))
                if not part:
                    continue
                gdi32.CombineRgn(acc, acc, part, 4)  # RGN_DIFF
                gdi32.DeleteObject(part)
            if user32.SetWindowRgn(hwnd, acc, True):
                handed = True
            else:
                log.debug("SetWindowRgn 设置代理窗口区域失败")
        except Exception:
            log.debug("设置输入代理窗口区域失败", exc_info=True)
        finally:
            if acc is not None and not handed:
                try:
                    gdi32.DeleteObject(acc)
                except Exception:
                    pass

    def _hide_input_proxy(self) -> None:
        """隐藏输入代理窗口（非穿透 / 固定 / 拖动 / 暂停 / 隐藏 / 专注 / 外部拖拽时）。"""
        was_sig = getattr(self, "_proxy_sig", None)
        was_geom = getattr(self, "_proxy_geom", None)
        was_shown = bool(getattr(self, "_proxy_shown", False))
        self._proxy_sig = None
        self._proxy_geom = None
        self._proxy_shown = False
        self._proxy_style_ok = False
        win = getattr(self, "_proxy_win", None)
        hwnd = int(getattr(self, "_proxy_hwnd", 0) or 0)
        if win is not None:
            try:
                if win.winfo_exists() and win.winfo_ismapped():
                    win.withdraw()
            except Exception:
                log.debug("隐藏输入代理窗口失败", exc_info=True)
        if hwnd:
            # 代理窗口装了防 Win+D 的显示钩子，withdraw 可能被它拦下仍保持可见；
            # 再补 WS_EX_TRANSPARENT：命中测试与拖放目标查找都会直接跳过它，点击 / 拖拽
            # 穿透到下方窗口或桌面。重新启用时 _sync_input_proxy 会摘掉该样式。
            # 已经处于隐藏且无残留状态时跳过重复样式写入（巡检每次都会调用本函数）。
            try:
                set_window_ex_style(hwnd, add=WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT,
                                    remove=WS_EX_APPWINDOW, refresh=False)
            except Exception:
                log.debug("输入代理窗口设置穿透失败", exc_info=True)
        if was_shown or was_sig is not None or was_geom is not None:
            cv = getattr(self, "_proxy_canvas", None)
            if cv is not None:
                try:
                    cv.config(cursor="")
                except Exception:
                    pass

    def _sync_input_proxy(self) -> None:
        """同步输入代理窗口：位置 / 尺寸跟随主时钟，区域 = 交互热区 − 图标洞，z 序紧贴主窗口正下方。"""
        if getattr(self, "_quitting", False):
            return
        layout = self._input_proxy_layout()
        if layout is None:
            # 布局为 None（含外部拖拽 / 图标拖动 / 固定 / 暂停 / 专注）：隐藏代理窗口。
            # _hide_input_proxy 是幂等的，只在窗口已映射时才真正 withdraw。
            self._hide_input_proxy()
            return
        rects, holes, w, h, x, y = layout
        if not self._ensure_input_proxy():
            return
        win = self._proxy_win
        cv = self._proxy_canvas
        hwnd = int(self._proxy_hwnd or 0)
        if win is None or cv is None or not hwnd:
            return
        main_hwnd = int(self._hwnd or 0)
        geom = (w, h, x, y)
        geom_changed = getattr(self, "_proxy_geom", None) != geom
        if geom_changed:
            self._proxy_geom = geom
            self._proxy_sig = None
            try:
                win.geometry(f"{w}x{h}+{x}+{y}")
            except Exception:
                log.debug("输入代理窗口定位失败", exc_info=True)
        try:
            topmost = bool(self.config.data.get("topmost"))
            if bool(win.attributes("-topmost")) != topmost:
                win.attributes("-topmost", topmost)
        except Exception:
            pass
        # 代理窗口必须紧贴在主窗口正下方：主窗口整窗 WS_EX_TRANSPARENT，命中测试跳过它后
        # 继续向下找，最先遇到的就是代理窗口；同时不占用主窗口“正上方”，图标叠层
        # （place_icon_overlay / is_icon_overlay_above）的 z 序判断不受干扰。
        # 这里用一次 SetWindowPos 同时完成位置 / 尺寸 / z 序提交（Tk 的 geometry() 要等
        # 空闲回调才落到原生窗口，单靠它位置会滞后）。
        placed = False
        if main_hwnd:
            try:
                if geom_changed:
                    placed = bool(user32.SetWindowPos(
                        hwnd, main_hwnd, int(x), int(y), int(w), int(h),
                        SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_NOREDRAW,
                    ))
                if not placed:
                    prev = int(user32.GetWindow(hwnd, GW_HWNDPREV) or 0)
                    if prev != main_hwnd:
                        user32.SetWindowPos(
                            hwnd, main_hwnd, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                            | SWP_NOOWNERZORDER | SWP_NOREDRAW,
                        )
            except Exception:
                log.debug("输入代理窗口层级同步失败", exc_info=True)
        try:
            if not getattr(self, "_proxy_shown", False) or not win.winfo_ismapped():
                win.deiconify()
                win.update_idletasks()
                self._proxy_shown = True
                # 重新显示后窗口层级可能被系统打乱，下一轮强制检查一次 z 序
                geom_changed = True
        except Exception:
            log.debug("显示输入代理窗口失败", exc_info=True)
        try:
            # 扩展样式只在“刚显示 / 样式未对齐”时重写一次：set_window_ex_style 内部虽有
            # 样式比较，但每次都读 GetWindowLongPtrW 并做 Python 调用；巡检每秒多次同步时
            # 用 _proxy_style_ok 直接短路，把这条热路径的 Win32 调用降到最低。
            if not getattr(self, "_proxy_style_ok", False) or getattr(self, "_proxy_style_hwnd", None) != hwnd:
                set_window_ex_style(hwnd, add=WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
                                    remove=WS_EX_APPWINDOW | WS_EX_TRANSPARENT, refresh=False)
                self._proxy_style_ok = True
                self._proxy_style_hwnd = hwnd
        except Exception:
            self._proxy_style_ok = False
        sig = (w, h, tuple(rects), tuple(holes))
        if sig != getattr(self, "_proxy_sig", None):
            self._proxy_sig = sig
            self._apply_input_proxy_region(rects, holes)

    def _destroy_input_proxy(self) -> None:
        win = getattr(self, "_proxy_win", None)
        self._proxy_win = None
        self._proxy_canvas = None
        self._proxy_hwnd = 0
        self._proxy_sig = None
        self._proxy_geom = None
        self._proxy_shown = False
        self._proxy_style_ok = False
        self._proxy_style_hwnd = 0
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _zone_at(self, ex: int, ey: int) -> Optional[str]:
        """返回时钟窗口内坐标 (ex, ey) 命中的可点击区域：'date' / 'time' / 'timer' / None。"""
        res = self.result
        if res is None or self.config.data.get("fixed_mode", False):
            return None
        zones = getattr(res, "zones", None) or {}
        c = self.config.data
        if c.get("click_timers", True):
            # 每枚定时胶囊都有自己的 timer:<id> 热区，优先判定
            for key, r in zones.items():
                key = str(key)
                if key.startswith("timer") and r and r[0] <= ex <= r[0] + r[2] and r[1] <= ey <= r[1] + r[3]:
                    return key
        if c.get("click_calendar", True):
            r = zones.get("date")
            if r and r[0] <= ex <= r[0] + r[2] and r[1] <= ey <= r[1] + r[3]:
                return "date"
        if c.get("click_timers", True):
            r = zones.get("time")
            if r and r[0] <= ex <= r[0] + r[2] and r[1] <= ey <= r[1] + r[3]:
                return "time"
        return None

    def _set_hover(self, value: bool) -> None:
        self._set_interaction(value, None)

    def _set_interaction(self, hot: bool, zone: Optional[str]) -> None:
        if self.config.data.get("fixed_mode", False) or getattr(self, "_ext_drag", False):
            hot, zone = False, None
        if self.hover == hot and self.zone_hover == zone:
            return
        self.hover = bool(hot)
        self.zone_hover = zone
        self._update_clock_mouse_style()
        self._render_clock()
        _set_clock_cursor(self, "hand2" if (hot or zone) else "")
        sync_proxy = getattr(self, "_sync_input_proxy", None)
        if callable(sync_proxy):
            try:
                sync_proxy()
            except Exception:
                pass

    def _cursor_visible_to_clock(self, cx: int, cy: int) -> bool:
        """屏幕坐标 (cx, cy) 处最上层窗口是否允许时钟响应悬停。

        时钟本身、桌面 / 任务栏等系统外壳、或无窗口（桌面）→ True；
        被其它应用窗口遮挡，或被本程序的面板 / 菜单 / 对话框盖住 → False。
        旧逻辑只按几何坐标判断悬停，鼠标在覆盖窗口上移动时也会不断切换时钟的交互态
        （改扩展样式 + 重绘），在时钟部分可见时表现为闪烁，打开面板后也会出现“时钟仍处于悬停态”。
        """
        h = get_root_window_at(cx, cy)
        if not h or h == self._hwnd:
            return True
        # 光标落在桌面图标（时钟窗口为图标留出的点击通道）上：点击与悬停都归桌面图标，时钟不响应。
        # 注意必须同时满足“该点在图标点击通道内”：鼠标穿透模式下时钟窗口整体透明，此时
        # WindowFromPoint 命中的也是桌面列表视图，不能据此把整个时钟判成桌面图标。
        try:
            if is_desktop_list_at(cx, cy) and any(
                    l <= cx < r and t <= cy < b for (l, t, r, b) in self._holes):
                return False
        except Exception:
            pass
        try:
            if get_window_pid(h) == os.getpid():
                # 穿透模式下热区内命中的是本进程的不可见输入代理窗口，同样算“时钟本身”
                proxy = int(getattr(self, "_proxy_hwnd", 0) or 0)
                return h == self._hwnd or (proxy != 0 and h == proxy)
        except Exception:
            pass
        if is_shell_window(h):
            return True
        # 其它应用的窗口只有在 z 序上确实盖在时钟上面时才算遮挡；
        # 置顶显示时时钟本身在最上层，它下方/后方窗口透过穿透区域被 WindowFromPoint 命中，并不遮挡时钟。
        return not is_window_above(h, self._hwnd)

    # ------------------------------------------------------------------ 外部拖拽经过时钟（只当壁纸）
    def _on_own_surface(self, cx: int, cy: int) -> bool:
        """屏幕坐标 (cx, cy) 处最上层窗口是否属于时钟自己（主窗 / 输入代理 / 面板）。"""
        try:
            h = int(get_root_window_at(cx, cy) or 0)
            if not h:
                return False
            if h == int(self._hwnd or 0) or h == int(getattr(self, "_proxy_hwnd", 0) or 0):
                return True
            return get_window_pid(h) == os.getpid()
        except Exception:
            return False

    def _set_ext_drag(self, active: bool) -> None:
        """进入 / 退出“外部拖拽经过时钟”状态：期间主窗整窗穿透、代理窗口隐藏，只当壁纸。

        仅在「鼠标智能穿透」开启时生效：关闭穿透后时钟不再让外部拖拽穿过（拖拽文件
        经过时钟会被挡住），热区与交互仍照常响应。
        """
        active = bool(active) and bool(self.config.data.get("click_through", True))
        if bool(getattr(self, "_ext_drag", False)) == active:
            return
        self._ext_drag = active
        if active and (getattr(self, "hover", False) or getattr(self, "zone_hover", None)):
            # 拖拽经过时撤掉悬停 / 热区交互态，不显示待办胶囊或手型光标
            self._set_interaction(False, None)
        try:
            self._update_clock_mouse_style()
        except Exception:
            log.debug("外部拖拽切换鼠标样式失败", exc_info=True)

    def _track_external_drag(self, cx: int, cy: int, down: Optional[bool] = None) -> None:
        """识别“外部拖拽经过时钟”（资源管理器 / 浏览器 / 其它窗口拖文件、图片等）。

        仅在「鼠标智能穿透」开启时生效（此时时钟默认整窗透明，只当壁纸看）：按下点既不在
        时钟自己身上（主窗 / 代理热区 / 面板），也不在桌面图标列表上，左键按住并移动超过
        阈值时判定为外部拖拽：隐藏输入代理窗口、主窗整窗 WS_EX_TRANSPARENT，让拖拽影像与
        落点反馈直接穿透到下方窗口 / 桌面，松手后的文件放置也交给下方窗口。
        关闭穿透后时钟是普通窗口，外部拖拽会被它挡住（不再能拖动文件经过它），热区与交互
        依旧响应；所以这里直接忽略，并在关闭穿透时主动清掉残留的拖拽态。
        """
        if not self.config.data.get("click_through", True):
            if getattr(self, "_ext_drag", False) or getattr(self, "_ext_drag_state", None) is not None:
                self._ext_drag_btn = False
                self._ext_drag_state = None
                if getattr(self, "_ext_drag", False):
                    self._set_ext_drag(False)
            return
        if down is None:
            down = left_button_down()
        if down:
            if not self._ext_drag_btn:
                self._ext_drag_btn = True
                self._ext_drag_state = None
                if not self._on_own_surface(cx, cy) and not is_desktop_list_at(cx, cy):
                    self._ext_drag_state = {"sx": cx, "sy": cy, "active": False}
            st = self._ext_drag_state
            if st is not None and not st.get("active"):
                threshold = max(4, int(round(5 * self.ui)))
                if abs(cx - st["sx"]) > threshold or abs(cy - st["sy"]) > threshold:
                    st["active"] = True
                    self._set_ext_drag(True)
        else:
            was_active = bool(self._ext_drag_state and self._ext_drag_state.get("active"))
            self._ext_drag_btn = False
            self._ext_drag_state = None
            if was_active or getattr(self, "_ext_drag", False):
                self._set_ext_drag(False)

    # ------------------------------------------------------------------ 桌面图标拖动到时钟上方
    def _track_desktop_drag(self, cx: int, cy: int, down: Optional[bool] = None) -> None:
        """识别“按住桌面图标拖动”的过程：拖动时让时钟临时透明，松开后立刻刷新图标位置。

        仅在「鼠标智能穿透」开启时让时钟当壁纸：拖动图标经过时钟时把时钟压回桌面层最底并
        整窗穿透，图标可以落在时钟上面。关闭穿透后时钟是普通窗口：不再压底、不再透明、
        也不在光标处开洞，拖动中的文件 / 图标经过时钟会被它挡住，不能放置在时钟上方。
        """
        if down is None:
            down = left_button_down()
        click_through = bool(self.config.data.get("click_through", True))
        if down:
            if not self._icon_drag_btn:
                self._icon_drag_btn = True
                # 命中最上层窗口是桌面图标列表（图标或桌面空白）：按下后若发生拖动，就视为桌面拖拽，
                # 不要求光标仍停留在图标矩形内（快速拖动时第一次轮询可能已经离开原图标）。
                on_icon = bool(is_desktop_list_at(cx, cy))
                self._icon_drag = {"active": False, "sx": cx, "sy": cy, "on_icon": on_icon}
            st = self._icon_drag
            if st is not None and st.get("on_icon"):
                if not st.get("active"):
                    threshold = max(4, int(round(5 * self.ui)))
                    if click_through and (abs(cx - st["sx"]) > threshold or abs(cy - st["sy"]) > threshold):
                        st["active"] = True
                        self._sink_below_desktop_drag()
                        self._update_clock_mouse_style()
                if st.get("active") and click_through:
                    self._update_icon_drag_hole(cx, cy)
        else:
            was_active = bool(self._icon_drag and self._icon_drag.get("active"))
            had_state = self._icon_drag_btn or self._icon_drag is not None or self._icon_drag_hole is not None
            self._icon_drag_btn = False
            self._icon_drag = None
            if was_active:
                self._on_icon_drag_end()
            elif had_state:
                if self._icon_drag_hole is not None:
                    self._icon_drag_hole = None
                    self._sync_icon_holes()
                    self._refresh_overlay()
                self._update_clock_mouse_style()

    def _sink_below_desktop_drag(self) -> None:
        """拖动桌面图标开始的一刻：把时钟压回紧贴桌面宿主的最底层。

        桌面层窗口默认就低于普通窗口，但拖动过程中系统会创建拖动影像 / 落点高亮等
        桌面自有的反馈窗口（位于 Progman 正上方、可能低于或高于时钟）。把时钟重新插到
        紧贴 Progman 的位置后，这些反馈窗口与图标都天然画在时钟之上，得到“壁纸背景”
        观感，不会出现拖动影像被时钟盖住（穿透）的情况。桌面已处于前台时函数内部直接
        返回，不与系统争抢 z 序。
        """
        if not self._hwnd or self._quitting:
            return
        try:
            if self.config.data.get("topmost") or self._fullscreen_paused:
                return
            send_to_desktop_layer(self._hwnd, force=True)
        except Exception:
            log.debug("拖动时沉底失败", exc_info=True)

    def _update_icon_drag_hole(self, cx: int, cy: int) -> None:
        """兜底方案：时钟未能贴到桌面层最底部时，才在光标处开一块临时透明通道。

        正常架构下时钟是桌面层（z 序紧贴桌面宿主上方、低于所有普通窗口）的顶层分层窗口：
        - 桌面被提到前台（RaisedDesktop / Win+D）时时钟整块留在桌面之下，由桌面自己画图标与拖动影像；
        - 拖拽桌面图标 / 框选时，系统的拖动影像（SysDragImage）与落点反馈窗口是置顶窗口，
          天然盖在时钟上方；把时钟再沉到紧贴 Progman 的位置后，它就像壁纸背景一样，
          完整画面不被挖洞，拖动影像与图标在它上面正常显示——不再出现“穿过图层”的缺口。
        只有确实没能沉到桌面层（例如置顶显示、或被别的窗口夹在中间）时才退回光标处开洞。
        """
        hole = None
        c = self.config.data
        size = self._canvas_size
        desktop_front = False
        on_bottom_layer = False
        if not c.get("topmost"):
            try:
                desktop_front = bool(desktop_host_above(self._hwnd))
            except Exception:
                desktop_front = False
            try:
                on_bottom_layer = bool(is_on_desktop_layer(self._hwnd))
            except Exception:
                on_bottom_layer = False
        if (not c.get("topmost") and not self._fullscreen_paused and size
                and size[0] > 0 and size[1] > 0 and self.root.winfo_ismapped()
                and not desktop_front and not on_bottom_layer):
            if self._drag_pos is not None:
                wx, wy = int(self._drag_pos[0]), int(self._drag_pos[1])
            else:
                wx, wy = int(self.root.winfo_x()), int(self.root.winfo_y())
            w, h = int(size[0]), int(size[1])
            if wx <= cx < wx + w and wy <= cy < wy + h:
                hw = hh = int(round(48 * self.ui))
                try:
                    rects = desktop_icon_rects(inflate=4, max_age=0.80)
                    if rects:
                        hw = max(24, min(140, int(round(max(r - l for (l, t, r, b) in rects) * 0.5))))
                        hh = max(24, min(140, int(round(max(b - t for (l, t, r, b) in rects) * 0.5))))
                except Exception:
                    pass
                l, t = max(wx, cx - hw), max(wy, cy - hh)
                r, b = min(wx + w, cx + hw), min(wy + h, cy + hh)
                if r - l >= 4 and b - t >= 4:
                    hole = (int(l), int(t), int(r), int(b))
        if hole == self._icon_drag_hole:
            return
        self._icon_drag_hole = hole
        self._sync_icon_holes()
        self._refresh_overlay()

    def _invalidate_icon_caches(self) -> None:
        try:
            invalidate_desktop_icon_cache()
        except Exception:
            pass
        self._overlay_icon_cache.update(img=None, box=None, ox=0, oy=0, t=0.0, key=None,
                                        interval=0.25, same_hits=0)
        self._overlay_icon_next_check = 0.0
        self._overlay_done = None

    def _on_icon_drag_end(self) -> None:
        """松开拖动的图标：撤掉临时透明通道并立刻重读图标位置，图标直接落在时钟上方。"""
        self._icon_drag_hole = None
        self._invalidate_icon_caches()
        self._update_clock_mouse_style()
        self._sync_icon_holes()
        self._refresh_overlay()
        # 资源管理器在松开鼠标后可能稍晚才更新图标位置，补两次刷新
        for delay in (120, 320):
            try:
                self.root.after(delay, self._after_icon_drop)
            except Exception:
                pass

    def _after_icon_drop(self) -> None:
        if self._quitting:
            return
        try:
            self._invalidate_icon_caches()
            self._sync_icon_holes()
            self._refresh_overlay()
        except Exception:
            log.debug("图标放下后刷新失败", exc_info=True)

    def _poll_cursor(self) -> None:
        if self._quitting:
            return
        now_mono = time.monotonic()
        # 光标位置 / 左键状态每轮最多查询一次，主检测与“是否贴近时钟”提速判定共用
        cx = cy = None
        self._poll_cursor_pt = None
        try:
            if self._fullscreen_paused:
                # 全屏暂停期间时钟已收起：只保留“退出全屏”检测（防抖要求 ≥ 0.45s 采样一次），
                # 定时检查、显示器检查与光标交互全部跳过，把暂停态轮询压到近乎空闲。
                if now_mono - self._fullscreen_check >= 0.5:
                    self._fullscreen_check = now_mono
                    self._check_fullscreen()
                if now_mono - self._timer_check >= 5.0:
                    self._timer_check = now_mono
                    try:
                        self.timers.tick()
                    except Exception:
                        log.debug("暂停期间定时检查失败", exc_info=True)
            else:
                if now_mono - self._fullscreen_check >= 0.45:
                    self._fullscreen_check = now_mono
                    self._check_fullscreen()
                if now_mono - self._timer_check >= 1.0:
                    self._timer_check = now_mono
                    self._check_timers()
                if now_mono - self._monitor_check >= 2.5:
                    self._monitor_check = now_mono
                    if self.refresh_monitors():
                        self._render_clock()
                        self._reschedule_tick()
                        sp = self.settings_panel
                        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
                            sp.render()
            if not self._fullscreen_paused:
                cx, cy = get_cursor_pos()
                self._poll_cursor_pt = (cx, cy)
                if not self._drag:
                    # 左键状态每轮只查询一次（GetAsyncKeyState），两个拖拽跟踪器共用
                    down = left_button_down()
                    self._track_desktop_drag(cx, cy, down)
                    # 外部拖拽跟踪只在「鼠标智能穿透」开启时才有意义（关闭后时钟不再让拖拽穿过）；
                    # 若关闭时还残留着旧的拖拽态则再调用一次，让它把残留状态清干净。
                    if (self.config.data.get("click_through", True) or getattr(self, "_ext_drag", False)
                            or getattr(self, "_ext_drag_state", None) is not None):
                        self._track_external_drag(cx, cy, down)
                dragging_icon = bool(self._icon_drag and self._icon_drag.get("active"))
                if dragging_icon or getattr(self, "_ext_drag", False):
                    # 正在把桌面图标拖过时钟 / 外部拖拽文件经过时钟：时钟不进入悬停/热区交互态，保持穿透
                    if self.hover or self.zone_hover:
                        self._set_interaction(False, None)
                else:
                    inside, zone = False, None
                    if self.result is not None and not self._drag:
                        # 两种鼠标模式下都由轮询统一维护悬停态：
                        # 旧逻辑只在穿透模式检测，非穿透模式下反而每帧把 hover 清掉，
                        # 导致「待办」胶囊刚浮现就消失、点击也经常不响应。
                        pos = getattr(self, "_win_pos", None)
                        if pos is not None:
                            wx, wy = int(pos[0]), int(pos[1])
                        else:
                            wx, wy = self.root.winfo_x(), self.root.winfo_y()
                        ex, ey = cx - wx, cy - wy
                        inside, zone = self._clock_hit(ex, ey)
                        if (inside or zone) and not self._cursor_visible_to_clock(cx, cy):
                            # 光标位置被其它窗口或本程序面板盖住：时钟保持非悬停 / 穿透，不切换交互态
                            inside, zone = False, None
                        if inside != self.hover or zone != self.zone_hover:
                            self._set_interaction(inside, zone)
        except Exception:
            log.debug("poll cursor error", exc_info=True)
        if not self._quitting:
            # 穿透模式下主窗口始终整窗 WS_EX_TRANSPARENT，交互热区由同位置的不可见输入代理窗口
            # 直接接收点击，不再依赖轮询“抢摘样式”，点击不会因轮询节奏丢失。这里仍按需提速轮询：
            # 光标进入时钟矩形就提到 60Hz（与屏幕刷新同频），移出矩形回落到 40ms，只为悬停态、
            # 手型光标与胶囊浮现及时跟手，同时把后台轮询开销压到最低。
            if self._fullscreen_paused:
                delay = 500
            else:
                active = bool(self._drag or self.hover or self.zone_hover
                              or (self._icon_drag and self._icon_drag.get("active"))
                              or getattr(self, "_ext_drag", False))
                near = False
                if not active and self.result is not None:
                    try:
                        pt = self._poll_cursor_pt
                        if pt is None:
                            pt = get_cursor_pos()
                        cx2, cy2 = int(pt[0]), int(pt[1])
                        pos = getattr(self, "_win_pos", None)
                        if pos is not None:
                            wx, wy = int(pos[0]), int(pos[1])
                        else:
                            wx, wy = self.root.winfo_x(), self.root.winfo_y()
                        near = (wx - 8 <= cx2 < wx + self.result.width + 8
                                and wy - 8 <= cy2 < wy + self.result.height + 8)
                    except Exception:
                        near = False
                delay = 16 if (active or near) else 50
            self.root.after(delay, self._poll_cursor)

    def _check_fullscreen(self) -> None:
        enabled = bool(self.config.data.get("fullscreen_pause", True))
        exclude = []
        for w in (self.root, self.task_panel, self.settings_panel,
                  self.timer_panel, self.reminder_panel, self.calendar_panel,
                  self.quick_todo_panel, self.task_alarm_panel, self._focus_win):
            if w is not None and w.winfo_exists():
                try:
                    exclude.append(int(get_wrapper_hwnd(w)))
                except Exception:
                    pass
        full = bool(enabled and is_foreground_fullscreen(tuple(exclude)))
        if full == self._fullscreen_paused:
            self._fs_pending = full
            self._fs_since = 0.0
            return
        # 防抖：全屏/退出全屏都需要持续一小段时间才真正切换，
        # 避免焦点在普通窗口、任务栏、输入法、开始菜单之间瞬时切换时反复收起/弹出时钟。
        now = time.monotonic()
        if self._fs_pending != full:
            self._fs_pending = full
            self._fs_since = now
            return
        hold = 0.3 if full else 0.8
        if now - self._fs_since < hold:
            return
        self._set_fullscreen_paused(full)

    def _set_fullscreen_paused(self, paused: bool) -> None:
        self._fullscreen_paused = paused
        self._fs_pending = paused
        self._fs_since = 0.0
        if paused:
            self._restore_panels = [
                name for name, p in (
                    ("tasks", self.task_panel), ("settings", self.settings_panel), ("timers", self.timer_panel),
                    ("reminder", self.reminder_panel),
                )
                if p is not None and p.winfo_exists() and p.winfo_ismapped()
            ]
            for p in (self.task_panel, self.settings_panel, self.timer_panel, self.reminder_panel, self.calendar_panel,
                      self.quick_todo_panel, self.task_alarm_panel):
                if p is not None and p.winfo_exists() and p.winfo_ismapped():
                    try:
                        p.withdraw()
                    except Exception:
                        pass
            if self._clock_job is not None:
                try:
                    self.root.after_cancel(self._clock_job)
                except Exception:
                    pass
                self._clock_job = None
            if self._tick_job is not None:
                try:
                    self.root.after_cancel(self._tick_job)
                except Exception:
                    pass
                self._tick_job = None
            self._withdraw_clock()
            self.hover = False
            self.zone_hover = None
            hide_proxy = getattr(self, "_hide_input_proxy", None)
            if callable(hide_proxy):
                hide_proxy()
            log.info("前台全屏，时钟已暂停以节省资源")
            self._sync_tray(force_state=True)
            return
        # 退出全屏：走统一的桌面层恢复流程（先藏掉残留叠层，再 deiconify 并立刻贴回桌面层重绘）
        self._restore_clock_layer()
        for name in self._restore_panels:
            try:
                self._restore_panel_after_fullscreen(name)
            except Exception:
                log.debug("恢复面板失败 %s", name, exc_info=True)
        self._restore_panels = []
        today = date.today()
        if today != self._today:
            # 全屏暂停期间跨天：恢复后再补一次日期/节假日/面板刷新
            self._on_date_changed(self._today, today)
        self._sync_tray(force_state=True)
        if self._pending_reminders:
            item = self._pending_reminders.pop(0)
            self._show_reminder(item)
        log.info("退出全屏，时钟已恢复")

    def _restore_panel_after_fullscreen(self, name: str) -> None:
        """退出全屏后把之前打开的面板按原位恢复（不再重新居中跳一下）。"""
        panel = {"tasks": self.task_panel, "settings": self.settings_panel, "timers": self.timer_panel}.get(name)
        if panel is not None and panel.winfo_exists():
            px, py = getattr(panel, "_x", None), getattr(panel, "_y", None)
            if px is not None and py is not None:
                try:
                    if name == "settings":
                        panel.pal = palette_for(self.config.data["theme"], self.config.data.get("accent_color"))
                        panel.render()
                    panel.show_at(int(px), int(py))
                    return
                except Exception:
                    log.debug("原位恢复面板失败 %s", name, exc_info=True)
        if name == "tasks":
            self.open_tasks()
        elif name == "settings":
            self.open_settings()
        elif name == "timers":
            self.open_timers(focus=False)
        elif name == "reminder":
            # 提醒窗在全屏期间被撤下，退出全屏必须原样恢复：
            # 否则这条提醒永远停在“提醒中”，既不响也无法完成 / 关闭
            panel = self.reminder_panel
            if panel is not None and panel.winfo_exists():
                px, py = getattr(panel, "_x", None), getattr(panel, "_y", None)
                try:
                    if px is not None and py is not None:
                        panel.show_at(int(px), int(py))
                    else:
                        w, h = panel.pixel_size()
                        wl, wt, wr, wb = self.work
                        panel.show_at(wl + (self.work_w - w) // 2, wt + max(12, int(self.work_h * 0.12)))
                    panel.attributes("-topmost", True)
                except Exception:
                    log.debug("恢复提醒窗失败", exc_info=True)

    def _check_timers(self) -> None:
        fired = self.timers.tick()
        # 倒计时替换显示：到点进入 ringing 时画面继续停在 00:00:00（不再瞬间跳回原时钟）；
        # 当前显示的倒计时被删除 / 完成 / 关闭，或关闭了「桌面倒计时显示」开关时才恢复原时钟。
        if self._drop_invalid_countdown_display():
            self._render_clock()
        for item in fired:
            tid = item.get("task_id")
            if tid and item.get("repeat", "once") == "once":
                task = self.tasks.get(tid)
                if task is not None and task.get("alarm_id") == item.get("id"):
                    # 一次性待办闹钟已响过：解除联动标记，待办上的到期时间保留
                    self.tasks.clear_alarm_link(tid)
            # 提醒窗口始终立即弹出并压在所有窗口最上方（包括前台全屏应用），确保第一时间看到
            self._show_reminder(item)
        tp = self.task_panel
        if tp is not None and tp.winfo_exists() and tp.winfo_ismapped():
            tp.render()
        # 定时面板打开时每秒跟随刷新：剩余时间实时走动，到点后立刻切到「等待确认」
        tm = self.timer_panel
        if tm is not None and tm.winfo_exists() and tm.winfo_ismapped() and (fired or self.timers.active()):
            try:
                tm.render()
            except Exception:
                log.debug("刷新定时面板失败", exc_info=True)
        self._sync_tray()

    def _show_reminder(self, item: dict) -> None:
        # 多个任务同时到点时排队展示：先前的提醒窗还开着就直接入队，
        # 否则后来者会把前一个顶掉，导致它的 one-shot 任务永远停在“待确认”。
        rp0 = self.reminder_panel
        if rp0 is not None and rp0.winfo_exists() and rp0.winfo_ismapped():
            self._pending_reminders.append(item)
            return
        try:
            if self.config.data.get("remind_sound", True):
                try:
                    import winsound
                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                except Exception:
                    pass
            self.tray.notify("桌面时钟 · 时间到", f"{item.get('label') or '提醒'}")
            rp = self.reminder_panel
            if rp is not None:
                try:
                    if rp.winfo_exists():
                        # 先走 hide()：让这条提醒正常“关闭”，否则旧任务会永远卡在“提醒中”
                        try:
                            rp.hide()
                        except Exception:
                            pass
                        rp.withdraw()
                        rp.destroy()
                except Exception:
                    pass
                self.reminder_panel = None
            self.reminder_panel = ReminderPanel(self, item)
            w, h = self.reminder_panel.pixel_size()
            wl, wt, wr, wb = self.work
            self.reminder_panel.show_at(wl + (self.work_w - w) // 2, wt + max(12, int(self.work_h * 0.12)))
            # 提醒必须盖在所有窗口（含其它置顶窗口 / 全屏应用）之上：多重保险再压一次顶
            try:
                self.reminder_panel.attributes("-topmost", True)
                self.reminder_panel.lift()
                if self.reminder_panel._hwnd:
                    bring_to_front(self.reminder_panel._hwnd)
            except Exception:
                log.debug("提醒窗口置顶失败", exc_info=True)
        except Exception:
            log.warning("显示提醒失败", exc_info=True)

    def _on_clock_motion(self, e) -> None:
        if self.config.data.get("fixed_mode") or self.config.data.get("click_through") or self._drag or self._press:
            return
        inside, zone = self._clock_hit(e.x, e.y)
        if inside != self.hover or zone != self.zone_hover:
            self._set_interaction(inside, zone)
        if not self._drag and not self.hover and not zone:
            _set_clock_cursor(self, "")

    def _on_clock_leave(self, _e) -> None:
        if self.config.data.get("fixed_mode") or self.config.data.get("click_through") or self._drag or self._press:
            return
        if self.hover or self.zone_hover:
            self._set_interaction(False, None)

    def _on_clock_double(self, e) -> None:
        if self.config.data.get("fixed_mode", False):
            return
        # 双击的第二次按下不会触发 <Button-1>（壁纸层合成输入则紧跟在 _on_clock_press 之后）：
        # 在这里撤销第一次松开排队的延迟单击并标记抑制，保证“双击只做双击的事”，
        # 不会顺带弹出单击对应的编辑面板。
        DeskClockApp._cancel_pending_click(self)
        self._suppress_click = True
        # 清掉可能残留的按下/拖动状态：双击是一次独立手势，若上一次按下的中间态
        # 还留在 _press 里（例如连点后立刻双击），松手时会误走拖动或单击分支。
        self._press = None
        self._drag = None
        self._drag_pos = None
        # 记录这次双击的坐标/时刻：后续再快速点一下应被视作“新的一次按下”，
        # 而不是延续上一个双击窗口，避免三连击被误判为又一次双击。
        if getattr(e, "x_root", None) is not None and getattr(e, "y_root", None) is not None:
            self._last_press_xy = (int(e.x_root), int(e.y_root))
            self._last_press_t = time.monotonic()
        # 待办入口 / 日期沿用旧版操作逻辑：单击松手时已即时生效，双击不再重复触发
        # （否则会在第一次单击打开面板后又把面板关掉 / 重复打开）。
        if self._in_hotspot(e.x, e.y):
            return
        zone = self._zone_at(e.x, e.y)
        if zone == "date":
            return
        # 处于倒计时替换显示：双击同一枚胶囊恢复原时钟；双击另一枚倒计时胶囊切换到那一枚；
        # 双击表盘 / 空白恢复原时钟
        if self._countdown_display_id:
            if zone and str(zone).startswith("timer"):
                tid = str(zone).split(":", 1)[1] if ":" in str(zone) else ""
                if tid and tid != self._countdown_display_id:
                    item = self.timers.get(tid)
                    if item and item.get("kind") == "countdown" and item.get("desk_show", True):
                        self._countdown_display_id = tid
                        self._render_clock()
                        return
            self._exit_countdown_display()
            return
        # 双击倒计时胶囊 → 进入倒计时替换显示（该倒计时需开启桌面显示开关）
        if zone and str(zone).startswith("timer"):
            tid = str(zone).split(":", 1)[1] if ":" in str(zone) else ""
            if tid:
                item = self.timers.get(tid)
                if item and item.get("kind") == "countdown" and item.get("desk_show", True):
                    self._countdown_display_id = tid
                    self._render_clock()
                    return
                # 其它胶囊（闹钟 / 循环提醒，或关闭了桌面显示的倒计时）没有双击动作：
                # 按旧版单击语义打开编辑，避免双击反而什么也不发生。
                self.open_timers_edit(tid)
            else:
                self.open_timers()
            return
        # 双击时钟主体（时间 / 空白）进入专注大屏
        self._enter_focus_mode()

    def _on_clock_double_release(self, _e) -> None:
        """双击的松开：不再排队任何单击动作，并清掉抑制标记（避免吞掉下一次单击）。"""
        self._suppress_click = False
        self._click_job = None
        self._press = None
        self._drag = None
        self._drag_pos = None

    def _exit_countdown_display(self) -> None:
        """退出倒计时替换显示，恢复原时钟界面。"""
        if self._countdown_display_id is None:
            return
        self._countdown_display_id = None
        self._render_clock()

    # ------------------------------------------------------------------ 专注大屏
    def _enter_focus_mode(self) -> None:
        """双击时钟空白进入专注大屏：深色 #16151C 全屏，翻页 / 圆盘点击（或点 ⇄）切换，日历常驻，右下角两枚裸图标（⇄ / 四角括号）切换与退出。"""
        if self._focus_mode:
            return
        self._focus_mode = True
        hide_proxy = getattr(self, "_hide_input_proxy", None)
        if callable(hide_proxy):
            try:
                hide_proxy()
            except Exception:
                pass
        self._focus_style = "flip"
        self._focus_collapse_rect = None
        self._focus_flip_shown = None
        self._focus_flip_anim = None
        self._focus_base_key = None
        self._focus_base_photo = None
        self._focus_clock_item = None
        self._focus_clock_photo = None
        self._focus_clock_rect = None
        self._focus_patch_items = []
        self._focus_patch_photos = []
        # 停掉主时钟的秒刷新与翻页帧，避免后台空转（专注大屏由 _focus_tick 独立驱动）
        for job_attr in ("_tick_job", "_flip_job"):
            job = getattr(self, job_attr, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, job_attr, None)
        try:
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            try:
                win.attributes("-topmost", True)
            except Exception:
                pass
            win.configure(bg="#16151C")
            win.geometry(f"{self.work_w}x{self.work_h}+{self.work[0]}+{self.work[1]}")
            canvas = tk.Canvas(win, bg="#16151C", highlightthickness=0, takefocus=1)
            canvas.pack(fill="both", expand=True)
            canvas.bind("<Button-1>", self._on_focus_click)
            # Esc 绑定在窗口与画布两处：只有画布拿到键盘焦点时画布绑定才生效，
            # 窗口绑定则兜底焦点在 Toplevel 本身的情况。
            win.bind("<Escape>", self._on_focus_escape)
            canvas.bind("<Escape>", self._on_focus_escape)
            self._focus_win = win
            self._focus_canvas = canvas
            try:
                win.lift()
                win.update()
            except Exception:
                pass
        except Exception:
            log.debug("创建专注大屏失败", exc_info=True)
            self._focus_mode = False
            return
        # 隐藏主时钟，避免透过专注屏下方看到它
        self._withdraw_clock()
        # 无边框全屏窗口不会自动获得键盘焦点：主动抢到前台，否则真实按 Esc 退不出专注大屏
        try:
            win.update_idletasks()
            bring_to_front(get_wrapper_hwnd(win))
            win.focus_force()
            canvas.focus_set()
        except Exception:
            log.debug("专注大屏聚焦失败", exc_info=True)
        self._render_focus()
        try:
            # 清掉进入前可能残留的“已按下”标记，避免刚进入就被历史 Esc 状态误退出
            user32.GetAsyncKeyState(0x1B)
        except Exception:
            pass
        self._schedule_focus_tick()
        self._schedule_focus_key()

    def _on_focus_escape(self, _e=None) -> None:
        self._exit_focus_mode()

    def _exit_focus_mode(self) -> None:
        """退出专注大屏，恢复主时钟。"""
        if not self._focus_mode:
            return
        self._focus_mode = False
        for job_attr in ("_focus_job", "_focus_key_job", "_focus_flip_job"):
            job = getattr(self, job_attr, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, job_attr, None)
        self._focus_flip_shown = None
        self._focus_flip_anim = None
        win = self._focus_win
        self._focus_win = None
        self._focus_canvas = None
        self._focus_photo = None
        self._focus_base_key = None
        self._focus_base_photo = None
        self._focus_clock_item = None
        self._focus_clock_photo = None
        self._focus_clock_rect = None
        self._focus_patch_items = []
        self._focus_patch_photos = []
        self._focus_collapse_rect = None
        self._focus_switch_rect = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        self._flip_shown = None
        self._flip_anim = None
        try:
            # 专注大屏期间主时钟与图标叠层都被隐藏：走统一的桌面层恢复流程，
            # 保证隐藏的叠层被清掉、几何/图标缓存重置、z 序重新贴回桌面层且不闪烁。
            self._restore_clock_layer()
        except Exception:
            log.debug("恢复主时钟失败", exc_info=True)

    def _schedule_focus_tick(self) -> None:
        if self._focus_job is not None or self._quitting:
            return
        # 对齐系统秒边界：避免每帧渲染延迟累积造成秒数字跳动一顿一顿
        now = datetime.now()
        frac = now.microsecond / 1_000_000.0
        delay = int(round((1.0 - frac) * 1000)) + 10
        self._focus_job = self.root.after(max(30, min(1080, delay)), self._focus_tick)

    def _focus_tick(self) -> None:
        self._focus_job = None
        if not self._focus_mode or self._quitting:
            return
        self._render_focus()
        self._schedule_focus_tick()

    def _schedule_focus_flip_frame(self) -> None:
        if self._quitting:
            return
        if self._focus_flip_job is not None:
            try:
                self.root.after_cancel(self._focus_flip_job)
            except Exception:
                pass
        self._focus_flip_job = self.root.after(16, self._focus_flip_next_frame)

    def _focus_flip_next_frame(self) -> None:
        self._focus_flip_job = None
        if self._quitting:
            return
        if self._focus_flip_anim is None:
            return
        try:
            self._render_focus()
        except Exception:
            log.debug("专注大屏翻页帧失败", exc_info=True)
            self._focus_flip_anim = None

    def _schedule_focus_key(self) -> None:
        if self._focus_key_job is not None or self._quitting or not self._focus_mode:
            return
        self._focus_key_job = self.root.after(30, self._poll_focus_key)

    def _poll_focus_key(self) -> None:
        """专注大屏期间轮询 Esc 物理按键：即使窗口没能抢到系统前台焦点也能退出。"""
        self._focus_key_job = None
        if not self._focus_mode or self._quitting:
            return
        try:
            # 0x8000 当前按下 / 0x0001 自上次查询后按下过：即使按键在两帧之间已抬起也能退出
            if int(user32.GetAsyncKeyState(0x1B)) & 0x8001:
                self._exit_focus_mode()
                return
        except Exception:
            pass
        self._schedule_focus_key()

    def _focus_config(self) -> dict:
        """专注大屏使用的配置：合并该风格记住的皮肤样式（与主时钟切换该主题时一致）。"""
        base = dict(self.config.data)
        sid = self._focus_style
        styles = base.get("theme_styles")
        raw = styles.get(sid) if isinstance(styles, dict) else None
        saved = clean_theme_style(sid, raw) if raw is not None else None
        if saved is not None:
            base.update(saved)
        elif base.get("theme") != sid:
            base.update(theme_style_defaults(sid))
        base["theme"] = sid
        base["show_timer_badges"] = False
        base["show_date"] = False  # 日期由专注大屏下方日历统一绘制，避免重复
        base["hide_todo_entry"] = True  # 专注大屏只做展示：不画待办入口、不登记避让槽位
        base["card"] = "off" if sid == "classic" else base.get("card", "on")
        return base

    def _draw_focus_collapse_button(self, base: Image.Image, w: int, h: int) -> None:
        """专注大屏右下角两枚无底裸图标（r28 参考图风格）。

        左 = ⇄（切换 翻页 / 圆盘），右 = 四角括号（收缩 / 退出专注）；颜色 #5C5967，
        贴右下角、低对比不抢眼。热区分别写入 _focus_switch_rect / _focus_collapse_rect。
        """
        ui = max(0.75, float(self.ui or 1.0))
        u = ui ** 0.5
        # 基准（2559×1597 参考图）：图标高 26、两图标空隙 35、右距 62、底距 63
        ih = max(13.0, h * 0.01628 * u)
        sw = max(1.4, ih * 0.115)
        gap = max(6, int(round(h * 0.0219 * u)))
        w1 = ih * 0.846    # ⇄ 宽
        w2 = ih * 0.923    # 四角括号 宽
        margin_r = max(10, int(round(w * 0.02423)))
        margin_b = max(10, int(round(h * 0.03945)))
        cy = h - margin_b - ih / 2.0
        x2r = w - margin_r
        x2l = x2r - w2
        x1r = x2l - gap
        x1l = x1r - w1
        pad = max(5, int(round(7 * ui)))
        self._focus_switch_rect = (max(0, int(round(x1l - pad))), max(0, int(round(cy - ih / 2.0 - pad))),
                                   min(w, int(round(x1r + pad))), min(h, int(round(cy + ih / 2.0 + pad))))
        self._focus_collapse_rect = (max(0, int(round(x2l - pad))), max(0, int(round(cy - ih / 2.0 - pad))),
                                     min(w, int(round(x2r + pad))), min(h, int(round(cy + ih / 2.0 + pad))))
        col = "#5C5967"
        m1 = _focus_icon_mask("switch", w1, ih, sw)
        m2 = _focus_icon_mask("collapse", w2, ih, sw)
        # 蒙版图比图标多出 2×sw+4 的留白，按中心贴到图标中心
        c1x = (x1l + x1r) / 2.0
        c2x = (x2l + x2r) / 2.0
        base.alpha_composite(mask_layer(m1, col, 0.95), (int(round(c1x - m1.width / 2.0)),
                                                         int(round(cy - m1.height / 2.0))))
        base.alpha_composite(mask_layer(m2, col, 0.95), (int(round(c2x - m2.width / 2.0)),
                                                         int(round(cy - m2.height / 2.0))))

    def _draw_focus_date(self, base: Image.Image, text: str, w: int, h: int, cy: int) -> None:
        """专注大屏日历：细体低饱和灰紫 (#5E5B6A)，日期与星期/农历之间留宽间隔。

        文本仍由 format_date 按用户日期配置生成（日期格式 / 自定义模板 / 星期 / 农历全部保留）；
        这里只做排版：ASCII 数字用细窄体 (dinl)、中文用细体 (cnl)，同一段内按字符紧排，
        空格分段（如「日期」与「星期 / 农历」）之间用宽间隔，整行按真实墨迹居中。
        """
        tokens = [t for t in str(text or "").split() if t]
        if not tokens:
            return
        size_d = max(11, int(round(h * 0.0196)))
        size_c = max(11, int(round(h * 0.0172)))
        gap = round(h * 0.0285)
        fd, fc = font("dinl", size_d), font("cnl", size_c)
        tr_d, tr_c = size_d * 0.055, size_c * 0.02

        def _runs(tk):
            out = []
            for ch in tk:
                asc = ord(ch) < 128
                if out and out[-1][2] == asc:
                    out[-1][0].append(ch)
                else:
                    out.append([[ch], fd if asc else fc, asc])
            return [(("".join(chs)), f, asc) for chs, f, asc in out]

        def _run_w(txt_, f_, asc_, last_):
            tr_ = tr_d if asc_ else tr_c
            w_ = tracked_width(f_, txt_, tr_)
            if last_:
                try:
                    _l, _, r_, _ = f_.getbbox(txt_[-1])
                    w_ = w_ - f_.getlength(txt_[-1]) + float(r_)
                except Exception:
                    pass
            return w_

        # 逐 token 逐段测宽（段间无额外间隔；不同类别交界处留极小呼吸位）
        laid = []
        for tk in tokens:
            runs = _runs(tk)
            items = []
            for ri, (txt_, f_, asc_) in enumerate(runs):
                items.append((txt_, f_, asc_, _run_w(txt_, f_, asc_, ri == len(runs) - 1)))
            laid.append(items)
        total = sum(sum(it[3] for it in items) for items in laid) + gap * (len(laid) - 1)
        x = (w - total) / 2.0
        # 首字符左侧墨迹偏移补偿，保证整行墨迹居中
        try:
            first_f = laid[0][0][1]
            x -= float(first_f.getbbox(laid[0][0][0][0])[0])
        except Exception:
            pass
        for ti, items in enumerate(laid):
            tx = x
            for txt_, f_, asc_, w_ in items:
                tr_ = tr_d if asc_ else tr_c
                draw_tracked(base, txt_, f_, tx, cy, color="#5E5B6A", alpha=1.0,
                             tracking=(tr_ if len(txt_) > 1 else 0.0), halign="left", valign="middle")
                tx += w_
            x += sum(it[3] for it in items) + gap

    def _render_focus(self) -> None:
        if not self._focus_mode:
            return
        canvas = self._focus_canvas
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
        except Exception:
            return
        w, h = self.work_w, self.work_h
        if w <= 0 or h <= 0:
            return
        now = datetime.now()
        c = self._focus_config()
        # 翻页主题的动效：数字变化时逐帧翻页，0.30s 动画（保留原有功能）
        flip_arg = None
        if self._focus_style == "flip":
            pairs = self._flip_pairs(now)
            anim = self._focus_flip_anim
            if anim is not None and anim.get("cur") == pairs:
                t = (time.monotonic() - anim["t0"]) / anim["dur"]
                if t >= 1.0:
                    self._focus_flip_anim = None
                    self._focus_flip_shown = pairs
                else:
                    flip_arg = (anim["prev"], max(0.0, min(0.999, t)))
                    self._schedule_focus_flip_frame()
            else:
                if anim is not None:
                    self._focus_flip_anim = None
                if self._focus_flip_shown is not None and tuple(self._focus_flip_shown) != tuple(pairs):
                    self._focus_flip_anim = {"prev": tuple(self._focus_flip_shown), "cur": list(pairs),
                                             "now": now, "t0": time.monotonic(), "dur": 0.30}
                    flip_arg = (self._focus_flip_anim["prev"], 0.0)
                    self._schedule_focus_flip_frame()
                else:
                    self._focus_flip_shown = pairs
        else:
            self._focus_flip_anim = None
            self._focus_flip_shown = None
        try:
            res = render_focus_clock(self._focus_style, c, now, w, h, flip_anim=flip_arg,
                                     flip_patches_only=bool(flip_arg is not None and self._focus_style == "flip"))
        except Exception:
            log.debug("专注大屏时钟渲染失败", exc_info=True)
            res = None
        flip_patches = list(getattr(res, "flip_patches", None) or ()) if res is not None else []
        # 两种样式共用同一垂直中心（屏高 46%）与同一日期中心（屏高 70.6%）：
        # flip 与 classic 的外接高度一致，切换时日期与时钟位置都不跳动
        cy_clock = int(round(h * 0.4602))
        cal_y = int(round(h * 0.7060))
        if res is not None:
            cx = (w - res.width) // 2
            top = cy_clock - res.height // 2
            clock_bottom = top + res.height
        else:
            cx, top, clock_bottom = 0, 0, 0
        # 日历常驻（内容来自用户日期配置，风格按参考图：细体灰紫）
        cal = format_date(now.date(), c.get("date_format", "cn"), bool(c.get("show_lunar")),
                          bool(c.get("show_weekday", True)), c.get("date_template") or "")
        base_key = (w, h, cal)
        if base_key != self._focus_base_key or self._focus_base_photo is None:
            bgc = (22, 21, 28, 255)  # #16151C
            base = Image.new("RGBA", (w, h), bgc)
            self._draw_focus_date(base, cal, w, h, cal_y)
            # 右下角两枚裸图标：⇄ 切换 + 四角括号 退出
            self._draw_focus_collapse_button(base, w, h)
            try:
                # 底图存 RGB（绘制仍用 RGBA 再转换）：每帧只需在 RGB 底图上裁剪/贴回时钟区域，
                # 少一次 RGBA→RGB 转换，且底图 PhotoImage 只建一次。
                base_rgb = base.convert("RGB")
                self._focus_base_img = base_rgb
                self._focus_base_photo = ImageTk.PhotoImage(base_rgb)
                canvas.delete("all")
                canvas.create_image(0, 0, image=self._focus_base_photo, anchor="nw")
                self._focus_clock_item = None
                self._focus_clock_photo = None
                self._focus_patch_items = []
                self._focus_patch_photos = []
                self._focus_clock_rect = None
                self._focus_base_key = base_key
            except Exception:
                log.debug("专注大屏底图显示失败", exc_info=True)
                return
        # 翻页动画帧：只刷新正在翻动的那张牌的小块（底图已缓存，整块时钟位图不动）
        if res is not None and flip_patches:
            try:
                self._show_focus_patches(canvas, cx, top, flip_patches)
                try:
                    canvas.update_idletasks()
                except Exception:
                    pass
            except Exception:
                log.debug("专注大屏翻页块显示失败", exc_info=True)
            return
        # 只重画时钟区域并原位更新（整屏底图复用）
        if res is not None:
            try:
                self._hide_focus_patches(canvas)
                cw, ch = int(res.width), int(res.height)
                # 牌尺寸 / 位置变化时（如切换样式、改秒显示、缩放变化）局部更新块尺寸不再匹配，直接重建
                if self._focus_clock_rect is not None and self._focus_clock_rect != (cx, top, cx + cw, top + ch):
                    self._reset_focus_patches()
                region = self._focus_base_img.crop((cx, top, cx + cw, top + ch))
                region.paste(res.img, (0, 0), res.img)
                photo = self._focus_clock_photo
                if (photo is None or self._focus_clock_item is None
                        or photo.width() != cw or photo.height() != ch):
                    photo = ImageTk.PhotoImage(region)
                    if self._focus_clock_item is None:
                        self._focus_clock_item = canvas.create_image(cx, top, image=photo, anchor="nw")
                    else:
                        canvas.coords(self._focus_clock_item, cx, top)
                        canvas.itemconfig(self._focus_clock_item, image=photo)
                    self._focus_clock_photo = photo
                else:
                    photo.paste(region)
                    if self._focus_clock_rect != (cx, top, cx + cw, top + ch):
                        canvas.coords(self._focus_clock_item, cx, top)
                self._focus_clock_rect = (cx, top, cx + cw, top + ch)
                try:
                    canvas.update_idletasks()
                except Exception:
                    pass
            except Exception:
                log.debug("专注大屏时钟显示失败", exc_info=True)

    def _hide_focus_patches(self, canvas=None) -> None:
        """隐藏专注大屏的翻页局部更新块（保留画布项与 PhotoImage 以便复用）。"""
        items = getattr(self, "_focus_patch_items", None) or []
        cv = canvas or self._focus_canvas
        for it in items:
            try:
                cv.itemconfig(it, state="hidden")
            except Exception:
                pass

    def _reset_focus_patches(self) -> None:
        """销毁专注大屏翻页局部更新块（退出专注 / 尺寸变化时调用）。"""
        cv = self._focus_canvas
        for it in (getattr(self, "_focus_patch_items", None) or []):
            try:
                if cv is not None:
                    cv.delete(it)
            except Exception:
                pass
        self._focus_patch_items = []
        self._focus_patch_photos = []

    def _show_focus_patches(self, canvas, cx: int, top: int, patches) -> None:
        """翻页动画帧：只把正在翻动的那张牌的小块贴到专注大屏上。

        底图与整块时钟位图保持不变（显示上一帧的完整画面），小块覆盖翻动牌整块区域
        （含投影、中缝与两周留白），因此看不到旧数字残影。PhotoImage 与画布项按牌位复用，
        每帧只做一次小块 RGB 覆盖与 `photo.paste`，不再整块刷新 1700×750 的时钟位图。
        """
        base_img = self._focus_base_img
        if base_img is None:
            return
        items = getattr(self, "_focus_patch_items", None)
        if items is None:
            items = self._focus_patch_items = []
        phs = getattr(self, "_focus_patch_photos", None)
        if phs is None:
            phs = self._focus_patch_photos = []
        # 块数变少（如多张牌同时翻动后只剩一张）：多出的项隐藏
        for k in range(len(patches), len(items)):
            try:
                canvas.itemconfig(items[k], state="hidden")
            except Exception:
                pass
        for k, (px0, py0, px1, py1, patch) in enumerate(patches):
            gx0, gy0 = cx + px0, top + py0
            pw, ph = int(px1 - px0), int(py1 - py0)
            block = base_img.crop((gx0, gy0, gx0 + pw, gy0 + ph))
            block.paste(patch, (0, 0), patch)
            if k < len(items):
                im = phs[k]
                if im.width() != pw or im.height() != ph:
                    im = ImageTk.PhotoImage(block)
                    phs[k] = im
                    canvas.itemconfig(items[k], image=im)
                else:
                    im.paste(block)
                canvas.coords(items[k], gx0, gy0)
                canvas.itemconfig(items[k], state="normal")
                canvas.tag_raise(items[k])
            else:
                im = ImageTk.PhotoImage(block)
                it = canvas.create_image(gx0, gy0, image=im, anchor="nw")
                phs.append(im)
                items.append(it)

    def _on_focus_click(self, e) -> None:
        r = self._focus_collapse_rect
        if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
            self._exit_focus_mode()
            return
        # 点击时钟区域或右下角 ⇄ 图标切换 翻页 / 圆盘；其余位置不响应（避免误触）
        sr = getattr(self, "_focus_switch_rect", None)
        on_switch = bool(sr and sr[0] <= e.x <= sr[2] and sr[1] <= e.y <= sr[3])
        cr = self._focus_clock_rect
        on_clock = bool(cr and cr[0] <= e.x <= cr[2] and cr[1] <= e.y <= cr[3])
        if not (on_switch or on_clock or cr is None):
            return
        self._focus_style = "classic" if self._focus_style == "flip" else "flip"
        self._focus_flip_shown = None
        self._focus_flip_anim = None
        self._focus_base_key = None
        self._focus_clock_item = None
        self._focus_clock_photo = None
        self._render_focus()

    def _cancel_pending_click(self) -> bool:
        """撤销尚未触发的延迟单击；返回 True 表示确实取消了一次挂起的单击。

        Tk 在双击时派发的是 <Double-Button-1>，第二次按下不再走 <Button-1>，
        因此必须在双击回调里显式撤销第一次松开排队的单击，
        否则双击倒计时胶囊会“既显示倒计时、又弹出定时编辑面板”。
        """
        job = getattr(self, "_click_job", None)
        if job is None:
            return False
        try:
            self.root.after_cancel(job)
        except Exception:
            pass
        self._click_job = None
        self._pending_action = None
        self._suppress_click = True
        return True

    def _fire_pending_click_now(self) -> bool:
        """立刻执行还挂着的延迟单击。

        连点两个不同位置时（不是双击），第一次点击不应被第二次吞掉：
        这里把挂起的单击马上执行掉，两次点击互不影响。
        """
        job = getattr(self, "_click_job", None)
        action = getattr(self, "_pending_action", None)
        if job is None or action is None:
            return False
        try:
            self.root.after_cancel(job)
        except Exception:
            pass
        self._click_job = None
        self._pending_action = None
        self._fire_single_click(action)
        return True

    def _press_far_from_last(self, e) -> bool:
        """本次按下是否明显远离上一次按下（是则说明不是双击，而是连点了两个地方）。"""
        last = getattr(self, "_last_press_xy", None)
        cur = (getattr(e, "x_root", None), getattr(e, "y_root", None))
        if not last or cur[0] is None or cur[1] is None:
            return False
        limit = _double_click_distance()
        return abs(int(cur[0]) - int(last[0])) > limit or abs(int(cur[1]) - int(last[1])) > limit

    def _press_within_double(self, e) -> bool:
        """本次按下是否落在上一次按下的双击时间与距离范围内。"""
        last = getattr(self, "_last_press_xy", None)
        t0 = getattr(self, "_last_press_t", None)
        cur = (getattr(e, "x_root", None), getattr(e, "y_root", None))
        if not last or t0 is None or cur[0] is None or cur[1] is None:
            return False
        if time.monotonic() - float(t0) > _double_click_delay_ms() / 1000.0:
            return False
        limit = _double_click_distance()
        return (abs(int(cur[0]) - int(last[0])) <= limit and abs(int(cur[1]) - int(last[1])) <= limit)

    def _remember_press(self, e) -> None:
        """记录本次按下的屏幕坐标与时刻，供下一次按下判断是不是双击。"""
        cur = (getattr(e, "x_root", None), getattr(e, "y_root", None))
        if cur[0] is not None and cur[1] is not None:
            self._last_press_xy = (int(cur[0]), int(cur[1]))
            self._last_press_t = time.monotonic()

    def _on_clock_press(self, e) -> None:
        """按下：记录潜在拖动 / 点击；真正区分“点击”与“拖动”推迟到移动超过阈值。

        旧逻辑在按下的瞬间就打开日历 / 定时器，而时间热区几乎覆盖整块时钟，
        导致解锁后几乎找不到可以按住拖动的区域（托盘「解锁以便拖动」看起来没生效）。
        """
        # 第二次按下 = 双击：撤销上一次 release 排队的延迟单击并抑制随后的松开，
        # 避免“双击时单击也生效”（待办入口 / 日期的单击已即时生效，这里只防重复触发）。
        far = DeskClockApp._press_far_from_last(self, e)
        dbl = DeskClockApp._press_within_double(self, e)
        if far and not dbl:
            # 不是双击（点在别处）：把上一次挂起的延迟单击立刻执行掉，两次点击互不吞掉
            DeskClockApp._fire_pending_click_now(self)
            self._suppress_click = False
        elif dbl:
            DeskClockApp._cancel_pending_click(self)
            self._suppress_click = True
        elif not DeskClockApp._cancel_pending_click(self):
            # 新的一轮按下（同点但已超出双击时间窗口）：取消不应再有挂起单击，并清掉旧抑制标记
            self._suppress_click = False
        DeskClockApp._remember_press(self, e)
        c = self.config.data
        if c.get("fixed_mode", False):
            self._press = None
            self._drag = None
            return
        inside, zone = self._clock_hit(e.x, e.y)
        can_drag = (not c.get("click_through")) and (not c.get("locked")) and (not c.get("fixed_mode"))
        self._press = {
            "x_root": int(e.x_root), "y_root": int(e.y_root),
            "x": int(e.x), "y": int(e.y),
            "hotspot": inside, "zone": zone, "can_drag": can_drag, "moved": False,
            "t": time.monotonic(),
        }
        if can_drag:
            _set_clock_cursor(self, "fleur")

    def _on_clock_drag(self, e) -> None:
        if self.config.data.get("fixed_mode", False):
            return
        p = self._press
        if p is None or not p.get("can_drag"):
            return
        if not p["moved"]:
            threshold = max(4, int(round(5 * self.ui)))
            if abs(e.x_root - p["x_root"]) < threshold and abs(e.y_root - p["y_root"]) < threshold:
                return
            p["moved"] = True
            self._drag = (p["x_root"] - self.root.winfo_x(), p["y_root"] - self.root.winfo_y())
            # 拖动一开始立即撤掉桌面图标合成叠层与旧位置点击通道，避免时钟移动后
            # 原位置的叠层仍盖在图标/拖动影像上；松手时再按新位置重建。
            self._invalidate_icon_caches()
            self._sync_icon_holes()
            self._refresh_overlay()
            _set_clock_cursor(self, "fleur")
        if not self._drag:
            return
        dx, dy = self._drag
        w = self.result.width if self.result else 1
        h = self.result.height if self.result else 1
        nx, ny = self._clamp_clock_pos(e.x_root - dx, e.y_root - dy, w, h)
        if self._drag_pos == (nx, ny):
            return
        self._drag_pos = (nx, ny)
        self._geom = (w, h, int(nx), int(ny))
        self.root.geometry(f"{w}x{h}+{nx}+{ny}")
        sync_proxy = getattr(self, "_sync_input_proxy", None)
        if callable(sync_proxy):
            try:
                sync_proxy()
            except Exception:
                pass

    def _on_clock_release(self, _e) -> None:
        if self.config.data.get("fixed_mode", False):
            self._press = None
            self._drag = None
            self._drag_pos = None
            return
        p = self._press
        self._press = None
        if self._drag:
            self._drag = None
            if self._drag_pos:
                self._save_position(list(self._drag_pos))
                self._drag_pos = None
                self.save_config()
            # 拖动结束后若处于桌面层模式，立刻确认层级并按新位置重建图标叠层。
            if not self.config.data.get("topmost"):
                self._apply_layer()
            self._invalidate_icon_caches()
            # 拖动开始时 _overlay_src 已清空；立即重绘当前位置的一帧，恢复合成源，
            # 再由渲染末尾同步点击通道与叠层，不等下一秒定时刷新。
            self._render_clock()
            _set_clock_cursor(self, "hand2" if (getattr(self, "hover", False)
                                                or getattr(self, "zone_hover", None)) else "")
            return
        # 抑制标记在这一轮松开时消费掉：双击的松开不再执行任何单击动作
        suppressed = bool(getattr(self, "_suppress_click", False))
        self._suppress_click = False
        if suppressed:
            _set_clock_cursor(self, "")
            return
        if p is None:
            return
        # 待办入口 / 日期沿用旧版操作逻辑：松手立即生效（无延迟）。
        # 双击时第二次按下的松开已被 _suppress_click 抑制，不会重复开关 / 重复打开。
        if p.get("hotspot"):
            self.toggle_tasks_panel()
        elif p.get("zone") == "date":
            self.open_calendar()
        else:
            action = None
            if p.get("zone") and str(p["zone"]).startswith("timer"):
                tid = str(p["zone"]).split(":", 1)[1] if ":" in str(p["zone"]) else ""
                action = ("timer", tid)
            elif p.get("zone") == "time":
                action = ("time", None)
            if action is not None:
                # 这些区域的单击与双击动作不同（双击胶囊=倒计时显示 / 双击时钟=专注大屏）：
                # 延迟一个双击窗口确认，若其间出现第二次按下则由 _on_clock_double 撤销。
                # 等待从按下时刻算起（系统同样按两次“按下”的间隔判双击）：按住再松手时
                # 不会再白白多等一个窗口，单击尽快生效。
                t_press = p.get("t")
                if t_press is not None:
                    elapsed_ms = (time.monotonic() - float(t_press)) * 1000.0
                    delay = max(0, int(round(_double_click_delay_ms() - elapsed_ms)))
                else:
                    delay = _double_click_delay_ms()
                self._pending_action = action
                self._click_job = self.root.after(delay, lambda: self._fire_single_click(action))
        _set_clock_cursor(self, "")

    def _fire_single_click(self, action: tuple) -> None:
        """延迟确认的单击：双击已在第二次按下时取消，此时才真正执行。"""
        self._click_job = None
        self._pending_action = None
        if getattr(self, "_quitting", False) or self.config.data.get("fixed_mode", False):
            return
        kind, arg = action
        if kind == "hotspot":
            self.toggle_tasks_panel()
        elif kind == "date":
            self.open_calendar()
        elif kind == "timer":
            if arg:
                self.open_timers_edit(arg)
            else:
                self.open_timers()
        elif kind == "time":
            self.open_timers()

    def _on_clock_menu(self, e) -> None:
        if self.config.data.get("fixed_mode") or self.config.data.get("click_through"):
            return
        c = self.config.data
        pal = palette_for(c["theme"], c.get("accent_color"))
        menu = tk.Menu(
            self.root, tearoff=0, bg=pal["surface"], fg=pal["text"], activebackground=pal["accent"],
            activeforeground=pal["on_accent"], disabledforeground=pal["faint"], bd=0, relief="flat",
            activeborderwidth=0, font=("Microsoft YaHei UI", 10),
        )
        menu.add_command(label=f"待办清单    {self.hotkey_label(1)}", command=self.toggle_tasks_panel)
        menu.add_command(label=f"外观设置    {self.hotkey_label(2)}", command=self.open_settings)
        menu.add_command(label="日历", command=self.open_calendar)
        menu.add_command(label="定时与闹钟", command=self.open_timers)
        sub = tk.Menu(
            menu, tearoff=0, bg=pal["surface"], fg=pal["text"], activebackground=pal["accent"],
            activeforeground=pal["on_accent"], bd=0, relief="flat", activeborderwidth=0,
            font=("Microsoft YaHei UI", 10),
        )
        for tid in THEME_ORDER:
            nm = THEME_META[tid]["name"]
            mark = "● " if tid == c["theme"] else "　 "
            sub.add_command(label=mark + nm, command=lambda t=tid: self.apply_theme(t))
        menu.add_cascade(label="快速切换主题", menu=sub)
        menu.add_separator()
        v_top = tk.BooleanVar(master=self.root, value=bool(c["topmost"]))
        v_lock = tk.BooleanVar(master=self.root, value=bool(c["locked"]))
        v_ct = tk.BooleanVar(master=self.root, value=bool(c["click_through"]))
        v_fixed = tk.BooleanVar(master=self.root, value=bool(c.get("fixed_mode", False)))
        menu.add_checkbutton(label="置顶显示", variable=v_top, command=lambda: self.set_config("topmost", bool(v_top.get())))
        menu.add_checkbutton(label="锁定位置", variable=v_lock, command=lambda: self.set_config("locked", bool(v_lock.get())))
        menu.add_checkbutton(label="鼠标智能穿透", variable=v_ct, command=lambda: self.set_config("click_through", bool(v_ct.get())))
        menu.add_checkbutton(label="完全固定（不响应鼠标）", variable=v_fixed,
                             command=lambda: self.set_config("fixed_mode", bool(v_fixed.get())))
        menu.add_command(label="回到右下角", command=lambda: self.set_clock_position_preset("br"))
        menu.add_command(label="重置位置", command=self.reset_position)
        menu.add_separator()
        menu.add_command(label="退出桌面时钟", command=self.quit_app)
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()

    # ------------------------------------------------------------------ 配置变更
    def _ensure_task_panel(self) -> TaskPanel:
        if self.task_panel is None or not self.task_panel.winfo_exists():
            self.task_panel = TaskPanel(self)
        return self.task_panel

    def _ensure_settings_panel(self) -> SettingsPanel:
        if self.settings_panel is None or not self.settings_panel.winfo_exists():
            self.settings_panel = SettingsPanel(self)
        return self.settings_panel

    def _ensure_timer_panel(self) -> TimerPanel:
        if self.timer_panel is None or not self.timer_panel.winfo_exists():
            self.timer_panel = TimerPanel(self)
        return self.timer_panel

    def _ensure_calendar_panel(self) -> CalendarPanel:
        if self.calendar_panel is None or not self.calendar_panel.winfo_exists():
            self.calendar_panel = CalendarPanel(self)
        return self.calendar_panel

    def _refresh_aux_panels(self) -> None:
        """换肤 / 改强调色后刷新所有已打开的面板，使 UI 配色与时钟皮肤全局一致。"""
        for attr in ("task_panel", "settings_panel", "timer_panel", "reminder_panel", "calendar_panel",
                     "quick_todo_panel", "task_alarm_panel"):
            p = getattr(self, attr, None)
            if p is None:
                continue
            try:
                if not p.winfo_exists():
                    continue
                if p.winfo_ismapped():
                    p.refresh_theme()
            except Exception:
                log.debug("刷新面板主题失败 %s", attr, exc_info=True)

    def apply_theme(self, theme_id: str) -> None:
        if theme_id not in THEME_META:
            return
        c = self.config.data
        if c.get("auto_theme") and theme_id != theme_for_time(datetime.now(), c):
            # 手动选择了非当前时段的主题：视为接管外观，关闭自动切换，避免下一秒被切回去
            c["auto_theme"] = False
        # 用户已经用滑杆/拖拽设定过位置时，换肤只换外观，不能把位置重置为
        # 新主题的推荐锚点；否则“锁定位置”会在换肤后失效。
        pos = c.get("position")
        has_custom_pos = isinstance(pos, list) and len(pos) == 2
        self.config.apply_theme(theme_id, reset_position=not has_custom_pos)
        self.save_config()
        self._render_clock()
        self._apply_layer()
        self._reschedule_tick()
        self._refresh_aux_panels()
        self._sync_tray(force_state=True)

    def set_config(self, key: str, value, live: bool = False) -> None:
        if key not in self.config.data:
            return
        c = self.config.data
        # 「锁定位置」与「解锁以便拖动」统一到同一套状态机：
        # 取消锁定 = 进入可拖动状态（若同时穿透 / 贴桌面层，临时解除并置前）；
        # 重新锁定 = 结束临时解锁会话并还原解锁前的穿透 / 层级。
        if key == "locked":
            if bool(value):
                if self._drag_session is not None:
                    self.relock_clock(force_locked=True)
                else:
                    c["locked"] = True
                    self.save_config()
                    self._render_clock()
                    self._reschedule_tick()
                    self._sync_tray(force_state=True)
            else:
                self.unlock_for_drag()
            return
        if key == "topmost" and self._drag_session is not None:
            # 解锁拖动期间用户手动切换置顶：同步进会话快照，重锁时不再覆盖用户选择
            self._drag_session["topmost"] = bool(value)
        if key == "fixed_mode" and value and self._drag_session is not None:
            # 完全固定的优先级最高：结束临时拖动会话，恢复原层级与锁定，再启用整窗穿透。
            sess = self._drag_session
            self._drag_session = None
            c["topmost"] = bool(sess.get("topmost", False))
            c["locked"] = bool(sess.get("locked", False))
            self._set_topmost_flag(c["topmost"])
            self._apply_layer()
        if key == "click_through" and value and self._drag_session is not None:
            # 解锁期间手动开启穿透：视为结束临时解锁，还原快照里的层级与锁定，保留本次穿透设置
            sess = self._drag_session
            self._drag_session = None
            c["topmost"] = bool(sess.get("topmost", False))
            c["locked"] = bool(sess.get("locked", False))
            c["fixed_mode"] = bool(sess.get("fixed_mode", False))
            self._set_topmost_flag(c["topmost"])
            self._apply_layer()
        c[key] = value
        if key == "topmost":
            self._set_topmost_flag(bool(value))
            self._apply_layer()
        elif key == "click_through":
            if value:
                pass
            else:
                self.hover = False
                self.zone_hover = None
                # 关闭穿透后不再允许外部拖拽穿过时钟：清掉残留的拖拽态，恢复普通窗口
                self._ext_drag_btn = False
                self._ext_drag_state = None
                self._ext_drag = False
                # 关闭时若正把桌面图标拖过时钟：收起「当壁纸」状态与临时洞，让时钟恢复普通窗口
                icon_drag = getattr(self, "_icon_drag", None)
                if icon_drag and icon_drag.get("active"):
                    self._icon_drag = None
                    self._icon_drag_btn = False
                    if getattr(self, "_icon_drag_hole", None) is not None:
                        self._icon_drag_hole = None
                        self._sync_icon_holes()
                        self._refresh_overlay()
            self._update_clock_mouse_style()
            if not value:
                self._render_clock()
            self.config.save()
        elif key == "fixed_mode":
            if value:
                self._press = None
                self._drag = None
                self._drag_pos = None
                self.hover = False
                self.zone_hover = None
                _set_clock_cursor(self, "")
            self._update_clock_mouse_style()
            self._sync_icon_holes()
            self._refresh_overlay()
        elif key == "fullscreen_pause":
            if not value and self._fullscreen_paused:
                self._set_fullscreen_paused(False)
        if key in ("auto_theme", "day_theme", "night_theme", "day_start", "night_start"):
            self._apply_scheduled_theme(datetime.now())
        if not live:
            self._record_history()
            self.config.save()
        else:
            self.schedule_save()
        # 顶栏穿透切换后，如果当前悬停态不再成立，轮询会自行修正
        if key in ("click_through", "fixed_mode"):
            self._update_clock_mouse_style()
        if live:
            self._request_clock_refresh(22)
        else:
            self._render_clock()
            self._reschedule_tick()
            self._refresh_aux_panels()
        self._sync_tray(force_state=True)

    def schedule_save(self) -> None:
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except Exception:
                pass
        self._save_job = self.root.after(380, self._flush_save)

    def _flush_save(self) -> None:
        self._save_job = None
        self._record_history()
        self.config.save()

    def save_config(self) -> None:
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except Exception:
                pass
            self._save_job = None
        self._record_history()
        self.config.save()

    def reset_position(self) -> None:
        self._save_position(None)
        self.config.data["position_preset"] = "auto"
        self.save_config()
        if self._fullscreen_paused:
            return
        try:
            self.root.deiconify()
        except Exception:
            pass
        self._apply_layer()
        self._render_clock()
        self._reschedule_tick()

    def set_clock_position_fraction(self, axis: str, frac: float) -> None:
        """按工作区百分比设置时钟位置；axis 为 x / y。"""
        if self._fullscreen_paused:
            return
        res = self.result
        w = res.width if res else (self.root.winfo_width() or 800)
        h = res.height if res else (self.root.winfo_height() or 400)
        wl, wt, wr, wb = self.work
        pos = self.config.data.get("position")
        preset = self.config.data.get("position_preset")
        if preset and preset in (getattr(self, "POSITION_PRESETS", None) or DeskClockApp.POSITION_PRESETS):
            px, py = self._preset_clock_pos(preset, w, h)
        elif isinstance(pos, list) and len(pos) == 2:
            px, py = int(pos[0]), int(pos[1])
        else:
            px, py = self._default_clock_pos(res) if res else (wl, wt)
        frac = max(0.0, min(1.0, float(frac)))
        if axis == "x":
            px = wl + int(round((wr - wl - w) * frac))
        else:
            py = wt + int(round((wb - wt - h) * frac))
        px, py = self._clamp_clock_pos(px, py, w, h)
        self._save_position([px, py])
        self.save_config()
        self._render_clock()
        self._reschedule_tick()

    def set_clock_position_preset(self, name: str) -> None:
        """选中快捷位置预设（自动 / 右下 / 左下 / 居中 / 顶部），按当前尺寸与工作区立即对齐。"""
        if name not in ("auto",) and name not in self._position_presets():
            return
        if self._fullscreen_paused:
            return
        c = self.config.data
        c["position_preset"] = name
        if name == "auto":
            self._save_position(None, keep_preset=True)
            c["position_preset"] = "auto"
        else:
            res = self.result
            w = res.width if res else (self.root.winfo_width() or 800)
            h = res.height if res else (self.root.winfo_height() or 400)
            x, y = self._preset_clock_pos(name, w, h)
            self._save_position([x, y], keep_preset=True)
            c["position_preset"] = name
        self.save_config()
        self._render_clock()
        self._reschedule_tick()

    def unlock_for_drag(self) -> None:
        """临时关闭穿透与锁定并把时钟提到最前，让用户真的能抓住它；位置不会重置。

        只在第一次进入时记录解锁前的持久配置（topmost / click_through / locked），
        重复触发不会覆盖快照；重锁或退出时原样还原，避免把临时状态写死成用户配置。
        """
        c = self.config.data
        already = self._drag_session is not None
        if not already:
            self._drag_session = {
                "topmost": bool(c.get("topmost")),
                "click_through": bool(c.get("click_through")),
                "fixed_mode": bool(c.get("fixed_mode", False)),
                "locked": bool(c.get("locked")),
            }
        self._press = None
        self._drag = None
        c["click_through"] = False
        c["fixed_mode"] = False
        c["locked"] = False
        c["topmost"] = True  # 桌面层在普通窗口之下，不提上来根本点不到
        self.hover = False
        self.zone_hover = None
        self._set_topmost_flag(True)
        self.save_config()
        self._apply_layer()
        self._update_clock_mouse_style()
        self._render_clock()
        self._reschedule_tick()
        self._sync_tray(force_state=True)
        if not already:
            self.tray.notify("桌面时钟 · 已解锁", "时钟已浮到最前，按住任意位置即可拖动；调好后点托盘「恢复穿透并锁定」")

    def relock_clock(self, force_locked: bool = False) -> None:
        """结束临时解锁：优先还原解锁前的穿透 / 锁定 / 层级；没有会话时按默认恢复穿透并锁定。"""
        c = self.config.data
        sess = self._drag_session
        if sess is not None:
            c["click_through"] = bool(sess.get("click_through", True))
            c["fixed_mode"] = bool(sess.get("fixed_mode", False))
            c["locked"] = bool(sess.get("locked", True))
            c["topmost"] = bool(sess.get("topmost", False))
            self._drag_session = None
        else:
            c["click_through"] = True
            c["locked"] = True
        if force_locked:
            c["locked"] = True
        self._press = None
        self._drag = None
        self.hover = False
        self.zone_hover = None
        self._set_topmost_flag(bool(c["topmost"]))
        self.save_config()
        self._apply_layer()
        self._update_clock_mouse_style()
        self._render_clock()
        self._reschedule_tick()
        self._sync_tray(force_state=True)

    def _withdraw_clock(self) -> None:
        """主动隐藏：临时放行隐藏消息，避免被 Win+D 拦截钩子挡住。

        同时隐藏独立顶层的图标叠层与输入代理：它们不随主窗 withdraw 隐藏，
        否则会在桌面残留旧画面（退出专注大屏 / 全屏暂停后尤其明显）。
        """
        hide_proxy = getattr(self, "_hide_input_proxy", None)
        if callable(hide_proxy):
            try:
                hide_proxy()
            except Exception:
                pass
        hide_overlay = getattr(self, "_hide_overlay", None)
        if callable(hide_overlay):
            try:
                hide_overlay()
            except Exception:
                pass
        self._pin_hide_gen = getattr(self, "_pin_hide_gen", 0) + 1
        gen = self._pin_hide_gen
        set_pin_allow_hide(True)
        try:
            self.root.withdraw()
        finally:
            def _release():
                if getattr(self, "_pin_hide_gen", 0) == gen:
                    set_pin_allow_hide(False)
            try:
                self.root.after(80, _release)
            except Exception:
                set_pin_allow_hide(False)

    def _toggle_clock_visible(self) -> None:
        if self._fullscreen_paused:
            return
        if self.root.winfo_ismapped():
            self._hidden_by_user = True
            self._withdraw_clock()
        else:
            self._hidden_by_user = False
            try:
                self._restore_clock_layer()
            except Exception:
                pass
        self._sync_tray(force_state=True)

    def set_color(self, kind: str, hex_color: Optional[str]) -> None:
        key = {"text": "text_color", "accent": "accent_color", "date": "date_color"}.get(kind)
        if not key:
            return
        self.config.data[key] = hex_color.upper() if hex_color else None
        self.config.save()
        self._render_clock()
        self._refresh_aux_panels()

    def pick_color(self, kind: str, panel) -> None:
        c = self.config.data
        theme = c["theme"]
        from panels import DEFAULT_TEXT
        if kind == "accent":
            current = c["accent_color"] or THEME_META[theme]["accent"]
            title = "选择强调色"
        elif kind == "date":
            current = c["date_color"] or c["text_color"] or DEFAULT_TEXT.get(theme, "#FFFFFF")
            title = "选择日期颜色"
        else:
            current = c["text_color"] or DEFAULT_TEXT.get(theme, "#FFFFFF")
            title = "选择数字颜色"
        try:
            panel.attributes("-topmost", False)
        except Exception:
            pass
        try:
            _rgb, hx = colorchooser.askcolor(color=current, parent=panel, title=title)
        finally:
            try:
                panel.attributes("-topmost", True)
                panel.lift()
            except Exception:
                pass
        if hx:
            self.set_color(kind, hx.upper())

    def toggle_autostart(self) -> None:
        new_val = not bool(self.config.data.get("autostart"))
        ok = set_autostart(new_val)
        if ok:
            self.config.data["autostart"] = new_val
            self.config.save()
        else:
            log.warning("开机自启设置失败")
        self._sync_tray(force_state=True)

    def reset_all(self) -> None:
        self._record_history()
        self.config.reset()
        self._set_topmost_flag(bool(self.config.data.get("topmost")))
        self.hover = False
        self.zone_hover = None
        self._apply_monitor(self._resolve_monitor(self.config.data.get("monitor")))
        self._apply_layer()
        self._update_clock_mouse_style()
        self.save_config()
        self._render_clock()
        self._reschedule_tick()
        self._refresh_aux_panels()
        self._sync_tray(force_state=True)
        sp = self.settings_panel
        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
            sp.render()

    # ------------------------------------------------------------------ 面板管理
    def close_panel(self, panel) -> None:
        # 快速待办 / 待办提醒是一次性小窗：关闭（含 Esc、取消、×）要真正销毁并清空引用，
        # 否则会留下隐藏窗口和过期引用，下一次打开时状态不一致。
        if panel is self.quick_todo_panel or panel is self.task_alarm_panel:
            was_alarm = panel is self.task_alarm_panel
            self._close_task_dialogs()
            if was_alarm:
                tp = self.task_panel
                if tp is not None and tp.winfo_exists():
                    try:
                        tp.render()
                    except Exception:
                        log.debug("刷新待办面板失败", exc_info=True)
            return
        try:
            panel.hide()
        except Exception:
            pass
        # 提醒窗关闭后依次弹出排队的其它到点提醒
        if panel is self.reminder_panel and self._pending_reminders and not self._quitting:
            self.root.after(180, self._show_pending_reminder)

    def _show_pending_reminder(self) -> None:
        if self._quitting or not self._pending_reminders:
            return
        item = self._pending_reminders.pop(0)
        self._show_reminder(item)

    def _close_task_dialogs(self) -> None:
        """销毁快速待办 / 待办提醒这类一次性小窗。"""
        for attr in ("quick_todo_panel", "task_alarm_panel"):
            p = getattr(self, attr, None)
            if p is not None:
                try:
                    if p.winfo_exists():
                        p.withdraw()
                        p.destroy()
                except Exception:
                    pass
            setattr(self, attr, None)

    def toggle_tasks_panel(self) -> None:
        tp = self.task_panel
        if tp is not None and tp.winfo_exists() and tp.winfo_ismapped() and self.task_alarm_panel is None:
            self.close_panel(tp)
        else:
            self.open_tasks()

    def open_tasks(self) -> None:
        self._close_task_dialogs()
        for p in (self.settings_panel, self.timer_panel, self.reminder_panel, self.calendar_panel):
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                self.close_panel(p)
        tp = self._ensure_task_panel()
        tp.refresh_theme()
        w, h = tp.pixel_size()
        wl, wt, wr, wb = self.work
        cx, cy = get_cursor_pos()
        x = cx - int(w * 0.72)
        y = cy - h - 16
        if y < wt + 8:
            y = cy + 22
        tp.show_at(x, y)

    def toggle_settings_panel(self) -> None:
        sp = self.settings_panel
        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
            self.close_panel(sp)
        else:
            self.open_settings()

    def open_settings(self) -> None:
        self._close_task_dialogs()
        for p in (self.task_panel, self.timer_panel, self.reminder_panel, self.calendar_panel):
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                self.close_panel(p)
        sp = self.settings_panel
        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
            sp.lift()
            try:
                sp.attributes("-topmost", True)
            except Exception:
                pass
            sp.focus_set()
            return
        sp = self._ensure_settings_panel()
        sp.pal = palette_for(self.config.data["theme"], self.config.data.get("accent_color"))
        sp.render()
        w, h = sp.pixel_size()
        wl, wt, wr, wb = self.work
        x = wl + (self.work_w - w) // 2
        y = wt + max(10, (self.work_h - h) // 2 - 10)
        sp.show_at(x, y)

    def toggle_calendar_panel(self) -> None:
        cp = self.calendar_panel
        if cp is not None and cp.winfo_exists() and cp.winfo_ismapped():
            self.close_panel(cp)
        else:
            self.open_calendar()

    def open_calendar(self) -> None:
        self._close_task_dialogs()
        for p in (self.task_panel, self.settings_panel, self.timer_panel, self.reminder_panel):
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                self.close_panel(p)
        cp = self._ensure_calendar_panel()
        # 每次打开日历都回到今天所在月份并选中今天，避免沿用上次翻到的月份
        cp.go_today()
        w, h = cp.pixel_size()
        cx, cy = get_cursor_pos()
        cp.show_at(cx - w // 2, cy - h // 2)

    # ------------------------------------------------------------------ 日期快捷待办 / 待办提醒
    def open_quick_todo(self, day: Optional[date] = None, anchor_panel=None) -> None:
        """在日历中右键某个日期：在日历正中上方打开快速待办窗，可拖动。"""
        anchor = anchor_panel or self.calendar_panel
        keep = anchor if (anchor is not None and anchor.winfo_exists() and anchor.winfo_ismapped()) else None
        for p in (self.task_panel, self.settings_panel, self.timer_panel, self.reminder_panel, self.calendar_panel):
            if p is keep:
                continue
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                self.close_panel(p)
        self._close_task_dialogs()
        panel = QuickTodoPanel(self, day or date.today())
        self.quick_todo_panel = panel
        w, h = panel.pixel_size()
        wl, wt, wr, wb = self.work
        if keep is not None:
            # 默认出现在当前日历窗口的正中间（图层在日历之上）
            ax, ay = keep.winfo_x(), keep.winfo_y()
            aw, ah = keep.winfo_width(), keep.winfo_height()
            x, y = ax + (aw - w) // 2, ay + (ah - h) // 2
        else:
            cx, cy = get_cursor_pos()
            x, y = cx - w // 2, cy - h - 14
            if y < wt + 8:
                y = cy + 20
        panel.show_at(x, y)

    def dismiss_quick_todo(self) -> None:
        """待办创建完成后收起快捷窗；若日历仍打开则留在日历并刷新待办标识与详情。"""
        panel = self.quick_todo_panel
        day = getattr(panel, "day", None) if panel is not None else None
        self._close_task_dialogs()
        cal = self.calendar_panel
        if cal is not None and cal.winfo_exists() and cal.winfo_ismapped():
            if day is not None:
                cal.year, cal.month = day.year, day.month
                cal.selected = day
                cal.ctx_date = day
                cal.follow_today = (day == date.today())
            cal.render()
            return
        try:
            self.open_tasks()
        except Exception:
            log.debug("打开待办面板失败", exc_info=True)

    def open_task_alarm(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if not task:
            return
        for p in (self.settings_panel, self.timer_panel, self.reminder_panel, self.calendar_panel):
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                self.close_panel(p)
        self._close_task_dialogs()
        panel = TaskAlarmPanel(self, task_id)
        self.task_alarm_panel = panel
        w, h = panel.pixel_size()
        tp = self.task_panel
        wl, wt, wr, wb = self.work
        if tp is not None and tp.winfo_exists() and tp.winfo_ismapped():
            x = tp.winfo_x() + tp.pixel_size()[0] - 28
            y = tp.winfo_y() + 58
            if x + w > wr - 8:
                x = max(wl + 8, tp.winfo_x() - w + 28)
            if y + h > wb - 8:
                y = max(wt + 8, wb - h - 8)
        else:
            cx, cy = get_cursor_pos()
            x, y = cx - w // 2, cy - h // 2
        panel.show_at(x, y)

    def close_task_alarm(self) -> None:
        self._close_task_dialogs()
        tp = self.task_panel
        if tp is not None and tp.winfo_exists():
            try:
                tp.render()
            except Exception:
                pass

    @staticmethod
    def _task_alarm_label(task: dict) -> str:
        return ("待办：" + str(task.get("text") or ""))[:40]

    def create_task_todo(self, text: str, target: datetime, sync: bool) -> tuple[Optional[dict], str]:
        txt = " ".join(str(text or "").split()).strip()
        if not txt:
            return None, "请先写下待办内容"
        if sync and target <= datetime.now():
            return None, "提醒时间已过去，请调晚时间或关闭「同步到闹钟」"
        task = self.tasks.add(txt, due=target, alarm=bool(sync))
        if task is None:
            return None, "请先写下待办内容"
        if sync:
            item = self.timers.add_alarm_at(target, label=self._task_alarm_label(task), task_id=task["id"])
            self.tasks.set_schedule(task["id"], due=target, alarm=True, alarm_id=item["id"])
        self.on_tasks_changed()
        self.on_timers_changed()
        log.info("已创建待办「%s」（%s%s）", txt[:30], target.strftime("%m-%d %H:%M"),
                 "，同步闹钟" if sync else "")
        return task, ""

    def set_task_schedule(self, task_id: str, target: datetime, sync: bool) -> tuple[bool, str]:
        task = self.tasks.get(task_id)
        if not task:
            return False, "待办不存在或已被删除"
        if sync and target <= datetime.now():
            return False, "闹钟时间需晚于当前时间"
        old_id = task.get("alarm_id")
        if sync:
            label = self._task_alarm_label(task)
            item = self.timers.get(old_id) if old_id else None
            if item is not None:
                self.timers.update_alarm_at(item["id"], target, label=label)
                alarm_id = item["id"]
            else:
                self.timers.delete_by_task(task_id)
                item = self.timers.add_alarm_at(target, label=label, task_id=task_id)
                alarm_id = item["id"]
            self.tasks.set_schedule(task_id, due=target, alarm=True, alarm_id=alarm_id)
        else:
            if old_id:
                self.timers.delete(old_id)
            self.timers.delete_by_task(task_id)
            self.tasks.set_schedule(task_id, due=target, alarm=False, alarm_id=None)
        self.on_tasks_changed()
        self.on_timers_changed()
        log.info("已更新待办提醒「%s」（%s%s）", str(task.get("text"))[:30],
                 target.strftime("%m-%d %H:%M"), "，同步闹钟" if sync else "，不设闹钟")
        return True, ""

    def clear_task_schedule(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task:
            return False
        old_id = task.get("alarm_id")
        if old_id:
            self.timers.delete(old_id)
        self.timers.delete_by_task(task_id)
        self.tasks.set_schedule(task_id, due=None, alarm=False, alarm_id=None)
        self.on_tasks_changed()
        self.on_timers_changed()
        log.info("已清除待办提醒「%s」", str(task.get("text"))[:30])
        return True

    def detach_task_alarm(self, task_id: str, alarm_id: Optional[str] = None) -> None:
        """定时列表里删除 / 清除闹钟时，同时解除待办上的联动标记。"""
        task = self.tasks.get(task_id)
        if task is not None and (alarm_id is None or task.get("alarm_id") == alarm_id):
            self.tasks.clear_alarm_link(task_id)

    def cancel_task_alarm(self, task_id: str) -> None:
        """完成 / 删除待办时取消它的联动闹钟。"""
        task = self.tasks.get(task_id)
        alarm_id = task.get("alarm_id") if task else None
        removed = 0
        if alarm_id and self.timers.get(alarm_id):
            if self.timers.delete(alarm_id) is not None:
                removed += 1
        removed += self.timers.delete_by_task(task_id)
        if task is not None and (task.get("alarm") or task.get("alarm_id")):
            self.tasks.clear_alarm_link(task_id)
        if removed:
            self.on_timers_changed()

    def toggle_timers_panel(self) -> None:
        tp = self.timer_panel
        if tp is not None and tp.winfo_exists() and tp.winfo_ismapped():
            self.close_panel(tp)
        else:
            self.open_timers()

    def open_timers(self, focus: bool = True) -> None:
        self._close_task_dialogs()
        for p in (self.task_panel, self.settings_panel, self.reminder_panel, self.calendar_panel):
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                self.close_panel(p)
        tp = self._ensure_timer_panel()
        tp.refresh_theme()
        w, h = tp.pixel_size()
        # 管理类面板统一在工作区居中打开（与设置面板同一位置，切换时不跳视线）
        wl, wt = self.work[0], self.work[1]
        x = wl + (self.work_w - w) // 2
        y = wt + max(10, (self.work_h - h) // 2 - 10)
        tp.show_at(x, y, focus_widget=tp.value_field.widget if focus else None)

    def open_timers_edit(self, tid: str) -> None:
        """从提醒窗 / 小图标直接进入某条定时任务的设置（调整后重新计时）。"""
        self.open_timers()
        tp = self.timer_panel
        if tp is not None and tp.winfo_exists():
            try:
                tp.begin_edit(str(tid))
            except Exception:
                log.debug("进入定时编辑失败 %s", tid, exc_info=True)

    def on_tasks_changed(self) -> None:
        # 待办计数变化会影响隐藏入口胶囊；光标可能正悬停在入口上
        if self._clock_job is not None:
            try:
                self.root.after_cancel(self._clock_job)
            except Exception:
                pass
            self._clock_job = None
        self._render_clock()
        cal = self.calendar_panel
        if cal is not None and cal.winfo_exists() and cal.winfo_ismapped():
            try:
                cal.render()
            except Exception:
                log.debug("刷新日历面板失败", exc_info=True)
        self._sync_tray()

    def on_timers_changed(self) -> None:
        # 增删 / 暂停 / 完成 / 改设置后：若正在放大显示的倒计时已失效（删除、关闭开关等），先退出显示
        self._drop_invalid_countdown_display()
        # 增删 / 暂停 / 完成定时后，日期下方的小图标也要立刻增删（不等下一秒刷新）
        self._request_clock_refresh()
        for attr in ("timer_panel", "task_panel"):
            p = getattr(self, attr, None)
            if p is not None and p.winfo_exists() and p.winfo_ismapped():
                try:
                    p.render()
                except Exception:
                    log.debug("刷新面板失败 %s", attr, exc_info=True)
        sp = self.settings_panel
        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
            sp.render()
        self._sync_tray()

    def toggle_hotkeys(self) -> None:
        enabled = not bool(self.config.data.get("hotkeys_enabled", True))
        self.config.data["hotkeys_enabled"] = enabled
        if enabled:
            self._start_hotkeys()
        elif self.hotkeys is not None:
            try:
                self.hotkeys.stop()
            except Exception:
                log.debug("停止快捷键失败", exc_info=True)
            self.hotkeys = None
        self.save_config()
        self.on_timers_changed()
        self._sync_tray(force_state=True)

    def hotkey_state(self) -> tuple[Optional[bool], Optional[bool]]:
        if not self.config.data.get("hotkeys_enabled", True):
            return (False, False)
        if self.hotkeys is None or not self.hotkeys.ready.is_set():
            return (None, None)
        return (self.hotkeys.status.get(1), self.hotkeys.status.get(2))

    def _watch_hotkeys(self) -> None:
        if self._quitting:
            return
        hk = self.hotkeys
        if hk is not None and hk.ready.is_set():
            if not self._hotkey_notified:
                self._hotkey_notified = True
                sp = self.settings_panel
                if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
                    sp.render()
            # 已就绪后只需低频巡检：快捷键线程被重新拉起时，设置页的“检测中”仍会刷新成真实状态，
            # 但不再以 300ms 的节奏空转（旧实现对 CPU 几乎没有意义，却持续唤醒主循环）。
            self.root.after(1000, self._watch_hotkeys)
            return
        if hk is None and not bool(self.config.data.get("hotkeys_enabled", True)):
            # 快捷键已关闭：没有可等待的线程，低频兜底即可；重新开启时 toggle_hotkeys 会立刻拉起
            # 线程并把巡检恢复到 150ms 的敏锐节奏。
            self.root.after(1000, self._watch_hotkeys)
            return
        self.root.after(150, self._watch_hotkeys)

    # ------------------------------------------------------------------ 消息队列
    def _poll_queue(self) -> None:
        if self._quitting:
            return
        handled = False
        try:
            while True:
                typ, payload = self.q.get_nowait()
                handled = True
                if typ == "hotkey":
                    if payload == 1:
                        self.toggle_tasks_panel()
                    elif payload == 2:
                        self.toggle_settings_panel()
                elif typ == "ui":
                    if payload in ("open-settings", "toggle-settings"):
                        self.open_settings()
                    elif payload in ("open-tasks", "toggle-tasks"):
                        self.open_tasks()
                    elif payload in ("open-timers", "toggle-timers"):
                        self.open_timers()
                elif typ == "tray":
                    if payload == "toggle-tasks":
                        self.toggle_tasks_panel()
                    elif payload == "toggle-settings":
                        self.toggle_settings_panel()
                    elif payload == "toggle-timers":
                        self.toggle_timers_panel()
                    elif payload == "toggle-calendar":
                        self.toggle_calendar_panel()
                    elif isinstance(payload, str) and payload.startswith("theme:"):
                        self.apply_theme(payload.split(":", 1)[1])
                        sp = self.settings_panel
                        if sp is not None and sp.winfo_exists() and sp.winfo_ismapped():
                            sp.render()
                    elif payload == "dock-br":
                        self.set_clock_position_preset("br")
                    elif payload == "unlock-drag":
                        self.unlock_for_drag()
                    elif payload == "relock":
                        self.relock_clock()
                    elif payload == "toggle-autostart":
                        self.toggle_autostart()
                    elif payload == "toggle-hotkeys":
                        self.toggle_hotkeys()
                    elif payload == "toggle-locked":
                        self.set_config("locked", not bool(self.config.data.get("locked")))
                    elif payload == "toggle-fixed":
                        self.set_config("fixed_mode", not bool(self.config.data.get("fixed_mode", False)))
                    elif payload == "toggle-visible":
                        self._toggle_clock_visible()
                    elif payload == "reset-position":
                        self.reset_position()
                    elif payload == "quit":
                        self.quit_app()
        except queue.Empty:
            pass
        except Exception:
            log.exception("消息处理异常")
        if not self._quitting:
            now = time.monotonic()
            # 托盘状态与提示不必跟着 85ms 的消息轮询重算（含 Tk 映射查询、待办统计、定时摘要）：
            # 有消息处理时立即同步，空闲时最多每 0.5 秒对齐一次（提示里的倒计时按秒级刷新足够）。
            if handled or now - float(getattr(self, "_last_tray_poll", 0.0) or 0.0) >= 0.5:
                self._last_tray_poll = now
                self._sync_tray()
            self.root.after(85, self._poll_queue)

    # ------------------------------------------------------------------ 生命周期
    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        log.info("收到退出请求，正在退出 (pid=%s)", os.getpid())
        if self._drag_session is not None:
            # 退出时仍在“解锁以便拖动”临时会话：还原持久配置，避免把临时状态写死
            sess = self._drag_session
            c = self.config.data
            c["click_through"] = bool(sess.get("click_through", c.get("click_through")))
            c["fixed_mode"] = bool(sess.get("fixed_mode", c.get("fixed_mode", False)))
            c["locked"] = bool(sess.get("locked", c.get("locked")))
            c["topmost"] = bool(sess.get("topmost", c.get("topmost")))
            self._drag_session = None
        try:
            self.save_config()
        except Exception:
            pass
        for job in (self._clock_job, self._tick_job, self._save_job, self._flip_job, self._holiday_job,
                    self._focus_job, self._focus_key_job, self._focus_flip_job, self._click_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
        try:
            if self.hotkeys is not None:
                self.hotkeys.stop()
        except Exception:
            pass
        try:
            if self.tray is not None:
                self.tray.stop()
        except Exception:
            pass
        for panel in (self.task_panel, self.settings_panel, self.timer_panel, self.reminder_panel, self.calendar_panel,
                      self.quick_todo_panel, self.task_alarm_panel):
            if panel is None:
                continue
            try:
                panel.destroy()
            except Exception:
                pass
        if self._focus_win is not None:
            try:
                self._focus_win.destroy()
            except Exception:
                pass
            self._focus_win = None
        try:
            self._destroy_input_proxy()
        except Exception:
            pass
        if self._overlay_hwnd:
            try:
                destroy_icon_overlay(self._overlay_hwnd)
            except Exception:
                pass
            self._overlay_hwnd = 0
            self._overlay_visible = False
        try:
            destroy_showdesktop_probe()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        log.info("DeskClock 主循环启动 (pid=%s, theme=%s)", os.getpid(), self.config.data.get("theme"))
        self.root.mainloop()
        log.info("主循环结束，进程即将退出 (pid=%s)", os.getpid())


def _install_crash_handlers():
    """把未捕获异常与原生崩溃（Tk/Tcl 致命错误等）落盘，便于排查偶发闪退。"""
    import faulthandler
    import threading

    def _hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        try:
            log.critical("未捕获异常", exc_info=(exc_type, exc, tb))
        except Exception:
            pass

    def _thread_hook(args) -> None:
        try:
            name = getattr(getattr(args, "thread", None), "name", "?")
            log.critical("线程 %s 未捕获异常", name,
                         exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        except Exception:
            pass

    sys.excepthook = _hook
    threading.excepthook = _thread_hook
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        crash_file = open(DATA_DIR / "crash.log", "a", encoding="utf-8")
        faulthandler.enable(file=crash_file, all_threads=True)
        return crash_file
    except Exception:
        return None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="DeskClock 轻量桌面时钟")
    parser.add_argument("--open", choices=["tasks", "settings", "timers"], default=None, help="启动后直接打开指定面板")
    args = parser.parse_args(argv)

    setup_logging()
    crash_file = _install_crash_handlers()  # noqa: F841 保持文件句柄存活
    set_dpi_awareness()
    no_single = bool(os.environ.get("DESKCLOCK_NO_SINGLETON"))
    single = SingleInstance(enabled=not no_single)
    if single.already_running:
        message = {"tasks": "open-tasks", "timers": "open-timers"}.get(args.open, "open-settings")
        log.info("已有实例在运行，转发信号 %s 后退出", message)
        single.signal_existing(message)
        single.close()
        return 0
    app: Optional[DeskClockApp] = None
    try:
        app = DeskClockApp(open_panel=args.open, single=single)
        app.run()
    except Exception:
        log.exception("DeskClock 启动失败")
        try:
            if app is not None:
                app.quit_app()
        except Exception:
            pass
        return 1
    finally:
        single.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
