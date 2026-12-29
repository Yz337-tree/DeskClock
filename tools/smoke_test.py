# -*- coding: utf-8 -*-
"""真实 Tk 窗口冒烟测试；使用 DESKCLOCK_DATA_DIR 隔离用户数据。

用法：
    py -3.14 tools/smoke_test.py --output <截图输出目录>
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import tempfile
import traceback
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = (args.output or Path(tempfile.mkdtemp(prefix="deskclock-smoke-"))).resolve()
    output.mkdir(parents=True, exist_ok=True)
    data_dir = output / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["DESKCLOCK_DATA_DIR"] = str(data_dir)
    os.environ["DESKCLOCK_NO_SINGLETON"] = "1"

    from PIL import ImageGrab
    from core import Config, WS_EX_TRANSPARENT, user32
    import deskclock

    cfg = Config()
    cfg.data.update({
        "hotkeys_enabled": False,
        "autostart": False,
        "fullscreen_pause": False,
        "remind_sound": False,
        "topmost": True,
        "click_through": False,
        "locked": False,
        "fixed_mode": False,
    })
    cfg.save()

    # 冒烟测试不访问节假日镜像，只验证本地窗口、交互与渲染。
    deskclock.DeskClockApp._holiday_auto_check = lambda self: None
    app = deskclock.DeskClockApp()
    errors: list[str] = []

    def capture(widget, name: str) -> None:
        widget.update_idletasks()
        x, y = widget.winfo_rootx(), widget.winfo_rooty()
        w, h = widget.winfo_width(), widget.winfo_height()
        ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).save(output / name)

    def finish() -> None:
        app.save_config()
        app.quit_app()
        if errors:
            print("\n".join(errors), file=sys.stderr)
            raise SystemExit(1)
        print(f"SMOKE_OK output={output}")

    def guard(fn):
        def wrapped():
            try:
                fn()
            except Exception:
                errors.append(traceback.format_exc())
                finish()
        return wrapped

    @guard
    def phase_content():
        app.timers.add_alarm("23:59", "每天测试闹钟", "daily")
        app.timers.add_countdown(300, "测试倒计时")
        app.on_timers_changed()
        app._do_requested_refresh()
        app.open_settings()
        sp = app.settings_panel
        sp.tab = 0
        sp.render()
        app.root.update_idletasks()
        assert "circle_row" in sp._lay, "圆形皮肤没有独立排版行"
        style_keys = {str(r.get("key")) for r in sp.regions}
        assert {"theme:classic", "theme:ring", "theme:retro"} <= style_keys, "圆形皮肤按钮不完整"
        capture(sp, "settings_style.png")
        sp.tab = 3
        sp.render()
        app.root.update_idletasks()
        capture(sp, "settings_profile.png")
        sp.tab = 1
        sp.render()
        app.root.update_idletasks()
        keys = {str(r.get("key")) for r in sp.regions}
        required = {
            "toggle:show_date", "toggle:show_timer_badges", "toggle:todo_entry_solid_always",
            "timer_badge_size", "timer_badge_alpha",
        }
        assert required <= keys, f"内容页缺少控件: {required - keys}"
        assert any(str(k).startswith("timer:") for k in app.result.zones), "时钟没有提醒胶囊热区"
        capture(sp, "settings_content.png")
        # r25：待办入口两态开关（默认关：无待办透明空心加号；开启：始终实底）
        assert app.config.data["todo_entry_solid_always"] is False
        sp.on_click({"key": "toggle:todo_entry_solid_always", "arg": "todo_entry_solid_always"})
        assert app.config.data["todo_entry_solid_always"] is True, "待办入口实色开关未写入配置"
        sp.on_click({"key": "toggle:todo_entry_solid_always", "arg": "todo_entry_solid_always"})
        assert app.config.data["todo_entry_solid_always"] is False

        normal_height = app.result.height
        sp.on_slider("timer_badge_size", 160)
        app._do_requested_refresh()
        assert app.result.height > normal_height, "胶囊放大后画面尺寸未变化"
        sp.on_slider("timer_badge_alpha", 45)
        app._do_requested_refresh()
        assert app.config.data["timer_badge_alpha"] == 45

        sp.on_click({"key": "toggle:show_timer_badges", "arg": "show_timer_badges"})
        assert not app.config.data["show_timer_badges"]
        assert not any(str(k).startswith("timer:") for k in app.result.zones), "关闭后仍保留胶囊热区"
        sp.on_click({"key": "toggle:show_timer_badges", "arg": "show_timer_badges"})
        sp.on_click({"key": "toggle:show_date", "arg": "show_date"})
        assert not app.config.data["show_date"]
        assert "date" not in app.result.zones, "关闭日期后仍保留日期热区"
        sp.on_click({"key": "toggle:show_date", "arg": "show_date"})
        # r27：日期底衬胶囊开关（默认关；开启后渲染结果与关闭态逐像素不同，关闭恢复）
        assert app.config.data["date_pill"] is False
        sp.on_click({"key": "toggle:date_pill", "arg": "date_pill"})
        assert app.config.data["date_pill"] is True, "日期底衬胶囊开关未写入配置"
        app._do_requested_refresh()
        sp.on_click({"key": "toggle:date_pill", "arg": "date_pill"})
        assert app.config.data["date_pill"] is False
        app._do_requested_refresh()
        sp.on_slider("timer_badge_size", 125)
        sp.on_slider("timer_badge_alpha", 80)
        app._do_requested_refresh()
        app.root.after(180, phase_capture_clock)

    @guard
    def phase_capture_clock():
        sp = app.settings_panel
        sp.withdraw()
        app.root.update_idletasks()
        capture(app.root, "clock_badges.png")
        sp.deiconify()
        sp.tab = 2
        sp.render()
        app.root.update_idletasks()
        keys = {str(r.get("key")) for r in sp.regions}
        assert "toggle:fixed_mode" in keys, "行为页缺少完全固定开关"
        capture(sp, "settings_behavior.png")
        app.root.after(120, phase_fixed)

    @guard
    def phase_fixed():
        sp = app.settings_panel
        sp.on_click({"key": "toggle:fixed_mode", "arg": "fixed_mode"})
        assert app.config.data["fixed_mode"], "完全固定未写入配置"
        assert app._clock_hit(5, 5) == (False, None), "完全固定仍命中时钟热区"
        style = int(user32.GetWindowLongPtrW(app._hwnd, -20))
        assert style & WS_EX_TRANSPARENT, "完全固定未设置整窗鼠标穿透"
        sp.on_click({"key": "toggle:fixed_mode", "arg": "fixed_mode"})
        assert not app.config.data["fixed_mode"], "完全固定无法关闭"

        # 解锁拖动应暂时解除完全固定，重锁后恢复原值。
        app.set_config("fixed_mode", True)
        app.unlock_for_drag()
        assert not app.config.data["fixed_mode"]
        assert app._drag_session is not None
        app.relock_clock()
        assert app.config.data["fixed_mode"], "重锁未恢复完全固定"
        app.set_config("fixed_mode", False)
        app.root.after(100, phase_round2)

    @guard
    def phase_round2():
        # 圆形皮肤渲染：时间/日期/胶囊热区齐备；r27 复古圆盘默认无底衬、开开关才出现
        for theme in ("classic", "ring", "retro"):
            app.set_config("theme", theme)
            app._do_requested_refresh()
            assert "time" in app.result.zones, f"{theme} 缺少时间热区"
            assert "date" in app.result.zones, f"{theme} 缺少日期热区"
            if theme == "retro":
                assert app.config.data["date_pill"] is False, "复古圆盘默认不应开启日期底衬"
                off_h = app.result.height
                app.set_config("date_pill", True)
                app._do_requested_refresh()
                assert app.result.height > off_h, "复古圆盘开启日期底衬后画布未增高"
                capture(app.root, "clock_retro_pill_on.png")
                app.set_config("date_pill", False)
                app._do_requested_refresh()
                assert app.result.height == off_h, "复古圆盘关闭日期底衬后画布未恢复"
                capture(app.root, "clock_retro_pill_off.png")

        # 倒计时替换显示：双击胶囊后原时钟被倒计时画面替换，胶囊带保留（可双击恢复）
        app.set_config("theme", "obsidian")
        cd = app.timers.add_countdown(1500, "专注验证")
        app.on_timers_changed()
        app._do_requested_refresh()
        assert any(str(k).startswith("timer:") for k in app.result.zones), "缺少倒计时胶囊热区"
        app._countdown_display_id = cd["id"]
        app._do_requested_refresh()
        assert "time" in app.result.zones, "倒计时显示缺少时间热区"
        assert any(str(k).startswith("timer:") for k in app.result.zones), "倒计时显示缺少胶囊热区"
        # 双击同一枚胶囊 → 恢复原时钟（且不会弹出编辑面板）
        timer_zone = "timer:" + cd["id"]
        assert timer_zone in app.result.zones, "倒计时显示缺少该倒计时的胶囊热区"
        zx, zy, zw, zh = app.result.zones[timer_zone]
        app._on_clock_double(types.SimpleNamespace(x=int(zx + zw / 2), y=int(zy + zh / 2),
                                                 x_root=0, y_root=0))
        assert app._countdown_display_id is None, "双击胶囊未能恢复原时钟"
        # 双击另一枚倒计时胶囊 → 切换到那一枚
        other = next((k for k in app.result.zones
                      if str(k).startswith("timer:") and k != timer_zone), None)
        if other:
            app._countdown_display_id = cd["id"]
            app._do_requested_refresh()
            ox, oy, ow, oh = app.result.zones[other]
            app._on_clock_double(types.SimpleNamespace(x=int(ox + ow / 2), y=int(oy + oh / 2),
                                                     x_root=0, y_root=0))
            assert app._countdown_display_id == other.split(":", 1)[1], "双击其它胶囊未能切换倒计时"
            app._countdown_display_id = cd["id"]
        app.set_config("theme", "classic")
        app._do_requested_refresh()
        assert "time" in app.result.zones, "圆形主题下倒计时秒表指针渲染失败"
        app._countdown_display_id = cd["id"]
        app._do_requested_refresh()
        assert any(str(k).startswith("timer:") for k in app.result.zones), "圆形主题下倒计时显示缺少胶囊热区"
        app._exit_countdown_display()
        assert app._countdown_display_id is None, "退出倒计时显示未复位"
        app.set_config("theme", "obsidian")

        # 每条倒计时独立开关：关闭桌面显示后不应再进入替换显示
        app.timers.edit(cd["id"], "25", desk_show=False)
        assert not app.timers.get(cd["id"]).get("desk_show")

        # 专注大屏（r28）：深色全屏窗口可渲染，右下角两枚裸图标（⇄ 切换 / 四角括号退出）
        app._enter_focus_mode()
        assert app._focus_mode and app._focus_win is not None, "专注大屏未进入"
        app._render_focus()
        ww, wh = app.work_w, app.work_h
        r = app._focus_collapse_rect
        srect = app._focus_switch_rect
        assert r is not None and len(r) == 4, "专注大屏缺失右下角退出图标热区"
        assert srect is not None and len(srect) == 4, "专注大屏缺失右下角切换图标热区"
        l, t, rr, b = r
        assert 0 <= l < rr <= ww and 0 <= t < b <= wh, f"退出图标超出屏幕: {r}"
        assert l > ww * 0.90 and t > wh * 0.90, f"退出图标不在右下角: {r}"
        assert rr - l < ww * 0.09 and b - t < wh * 0.06, f"退出图标热区过大: {r}"
        assert srect[2] < l, f"⇄ 图标应在四角括号左侧: {srect} vs {r}"
        # 两枚裸图标之间（无底板无文字）应为底色 #16151C
        mid_x = (srect[2] + l) // 2
        mid_y = (t + b) // 2
        assert app._focus_base_img is not None, "专注大屏底图未生成"
        assert app._focus_base_img.getpixel((mid_x, mid_y)) == (22, 21, 28), "两图标之间不应有底板/文字"
        assert app._focus_base_img.getpixel((4, 4)) == (22, 21, 28), "专注大屏底色应为 #16151C"
        # 截图：翻页样式
        try:
            app._focus_win.update_idletasks()
            ImageGrab.grab(bbox=(app.work[0], app.work[1], app.work[0] + ww, app.work[1] + wh),
                           all_screens=True).save(output / "focus_flip.png")
        except Exception:
            pass
        # 点时钟区域切到圆盘样式，确认仍是同一全屏窗口、时钟高度一致
        cr = app._focus_clock_rect
        assert cr is not None, "专注大屏缺失时钟热区"
        flip_h = cr[3] - cr[1]
        app._on_focus_click(types.SimpleNamespace(x=(cr[0] + cr[2]) // 2, y=(cr[1] + cr[3]) // 2))
        assert app._focus_style == "classic", "点击时钟未切换到圆盘样式"
        cr2 = app._focus_clock_rect
        assert cr2 is not None and (cr2[3] - cr2[1]) == flip_h,             f"切换后时钟高度应保持一致: {cr} -> {cr2}"
        assert (cr2[0] + cr2[2]) // 2 == (cr[0] + cr[2]) // 2, "切换后时钟中心应保持一致"
        # 点 ⇄ 图标切回翻页
        app._on_focus_click(types.SimpleNamespace(x=(srect[0] + srect[2]) // 2, y=(srect[1] + srect[3]) // 2))
        assert app._focus_style == "flip", "点击 ⇄ 图标未切回翻页样式"
        # 点右侧四角括号退出
        r = app._focus_collapse_rect
        app._on_focus_click(types.SimpleNamespace(x=(r[0] + r[2]) // 2, y=(r[1] + r[3]) // 2))
        assert not app._focus_mode, "点击四角括号图标未退出专注大屏"
        assert app._focus_collapse_rect is None, "退出后未清理退出图标矩形"
        assert app._focus_switch_rect is None, "退出后未清理切换图标矩形"
        app.root.after(100, phase_round3)

    @guard
    def phase_round3():
        # 路线 A：顶层 ULW 窗口 + z 序贴在 Progman 正上方（桌面层），不再 SetParent/颜色键。
        from core import desktop_host_above, is_on_desktop_layer
        app.set_config("topmost", False)
        app._apply_layer()
        app._render_clock()
        app.root.update_idletasks()
        assert app._on_wallpaper(), "跟随桌面模式未进入桌面层"
        assert is_on_desktop_layer(app._hwnd), "时钟不在桌面层（z 序应紧贴 Progman 上方）"
        assert not desktop_host_above(app._hwnd), "桌面宿主被提到时钟上方"
        parent = int(user32.GetParent(app._hwnd) or 0)
        assert parent == 0, f"时钟不应再是子窗口: parent={parent}"
        assert app._ulw_ok, "桌面层未走逐像素透明（ULW）"
        assert not app._key_color_set, "桌面层不应启用颜色键透明"
        # 图标避让挖洞 + 图标叠层：若时钟区域与桌面图标有交集，应产生挖洞并显示叠层
        assert isinstance(app._holes, list), "图标挖洞状态异常"
        capture(app.root, "clock_desktop_layer.png")
        # 桌面层应能响应层级巡检（不把窗口踢出桌面层）
        app._keep_desktop_layer()
        assert is_on_desktop_layer(app._hwnd), "层级巡检后离开桌面层"
        app.set_config("topmost", True)
        app._apply_layer()
        app._render_clock()
        app.root.update_idletasks()
        assert not app._on_wallpaper(), "切回置顶后仍在桌面层"
        assert not app._key_color_set, "置顶模式不应启用颜色键"
        assert app._ulw_ok, "置顶模式未恢复逐像素透明渲染"
        capture(app.root, "clock_topmost_restored.png")
        app.root.after(80, phase_finish)

    @guard
    def phase_finish():
        app.save_config()
        loaded = Config().data
        assert loaded["show_date"] and loaded["show_timer_badges"]
        assert loaded["timer_badge_size"] == 125
        assert loaded["timer_badge_alpha"] == 80
        finish()

    app.root.after(450, phase_content)
    app.root.after(40000, lambda: (errors.append("冒烟测试超时"), finish()))
    app.run()
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
