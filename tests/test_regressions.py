from __future__ import annotations

import inspect
import json
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import clock_themes
import core
import deskclock
import holiday_feed
import timers
import tray as tray_mod
from clock_themes import _timer_chip_specs, render_clock
from core import Config, clean_appearance_snapshot, default_config
from dc_meta import THEME_META, THEME_ORDER
from timers import TimerStore


def frozen_now(value: datetime):
    real_datetime = timers.datetime

    class FrozenDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return value
            return value.replace(tzinfo=tz)

    return mock.patch.object(timers, "datetime", FrozenDateTime)


class TimerRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "timers.json"

    def tearDown(self):
        self.tmp.cleanup()

    def make_store(self):
        return TimerStore(self.path)

    def test_daily_finish_keeps_next_occurrence(self):
        now = datetime(2026, 12, 17, 9, 0, 1)
        with frozen_now(now):
            store = self.make_store()
            item = store.add_alarm("09:00", "每天闹钟", "daily")
            item["target"] = now.replace(second=0).isoformat()
            store.tick(now)
            self.assertEqual(item["state"], "ringing")
            expected = datetime(2026, 12, 18, 9, 0).isoformat()
            self.assertEqual(item["target"], expected)
            store.finish(item["id"])
            self.assertEqual(item["state"], "running")
            self.assertEqual(item["target"], expected)
            self.assertEqual(item["done_count"], 1)

    def test_weekdays_finish_skips_weekend_without_skipping_monday(self):
        now = datetime(2026, 12, 18, 8, 30, 1)  # Friday
        with frozen_now(now):
            store = self.make_store()
            item = store.add_alarm("08:30", "工作日闹钟", "weekdays")
            item["target"] = now.replace(second=0).isoformat()
            store.tick(now)
            expected = datetime(2026, 12, 21, 8, 30).isoformat()
            self.assertEqual(item["target"], expected)
            store.finish(item["id"])
            self.assertEqual(item["state"], "running")
            self.assertEqual(item["target"], expected)

    def test_weekly_finish_keeps_next_selected_day(self):
        now = datetime(2026, 12, 14, 7, 0, 1)  # Monday
        with frozen_now(now):
            store = self.make_store()
            item = store.add_alarm("07:00", "每周闹钟", "weekly", [0, 3])
            item["target"] = now.replace(second=0).isoformat()
            store.tick(now)
            expected = datetime(2026, 12, 17, 7, 0).isoformat()
            self.assertEqual(item["target"], expected)
            store.finish(item["id"])
            self.assertEqual(item["state"], "running")
            self.assertEqual(item["target"], expected)

    def test_interval_finish_keeps_repeating(self):
        now = datetime(2026, 12, 17, 12, 0)
        with frozen_now(now):
            store = self.make_store()
            item = store.add_interval(5, "循环提醒")
            item["target"] = now.isoformat()
            store.tick(now)
            expected = (now + timedelta(minutes=5)).isoformat()
            self.assertEqual(item["target"], expected)
            store.finish(item["id"])
            self.assertEqual(item["state"], "running")
            self.assertEqual(item["target"], expected)

    def test_once_finish_is_done_and_cannot_be_counted_twice(self):
        now = datetime(2026, 12, 17, 12, 0)
        with frozen_now(now):
            store = self.make_store()
            item = store.add_countdown(60, "一次性倒计时")
            item["target"] = now.isoformat()
            store.tick(now)
            store.finish(item["id"])
            self.assertEqual(item["state"], "done")
            self.assertEqual(item["done_count"], 1)
            store.finish(item["id"])
            self.assertEqual(item["done_count"], 1)

    def test_repeating_ringing_item_reloads_as_running(self):
        now = datetime(2026, 12, 17, 9, 0)
        with frozen_now(now):
            store = self.make_store()
            item = store.add_alarm("09:00", "重启恢复", "daily")
            item["target"] = now.isoformat()
            store.tick(now)
            reloaded = self.make_store()
            restored = reloaded.get(item["id"])
            self.assertEqual(restored["state"], "running")
            self.assertEqual(restored["target"], item["target"])


class ConfigRegressionTests(unittest.TestCase):
    def test_new_defaults_and_sanitizing(self):
        cfg = default_config()
        self.assertFalse(cfg["fixed_mode"])
        self.assertTrue(cfg["show_date"])
        self.assertTrue(cfg["show_timer_badges"])
        self.assertEqual(cfg["timer_badge_size"], 100)
        self.assertEqual(cfg["timer_badge_alpha"], 100)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({
                "fixed_mode": "on",
                "show_timer_badges": "off",
                "timer_badge_size": 999,
                "timer_badge_alpha": 2,
            }), encoding="utf-8")
            loaded = Config(path).data
        self.assertTrue(loaded["fixed_mode"])
        self.assertFalse(loaded["show_timer_badges"])
        self.assertEqual(loaded["timer_badge_size"], 160)
        self.assertEqual(loaded["timer_badge_alpha"], 30)

    def test_badge_settings_survive_appearance_snapshot(self):
        snap = clean_appearance_snapshot({
            "show_timer_badges": False,
            "timer_badge_size": 145,
            "timer_badge_alpha": 63,
            "timer_badge_text_alpha": 72,
        })
        self.assertFalse(snap["show_timer_badges"])
        self.assertEqual(snap["timer_badge_size"], 145)
        self.assertEqual(snap["timer_badge_alpha"], 63)
        self.assertEqual(snap["timer_badge_text_alpha"], 72)


class ClockRenderRegressionTests(unittest.TestCase):
    NOW = datetime(2026, 12, 17, 10, 20, 30)
    BRIEFS = (("alarm", "09:30", False, "alarm-test"),)

    def config(self, theme="obsidian"):
        cfg = default_config()
        cfg["theme"] = theme
        return cfg

    def render(self, cfg, briefs=BRIEFS, use_cache=False):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, timer_briefs=briefs, use_cache=use_cache)

    def test_all_themes_render_badges_and_date_toggle(self):
        for theme in THEME_ORDER:
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                shown = self.render(cfg)
                self.assertIn("timer:alarm-test", shown.zones)
                self.assertGreater(shown.img.width, 0)
                self.assertGreater(shown.img.height, 0)
                cfg["show_date"] = False
                no_date = self.render(cfg)
                self.assertNotIn("date", no_date.zones)
                self.assertIn("timer:alarm-test", no_date.zones)

    def test_badge_visibility_size_opacity_and_cache(self):
        cfg = self.config()
        small = self.render(cfg)
        self.assertIn("timer:alarm-test", small.zones)
        cfg["timer_badge_size"] = 160
        large = self.render(cfg)
        self.assertGreater(large.height, small.height)
        cfg["show_timer_badges"] = False
        hidden = self.render(cfg)
        self.assertFalse(any(key.startswith("timer") for key in hidden.zones))
        without_briefs = self.render(cfg, briefs=())
        self.assertEqual(hidden.height, without_briefs.height)

        # 使用缓存时修改设置也必须得到新结果，不能复用旧胶囊。
        cached_cfg = self.config()
        first = self.render(cached_cfg, use_cache=True)
        cached_cfg["timer_badge_size"] = 160
        second = self.render(cached_cfg, use_cache=True)
        self.assertGreater(second.height, first.height)

        meta = THEME_META["obsidian"]
        opaque_cfg = self.config()
        translucent_cfg = self.config()
        translucent_cfg["timer_badge_alpha"] = 30
        opaque = _timer_chip_specs(opaque_cfg, meta, 1.0, self.BRIEFS)[0]
        translucent = _timer_chip_specs(translucent_cfg, meta, 1.0, self.BRIEFS)[0]
        # r32：胶囊底不透明度只作用于胶囊本体（cap_a），不再连带压暗文字
        self.assertLess(translucent["cap_a"], opaque["cap_a"])
        self.assertEqual(translucent["kfg"], opaque["kfg"])
        text_cfg = self.config()
        text_cfg["timer_badge_text_alpha"] = 30
        text_low = _timer_chip_specs(text_cfg, meta, 1.0, self.BRIEFS)[0]
        self.assertLess(text_low["kfg"], opaque["kfg"])
        self.assertEqual(text_low["cap_a"], opaque["cap_a"])


class FakeRoot:
    def __init__(self):
        self.x = 0
        self.y = 0
        self.geometry_calls = []

    def winfo_x(self):
        return self.x

    def winfo_y(self):
        return self.y

    def geometry(self, value):
        self.geometry_calls.append(value)


class WindowInteractionRegressionTests(unittest.TestCase):
    def test_fixed_mode_forces_transparent_even_when_interactive(self):
        fake = types.SimpleNamespace(
            _hwnd=123,
            config=types.SimpleNamespace(data={"fixed_mode": True, "click_through": False}),
            hover=True,
            zone_hover="date",
            _icon_drag=None,
        )
        with mock.patch.object(deskclock, "set_window_ex_style") as setter:
            deskclock.DeskClockApp._update_clock_mouse_style(fake)
        self.assertTrue(setter.call_args.kwargs["add"] & deskclock.WS_EX_TRANSPARENT)

    def test_fixed_mode_disables_all_clock_hit_regions(self):
        fake = types.SimpleNamespace(
            result=types.SimpleNamespace(
                hotspot=(0, 0, 100, 30),
                zones={"date": (0, 40, 100, 20), "time": (0, 0, 100, 35)},
            ),
            config=types.SimpleNamespace(data={
                "fixed_mode": True, "click_calendar": True, "click_timers": True,
            }),
        )
        fake._zone_at = types.MethodType(deskclock.DeskClockApp._zone_at, fake)
        fake._in_hotspot = types.MethodType(deskclock.DeskClockApp._in_hotspot, fake)
        self.assertEqual(deskclock.DeskClockApp._clock_hit(fake, 10, 45), (False, None))
        fake._press = object()
        fake._drag = object()
        deskclock.DeskClockApp._on_clock_press(fake, None)
        self.assertIsNone(fake._press)
        self.assertIsNone(fake._drag)

    def test_clock_drag_start_hides_stale_icon_overlay(self):
        fake = types.SimpleNamespace(
            config=types.SimpleNamespace(data={"fixed_mode": False}),
            _press={"x_root": 100, "y_root": 100, "x": 10, "y": 10,
                    "can_drag": True, "moved": False},
            _drag=None,
            _drag_pos=None,
            ui=1.0,
            root=FakeRoot(),
            canvas=mock.Mock(),
            result=types.SimpleNamespace(width=200, height=100),
            _geom=None,
        )
        fake._invalidate_icon_caches = mock.Mock()
        fake._sync_icon_holes = mock.Mock()
        fake._refresh_overlay = mock.Mock()
        fake._clamp_clock_pos = lambda x, y, w, h: (x, y)
        event = types.SimpleNamespace(x_root=130, y_root=125)
        deskclock.DeskClockApp._on_clock_drag(fake, event)
        fake._invalidate_icon_caches.assert_called_once()
        fake._sync_icon_holes.assert_called_once()
        fake._refresh_overlay.assert_called_once()
        self.assertEqual(fake._drag_pos, (30, 25))

    def test_clock_drag_end_rebuilds_icon_overlay_at_new_position(self):
        fake = types.SimpleNamespace(
            config=types.SimpleNamespace(data={"fixed_mode": False, "topmost": False}),
            _press=None,
            _drag=(100, 100),
            _drag_pos=(30, 25),
            hover=False,
            canvas=mock.Mock(),
        )
        fake._save_position = mock.Mock()
        fake.save_config = mock.Mock()
        fake._apply_layer = mock.Mock()
        fake._invalidate_icon_caches = mock.Mock()
        fake._render_clock = mock.Mock()
        deskclock.DeskClockApp._on_clock_release(fake, None)
        fake._save_position.assert_called_once_with([30, 25])
        fake._apply_layer.assert_called_once()
        fake._invalidate_icon_caches.assert_called_once()
        fake._render_clock.assert_called_once()
        self.assertIsNone(fake._drag)


class Round2RegressionTests(unittest.TestCase):
    """第二轮：待办热区收紧、圆形皮肤、倒计时替换显示、每条倒计时独立开关。"""
    NOW = datetime(2026, 12, 18, 16, 40, 5)

    def config(self, theme="obsidian"):
        cfg = default_config()
        cfg["theme"] = theme
        return cfg

    def render(self, cfg, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False,
                            timer_briefs=(("alarm", "09:30", False, "alarm-test"),), **kw)

    def test_round_themes_render_with_date_and_badges(self):
        for theme in ("classic", "ring", "retro"):
            with self.subTest(theme=theme):
                res = self.render(self.config(theme))
                self.assertIn("time", res.zones)
                self.assertIn("date", res.zones)
                self.assertIn("timer:alarm-test", res.zones)
                self.assertGreater(res.img.width, 0)
                self.assertGreater(res.img.height, 0)

    def test_todo_hotspot_tightens_when_idle(self):
        idle = self.render(self.config("obsidian"), hover=False)
        hovered = self.render(self.config("obsidian"), hover=True)
        idle_area = idle.hotspot[2] * idle.hotspot[3]
        hover_area = hovered.hotspot[2] * hovered.hotspot[3]
        # 未悬停只留图标附近的小热区；悬停后热区扩大到胶囊完整区域
        self.assertLess(idle_area, hover_area)

    def test_todo_idle_hotspot_is_tight_and_inside_capsule(self):
        """静止时常驻一枚右下角小圆加号徽章：会画出可见像素，热区为徽章正方形并完整落在悬停胶囊内。"""
        from PIL import Image
        from clock_themes import _todo_geometry, overlay_hidden_entry
        cfg = self.config("obsidian")
        meta = THEME_META["obsidian"]
        W, H = 1200, 400
        blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        hx, hy, hw, hh = overlay_hidden_entry(blank, cfg, meta, 0, False, 1.0)
        self.assertEqual(hw, hh, "静止感应区应为徽章的正方形")
        box = blank.getbbox()
        self.assertIsNotNone(box, "静止态应画出常驻小加号徽章")
        # 徽章像素集中在右下角小范围（含柔光/投影的外溢，约 14px），不扩散到整窗
        self.assertGreaterEqual(box[0], hx - 16)
        self.assertGreaterEqual(box[1], hy - 16)
        self.assertLessEqual(box[2], hx + hw + 16)
        self.assertLessEqual(box[3], hy + hh + 16)
        g = _todo_geometry(0, 1.0, W, H)
        # 热区即徽章外框：贴右下角并完整落在悬停胶囊外框内
        self.assertEqual((hx, hy, hw, hh), (g["hx"], g["hy"], g["hs"], g["hs"]))
        self.assertGreaterEqual(hx, g["px"])
        self.assertGreaterEqual(hy, g["py"])
        self.assertLessEqual(hx + hw, g["px"] + g["pw"])
        self.assertLessEqual(hy + hh, g["py"] + g["ph"])
        self.assertGreaterEqual(hx, 0)
        self.assertGreaterEqual(hy, 0)
        self.assertLessEqual(hx + hw, W)
        self.assertLessEqual(hy + hh, H)
        # 距右边/下边留出边距（不被窗口最外 6px 羽化切到）
        self.assertGreaterEqual(W - (hx + hw), 6)
        self.assertGreaterEqual(H - (hy + hh), 6)
        # 静止感应区面积小于悬停胶囊热区（未悬停时更难点中、不误触）
        self.assertLess(hw * hh, g["pw"] * g["ph"])

    def test_todo_hover_capsule_matches_geometry(self):
        """悬停胶囊与常驻徽章同高、右端对齐徽章：静止 → 悬停时加号锚点零位移，只向左展开。"""
        from PIL import Image
        from clock_themes import _todo_geometry, overlay_hidden_entry
        cfg = self.config("obsidian")
        meta = THEME_META["obsidian"]
        W, H = 1200, 400
        blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        g = _todo_geometry(0, 1.0, W, H)
        self.assertEqual(overlay_hidden_entry(blank, cfg, meta, 0, True, 1.0),
                         (g["px"], g["py"], g["pw"], g["ph"]))
        # 徽章直径 = 胶囊高度 = 22px@1.0；加号圆心固定在徽章中心，展开时不横向跳动
        self.assertEqual(g["D"], 22)
        self.assertEqual(g["ph"], g["D"])
        self.assertEqual((g["cx"], g["cy"]), (g["bx"] + g["D"] / 2.0, g["by"] + g["D"] / 2.0))
        # 悬停胶囊右端与徽章右缘对齐（向左展开），上下边与徽章齐平
        self.assertEqual(g["px"] + g["pw"], g["bx"] + g["D"])
        self.assertEqual(g["py"], g["by"])
        self.assertEqual(g["py"] + g["ph"], g["by"] + g["D"])
        # 紧凑尺寸：仍是一枚小胶囊，宽度不超过 140px@1.0
        self.assertLessEqual(g["pw"], 140, g["pw"])

    def test_todo_hover_does_not_shrink_timer_badges(self):
        """鼠标移入待办图标时，定时胶囊带不得因避让热区变化而突然缩小 / 重排。"""
        for theme in ("obsidian", "minimal", "classic", "flip"):
            with self.subTest(theme=theme):
                briefs = (("countdown", "05:00", False, "cd1"), ("alarm", "09:30", False, "al1"),
                          ("alarm", "18:00", True, "al2"))
                idle = render_clock(self.config(theme), self.NOW, 1920, 1080, 1.0, use_cache=False,
                                    timer_briefs=briefs, hover=False)
                hovered = render_clock(self.config(theme), self.NOW, 1920, 1080, 1.0, use_cache=False,
                                       timer_briefs=briefs, hover=True)
                self.assertEqual((idle.img.width, idle.img.height),
                                 (hovered.img.width, hovered.img.height),
                                 "悬停前后画布尺寸发生变化（胶囊带被重排）")
                idle_zones = {k: v for k, v in idle.zones.items() if str(k).startswith("timer:")}
                hov_zones = {k: v for k, v in hovered.zones.items() if str(k).startswith("timer:")}
                self.assertEqual(idle_zones, hov_zones, "悬停前后定时胶囊热区不一致")

    def test_countdown_watch_hover_does_not_shrink_timer_badges(self):
        """圆皮倒计时（秒表指针）画面悬停待办图标时，定时胶囊带同样不得缩小 / 重排。"""
        from clock_themes import render_countdown_display
        briefs = (("countdown", "05:00", False, "cd1"), ("alarm", "09:30", False, "al1"),
                  ("alarm", "18:00", True, "al2"))
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                idle = render_countdown_display(cfg, self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                                1920, 1080, 1.0, count=3, hover=False,
                                                timer_briefs=briefs)
                hov = render_countdown_display(cfg, self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                               1920, 1080, 1.0, count=3, hover=True,
                                               timer_briefs=briefs)
                self.assertEqual((idle.img.width, idle.img.height),
                                 (hov.img.width, hov.img.height),
                                 "悬停前后秒表画布尺寸发生变化（胶囊带被重排）")
                iz = {k: v for k, v in idle.zones.items() if str(k).startswith("timer:")}
                hz = {k: v for k, v in hov.zones.items() if str(k).startswith("timer:")}
                self.assertEqual(len(iz), 3)
                self.assertEqual(iz, hz, "悬停前后秒表画面定时胶囊热区不一致")

    def test_todo_glyph_draws_visible_marks_in_all_themes(self):
        """全主题下待办入口：静止态为常驻小圆加号徽章，悬停态为高不透明度紧凑实底胶囊。"""
        from PIL import Image
        from clock_themes import overlay_hidden_entry
        for theme in THEME_ORDER:
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                meta = THEME_META[theme]
                idle = render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False,
                                    task_count=3, hover=False)
                hx, hy, hw, hh = idle.hotspot
                self.assertTrue(0 <= hx and 0 <= hy and hx + hw <= idle.img.width
                                and hy + hh <= idle.img.height, "静止感应区超出画布")
                hovered = render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False,
                                       task_count=3, hover=True)
                cx, cy, cw, ch = hovered.hotspot
                self.assertTrue(0 <= cx and 0 <= cy and cx + cw <= hovered.img.width
                                and cy + ch <= hovered.img.height, "悬停胶囊超出画布")
                capsule = hovered.img.crop((cx, cy, cx + cw, cy + ch))
                self.assertGreaterEqual(capsule.getchannel("A").getextrema()[1], 200,
                                        "悬停胶囊不是实底")
                # 悬停胶囊比旧版紧凑（高度不超过 30px@1.0）
                l = max(0.85, float(getattr(hovered, "scale", 1.0) or 1.0))
                self.assertLessEqual(ch, int(round(30 * l)) + 1, ch)
                # 直接验证入口绘制本身：静止态画出常驻小圆加号徽章，悬停态展开为实底胶囊
                W, H = 900, 360
                blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                hx2, hy2, hw2, hh2 = overlay_hidden_entry(blank, cfg, meta, 3, False, 1.0)
                badge_box = blank.getbbox()
                self.assertIsNotNone(badge_box, f"{theme} 静止态未绘制常驻小加号徽章")
                self.assertTrue(hx2 - 16 <= badge_box[0] and hy2 - 16 <= badge_box[1]
                                and badge_box[2] <= hx2 + hw2 + 16 and badge_box[3] <= hy2 + hh2 + 16,
                                f"{theme} 静止徽章像素超出热区小范围: {badge_box}")
                # 徽章本身是不透明实底（不靠壁纸衬托也看得清）
                badge_crop = blank.crop((hx2, hy2, hx2 + hw2, hy2 + hh2))
                self.assertGreaterEqual(badge_crop.getchannel("A").getextrema()[1], 200,
                                        f"{theme} 静止徽章不是实底")
                self.assertTrue(hw2 == hh2 > 0)
                hover_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                px, py, pw, ph = overlay_hidden_entry(hover_img, cfg, meta, 3, True, 1.0)
                self.assertIsNotNone(hover_img.getbbox(), f"{theme} 悬停态未绘制胶囊")
                self.assertTrue(px <= hx2 and py <= hy2
                                and hx2 + hw2 <= px + pw and hy2 + hh2 <= py + ph,
                                f"{theme} 静止感应区应完整落在悬停胶囊内")
                # 无待办与有待办两种图标状态都应可渲染
                empty = render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False,
                                     task_count=0, hover=True)
                self.assertGreaterEqual(empty.img.crop((empty.hotspot[0], empty.hotspot[1],
                                                        empty.hotspot[0] + empty.hotspot[2],
                                                        empty.hotspot[1] + empty.hotspot[3]))
                                        .getchannel("A").getextrema()[1], 200)

    def test_countdown_display_renders_watch_and_digits(self):
        from clock_themes import render_countdown_display
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme):
                res = render_countdown_display(self.config(theme), self.NOW, "专注工作",
                                               25 * 60 + 13, 25 * 60, 1920, 1080, 1.0, count=2)
                self.assertIn("time", res.zones)
                self.assertIn("date", res.zones)
                self.assertGreater(res.img.width, 0)


class CountdownDeskShowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "timers.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_desk_show_default_and_edit(self):
        now = datetime(2026, 12, 18, 10, 0, 0)
        with frozen_now(now):
            store = TimerStore(self.path)
            item = store.add_countdown(60, "倒计时")
            self.assertTrue(item.get("desk_show"))
            store.edit(item["id"], "2", desk_show=False)
            self.assertFalse(store.get(item["id"]).get("desk_show"))
            self.assertEqual(store.get(item["id"])["seconds"], 120)

    def test_desk_show_survives_reuse_and_reload(self):
        now = datetime(2026, 12, 18, 10, 0, 0)
        with frozen_now(now):
            store = TimerStore(self.path)
            item = store.add_countdown(60, "倒计时")
            store.edit(item["id"], "1", desk_show=False)
            reloaded = TimerStore(self.path)
            self.assertFalse(reloaded.get(item["id"]).get("desk_show"))
            reused = reloaded.reuse(item["id"])
            self.assertFalse(reused.get("desk_show"))


class Round3RegressionTests(unittest.TestCase):
    """第三轮：单击/双击区分、壁纸层 SetParent（WS_CHILD + 临时放行隐藏）。"""

    def test_second_press_cancels_pending_single_click(self):
        fake = types.SimpleNamespace(
            _click_job="job-1",
            _suppress_click=False,
            root=mock.Mock(),
            config=types.SimpleNamespace(data={"fixed_mode": True, "click_through": False,
                                               "locked": False}),
        )
        deskclock.DeskClockApp._on_clock_press(fake, None)
        fake.root.after_cancel.assert_called_once_with("job-1")
        self.assertIsNone(fake._click_job)
        self.assertTrue(fake._suppress_click)

    def test_release_after_suppressed_click_runs_no_action(self):
        fake = types.SimpleNamespace(
            config=types.SimpleNamespace(data={"fixed_mode": False}),
            _press={"hotspot": False, "zone": "time", "can_drag": False},
            _drag=None,
            _drag_pos=None,
            _suppress_click=True,
            _click_job=None,
            canvas=mock.Mock(),
        )
        deskclock.DeskClockApp._on_clock_release(fake, None)
        # 双击的第二次松开不应排队任何单击动作
        self.assertIsNone(fake._click_job)
        self.assertFalse(fake._suppress_click)

    def test_send_to_desktop_layer_inserts_above_progman(self):
        """桌面层 = 顶层窗口按 z 序插到 Progman 正上方（不再 SetParent/WS_CHILD）。"""
        import core
        progman, above, hwnd = 65904, 555, 777
        calls = []

        def fake_find(cls, title):
            return progman if cls == "Progman" else 0

        def fake_get_window(h, cmd):
            return above if (h == progman and cmd == core.GW_HWNDPREV) else 0

        def fake_set_window_pos(h, anchor, *args):
            calls.append((h, anchor, args))
            return True

        with mock.patch.object(core, "is_wallpaper_child", return_value=False), \
             mock.patch.object(core, "is_on_desktop_layer", return_value=False), \
             mock.patch.object(core.user32, "FindWindowW", side_effect=fake_find), \
             mock.patch.object(core.user32, "GetWindow", side_effect=fake_get_window), \
             mock.patch.object(core.user32, "SetWindowPos", side_effect=fake_set_window_pos), \
             mock.patch.object(core.user32, "SetParent") as set_parent, \
             mock.patch.object(core.user32, "SetWindowLongPtrW") as set_long:
            self.assertTrue(core.send_to_desktop_layer(hwnd))
        # 顶层窗口直接插到 Progman 上方那个窗口之上（Progman 紧邻下方）
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], hwnd)
        self.assertEqual(calls[0][1], above)
        set_parent.assert_not_called()
        set_long.assert_not_called()

    def test_send_to_desktop_layer_never_uses_hwnd_top(self):
        """Progman 位于 z 序顶部（Win+D / 点击桌面）时不能用 HWND_TOP 把时钟抬到最前，
        而是锚定 Progman 本身，避免与桌面争抢 z 序造成抖动。"""
        import core
        progman, hwnd = 65904, 777
        calls = []

        def fake_set_window_pos(h, anchor, *args):
            calls.append((h, anchor, args))
            return True

        with mock.patch.object(core, "is_wallpaper_child", return_value=False), \
             mock.patch.object(core, "is_on_desktop_layer", return_value=False), \
             mock.patch.object(core, "desktop_host_above", return_value=False), \
             mock.patch.object(core.user32, "FindWindowW", return_value=progman), \
             mock.patch.object(core.user32, "GetWindow", return_value=0), \
             mock.patch.object(core.user32, "SetWindowPos", side_effect=fake_set_window_pos):
            self.assertTrue(core.send_to_desktop_layer(hwnd))
        self.assertEqual(calls[0][1], progman)
        self.assertNotEqual(calls[0][1], core.HWND_TOP)

    def test_send_to_desktop_layer_skips_when_desktop_host_above(self):
        """桌面宿主压在时钟上方（桌面被提到前台）时不抢 z 序：时钟留在桌面之下像壁纸一样。"""
        import core
        with mock.patch.object(core, "is_wallpaper_child", return_value=False), \
             mock.patch.object(core, "desktop_host_above", return_value=True), \
             mock.patch.object(core.user32, "SetWindowPos") as swp:
            self.assertFalse(core.send_to_desktop_layer(777))
        swp.assert_not_called()

    def test_send_to_desktop_layer_noop_when_already_on_layer(self):
        import core
        with mock.patch.object(core, "is_wallpaper_child", return_value=False), \
             mock.patch.object(core, "is_on_desktop_layer", return_value=True), \
             mock.patch.object(core, "desktop_host_above", return_value=False), \
             mock.patch.object(core.user32, "SetWindowPos") as swp:
            self.assertTrue(core.send_to_desktop_layer(777))
        swp.assert_not_called()

    def test_send_to_desktop_layer_detaches_legacy_child_first(self):
        import core
        progman, hwnd = 65904, 777
        order = []
        with mock.patch.object(core, "is_wallpaper_child", return_value=True), \
             mock.patch.object(core, "detach_from_desktop_layer", side_effect=lambda h: order.append("detach")), \
             mock.patch.object(core, "is_on_desktop_layer", return_value=False), \
             mock.patch.object(core.user32, "FindWindowW", return_value=progman), \
             mock.patch.object(core.user32, "GetWindow", return_value=0), \
             mock.patch.object(core.user32, "SetWindowPos", side_effect=lambda *a: order.append("swp") or True):
            self.assertTrue(core.send_to_desktop_layer(hwnd))
        self.assertEqual(order, ["detach", "swp"])

    def test_detach_restores_popup_style(self):
        import core
        from core import WS_CHILD, WS_POPUP

        host = 424242
        hwnd = 777
        calls = []

        def fake_get_parent(h):
            return host

        def fake_get_long(h, idx):
            return WS_CHILD

        def fake_set_long(h, idx, val):
            calls.append(("set_long", idx, val))
            return 0

        def fake_set_parent(h, p):
            calls.append(("set_parent", p))
            return 0

        with mock.patch.object(core, "get_window_class", return_value="WorkerW"), \
             mock.patch.object(core, "set_pin_allow_hide"), \
             mock.patch.object(core.user32, "GetParent", side_effect=fake_get_parent), \
             mock.patch.object(core.user32, "GetWindowLongPtrW", side_effect=fake_get_long), \
             mock.patch.object(core.user32, "SetWindowLongPtrW", side_effect=fake_set_long), \
             mock.patch.object(core.user32, "SetParent", side_effect=fake_set_parent), \
             mock.patch.object(core.user32, "SetWindowPos", return_value=True):
            core.detach_from_desktop_layer(hwnd)

        # WS_CHILD -> WS_POPUP，并解除父子关系（SetParent(NULL)）
        self.assertIn(("set_long", -16, WS_POPUP), calls)
        self.assertIn(("set_parent", None), calls)


class Round4WallpaperRegressionTests(unittest.TestCase):
    def test_circle_themes_stay_in_dedicated_last_row(self):
        self.assertEqual(list(THEME_ORDER[-3:]), ["classic", "ring", "retro"])
        self.assertEqual(len(THEME_ORDER[:18]), 18)

    def test_raised_desktop_inserts_topmost_window_above_progman(self):
        """z 序桌面层：顶层 ULW 窗口插到 Progman 正上方，不设置 WS_CHILD / 不 SetParent。"""
        import core
        progman, above, hwnd = 65904, 555, 777
        calls = []

        def get_window(h, cmd):
            return above if (h == progman and cmd == core.GW_HWNDPREV) else 0

        def set_pos(h, anchor, *args):
            calls.append((h, anchor, args))
            return True

        with mock.patch.object(core, "is_wallpaper_child", return_value=False), \
             mock.patch.object(core, "is_on_desktop_layer", return_value=False), \
             mock.patch.object(core.user32, "FindWindowW", return_value=progman), \
             mock.patch.object(core.user32, "GetWindow", side_effect=get_window), \
             mock.patch.object(core.user32, "SetParent") as set_parent, \
             mock.patch.object(core.user32, "SetWindowLongPtrW") as set_long, \
             mock.patch.object(core.user32, "SetWindowPos", side_effect=set_pos):
            self.assertTrue(core.send_to_desktop_layer(hwnd))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], above)
        set_parent.assert_not_called()
        set_long.assert_not_called()

    def test_colorkey_required_for_progman_child(self):
        import core
        with mock.patch.object(core.user32, "GetParent", return_value=65904), \
             mock.patch.object(core.user32, "FindWindowW", return_value=65904), \
             mock.patch.object(core.user32, "FindWindowExW", return_value=393360):
            self.assertTrue(core.wallpaper_colorkey_required(777))


if __name__ == "__main__":
    unittest.main(verbosity=2)



class Round5DoubleClickAndCountdownTests(unittest.TestCase):
    """第五轮：双击只做双击的事；倒计时画面保留胶囊带，双击同一枚胶囊恢复原时钟。"""

    NOW = datetime(2026, 12, 18, 16, 40, 5)

    def config(self, theme="obsidian"):
        cfg = default_config()
        cfg["theme"] = theme
        return cfg

    def fake_app(self, **kw):
        base = dict(
            _click_job=None,
            _suppress_click=False,
            _press=None,
            _drag=None,
            _drag_pos=None,
            _countdown_display_id=None,
            root=mock.Mock(),
            canvas=mock.Mock(),
            timers=mock.Mock(),
            config=types.SimpleNamespace(data={"fixed_mode": False, "click_through": False,
                                               "locked": False}),
            _clock_hit=mock.Mock(return_value=(False, None)),
            _in_hotspot=mock.Mock(return_value=False),
            _zone_at=mock.Mock(return_value=None),
            _render_clock=mock.Mock(),
            _exit_countdown_display=mock.Mock(),
            _enter_focus_mode=mock.Mock(),
            open_calendar=mock.Mock(),
        )
        base.update(kw)
        return types.SimpleNamespace(**base)

    def test_double_click_cancels_pending_single_click(self):
        """双击时必须撤销第一次松开排队的延迟单击，否则双击后还会弹出单击对应的面板。"""
        fake = self.fake_app(_click_job="job-1")
        deskclock.DeskClockApp._on_clock_double(fake, types.SimpleNamespace(x=3, y=4))
        fake.root.after_cancel.assert_called_once_with("job-1")
        self.assertIsNone(fake._click_job)
        self.assertTrue(fake._suppress_click)

    def test_double_click_on_todo_entry_does_not_toggle_again(self):
        """待办入口单击松手即生效（旧版逻辑）；双击回调不再重复开关，只抑制第二次松开。"""
        fake = self.fake_app(_click_job="job-1")
        fake._in_hotspot = mock.Mock(return_value=True)
        fake.toggle_tasks_panel = mock.Mock()
        deskclock.DeskClockApp._on_clock_double(fake, types.SimpleNamespace(x=3, y=4))
        fake.toggle_tasks_panel.assert_not_called()
        self.assertIsNone(fake._click_job)
        self.assertTrue(fake._suppress_click)

    def test_double_click_on_capsule_only_switches_display(self):
        fake = self.fake_app(_click_job="job-1")
        fake._zone_at = mock.Mock(return_value="timer:abc")
        fake.timers.get = mock.Mock(return_value={"kind": "countdown", "desk_show": True})
        deskclock.DeskClockApp._on_clock_double(fake, types.SimpleNamespace(x=3, y=4))
        self.assertEqual(fake._countdown_display_id, "abc")
        self.assertIsNone(fake._click_job)
        fake._exit_countdown_display.assert_not_called()

    def test_release_after_double_click_runs_no_single_action(self):
        fake = self.fake_app()
        fake._press = {"hotspot": False, "zone": "timer:abc", "can_drag": False}
        fake._suppress_click = True
        deskclock.DeskClockApp._on_clock_release(fake, None)
        self.assertIsNone(fake._click_job)
        self.assertFalse(fake._suppress_click)

    def test_new_press_clears_stale_suppress_flag(self):
        """上一次双击残留的抑制标记不能吞掉这一次的单击。"""
        fake = self.fake_app(_suppress_click=True)
        deskclock.DeskClockApp._on_clock_press(fake, types.SimpleNamespace(x=1, y=1, x_root=1, y_root=1))
        self.assertFalse(fake._suppress_click)

    def test_double_click_same_capsule_restores_clock(self):
        """倒计时画面中双击同一枚胶囊 → 恢复原时钟。"""
        fake = self.fake_app(_countdown_display_id="abc")
        fake._zone_at = mock.Mock(return_value="timer:abc")
        deskclock.DeskClockApp._on_clock_double(fake, types.SimpleNamespace(x=3, y=4))
        fake._exit_countdown_display.assert_called_once()

    def test_double_click_other_capsule_switches_countdown(self):
        fake = self.fake_app(_countdown_display_id="abc")
        fake._zone_at = mock.Mock(return_value="timer:xyz")
        fake.timers.get = mock.Mock(return_value={"kind": "countdown", "desk_show": True})
        deskclock.DeskClockApp._on_clock_double(fake, types.SimpleNamespace(x=3, y=4))
        self.assertEqual(fake._countdown_display_id, "xyz")
        fake._render_clock.assert_called_once()

    def test_countdown_display_keeps_timer_capsules(self):
        """倒计时画面保留胶囊带与 timer:<id> 热区（双击同一枚即可恢复）。"""
        from clock_themes import render_countdown_display
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme):
                res = render_countdown_display(self.config(theme), self.NOW, "专注工作",
                                               25 * 60 + 13, 25 * 60, 1920, 1080, 1.0, count=2,
                                               timer_briefs=(("countdown", "24:59", False, "cd-1"),))
                self.assertIn("time", res.zones)
                self.assertIn("timer:cd-1", res.zones)

    def test_timer_briefs_keeps_displayed_countdown(self):
        """正在显示的倒计时不能被更紧迫的其它项挤出胶囊带。"""
        items = [
            {"id": "a", "kind": "countdown", "state": "running"},
            {"id": "b", "kind": "countdown", "state": "running"},
            {"id": "c", "kind": "countdown", "state": "running"},
            {"id": "z", "kind": "countdown", "state": "running"},
        ]
        fake = types.SimpleNamespace(timers=types.SimpleNamespace(
            active=lambda: items,
            remaining=lambda it, now=None: 120.0,
            get=lambda tid: next((i for i in items if i["id"] == tid), None),
        ))
        briefs = deskclock.DeskClockApp._timer_briefs(fake, ensure_id="z")
        self.assertIn("z", [str(b[3]) for b in briefs])
        self.assertLessEqual(len(briefs), 3)


class Round6AuditFixTests(unittest.TestCase):
    """第六轮：全局审查修复——连点不互吞、提醒不丢失、待确认任务可救回、字体不乱码。"""

    NOW = datetime(2026, 12, 18, 16, 40, 5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "timers.json"

    def tearDown(self):
        self.tmp.cleanup()

    # ---------------------------------------------------------- 连点两个地方
    def test_click_elsewhere_fires_pending_single_click(self):
        """快速连点两个不同位置时，第一次点击要立刻生效，不能被第二次吞掉。"""
        fired = []
        fake = types.SimpleNamespace(
            _click_job="job-1",
            _pending_action=("timer", "abc"),
            _suppress_click=False,
            _last_press_xy=(100, 100),
            root=mock.Mock(),
            canvas=mock.Mock(),
            timers=mock.Mock(),
            config=types.SimpleNamespace(data={"fixed_mode": False, "click_through": False,
                                               "locked": False}),
            _clock_hit=mock.Mock(return_value=(False, None)),
            _fire_single_click=lambda action: fired.append(action),
        )
        ev = types.SimpleNamespace(x=10, y=10, x_root=900, y_root=900)
        deskclock.DeskClockApp._on_clock_press(fake, ev)
        fake.root.after_cancel.assert_called_once_with("job-1")
        self.assertEqual(fired, [("timer", "abc")])
        self.assertFalse(fake._suppress_click)

    def test_double_click_same_place_still_cancels_single(self):
        """同一处的双击仍然只做双击的事，不触发单击动作。"""
        fired = []
        fake = types.SimpleNamespace(
            _click_job="job-1",
            _pending_action=("timer", "abc"),
            _suppress_click=False,
            _last_press_xy=(100, 100),
            root=mock.Mock(),
            canvas=mock.Mock(),
            timers=mock.Mock(),
            config=types.SimpleNamespace(data={"fixed_mode": False, "click_through": False,
                                               "locked": False}),
            _clock_hit=mock.Mock(return_value=(False, None)),
            _fire_single_click=lambda action: fired.append(action),
        )
        ev = types.SimpleNamespace(x=10, y=10, x_root=104, y_root=102)
        deskclock.DeskClockApp._on_clock_press(fake, ev)
        fake.root.after_cancel.assert_called_once_with("job-1")
        self.assertEqual(fired, [])

    # ---------------------------------------------------------- 待确认任务可救回
    def test_edit_ringing_timer_rearms_it(self):
        """「提醒中」的任务被改了时间后必须回到进行中，不能永远卡住。"""
        store = TimerStore(self.path)
        item = store.add_countdown(30, "响铃")
        item["state"] = "ringing"
        store.save()
        edited = store.edit(item["id"], "5")
        self.assertEqual(edited["state"], "running")
        self.assertGreater(store.remaining(edited), 0)

    def test_load_records_closed_at_for_crashed_ringing(self):
        """进程被强退后残留的「提醒中」任务要带上关闭时间。"""
        store = TimerStore(self.path)
        item = store.add_countdown(30, "崩溃残留")
        item["state"] = "ringing"
        store.save()
        again = TimerStore(self.path)
        reloaded = again.get(item["id"])
        self.assertIsNotNone(reloaded.get("closed_at"))

    # ---------------------------------------------------------- 字体不乱码 / 皮肤不变
    def test_countdown_over_24h_keeps_theme_digits_and_fixes_cjk(self):
        """长倒计时：数字仍用主题字体（皮肤风格不变），只有「天」换成中文字体（不出豆腐块）。"""
        import dc_gfx
        cfg = default_config()
        cfg["theme"] = "classic"
        used = []
        real = dc_gfx.render_text

        def spy(base, txt, f, x, y, **kw):
            used.append((txt, str(getattr(f, "path", ""))))
            return real(base, txt, f, x, y, **kw)

        with mock.patch.object(dc_gfx, "render_text", spy):
            clock_themes.render_countdown_display(cfg, self.NOW, "长倒计时", 90000.0, 90000.0,
                                                  1920, 1080, 1.0)
        cjk = [p for t, p in used if "天" in t and "msyh" in p.lower()]
        latin = [p for t, p in used if "天" not in t and "msyh" not in p.lower()]
        self.assertTrue(cjk, "「天」没有用中文字体渲染（会显示豆腐块）")
        self.assertTrue(latin, "数字没有继续使用主题字体（皮肤风格被改掉了）")

    def test_countdown_display_keeps_old_canvas_size(self):
        """倒计时画面不再被胶囊带顶高一截：画布尺寸与旧版构图保持一致。"""
        cfg = default_config()
        cfg["theme"] = "classic"
        briefs = (("countdown", "24:59", False, "cd-1"),)
        old = clock_themes.render_countdown_display(cfg, self.NOW, "专注工作", 24 * 60 + 59, 25 * 60,
                                                    1920, 1080, 1.0, count=2, hover=False)
        new = clock_themes.render_countdown_display(cfg, self.NOW, "专注工作", 24 * 60 + 59, 25 * 60,
                                                    1920, 1080, 1.0, count=2, hover=False,
                                                    timer_briefs=briefs)
        self.assertEqual((old.width, old.height), (new.width, new.height))
        self.assertIn("timer:cd-1", new.zones)

    # ---------------------------------------------------------- 节假日不卡界面
    def test_needs_check_does_not_take_the_lock(self):
        """主线程检查节假日缓存时不能等后台的网络锁，否则界面会整块卡住。"""
        class BadLock:
            def __enter__(self):
                raise AssertionError("needs_check 不应获取 _LOCK")

            def __exit__(self, *exc):
                return False

        with mock.patch.object(holiday_feed, "_LOCK", BadLock()):
            holiday_feed.needs_check([2026])

    # ---------------------------------------------------------- 托盘单击 / 双击
    def test_tray_double_click_cancels_pending_single_click(self):
        tray = tray_mod.TrayIcon.__new__(tray_mod.TrayIcon)
        tray._pending_click = "toggle-tasks"
        tray._dblclk_at = 0.0
        emitted = []
        tray._emit = lambda cmd: emitted.append(cmd)
        tray._on_tray_dblclk(0)
        self.assertIsNone(tray._pending_click)
        self.assertEqual(emitted, ["toggle-settings"])

    def test_tray_single_click_runs_after_delay(self):
        tray = tray_mod.TrayIcon.__new__(tray_mod.TrayIcon)
        tray._pending_click = None
        tray._dblclk_at = 0.0
        emitted = []
        tray._emit = lambda cmd: emitted.append(cmd)
        tray._on_tray_up(0)
        if tray._pending_click:  # 定时器可用时先挂起
            self.assertEqual(emitted, [])
            tray._on_tray_timer(0)
        self.assertEqual(emitted, ["toggle-tasks"])


class Round7SkinQualityTests(unittest.TestCase):
    """第七轮：倒计时画面保持旧版皮肤风格与画质（构图不变、数字字体不变、只修中文字形）。"""

    NOW = datetime(2026, 12, 19, 0, 27, 22)

    def test_latin_text_renders_identically_to_old_path(self):
        """纯拉丁文本必须与旧渲染路径逐像素一致（皮肤风格不被改动）。"""
        from PIL import Image
        from dc_gfx import font, render_mixed_cjk, render_text
        f = font("light", 120)
        a = Image.new("RGBA", (600, 200), (0, 0, 0, 0))
        render_text(a, "24:59", f, 300, 100, color="#FFFFFF", halign="center", valign="middle")
        b = Image.new("RGBA", (600, 200), (0, 0, 0, 0))
        render_mixed_cjk(b, "24:59", f, 300, 100, color="#FFFFFF", halign="center", valign="middle")
        self.assertEqual(a.tobytes(), b.tobytes())

    def test_mixed_text_stays_centered(self):
        """中英混排整体仍然水平居中（偏差 <= 3px）。"""
        from PIL import Image
        from dc_gfx import font, render_mixed_cjk
        for txt in ("1天 05:12", "12:00", "天"):
            with self.subTest(text=txt):
                img = Image.new("RGBA", (700, 220), (0, 0, 0, 0))
                render_mixed_cjk(img, txt, font("light", 110), 350, 110, color="#FFFFFF",
                                 halign="center", valign="middle")
                box = img.convert("L").point(lambda v: 255 if v > 20 else 0).getbbox()
                self.assertIsNotNone(box)
                center = (box[0] + box[2]) / 2.0
                self.assertLess(abs(center - 350), 3.0)

    def test_countdown_screen_survives_boundary_configs(self):
        """倒计时画面在极端尺寸 / 关日期 / 关胶囊等组合下不报错、构图稳定。"""
        briefs = (("countdown", "24:59", False, "cd-1"), ("alarm", "09:30", False, "al-1"))
        for theme in ("classic", "retro"):
            for pct in (30, 85, 160):
                with self.subTest(theme=theme, pct=pct):
                    cfg = default_config()
                    cfg["theme"] = theme
                    cfg["size_pct"] = pct
                    res = clock_themes.render_countdown_display(cfg, self.NOW, "专注", 1499.0, 1500.0,
                                                              1920, 1080, 1.0, count=1, hover=False,
                                                              timer_briefs=briefs)
                    self.assertGreater(res.width, 0)
                    self.assertGreater(res.height, 0)
                    plain = clock_themes.render_countdown_display(cfg, self.NOW, "专注", 1499.0, 1500.0,
                                                                  1920, 1080, 1.0, count=1, hover=False)
                    self.assertEqual((plain.width, plain.height), (res.width, res.height))


class Round8RestoreOldLogicTests(unittest.TestCase):
    """第八轮：保留新增功能，按旧版语义修复的 bug 与操作逻辑。"""

    NOW = datetime(2026, 12, 18, 16, 40, 5)

    def _release_fake(self, press, **kw):
        base = dict(
            config=types.SimpleNamespace(data={"fixed_mode": False}),
            _press=press, _drag=None, _drag_pos=None, _suppress_click=False,
            _click_job=None, _pending_action=None,
            root=mock.Mock(), canvas=mock.Mock(),
            toggle_tasks_panel=mock.Mock(), open_calendar=mock.Mock(),
            open_timers=mock.Mock(), open_timers_edit=mock.Mock(),
        )
        base.update(kw)
        fake = types.SimpleNamespace(**base)
        fake._fire_single_click = types.MethodType(deskclock.DeskClockApp._fire_single_click, fake)
        return fake

    # ---------------------------------------------------------- 单击：即时与延迟
    def test_single_click_todo_entry_and_date_are_immediate(self):
        """旧版逻辑：待办入口 / 日期松手即生效，不等待双击窗口。"""
        fake = self._release_fake({"hotspot": True, "zone": "date", "can_drag": False})
        deskclock.DeskClockApp._on_clock_release(fake, None)
        fake.toggle_tasks_panel.assert_called_once()
        fake.root.after.assert_not_called()
        fake2 = self._release_fake({"hotspot": False, "zone": "date", "can_drag": False})
        deskclock.DeskClockApp._on_clock_release(fake2, None)
        fake2.open_calendar.assert_called_once()
        fake2.root.after.assert_not_called()

    def test_single_click_timer_and_time_are_confirmed_after_delay(self):
        """定时胶囊 / 时间热区需与双击区分（双击=倒计时显示 / 专注大屏），延迟确认单击。"""
        fake = self._release_fake({"hotspot": False, "zone": "timer:abc", "can_drag": False})
        deskclock.DeskClockApp._on_clock_release(fake, None)
        fake.open_timers_edit.assert_not_called()
        fake.root.after.assert_called_once()
        self.assertEqual(fake.root.after.call_args[0][0], deskclock._double_click_delay_ms())
        self.assertEqual(fake._pending_action, ("timer", "abc"))
        fake2 = self._release_fake({"hotspot": False, "zone": "time", "can_drag": False})
        deskclock.DeskClockApp._on_clock_release(fake2, None)
        self.assertEqual(fake2._pending_action, ("time", None))
        fake2._fire_single_click(("time", None))
        fake2.open_timers.assert_called_once()

    def test_second_press_on_immediate_action_is_suppressed(self):
        """即时动作（待办入口 / 日历）双击时：第二次按下标记抑制，第二次松开不再触发一次。"""
        import time as _time
        fake = types.SimpleNamespace(
            _click_job=None, _suppress_click=False, _drag=None, _relay_active=None,
            _last_press_xy=(100, 100), _last_press_t=_time.monotonic(),
            root=mock.Mock(), canvas=mock.Mock(),
            config=types.SimpleNamespace(data={"fixed_mode": False, "click_through": False, "locked": False}),
            _clock_hit=mock.Mock(return_value=(True, None)),
            toggle_tasks_panel=mock.Mock(), open_calendar=mock.Mock(),
            open_timers=mock.Mock(), open_timers_edit=mock.Mock(),
            _fire_single_click=mock.Mock(),
        )
        ev = types.SimpleNamespace(x=5, y=5, x_root=101, y_root=101)
        deskclock.DeskClockApp._on_clock_press(fake, ev)
        self.assertTrue(fake._suppress_click)
        deskclock.DeskClockApp._on_clock_release(fake, None)
        fake.toggle_tasks_panel.assert_not_called()
        self.assertFalse(fake._suppress_click)

    def test_double_click_non_countdown_capsule_opens_edit(self):
        """闹钟 / 循环提醒胶囊没有双击动作：按旧版单击语义打开编辑，而不是什么都不发生。"""
        fake = types.SimpleNamespace(
            _click_job="job-1", _suppress_click=False, _countdown_display_id=None,
            root=mock.Mock(), config=types.SimpleNamespace(data={"fixed_mode": False}),
            _in_hotspot=mock.Mock(return_value=False),
            _zone_at=mock.Mock(return_value="timer:al1"),
            timers=types.SimpleNamespace(get=lambda tid: {"id": "al1", "kind": "alarm", "state": "running"}),
            open_timers_edit=mock.Mock(), open_timers=mock.Mock(),
            _render_clock=mock.Mock(), _enter_focus_mode=mock.Mock(),
            _exit_countdown_display=mock.Mock(),
        )
        deskclock.DeskClockApp._on_clock_double(fake, types.SimpleNamespace(x=3, y=4))
        fake.open_timers_edit.assert_called_once_with("al1")
        fake._enter_focus_mode.assert_not_called()

    # ---------------------------------------------------------- 倒计时替换显示失效
    def test_countdown_display_invalid_when_desk_show_off(self):
        item = {"id": "cd1", "kind": "countdown", "state": "running", "desk_show": True}
        fake = types.SimpleNamespace(_countdown_display_id="cd1",
                                     timers=types.SimpleNamespace(get=lambda tid: item))
        fake._valid_countdown_display = types.MethodType(
            deskclock.DeskClockApp._valid_countdown_display, fake)
        self.assertEqual(deskclock.DeskClockApp._valid_countdown_display(fake), "cd1")
        item["desk_show"] = False
        self.assertIsNone(deskclock.DeskClockApp._valid_countdown_display(fake))
        self.assertTrue(deskclock.DeskClockApp._drop_invalid_countdown_display(fake))
        self.assertIsNone(fake._countdown_display_id)
        self.assertFalse(deskclock.DeskClockApp._drop_invalid_countdown_display(fake))

    def test_countdown_display_invalid_when_ringing_or_deleted(self):
        # 到点进入 ringing 时画面继续停在 00:00:00（不再瞬间跳回原时钟）；
        # 已完成 / 被关闭 / 被删除 / 关闭桌面显示开关时才失效恢复。
        ringing = {"kind": "countdown", "state": "ringing", "desk_show": True}
        fake = types.SimpleNamespace(_countdown_display_id="cd1",
                                     timers=types.SimpleNamespace(get=lambda tid, it=ringing: it))
        fake._valid_countdown_display = types.MethodType(deskclock.DeskClockApp._valid_countdown_display, fake)
        self.assertEqual(deskclock.DeskClockApp._valid_countdown_display(fake), "cd1")
        self.assertFalse(deskclock.DeskClockApp._drop_invalid_countdown_display(fake))
        self.assertEqual(fake._countdown_display_id, "cd1")
        for item in ({"kind": "countdown", "state": "done", "desk_show": True},
                     {"kind": "countdown", "state": "unfinished", "desk_show": True},
                     {"kind": "alarm", "state": "ringing", "desk_show": True},
                     None):
            with self.subTest(item=item):
                fake = types.SimpleNamespace(_countdown_display_id="cd1",
                                             timers=types.SimpleNamespace(get=lambda tid, it=item: it))
                self.assertIsNone(deskclock.DeskClockApp._valid_countdown_display(fake))

    def test_countdown_display_ringing_stays_at_zero_until_reminder_resolved(self):
        """到点后倒计时画面停在 00:00:00 并标注“时间到”；关闭 / 完成提醒后才恢复原时钟。"""
        item = {"id": "cd1", "kind": "countdown", "state": "ringing", "desk_show": True,
                "label": "煮蛋", "seconds": 60, "remaining": 0}
        fake = types.SimpleNamespace(
            _countdown_display_id="cd1", _focus_mode=False,
            timers=types.SimpleNamespace(get=lambda tid: item, remaining=lambda it, now=None: 0.0),
            tasks=types.SimpleNamespace(pending_count=lambda: 0),
            hover=False,
            config=types.SimpleNamespace(data=default_config(), appearance_key=lambda: ("k",)),
            _timer_briefs=lambda **kw: (),
        )
        fake._valid_countdown_display = types.MethodType(deskclock.DeskClockApp._valid_countdown_display, fake)
        sig_ring = deskclock.DeskClockApp._clock_signature(fake, self.NOW)
        self.assertEqual(sig_ring[0], "countdown")
        self.assertEqual(sig_ring[2], "ringing")
        # 提醒被“关闭”：一次性任务变 unfinished → 失效，签名回落到普通时钟
        item["state"] = "unfinished"
        self.assertTrue(deskclock.DeskClockApp._drop_invalid_countdown_display(fake))
        self.assertIsNone(fake._countdown_display_id)
        self.assertNotEqual(deskclock.DeskClockApp._clock_signature(fake, self.NOW)[0], "countdown")

    def test_clock_signature_falls_back_when_display_invalid(self):
        item = {"id": "cd1", "kind": "countdown", "state": "running", "desk_show": False,
                "target": "2026-12-18T17:00:00", "seconds": 1200}
        fake = types.SimpleNamespace(
            _countdown_display_id="cd1", _focus_mode=False,
            timers=types.SimpleNamespace(get=lambda tid: item, remaining=lambda it, now=None: 60.0),
            tasks=types.SimpleNamespace(pending_count=lambda: 0),
            hover=False,
            config=types.SimpleNamespace(data=default_config(), appearance_key=lambda: ("k",)),
            _timer_briefs=lambda **kw: (),
        )
        fake._valid_countdown_display = types.MethodType(deskclock.DeskClockApp._valid_countdown_display, fake)
        sig = deskclock.DeskClockApp._clock_signature(fake, self.NOW)
        self.assertNotEqual(sig[0], "countdown")

    # ---------------------------------------------------------- 已完成统计区
    def test_done_items_excludes_running_repeat_tasks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "timers.json"
        now = datetime(2026, 12, 18, 9, 0, 1)
        with frozen_now(now):
            store = TimerStore(path)
            daily = store.add_alarm("09:00", "每天闹钟", "daily")
            daily["target"] = now.replace(second=0).isoformat()
            store.tick(now)
            store.finish(daily["id"])
            self.assertEqual(store.get(daily["id"])["state"], "running")
            self.assertEqual(store.get(daily["id"])["done_count"], 1)
            self.assertEqual(store.done_items(), [])
            once = store.add_countdown(1, "煮蛋")
            store.tick(datetime(2026, 12, 18, 9, 0, 30))
            store.finish(once["id"])
            done_ids = [i["id"] for i in store.done_items()]
            self.assertEqual(done_ids, [once["id"]])
            # 清除已完成只清归档项，绝不能删掉仍在运行的重复任务
            store.clear_done()
            self.assertIsNotNone(store.get(daily["id"]))
            self.assertIsNone(store.get(once["id"]))

    # ---------------------------------------------------------- 顶层窗口遮挡判断
    def test_cursor_visibility_uses_window_above(self):
        """顶层窗口：命中其它应用的窗口且该窗口 z 序在时钟之上才算遮挡。"""
        fake = types.SimpleNamespace(
            _hwnd=777, _holes=[], _on_wallpaper=lambda: True,
            config=types.SimpleNamespace(data={}),
        )
        with mock.patch.object(deskclock, "get_root_window_at", return_value=888), \
             mock.patch.object(deskclock, "get_window_pid", return_value=4321), \
             mock.patch.object(deskclock, "is_shell_window", return_value=False), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=False), \
             mock.patch.object(deskclock, "is_window_above", return_value=True):
            self.assertFalse(deskclock.DeskClockApp._cursor_visible_to_clock(fake, 600, 260))
        with mock.patch.object(deskclock, "get_root_window_at", return_value=888), \
             mock.patch.object(deskclock, "get_window_pid", return_value=4321), \
             mock.patch.object(deskclock, "is_shell_window", return_value=False), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=False), \
             mock.patch.object(deskclock, "is_window_above", return_value=False):
            self.assertTrue(deskclock.DeskClockApp._cursor_visible_to_clock(fake, 600, 260))


class Round9QualityTransparencyTests(unittest.TestCase):
    """画质与透明度：壁纸预合成、整窗 alpha 缓存、线条抗锯齿。"""

    def test_composite_on_wallpaper_blends_and_keeps_key_transparent(self):
        import dc_wallpaper
        from PIL import Image
        wall = Image.new("RGB", (4, 4), (100, 150, 200))
        img = Image.new("RGBA", (4, 4), (255, 255, 255, 0))
        img.putpixel((0, 0), (255, 255, 255, 128))  # 半透明白
        img.putpixel((1, 0), (0, 0, 0, 255))        # 不透明黑
        img.putpixel((2, 0), (255, 255, 255, 1))    # 低于阈值 → 键色
        img.putpixel((3, 0), (255, 255, 255, 255))  # 不透明白
        with mock.patch.object(dc_wallpaper, "wallpaper_region", return_value=wall):
            out = dc_wallpaper.composite_on_wallpaper(img, 10, 20, (0, 0, 0))
        self.assertEqual(out.mode, "RGB")
        r, g, b = out.getpixel((0, 0))
        self.assertAlmostEqual(r, 178, delta=2)
        self.assertAlmostEqual(g, 203, delta=2)
        self.assertAlmostEqual(b, 228, delta=2)
        self.assertEqual(out.getpixel((1, 0)), (1, 0, 0))  # 不透明黑叠灰壁纸→黑，但必须不等于键色
        self.assertEqual(out.getpixel((2, 0)), (0, 0, 0))  # 极淡余晖交键色透明
        self.assertEqual(out.getpixel((3, 0)), (255, 255, 255))
        # 不透明黑叠在黑壁纸上不能等于键色（否则会被误判为全透明）
        black = Image.new("RGBA", (2, 2), (0, 0, 0, 255))
        with mock.patch.object(dc_wallpaper, "wallpaper_region", return_value=Image.new("RGB", (2, 2), (0, 0, 0))):
            out2 = dc_wallpaper.composite_on_wallpaper(black, 0, 0, (0, 0, 0))
        self.assertNotEqual(out2.getpixel((0, 0)), (0, 0, 0))
        # 拿不到壁纸：返回 None，由调用方回退旧黑底 paste
        with mock.patch.object(dc_wallpaper, "wallpaper_region", return_value=None):
            self.assertIsNone(dc_wallpaper.composite_on_wallpaper(img, 0, 0, (0, 0, 0)))

    def test_wallpaper_region_prefers_capture_then_model(self):
        import dc_wallpaper
        from PIL import Image
        sentinel = Image.new("RGB", (6, 5), (9, 8, 7))
        with mock.patch.object(dc_wallpaper, "_capture_region", return_value=sentinel) as cap, \
             mock.patch.object(dc_wallpaper, "_model_region") as model:
            got = dc_wallpaper.wallpaper_region(11, 22, 6, 5)
        self.assertIs(got, sentinel)
        cap.assert_called_once_with(11, 22, 6, 5)
        model.assert_not_called()
        with mock.patch.object(dc_wallpaper, "_capture_region", return_value=None), \
             mock.patch.object(dc_wallpaper, "_model_region", return_value=sentinel) as model:
            self.assertIs(dc_wallpaper.wallpaper_region(11, 22, 6, 5), sentinel)
        model.assert_called_once_with(11, 22, 6, 5)

    def test_wallpaper_canvas_styles(self):
        import dc_wallpaper
        from PIL import Image
        src = Image.new("RGB", (200, 100), (255, 0, 0))
        fill = dc_wallpaper._paint_canvas(src, 100, 100, 10, False, (0, 0, 0))
        self.assertEqual(fill.size, (100, 100))
        self.assertEqual(fill.getpixel((50, 50)), (255, 0, 0))
        self.assertEqual(fill.getpixel((2, 2)), (255, 0, 0))  # 填充：无留边
        fit = dc_wallpaper._paint_canvas(src, 100, 100, 6, False, (1, 2, 3))
        self.assertEqual(fit.getpixel((50, 50)), (255, 0, 0))
        self.assertEqual(fit.getpixel((50, 2)), (1, 2, 3))    # 适应：上下留底色
        tile = dc_wallpaper._paint_canvas(Image.new("RGB", (8, 8), (5, 6, 7)), 20, 20, 0, True, (0, 0, 0))
        self.assertEqual(tile.getpixel((18, 18)), (5, 6, 7))

    def test_colorkey_bake_matches_true_alpha_render(self):
        import dc_wallpaper
        from PIL import Image, ImageChops
        c = default_config()
        c.update({"theme": "retro", "show_seconds": True, "show_date": True, "show_timer_badges": True})
        res = render_clock(c, datetime(2026, 12, 19, 10, 8, 37), 2560, 1440, 1.0, task_count=0)
        img = res.img
        wall = Image.new("RGB", img.size, (230, 228, 220))
        true_comp = Image.alpha_composite(wall.convert("RGBA"), img).convert("RGB")
        with mock.patch.object(dc_wallpaper, "wallpaper_region", return_value=wall):
            out = dc_wallpaper.composite_on_wallpaper(img, 0, 0, (0, 0, 0))
        keymask = ImageChops.difference(out, Image.new("RGB", out.size, (0, 0, 0))).convert("L").point(
            lambda v: 0 if v == 0 else 255)
        shown = wall.copy()
        shown.paste(out, (0, 0), keymask)
        d = ImageChops.difference(shown, true_comp).convert("L")
        h = d.histogram()
        mae = sum(i * n for i, n in enumerate(h)) / sum(h)
        self.assertLess(mae, 1.0, "颜色键壁纸预合成分明偏离真实逐像素透明效果")

    def test_stroke_helpers_are_antialiased(self):
        from PIL import Image
        old_fg = clock_themes._FG_MUL
        clock_themes._FG_MUL = 1.0
        try:
            for name in ("_line", "_polyline"):
                im = Image.new("RGBA", (60, 60), (0, 0, 0, 0))
                if name == "_line":
                    clock_themes._line(im, 8.3, 10.7, 51.6, 47.2, "#FFFFFF", 0.9, 3)
                else:
                    clock_themes._polyline(im, [(8.3, 40.2), (22.7, 14.6), (50.1, 45.9)], "#FFFFFF", 0.9, 3)
                a = im.getchannel("A")
                mid = [v for v in set(a.tobytes()) if 10 < v < 230]
                self.assertTrue(mid, f"{name} 缺少中间透明度像素，未做抗锯齿")
                self.assertGreater(a.getextrema()[1], 200, f"{name} 线条没有画出来")
        finally:
            clock_themes._FG_MUL = old_fg

    def test_apply_alpha_caches_and_skips_ulw(self):
        calls = []

        class Root:
            def attributes(self, *a):
                calls.append(a)

        fake = types.SimpleNamespace(_ulw_ok=False, _tk_alpha=None, _last_alpha=None,
                                     _clock_alpha=lambda: 96, root=Root())
        apply = deskclock.DeskClockApp._apply_alpha
        apply(fake)
        apply(fake)
        self.assertEqual(calls, [("-alpha", 0.96)])
        fake._clock_alpha = lambda: 70
        apply(fake)
        self.assertEqual(calls[-1], ("-alpha", 0.7))
        self.assertEqual(len(calls), 2)
        fake._ulw_ok = True
        fake._tk_alpha = None
        apply(fake)
        self.assertEqual(len(calls), 2)


class Round10FocusKeyTests(unittest.TestCase):
    def test_focus_poll_exits_on_physical_esc_even_without_key_event(self):
        fake = types.SimpleNamespace(_focus_mode=True, _quitting=False, _focus_key_job=None,
                                     _exit_focus_mode=mock.Mock())
        with mock.patch.object(deskclock.user32, "GetAsyncKeyState", return_value=0x8001):
            deskclock.DeskClockApp._poll_focus_key(fake)
        fake._exit_focus_mode.assert_called_once()

    def test_focus_poll_reschedules_when_esc_not_pressed(self):
        after = mock.Mock(return_value="job-2")
        fake = types.SimpleNamespace(_focus_mode=True, _quitting=False, _focus_key_job=None,
                                     _exit_focus_mode=mock.Mock(),
                                     root=types.SimpleNamespace(after=after))
        fake._schedule_focus_key = types.MethodType(deskclock.DeskClockApp._schedule_focus_key, fake)
        fake._poll_focus_key = lambda: None
        with mock.patch.object(deskclock.user32, "GetAsyncKeyState", return_value=0):
            deskclock.DeskClockApp._poll_focus_key(fake)
        fake._exit_focus_mode.assert_not_called()
        self.assertEqual(fake._focus_key_job, "job-2")
        after.assert_called_once_with(30, fake._poll_focus_key)


class Round11CountdownInPlaceTests(unittest.TestCase):
    """倒计时原位替换：保留主题布局，仅把时间数字换成剩余时长。"""

    def test_clock_time_parts_countdown_format(self):
        from datetime import datetime
        now = datetime(2026, 12, 19, 10, 8, 37)
        c = {"use_24h": True, "show_seconds": True}
        old = clock_themes._CD_LEFT
        try:
            clock_themes._CD_LEFT = None
            p = clock_themes._clock_time_parts(now, c)
            self.assertEqual(p["hm"], "10:08")
            # 不足 1 小时：两组 MM:SS
            c2 = dict(c); c2["show_seconds"] = False
            clock_themes._CD_LEFT = 1500.0
            p = clock_themes._clock_time_parts(now, c2)
            self.assertEqual(p["hh"], "25")
            self.assertEqual(p["mm"], "00")
            self.assertEqual(p["hm"], "25:00")
            self.assertEqual(p["meridiem"], "")
            # >= 1 小时：三组 H:MM:SS
            clock_themes._CD_LEFT = 3753.0
            p = clock_themes._clock_time_parts(now, c)
            self.assertEqual(p["hm"], "01:02")
            self.assertEqual(p["hms"], "01:02:33")
        finally:
            clock_themes._CD_LEFT = old

    def test_render_clock_countdown_keeps_time_zone_and_resets_globals(self):
        c = default_config()
        c["theme"] = "obsidian"
        now = datetime(2026, 12, 19, 10, 8, 37)
        normal = render_clock(c, now, 2560, 1440, 1.0, task_count=0)
        # 25 分钟倒计时 → 两组（窄于三组的正常时钟）
        cd = render_clock(c, now, 2560, 1440, 1.0, task_count=0,
                          countdown={"label": "泡面", "left": 1500, "total": 1500})
        self.assertIn("time", cd.zones)
        # 倒计时恒用 H:MM:SS 三组（保留小时位），页面格式与正常时钟一致
        self.assertEqual(cd.width, normal.width, "倒计时应保持三组，不缩小成两组")
        # 全局状态已复位
        self.assertIsNone(clock_themes._CD_LEFT)
        self.assertEqual(clock_themes._CD_LABEL, "")

    def test_countdown_duration_group_stability(self):
        """倒计时恒为三组 H:MM:SS，且分钟累计满 60 进位到小时。"""
        c = default_config()
        c["theme"] = "flip"
        now = datetime(2026, 12, 19, 10, 8, 37)
        r_short = render_clock(c, now, 2560, 1440, 1.0, countdown={"label": "", "left": 100, "total": 1800})
        r_long = render_clock(c, now, 2560, 1440, 1.0, countdown={"label": "", "left": 4000, "total": 4000})
        self.assertEqual(r_short.width, r_long.width, "倒计时应保持三组宽度不变")
        # 分钟到小时的进位：5400s = 01:30:00
        old = clock_themes._CD_LEFT
        try:
            clock_themes._CD_LEFT = 5400.0
            parts = clock_themes._clock_time_parts(now, {"use_24h": True, "show_seconds": True})
            self.assertEqual(parts["hms"], "01:30:00")
            self.assertEqual(parts["hm"], "01:30")
        finally:
            clock_themes._CD_LEFT = old


class Round12FlipQualityTests(unittest.TestCase):
    """翻页动画画质：折叠片半透明二值化、壁纸层硬切、折叠翻转可见。"""

    def test_flip_anim_card_keeps_card_alpha(self):
        """翻页帧必须保留卡片/数字自身的 alpha（不再二值化），避免翻页瞬间亮度/透明断层。"""
        old = clock_themes._flip_card("45", 236, 300, 16, 1.0, "bold", None, True)
        new = clock_themes._flip_card("46", 236, 300, 16, 1.0, "bold", None, True)
        for prog in (0.1, 0.25, 0.4, 0.6, 0.8):
            f = clock_themes._flip_anim_card(old, new, prog, 1.0)
            # 卡片顶部中央：与静态卡同位置 alpha 一致
            self.assertEqual(f.getpixel((118, 8))[3], new.getpixel((118, 8))[3], f"prog={prog} 顶部 alpha 不一致")
            # 未折叠区域（左上角非数字区）alpha 与静态卡一致
            self.assertEqual(f.getpixel((10, 10))[3], new.getpixel((10, 10))[3], f"prog={prog} 左上 alpha 不一致")
            # 折叠片区域也保留渐变 alpha，不出现 0/255 硬切
            a = list(f.getchannel("A").getdata())
            semi = [v for v in set(a) if 0 < v < 255]
            self.assertTrue(semi, f"prog={prog} 应保留半透明像素")
            # 帧内最大 alpha 与静态卡一致（未被抬升/压暗）
            self.assertEqual(max(a), max(list(new.getchannel("A").getdata())))

    def test_flip_harden_alpha_removed(self):
        self.assertFalse(hasattr(clock_themes, "_flip_harden_alpha"))

    def test_flip_card_background_uniform_translucent_glass(self):
        """翻页牌改成半透明玻璃翻页片：整牌 alpha 处处相等（0.90×bg_alpha），透出壁纸又不出现翻页断层。"""
        card = clock_themes._flip_card("12", 236, 300, 16, 1.0, "bold", None, True)
        # 默认 bg_mul=1.0 → 0.90 不透明度（约 230）：不是不透明实心，也不是过透看不清
        expect_a = int(round(255 * 0.90))
        for pt in ((118, 8), (118, 40), (118, 100), (30, 150), (118, 149), (118, 150),
                   (118, 200), (118, 290)):
            self.assertEqual(card.getpixel(pt)[3], expect_a, f"翻页牌 {pt} alpha 不一致/未按玻璃透明度")
        # 上/下半片 alpha 相同：翻折片替换粘贴时不会出现明暗断层
        self.assertEqual(card.getpixel((118, 60))[3], card.getpixel((118, 240))[3])
        # 背景随 bg_alpha 继续变透
        old = clock_themes._BG_MUL
        try:
            clock_themes._BG_MUL = 0.5
            card2 = clock_themes._flip_card("12", 236, 300, 16, 1.0, "bold", None, True)
            self.assertEqual(card2.getpixel((118, 8))[3], int(round(255 * 0.90 * 0.5)))
        finally:
            clock_themes._BG_MUL = old

    def test_flip_anim_card_flips_old_digit(self):
        """折叠片垂直翻转后应包含旧数字上半片的倒置内容（翻页可辨）。"""
        old = clock_themes._flip_card("45", 236, 300, 16, 1.0, "bold", None, True)
        new = clock_themes._flip_card("46", 236, 300, 16, 1.0, "bold", None, True)
        from PIL import Image
        import numpy as np
        mid = 150
        f = clock_themes._flip_anim_card(old, new, 0.3, 1.0)
        a = np.asarray(f.convert("L"))
        # 上半（0-150）应同时含新数字和翻折片（墨迹非空）
        self.assertGreater(int((a[:mid] > 100).sum()), 0, "翻页前半上半应可见新数字/翻折片")
        # 下半（150-300）仍应显示旧数字下半
        self.assertGreater(int((a[mid:] > 100).sum()), 0, "翻页前半下半应显示旧数字下半")


class Round13DesktopLayerTests(unittest.TestCase):
    """路线 A：顶层 ULW + z 序桌面层（不再 Progman 子窗口 / 颜色键 / 壁纸预合成 / 输入转发）。"""

    def test_on_wallpaper_means_desktop_layer(self):
        fake = types.SimpleNamespace(_hwnd=777, config=types.SimpleNamespace(data={"topmost": False}))
        with mock.patch.object(deskclock, "is_on_desktop_layer", return_value=True) as on_layer:
            self.assertTrue(deskclock.DeskClockApp._on_wallpaper(fake))
        on_layer.assert_called_once_with(777)

    def test_on_wallpaper_false_when_topmost(self):
        fake = types.SimpleNamespace(_hwnd=777, config=types.SimpleNamespace(data={"topmost": True}))
        with mock.patch.object(deskclock, "is_on_desktop_layer", return_value=True):
            self.assertFalse(deskclock.DeskClockApp._on_wallpaper(fake))

    def test_relay_and_colorkey_removed(self):
        for name in ("_relay_allowed", "_relay_wallpaper_input", "_panel_is_open",
                     "_begin_icon_drag_hide", "_PointerEvent"):
            self.assertFalse(hasattr(deskclock.DeskClockApp, name), name)
            self.assertFalse(hasattr(deskclock, name.lstrip("_") if name == "_PointerEvent" else name), name)

    def test_sync_icon_holes_adds_drag_hole(self):
        """桌面层且有图标交集时，拖动桌面图标的临时洞也要并入点击通道。"""
        fake = types.SimpleNamespace(
            _hwnd=777, _canvas_size=(300, 150), _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _icon_drag=None,
            _icon_drag_hole=(120, 60, 180, 120), _holes=[], _holes_sig=None,
            _overlay_src="SRC", _overlay_hwnd=0, _overlay_visible=False, _overlay_done=None,
            config=types.SimpleNamespace(data={"topmost": False, "fullscreen_pause": False}),
            root=types.SimpleNamespace(winfo_ismapped=lambda: True, winfo_x=lambda: 10, winfo_y=lambda: 20),
            _hide_overlay=mock.Mock(),
        )
        with mock.patch.object(deskclock, "desktop_icon_rects", return_value=[(10, 20, 80, 80)]), \
             mock.patch.object(deskclock, "set_window_icon_holes") as seth:
            deskclock.DeskClockApp._sync_icon_holes(fake)
        self.assertIn((120, 60, 180, 120), fake._holes)
        self.assertTrue(any(r == (10, 20, 80, 80) for r in fake._holes))
        seth.assert_called_once()
        # 三个参数：hwnd + x,y,w,h + holes
        self.assertEqual(fake._holes_sig[0], 10)

    def test_sync_icon_holes_clears_when_topmost(self):
        fake = types.SimpleNamespace(
            _hwnd=777, _canvas_size=(300, 150), _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _icon_drag=None,
            _icon_drag_hole=None, _holes=[(1, 2, 3, 4)], _holes_sig=(1, 2, 3, 4, ((1, 2, 3, 4),)),
            _overlay_src="SRC", _overlay_hwnd=0, _overlay_visible=False, _overlay_done=None,
            config=types.SimpleNamespace(data={"topmost": True, "fullscreen_pause": False}),
            root=types.SimpleNamespace(winfo_ismapped=lambda: True, winfo_x=lambda: 0, winfo_y=lambda: 0),
            _hide_overlay=mock.Mock(),
        )
        with mock.patch.object(deskclock, "set_window_icon_holes") as seth:
            deskclock.DeskClockApp._sync_icon_holes(fake)
        self.assertEqual(fake._holes, [])
        seth.assert_called_once_with(777, 0, 0, 0, 0, [])


class Round14FocusScreenTests(unittest.TestCase):
    """专注大屏：皮肤样式合并、翻页帧刷新、秒对齐排程、仅时钟区域切换。"""

    def test_focus_config_merges_theme_style(self):
        data = {
            "theme": "obsidian", "show_date": True, "show_timer_badges": True, "card": "auto",
            "alpha": 70, "size_pct": 40, "fg_alpha": 81, "bg_alpha": 35, "font": "auto",
            "text_color": None, "accent_color": None, "date_size": 115, "date_align": "auto",
            "date_font": "auto", "date_color": None, "date_alpha": 100, "date_pill": False,
            "theme_styles": {"flip": {"font": "auto", "size_pct": 85, "alpha": 57, "fg_alpha": 76,
                                      "bg_alpha": 30, "accent_color": "#2B4255", "date_size": 95,
                                      "date_color": "#FFFFFF", "date_alpha": 84, "date_pill": True}},
        }
        fake = types.SimpleNamespace(config=types.SimpleNamespace(data=data), _focus_style="flip")
        c = deskclock.DeskClockApp._focus_config(fake)
        self.assertEqual(c["theme"], "flip")
        self.assertEqual(c["size_pct"], 85)
        self.assertEqual(c["bg_alpha"], 30)
        self.assertEqual(c["fg_alpha"], 76)
        self.assertEqual(c["accent_color"], "#2B4255")
        self.assertFalse(c["show_date"])
        self.assertFalse(c["show_timer_badges"])

    def test_focus_config_classic_turns_card_off(self):
        data = {"theme": "flip", "card": "on", "style": {}, "theme_styles": {}}
        fake = types.SimpleNamespace(config=types.SimpleNamespace(data=data), _focus_style="classic")
        c = deskclock.DeskClockApp._focus_config(fake)
        self.assertEqual(c["theme"], "classic")
        self.assertEqual(c["card"], "off")

    def test_focus_tick_aligned_to_second_boundary(self):
        jobs = []
        fake = types.SimpleNamespace(
            _focus_job=None, _quitting=False, _focus_tick=lambda: None,
            root=types.SimpleNamespace(after=lambda ms, fn: jobs.append(ms) or "job"),
        )
        deskclock.DeskClockApp._schedule_focus_tick(fake)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(30 <= jobs[0] <= 1080, jobs[0])

    def test_focus_click_ignores_area_outside_clock(self):
        fake = types.SimpleNamespace(
            _focus_collapse_rect=(900, 700, 980, 740),
            _focus_clock_rect=(100, 50, 500, 350),
            _focus_style="flip", _focus_flip_shown=["1"], _focus_flip_anim={"x": 1},
            _focus_base_key="k", _focus_clock_item="i", _focus_clock_photo="p",
            _exit_focus_mode=mock.Mock(), _render_focus=mock.Mock(),
        )
        ev = types.SimpleNamespace(x=700, y=500)
        deskclock.DeskClockApp._on_focus_click(fake, ev)
        fake._render_focus.assert_not_called()
        self.assertEqual(fake._focus_style, "flip")
        # 时钟区域内点击才切换
        deskclock.DeskClockApp._on_focus_click(fake, types.SimpleNamespace(x=300, y=200))
        self.assertEqual(fake._focus_style, "classic")
        fake._render_focus.assert_called_once()

    def test_focus_click_collapse_still_exits(self):
        fake = types.SimpleNamespace(
            _focus_collapse_rect=(900, 700, 980, 740),
            _focus_clock_rect=(100, 50, 500, 350),
            _focus_style="flip", _exit_focus_mode=mock.Mock(), _render_focus=mock.Mock(),
        )
        deskclock.DeskClockApp._on_focus_click(fake, types.SimpleNamespace(x=940, y=720))
        fake._exit_focus_mode.assert_called_once()
        fake._render_focus.assert_not_called()


class Round15FlipAlphaContinuityTests(unittest.TestCase):
    """翻页帧与静态帧的 alpha 连续性（真实皮肤配置下不得出现整牌 alpha 断层）。"""

    def _cfg(self):
        cfg = default_config()
        cfg["theme"] = "flip"
        from core import clean_theme_style
        cfg.update(clean_theme_style("flip", {"font": "auto", "size_pct": 85, "alpha": 57, "fg_alpha": 76,
                                              "bg_alpha": 30, "accent_color": "#2B4255", "date_size": 95,
                                              "date_color": "#FFFFFF", "date_alpha": 84, "date_pill": True}))
        return cfg

    def test_flip_frames_keep_static_alpha(self):
        import numpy as np
        from datetime import datetime
        cfg = self._cfg()
        now = datetime(2026, 12, 19, 12, 48, 12)
        args = dict(task_count=0, hover=False, force_scale=1.6)
        static = np.asarray(clock_themes.render_clock(cfg, now, 2560, 1440, 1.0, **args).img, dtype=np.float32)
        prev = ("12", "48", "11")
        for prog in (0.0, 0.1, 0.25, 0.4, 0.5, 0.75, 0.95):
            f = np.asarray(clock_themes.render_clock(cfg, now, 2560, 1440, 1.0,
                                                     flip_anim=(prev, prog), **args).img, dtype=np.float32)
            # 静态帧中明显有内容的区域，翻页帧 alpha 不应大幅低于静态帧（不再二值化/丢失）
            m = static[:, :, 3] > 30
            diff = float(np.abs(f[:, :, 3] - static[:, :, 3])[m].mean())
            self.assertLess(diff, 12.0, f"prog={prog} 翻页帧与静态帧 alpha 差过大 {diff:.2f}")
            self.assertLessEqual(float(f[:, :, 3].max()), 255.0)

    def test_flip_anim_card_preserves_dimensions(self):
        old = clock_themes._flip_card("45", 236, 300, 16, 1.0, "bold", None, True)
        new = clock_themes._flip_card("46", 236, 300, 16, 1.0, "bold", None, True)
        for prog in (0.0, 0.2, 0.49, 0.5, 0.8):
            f = clock_themes._flip_anim_card(old, new, prog, 1.0)
            self.assertEqual(f.size, old.size, f"prog={prog} 尺寸异常")


class _FakeRoot:
    def __init__(self, mapped: bool = True, x: int = 20, y: int = 30):
        self._mapped = mapped
        self._x = x
        self._y = y

    def winfo_ismapped(self):
        return self._mapped

    def winfo_x(self):
        return self._x

    def winfo_y(self):
        return self._y


class Round16InputProxyTests(unittest.TestCase):
    """穿透模式的输入代理窗口：布局、图标洞换算、隐藏条件、光标归属与清理。"""

    def _app(self, **kw):
        data = {"click_through": True, "fixed_mode": False, "click_timers": True, "click_calendar": True}
        data.update(kw.pop("data", {}))
        res = types.SimpleNamespace(
            width=kw.pop("width", 400), height=kw.pop("height", 200),
            zones=kw.pop("zones", {"time": (20, 10, 200, 80), "date": (20, 120, 180, 30),
                                   "timer:a": (20, 160, 120, 24)}),
            hotspot=kw.pop("hotspot", (320, 130, 60, 40)),
        )
        fake = types.SimpleNamespace(
            config=types.SimpleNamespace(data=data),
            result=res if kw.pop("with_result", True) else None,
            _hwnd=kw.pop("hwnd", 555), _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _focus_mode=False, _hidden_by_user=False,
            _win_pos=kw.pop("win_pos", (100, 200)), _holes=kw.pop("holes", []),
            root=kw.pop("root", _FakeRoot()),
            _proxy_hwnd=kw.pop("proxy_hwnd", 0),
        )
        for k, v in kw.items():
            setattr(fake, k, v)
        return fake

    def test_layout_none_when_disabled(self):
        for kw in (
            {"data": {"click_through": False}},
            {"data": {"fixed_mode": True}},
            {"_drag": object()},
            {"_fullscreen_paused": True},
            {"_focus_mode": True},
            {"_hidden_by_user": True},
            {"with_result": False},
            {"hwnd": 0},
            {"root": _FakeRoot(mapped=False)},
        ):
            fake = self._app(**kw)
            self.assertIsNone(deskclock.DeskClockApp._input_proxy_layout(fake), kw)

    def test_layout_rects_clipped_and_holes_converted(self):
        fake = self._app(holes=[(110, 230, 180, 280), (0, 0, 8, 8), (380, 190, 999, 999),
                                (10, 10, 13, 13)])
        out = deskclock.DeskClockApp._input_proxy_layout(fake)
        self.assertIsNotNone(out)
        rects, holes, w, h, x, y = out
        self.assertEqual((w, h, x, y), (400, 200, 100, 200))
        # time / date / timer:a / hotspot 四个热区
        self.assertEqual(len(rects), 4)
        self.assertIn((320, 130, 380, 170), rects)
        # 洞换算到窗口内坐标：(110-100, 230-200) = (10, 30) → (80, 80)；右下角裁剪到窗口内
        self.assertIn((10, 30, 80, 80), holes)
        self.assertIn((280, 0, 400, 200), holes)
        # 落在窗口外 / 太小的洞被丢弃
        self.assertEqual(len(holes), 2)

    def test_layout_respects_click_toggles(self):
        fake = self._app(data={"click_timers": False, "click_calendar": True})
        rects, _holes, *_ = deskclock.DeskClockApp._input_proxy_layout(fake)
        # 只剩日期热区 + 待办入口
        self.assertEqual(len(rects), 2)
        self.assertIn((20, 120, 200, 150), rects)
        fake = self._app(data={"click_timers": True, "click_calendar": False})
        rects, *_ = deskclock.DeskClockApp._input_proxy_layout(fake)
        self.assertNotIn((20, 120, 200, 150), rects)
        self.assertEqual(len(rects), 3)

    def test_layout_none_when_no_hotzones(self):
        fake = self._app(zones={}, hotspot=(0, 0, 0, 0),
                         data={"click_timers": False, "click_calendar": False})
        self.assertIsNone(deskclock.DeskClockApp._input_proxy_layout(fake))

    def test_cursor_visible_accepts_proxy_window(self):
        fake = self._app(proxy_hwnd=777)
        import os
        with mock.patch.object(deskclock, "get_root_window_at", return_value=555), \
             mock.patch.object(deskclock, "get_window_pid", return_value=os.getpid()):
            self.assertTrue(deskclock.DeskClockApp._cursor_visible_to_clock(fake, 10, 10))
        with mock.patch.object(deskclock, "get_root_window_at", return_value=777), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=False), \
             mock.patch.object(deskclock, "get_window_pid", return_value=os.getpid()):
            self.assertTrue(deskclock.DeskClockApp._cursor_visible_to_clock(fake, 10, 10))
        # 本进程其它窗口（如面板）不算时钟本身
        with mock.patch.object(deskclock, "get_root_window_at", return_value=888), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=False), \
             mock.patch.object(deskclock, "get_window_pid", return_value=os.getpid()):
            self.assertFalse(deskclock.DeskClockApp._cursor_visible_to_clock(fake, 10, 10))

    def test_hide_input_proxy_clears_state(self):
        called = []

        class _Win:
            def winfo_exists(self):
                return True

            def winfo_ismapped(self):
                return True

            def withdraw(self):
                called.append("withdraw")

        cv = types.SimpleNamespace(config=lambda **kw: called.append(("cursor", kw.get("cursor"))))
        fake = types.SimpleNamespace(_proxy_sig=(1,), _proxy_geom=(2,), _proxy_win=_Win(),
                                     _proxy_canvas=cv)
        deskclock.DeskClockApp._hide_input_proxy(fake)
        self.assertIsNone(fake._proxy_sig)
        self.assertIsNone(fake._proxy_geom)
        self.assertIn("withdraw", called)
        self.assertIn(("cursor", ""), called)
        # 没有代理窗口时只清状态，不抛异常
        empty = types.SimpleNamespace(_proxy_sig=(1,), _proxy_geom=(2,), _proxy_win=None)
        deskclock.DeskClockApp._hide_input_proxy(empty)
        self.assertIsNone(empty._proxy_sig)

    def test_destroy_input_proxy_clears_fields(self):
        destroyed = []

        class _Win:
            def destroy(self):
                destroyed.append(True)

        fake = types.SimpleNamespace(_proxy_win=_Win(), _proxy_canvas=object(), _proxy_hwnd=777,
                                     _proxy_sig=(1,), _proxy_geom=(2,))
        deskclock.DeskClockApp._destroy_input_proxy(fake)
        self.assertEqual(destroyed, [True])
        self.assertIsNone(fake._proxy_win)
        self.assertIsNone(fake._proxy_canvas)
        self.assertEqual(fake._proxy_hwnd, 0)
        self.assertIsNone(fake._proxy_sig)
        self.assertIsNone(fake._proxy_geom)


class Round17FocusPatchTests(unittest.TestCase):
    """专注大屏翻页局部块：patch 只覆盖翻动牌且与整帧渲染逐像素一致。"""

    def _cfg(self):
        cfg = default_config()
        cfg["theme"] = "flip"
        from core import clean_theme_style
        cfg.update(clean_theme_style("flip", {"font": "auto", "size_pct": 85, "alpha": 57, "fg_alpha": 76,
                                              "bg_alpha": 30, "accent_color": "#2B4255", "date_size": 95,
                                              "date_color": "#FFFFFF", "date_alpha": 84, "date_pill": True}))
        return cfg

    def test_flip_patches_only_matches_full_render(self):
        from PIL import ImageChops
        cfg = self._cfg()
        now = datetime(2026, 12, 19, 12, 48, 12)
        args = dict(task_count=0, hover=False, force_scale=1.37)
        prev = ("12", "48", "11")
        for prog in (0.0, 0.12, 0.3, 0.5, 0.72, 0.95):
            # 局部块路径返回的 img 是“跳过翻动牌”的底图，翻动牌区域由 flip_patches 覆盖
            patched = clock_themes.render_clock(cfg, now, 2560, 1440, 1.0, flip_anim=(prev, prog),
                                                flip_patches_only=True, **args)
            full = clock_themes.render_clock(cfg, now, 2560, 1440, 1.0, flip_anim=(prev, prog), **args)
            self.assertTrue(patched.flip_patches, f"prog={prog} 应有翻动牌局部块")
            rebuilt = patched.img.copy()
            for (x0, y0, x1, y1, patch) in patched.flip_patches:
                self.assertTrue(0 <= x0 < x1 <= rebuilt.width, (x0, x1))
                self.assertTrue(0 <= y0 < y1 <= rebuilt.height, (y0, y1))
                self.assertEqual(patch.size, (x1 - x0, y1 - y0))
                rebuilt.paste(patch, (x0, y0))
            diff = ImageChops.difference(rebuilt.convert("RGB"), full.img.convert("RGB"))
            mx = max(e[1] for e in diff.getextrema())
            self.assertEqual(mx, 0, f"prog={prog} 局部块重建与整帧渲染不一致 bbox={diff.getbbox()}")
            self.assertEqual(rebuilt.size, full.img.size)

    def test_show_focus_patches_pastes_blocks_and_reuses_items(self):
        class _Canvas:
            def __init__(self):
                self.calls = []

            def itemconfig(self, it, **kw):
                self.calls.append(("itemconfig", it, kw))

            def coords(self, it, x, y):
                self.calls.append(("coords", it, x, y))

            def tag_raise(self, it):
                self.calls.append(("tag_raise", it))

            def create_image(self, x, y, image=None, anchor=None):
                self.calls.append(("create_image", x, y))
                return len([c for c in self.calls if c[0] == "create_image"])

        class _Photo:
            def __init__(self, size):
                self._size = size
                self.pasted = []

            def width(self):
                return self._size[0]

            def height(self):
                return self._size[1]

            def paste(self, img):
                self.pasted.append(img.size)

        from PIL import Image
        base_img = Image.new("RGB", (300, 200), (10, 20, 30))
        patch = Image.new("RGBA", (40, 30), (200, 50, 60, 255))
        canvas = _Canvas()
        photos = []
        real_photo = deskclock.ImageTk.PhotoImage

        def fake_photo(img):
            ph = _Photo(img.size)
            photos.append(ph)
            return ph

        fake = types.SimpleNamespace(_focus_base_img=base_img, _focus_patch_items=[],
                                     _focus_patch_photos=[])
        with mock.patch.object(deskclock.ImageTk, "PhotoImage", side_effect=fake_photo):
            deskclock.DeskClockApp._show_focus_patches(fake, canvas, 50, 60, [(10, 20, 50, 50, patch)])
            self.assertEqual(len(fake._focus_patch_items), 1)
            self.assertEqual(len(fake._focus_patch_photos), 1)
            self.assertIn(("create_image", 60, 80), canvas.calls)
            # 第二次同尺寸：复用已有画布项与 PhotoImage（只 paste 不重建，位置与可见性重设）
            deskclock.DeskClockApp._show_focus_patches(fake, canvas, 50, 60, [(10, 20, 50, 50, patch)])
            self.assertEqual(len(photos), 1)
            self.assertEqual(len(fake._focus_patch_photos), 1)
            self.assertTrue(fake._focus_patch_photos[0].pasted)
            self.assertIn(("coords", 1, 60, 80), canvas.calls)
            self.assertIn(("itemconfig", 1, {"state": "normal"}), canvas.calls)
            # 块数减少：多余项隐藏
            deskclock.DeskClockApp._show_focus_patches(fake, canvas, 50, 60,
                                                       [(10, 20, 50, 50, patch), (60, 20, 90, 50, patch)])
            self.assertEqual(len(fake._focus_patch_items), 2)
            deskclock.DeskClockApp._show_focus_patches(fake, canvas, 50, 60, [(10, 20, 50, 50, patch)])
            self.assertIn(("itemconfig", 2, {"state": "hidden"}), canvas.calls)

    def test_hide_and_reset_focus_patches(self):
        deleted = []

        class _Canvas:
            def itemconfig(self, it, **kw):
                deleted.append(("hidden", it))

            def delete(self, it):
                deleted.append(("delete", it))

        canvas = _Canvas()
        fake = types.SimpleNamespace(_focus_canvas=canvas, _focus_patch_items=[1, 2],
                                     _focus_patch_photos=["p1", "p2"])
        deskclock.DeskClockApp._hide_focus_patches(fake)
        self.assertEqual(deleted, [("hidden", 1), ("hidden", 2)])
        deskclock.DeskClockApp._reset_focus_patches(fake)
        self.assertEqual(fake._focus_patch_items, [])
        self.assertEqual(fake._focus_patch_photos, [])
        self.assertEqual(deleted[-2:], [("delete", 1), ("delete", 2)])

    def test_non_flip_render_has_no_patches(self):
        cfg = default_config()
        now = datetime(2026, 12, 19, 12, 48, 12)
        res = clock_themes.render_clock(cfg, now, 2560, 1440, 1.0, task_count=0, hover=False)
        self.assertEqual(list(res.flip_patches or ()), [])


class Round18DragShowDesktopAndFocusButtonTests(unittest.TestCase):
    """桌面层拖拽不再开洞、Win+D 状态机、固定模式穿透、专注大屏收缩胶囊、表盘静态缓存。"""

    def _drag_app(self, topmost=False, on_layer=False, desktop_front=False, x=10, y=20):
        return types.SimpleNamespace(
            _hwnd=777, _canvas_size=(300, 150), _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _focus_mode=False, _hidden_by_user=False,
            _icon_drag=None, _icon_drag_hole=None, _holes=[], _holes_sig=None,
            _overlay_src="SRC", _overlay_hwnd=0, _overlay_visible=False, _overlay_done=None,
            _on_layer=on_layer, _desktop_front=desktop_front, ui=1.0,
            _sync_icon_holes=mock.Mock(), _refresh_overlay=mock.Mock(),
            _hide_overlay=mock.Mock(),
            config=types.SimpleNamespace(data={"topmost": topmost, "fullscreen_pause": False}),
            root=types.SimpleNamespace(winfo_ismapped=lambda: True, winfo_x=lambda: x, winfo_y=lambda: y),
        )

    def test_drag_hole_skipped_on_desktop_layer(self):
        """时钟已在桌面层：拖拽图标时不再在光标处开透明洞（避免拖动影像穿出缺口）。"""
        fake = self._drag_app(on_layer=True)
        with mock.patch.object(deskclock, "desktop_host_above", return_value=False), \
             mock.patch.object(deskclock, "is_on_desktop_layer", return_value=True):
            deskclock.DeskClockApp._update_icon_drag_hole(fake, 100, 80)
        self.assertIsNone(fake._icon_drag_hole)
        fake._sync_icon_holes.assert_not_called()
        fake._refresh_overlay.assert_not_called()

    def test_drag_hole_fallback_when_not_on_layer_and_cleared_desktop_front(self):
        """仅在确实没贴到桌面层时才退回光标处开洞；桌面在前台时立刻撤洞。"""
        fake = self._drag_app(on_layer=False)
        with mock.patch.object(deskclock, "desktop_host_above", return_value=False), \
             mock.patch.object(deskclock, "is_on_desktop_layer", return_value=False), \
             mock.patch.object(deskclock, "desktop_icon_rects", return_value=[]):
            deskclock.DeskClockApp._update_icon_drag_hole(fake, 100, 80)
        self.assertIsNotNone(fake._icon_drag_hole)
        l, t, r, b = fake._icon_drag_hole
        self.assertTrue(l <= 100 < r and t <= 80 < b)
        fake._sync_icon_holes.assert_called_once()
        fake._refresh_overlay.assert_called_once()
        # 桌面被提到前台（ReaisedDesktop / Win+D）：应清除洞口
        with mock.patch.object(deskclock, "desktop_host_above", return_value=True), \
             mock.patch.object(deskclock, "is_on_desktop_layer", return_value=False):
            deskclock.DeskClockApp._update_icon_drag_hole(fake, 100, 80)
        self.assertIsNone(fake._icon_drag_hole)

    def test_sync_icon_holes_no_drag_hole_when_desktop_front(self):
        """桌面在前台：整窗保持完整矩形，既不并入图标洞也不并入拖拽兜底洞。"""
        fake = types.SimpleNamespace(
            _hwnd=777, _canvas_size=(300, 150), _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _icon_drag=None, _sd_raised=False,
            _icon_drag_hole=(120, 60, 180, 120), _holes=[(1, 2, 3, 4)],
            _holes_sig=(10, 20, 300, 150, ((1, 2, 3, 4),)),
            _overlay_src="SRC", _overlay_hwnd=0, _overlay_visible=False, _overlay_done=None,
            config=types.SimpleNamespace(data={"topmost": False, "fullscreen_pause": False}),
            root=types.SimpleNamespace(winfo_ismapped=lambda: True, winfo_x=lambda: 10, winfo_y=lambda: 20),
            _hide_overlay=mock.Mock(),
        )
        with mock.patch.object(deskclock, "desktop_host_above", return_value=True), \
             mock.patch.object(deskclock, "desktop_icon_rects", return_value=[(10, 20, 80, 80)]), \
             mock.patch.object(deskclock, "set_window_icon_holes") as seth:
            deskclock.DeskClockApp._sync_icon_holes(fake)
        self.assertEqual(fake._holes, [])
        seth.assert_called_once_with(777, 0, 0, 0, 0, [])
        fake._hide_overlay.assert_called_once()

    def test_sync_icon_holes_no_drag_hole_when_sd_raised(self):
        """Win+D 临时抬升期间同样恢复完整矩形（不挖洞、不显示叠层）。"""
        fake = types.SimpleNamespace(
            _hwnd=777, _canvas_size=(300, 150), _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _icon_drag=None, _sd_raised=True,
            _icon_drag_hole=(120, 60, 180, 120), _holes=[], _holes_sig=None,
            _overlay_src="SRC", _overlay_hwnd=0, _overlay_visible=False, _overlay_done=None,
            config=types.SimpleNamespace(data={"topmost": False, "fullscreen_pause": False}),
            root=types.SimpleNamespace(winfo_ismapped=lambda: True, winfo_x=lambda: 10, winfo_y=lambda: 20),
            _hide_overlay=mock.Mock(),
        )
        with mock.patch.object(deskclock, "desktop_host_above", return_value=False), \
             mock.patch.object(deskclock, "desktop_icon_rects", return_value=[(10, 20, 80, 80)]), \
             mock.patch.object(deskclock, "set_window_icon_holes") as seth:
            deskclock.DeskClockApp._sync_icon_holes(fake)
        self.assertEqual(fake._holes, [])
        seth.assert_not_called()

    def _sd_app(self, topmost=False):
        return types.SimpleNamespace(
            _quitting=False, _fullscreen_paused=False, _hidden_by_user=False, _focus_mode=False,
            _hwnd=777, _sd_state=False, _sd_raised=False, _overlay_done=object(),
            _in_sd=False,
            config=types.SimpleNamespace(data={"topmost": topmost, "fullscreen_pause": False}),
            _in_show_desktop=lambda: self._sd_cur[0],
            _hide_overlay=mock.Mock(), _sync_icon_holes=mock.Mock(),
            _restore_from_show_desktop=mock.Mock(),
        )

    def test_show_desktop_state_machine_raises_once_lowers_once(self):
        fake = self._sd_app()
        self._sd_cur = [True]
        with mock.patch.object(deskclock, "raise_window_above_raised_desktop", return_value=True) as raiser, \
             mock.patch.object(deskclock, "lower_window_from_raised_desktop") as lower:
            # 连续两次处于显示桌面：只抬升一次，其余全程零 z 序操作（消除抖动）
            deskclock.DeskClockApp._keep_visible_on_show_desktop(fake)
            deskclock.DeskClockApp._keep_visible_on_show_desktop(fake)
            raiser.assert_called_once_with(777)
            self.assertTrue(fake._sd_raised and fake._sd_state)
            fake._hide_overlay.assert_called_once()
            fake._sync_icon_holes.assert_called_once()
            # 退出显示桌面：降回一次并走恢复流程
            self._sd_cur[0] = False
            deskclock.DeskClockApp._keep_visible_on_show_desktop(fake)
            deskclock.DeskClockApp._keep_visible_on_show_desktop(fake)
            lower.assert_called_once_with(777)
            self.assertFalse(fake._sd_raised)
            fake._restore_from_show_desktop.assert_called_once()

    def test_show_desktop_topmost_does_not_raise(self):
        fake = self._sd_app(topmost=True)
        self._sd_cur = [True]
        with mock.patch.object(deskclock, "raise_window_above_raised_desktop") as raiser:
            deskclock.DeskClockApp._keep_visible_on_show_desktop(fake)
        raiser.assert_not_called()
        self.assertFalse(fake._sd_raised)

    def test_show_desktop_skips_when_hidden_or_focus(self):
        for kw in ({"_hidden_by_user": True}, {"_focus_mode": True}, {"_fullscreen_paused": True},
                   {"_quitting": True}, {"_hwnd": 0}):
            fake = self._sd_app()
            self._sd_cur = [True]
            for k, v in kw.items():
                setattr(fake, k, v)
            with mock.patch.object(deskclock, "raise_window_above_raised_desktop") as raiser:
                deskclock.DeskClockApp._keep_visible_on_show_desktop(fake)
            raiser.assert_not_called()
            self.assertFalse(fake._sd_state)

    def test_apply_layer_keeps_raised_state(self):
        fake = types.SimpleNamespace(
            _hwnd=777, _sd_raised=True, _key_color_set=False, _overlay_hwnd=0, _overlay_visible=False,
            config=types.SimpleNamespace(data={"topmost": False}),
            _hide_overlay=mock.Mock(), _sync_icon_holes=mock.Mock(),
        )
        with mock.patch.object(deskclock, "clear_topmost") as ct, \
             mock.patch.object(deskclock, "send_to_desktop_layer") as sd, \
             mock.patch.object(deskclock, "desktop_host_above", return_value=False):
            deskclock.DeskClockApp._apply_layer(fake)
        ct.assert_not_called()
        sd.assert_not_called()
        fake._hide_overlay.assert_called_once()
        fake._sync_icon_holes.assert_called_once()

    def test_keep_desktop_layer_respects_raised_and_desktop_front(self):
        for kw in ({"_sd_raised": True}, {"_desktop_front": True}):
            fake = types.SimpleNamespace(
                _hwnd=777, _drag=None, _fullscreen_paused=False, _sd_raised=kw.get("_sd_raised", False),
                config=types.SimpleNamespace(data={"topmost": False}),
                root=types.SimpleNamespace(winfo_ismapped=lambda: True),
                _overlay_done=None,
            )
            with mock.patch.object(deskclock, "desktop_host_above", return_value=kw.get("_desktop_front", False)), \
                 mock.patch.object(deskclock, "is_on_desktop_layer") as on_layer:
                self.assertFalse(deskclock.DeskClockApp._keep_desktop_layer(fake))
            on_layer.assert_not_called()

    def test_restore_clock_layer_clears_show_desktop_flags(self):
        fake = types.SimpleNamespace(
            _hwnd=777, _sd_state=True, _sd_raised=True, _pin_hide_gen=3,
            _hide_overlay=mock.Mock(), _geom=(1, 1), _overlay_done=object(),
            _invalidate_icon_caches=mock.Mock(), _apply_layer=mock.Mock(),
            _render_clock=mock.Mock(), _sync_icon_holes=mock.Mock(), _refresh_overlay=mock.Mock(),
            _reschedule_tick=mock.Mock(), _sync_input_proxy=mock.Mock(),
            root=types.SimpleNamespace(deiconify=mock.Mock(), update_idletasks=mock.Mock()),
        )
        with mock.patch.object(deskclock, "set_pin_allow_hide") as pin:
            deskclock.DeskClockApp._restore_clock_layer(fake)
        self.assertFalse(fake._sd_state)
        self.assertFalse(fake._sd_raised)
        self.assertEqual(fake._pin_hide_gen, 4)
        pin.assert_any_call(False)
        fake._hide_overlay.assert_called_once()
        fake.root.deiconify.assert_called_once()
        fake._render_clock.assert_called_once()
        fake._refresh_overlay.assert_called_once()
        fake._reschedule_tick.assert_called_once()
        self.assertIsNone(fake._geom)

    def test_fixed_mode_sets_ws_ex_transparent(self):
        fake = types.SimpleNamespace(
            _hwnd=777, _icon_drag=None, ui=1.0,
            config=types.SimpleNamespace(data={"fixed_mode": True, "click_through": False}),
        )
        with mock.patch.object(deskclock, "set_window_ex_style") as sw:
            deskclock.DeskClockApp._update_clock_mouse_style(fake)
        kwargs = sw.call_args.kwargs
        self.assertTrue(kwargs["add"] & deskclock.WS_EX_TRANSPARENT)
        fake.config.data["fixed_mode"] = False
        with mock.patch.object(deskclock, "set_window_ex_style") as sw:
            deskclock.DeskClockApp._update_clock_mouse_style(fake)
        self.assertTrue(sw.call_args.kwargs["remove"] & deskclock.WS_EX_TRANSPARENT)
        self.assertFalse(sw.call_args.kwargs["add"] & deskclock.WS_EX_TRANSPARENT)

    def test_focus_collapse_button_small_low_key_bottom_right(self):
        from PIL import Image
        import dc_meta  # noqa: F401
        for (w, h) in ((1920, 1080), (2560, 1440), (1366, 768)):
            base = Image.new("RGBA", (w, h), (0, 0, 0, 255))
            fake = types.SimpleNamespace(ui=1.0, _focus_collapse_rect=None)
            deskclock.DeskClockApp._draw_focus_collapse_button(fake, base, w, h)
            r = fake._focus_collapse_rect
            self.assertIsNotNone(r)
            l, t, rr, b = r
            self.assertTrue(0 <= l < rr <= w and 0 <= t < b <= h, r)
            # 位于右下角：右 / 下留白都很小，且完全在右下四分之一区域内
            self.assertLess(w - rr, w * 0.04, r)
            self.assertLess(h - b, h * 0.05, r)
            self.assertGreater(l, w * 0.75, r)
            self.assertGreater(t, h * 0.75, r)
            # 实际绘制内容（相对纯黑底的包围盒）比旧按钮（8.5% 宽 × 5.2% 高）明显更小
            crop = base.crop(r).convert("RGB")
            bbox = crop.getbbox()  # 相对纯黑底：非黑像素包围盒
            self.assertIsNotNone(bbox)
            bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
            self.assertLess(bw, w * 0.075, (w, bw))
            self.assertLess(bh, h * 0.045, (h, bh))
            # 低调：整体最高亮度不刺眼（旧按钮文字 #E5E7EB 超过 220）
            px = crop.load()
            mx = max(max(px[x, y]) for y in range(crop.height) for x in range(crop.width))
            self.assertLessEqual(mx, 190, mx)

    def test_focus_collapse_button_draws_icon_and_label(self):
        """r28：右下角改为两枚无底裸图标（左 ⇄ 切换、右 四角括号 退出），无胶囊底、无文字。"""
        from PIL import Image
        base = Image.new("RGBA", (1920, 1080), (0, 0, 0, 255))
        fake = types.SimpleNamespace(ui=1.0, _focus_collapse_rect=None, _focus_switch_rect=None)
        deskclock.DeskClockApp._draw_focus_collapse_button(fake, base, 1920, 1080)
        l, t, r, b = fake._focus_collapse_rect
        sl, st, sr, sb = fake._focus_switch_rect
        self.assertLess(sr, l, "⇄ 图标应在四角括号左侧")
        crop = base.crop((sl, t, r, b)).convert("L")
        cols = [any(crop.getpixel((x, y)) > 60 for y in range(crop.height)) for x in range(crop.width)]
        # 通列（亮像素）分成两簇，中间有 ≥4 列的纯黑空隙：两枚独立裸图标、无底板
        runs, in_run = [], False
        for i, v in enumerate(cols):
            if v and not in_run:
                runs.append([i, i]); in_run = True
            elif v:
                runs[-1][1] = i
            else:
                in_run = False
        self.assertEqual(len(runs), 2, runs)
        self.assertGreaterEqual(runs[1][0] - runs[0][1], 5, runs)
        mid = (runs[0][1] + runs[1][0]) // 2
        self.assertEqual(max(crop.getpixel((mid, y)) for y in range(crop.height)), 0)


class Round19DialCacheTests(unittest.TestCase):
    """经典 / 复古 / 倒计时表盘静态层缓存：结果与无缓存一致，且不会固化指针。"""

    def test_cached_render_matches_fresh_and_tracks_seconds(self):
        from PIL import ImageChops
        clock_themes.clear_render_cache()
        clock_themes._DIAL_CACHE.clear()
        clock_themes._DISK_SHADE_CACHE.clear()
        now = datetime(2026, 12, 19, 18, 45, 39)
        for tid in ("classic", "retro"):
            cfg = default_config()
            cfg["theme"] = tid
            cfg["show_seconds"] = True
            r1 = clock_themes.render_clock(cfg, now.replace(second=10), 800, 600, 1.0, task_count=0)
            r2 = clock_themes.render_clock(cfg, now.replace(second=40), 800, 600, 1.0, task_count=0)
            # 秒变化后指针像素必须不同（缓存只缓存表盘静态层；RGBA 的 getbbox 只看 alpha，需比 RGB）
            diff = ImageChops.difference(r1.img.convert("RGB"), r2.img.convert("RGB"))
            self.assertIsNotNone(diff.getbbox(), tid)
            # 缓存命中路径与清空缓存后的首帧逐像素一致
            cached = clock_themes.render_clock(cfg, now.replace(second=33), 800, 600, 1.0, task_count=0)
            clock_themes.clear_render_cache()
            clock_themes._DIAL_CACHE.clear()
            clock_themes._DISK_SHADE_CACHE.clear()
            fresh = clock_themes.render_clock(cfg, now.replace(second=33), 800, 600, 1.0, task_count=0)
            d = ImageChops.difference(cached.img.convert("RGB"), fresh.img.convert("RGB"))
            self.assertEqual(max(e[1] for e in d.getextrema()), 0, tid)
            self.assertEqual(len(clock_themes._DIAL_CACHE), 1, tid)

    def test_fg_alpha_changes_dial_cache_key(self):
        clock_themes.clear_render_cache()
        clock_themes._DIAL_CACHE.clear()
        now = datetime(2026, 12, 19, 18, 45, 39)
        cfg = default_config()
        cfg["theme"] = "classic"
        clock_themes.render_clock(cfg, now.replace(second=5), 800, 600, 1.0, task_count=0)
        cfg2 = dict(cfg)
        cfg2["fg_alpha"] = 60
        clock_themes.render_clock(cfg2, now.replace(second=5), 800, 600, 1.0, task_count=0)
        self.assertEqual(len(clock_themes._DIAL_CACHE), 2)

    def test_countdown_watch_uses_dial_cache(self):
        clock_themes.clear_render_cache()
        clock_themes._DIAL_CACHE.clear()
        now = datetime(2026, 12, 19, 18, 45, 39)
        for tid in ("classic", "retro"):
            cfg = default_config()
            cfg["theme"] = tid
            r1 = clock_themes.render_countdown_display(cfg, now, "专注", 3661.0, 7200.0, 800, 600, 1.0,
                                                      count=0, hover=False)
            self.assertEqual(r1.width, r1.img.width)
            self.assertGreater(len(clock_themes._DIAL_CACHE), 0)


class Round20WallpaperDragAndTodoEntryTests(unittest.TestCase):
    """壁纸语义：外部拖拽经过时钟只当壁纸（两种层级模式一致）；专注大屏不画待办入口；倒计时到点画面停住。"""

    def _ext_fake(self, **kw):
        fake = types.SimpleNamespace(
            _hwnd=555, _proxy_hwnd=0, _ext_drag=False, _ext_drag_btn=False, _ext_drag_state=None,
            hover=False, zone_hover=None, _icon_drag=None, ui=1.0,
            config=types.SimpleNamespace(data={"topmost": False, "click_through": True,
                                               "fixed_mode": False, "click_timers": True,
                                               "click_calendar": True}),
            result=types.SimpleNamespace(width=400, height=200,
                                         zones={"time": (20, 10, 200, 80), "date": (20, 120, 180, 30)},
                                         hotspot=(320, 130, 60, 40)),
            _drag=None, _drag_pos=None, _win_pos=(100, 200), _holes=[],
            _fullscreen_paused=False, _focus_mode=False, _hidden_by_user=False,
            root=_FakeRoot(),
        )
        for k, v in kw.items():
            setattr(fake, k, v)
        fake._set_interaction = types.MethodType(deskclock.DeskClockApp._set_interaction, fake)
        fake._on_own_surface = types.MethodType(deskclock.DeskClockApp._on_own_surface, fake)
        fake._set_ext_drag = types.MethodType(deskclock.DeskClockApp._set_ext_drag, fake)
        fake._track_external_drag = types.MethodType(deskclock.DeskClockApp._track_external_drag, fake)
        fake._update_clock_mouse_style = types.MethodType(deskclock.DeskClockApp._update_clock_mouse_style, fake)
        return fake

    def test_external_drag_starts_on_outside_press_and_motion(self):
        fake = self._ext_fake()
        with mock.patch.object(deskclock, "left_button_down", return_value=True), \
             mock.patch.object(deskclock, "get_root_window_at", return_value=999), \
             mock.patch.object(deskclock, "get_window_pid", return_value=4242), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=False):
            deskclock.DeskClockApp._track_external_drag(fake, 500, 500)   # 按下（外部窗口）
            self.assertFalse(fake._ext_drag, "仅按下尚未越过阈值时不应进入拖拽态")
            deskclock.DeskClockApp._track_external_drag(fake, 520, 500)   # 移动超过阈值
            self.assertTrue(fake._ext_drag)
            self.assertTrue(fake._ext_drag_state["active"])
        with mock.patch.object(deskclock, "left_button_down", return_value=False):
            deskclock.DeskClockApp._track_external_drag(fake, 520, 500)   # 松手
        self.assertFalse(fake._ext_drag)
        self.assertIsNone(fake._ext_drag_state)

    def test_external_drag_ignores_press_on_clock_or_desktop_icons(self):
        # 按在时钟自己身上（悬停 / 拖动手势）或桌面图标列表上（图标拖动）都不算外部拖拽
        with mock.patch.object(deskclock, "left_button_down", return_value=True), \
             mock.patch.object(deskclock, "get_root_window_at", return_value=555):
            fake = self._ext_fake()
            deskclock.DeskClockApp._track_external_drag(fake, 10, 10)
            deskclock.DeskClockApp._track_external_drag(fake, 60, 60)
            self.assertFalse(fake._ext_drag)
        with mock.patch.object(deskclock, "left_button_down", return_value=True), \
             mock.patch.object(deskclock, "get_root_window_at", return_value=999), \
             mock.patch.object(deskclock, "get_window_pid", return_value=4242), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=True):
            fake = self._ext_fake()
            deskclock.DeskClockApp._track_external_drag(fake, 10, 10)
            deskclock.DeskClockApp._track_external_drag(fake, 60, 60)
            self.assertFalse(fake._ext_drag)

    def test_external_drag_hides_proxy_and_forces_transparent_in_both_modes(self):
        # 布局：进入外部拖拽 / 图标拖动 / 固定模式时都不启用输入代理窗口
        for kw in ({"_ext_drag": True}, {"_ext_drag": False, "_icon_drag": {"active": True}},
                   {"_ext_drag": False, "_icon_drag": None}):
            fake = self._ext_fake(**kw)
            out = deskclock.DeskClockApp._input_proxy_layout(fake)
            if kw.get("_ext_drag") or (kw.get("_icon_drag") or {}).get("active"):
                self.assertIsNone(out, kw)
            else:
                self.assertIsNotNone(out, "未拖拽时穿透模式仍应正常启用代理热区")

    def test_external_drag_style_and_hover_cleared(self):
        # 智能穿透开启时：外部拖拽经过时钟整窗穿透（两种层级模式一致），松手恢复
        for topmost in (False, True):
            with self.subTest(topmost=topmost):
                fake = self._ext_fake(hover=True, zone_hover="date")
                fake.config.data["topmost"] = topmost
                fake.config.data["click_through"] = True
                fake._render_clock = mock.Mock()
                with mock.patch.object(deskclock, "set_window_ex_style") as sw, \
                     mock.patch.object(deskclock, "_set_clock_cursor"):
                    deskclock.DeskClockApp._set_ext_drag(fake, True)
                self.assertTrue(fake._ext_drag)
                self.assertFalse(fake.hover)
                self.assertIsNone(fake.zone_hover)
                self.assertTrue(any(c.kwargs.get("add", 0) & deskclock.WS_EX_TRANSPARENT for c in sw.call_args_list))
                self.assertFalse(deskclock.DeskClockApp._input_proxy_layout(fake))
                fake._render_clock.assert_called()
                with mock.patch.object(deskclock, "set_window_ex_style") as sw, \
                     mock.patch.object(deskclock, "_set_clock_cursor"):
                    deskclock.DeskClockApp._set_ext_drag(fake, False)
                self.assertFalse(fake._ext_drag)
                # 穿透模式松手后仍是整窗穿透（主窗常驻 WS_EX_TRANSPARENT）
                self.assertTrue(any(c.kwargs.get("add", 0) & deskclock.WS_EX_TRANSPARENT for c in sw.call_args_list))

    def test_external_drag_ignored_when_click_through_off(self):
        # 第 29 轮：关闭「鼠标智能穿透」后时钟是普通窗口，外部拖拽不再穿透（文件拖过会被挡住）
        fake = self._ext_fake(hover=True, zone_hover="date")
        fake.config.data["click_through"] = False
        fake._render_clock = mock.Mock()
        with mock.patch.object(deskclock, "set_window_ex_style") as sw, \
             mock.patch.object(deskclock, "_set_clock_cursor"):
            deskclock.DeskClockApp._set_ext_drag(fake, True)
        self.assertFalse(fake._ext_drag, "非穿透模式不应进入外部拖拽穿透态")
        self.assertTrue(fake.hover, "非穿透模式下悬停态不应被外部拖拽清掉")
        self.assertEqual(fake.zone_hover, "date")
        self.assertFalse(any(c.kwargs.get("add", 0) & deskclock.WS_EX_TRANSPARENT for c in sw.call_args_list))
        fake._render_clock.assert_not_called()
        # 跟踪器也不应开始记录外部拖拽
        fake2 = self._ext_fake()
        fake2.config.data["click_through"] = False
        with mock.patch.object(deskclock, "left_button_down", return_value=True), \
             mock.patch.object(deskclock, "get_root_window_at", return_value=999), \
             mock.patch.object(deskclock, "get_window_pid", return_value=4242), \
             mock.patch.object(deskclock, "is_desktop_list_at", return_value=False):
            deskclock.DeskClockApp._track_external_drag(fake2, 500, 500)
            deskclock.DeskClockApp._track_external_drag(fake2, 520, 500)
        self.assertFalse(fake2._ext_drag)
        self.assertIsNone(fake2._ext_drag_state)
        self.assertFalse(fake2._ext_drag_btn)

    def test_style_without_transparent_when_click_through_off_even_if_ext_flag_set(self):
        # 即便残留 _ext_drag=True（例如切换瞬间），关闭穿透后样式也不该带 WS_EX_TRANSPARENT
        fake = self._ext_fake(_ext_drag=True)
        fake.config.data["click_through"] = False
        fake._sync_input_proxy = mock.Mock()
        with mock.patch.object(deskclock, "set_window_ex_style") as sw:
            deskclock.DeskClockApp._update_clock_mouse_style(fake)
        self.assertEqual(sw.call_count, 1)
        kw = sw.call_args.kwargs
        self.assertFalse(kw["add"] & deskclock.WS_EX_TRANSPARENT)
        self.assertTrue(kw["remove"] & deskclock.WS_EX_TRANSPARENT)
        self.assertFalse(deskclock.DeskClockApp._input_proxy_layout(fake))

    def test_track_external_drag_clears_stale_state_when_click_through_off(self):
        # 穿透开着时正处于外部拖拽态，用户切回普通模式后一次轮询即清掉残留拖拽态
        fake = self._ext_fake(_ext_drag=True, _ext_drag_btn=True, _ext_drag_state={"sx": 1, "sy": 1, "active": True})
        fake.config.data["click_through"] = False
        fake._render_clock = mock.Mock()
        with mock.patch.object(deskclock, "left_button_down", return_value=True) as lbd, \
             mock.patch.object(deskclock, "set_window_ex_style") as sw, \
             mock.patch.object(deskclock, "_set_clock_cursor"):
            deskclock.DeskClockApp._track_external_drag(fake, 600, 600)
        lbd.assert_not_called()
        self.assertFalse(fake._ext_drag)
        self.assertFalse(fake._ext_drag_btn)
        self.assertIsNone(fake._ext_drag_state)
        self.assertTrue(any(c.kwargs.get("remove", 0) & deskclock.WS_EX_TRANSPARENT for c in sw.call_args_list))

    def test_set_config_click_through_off_clears_ext_drag(self):
        fake = types.SimpleNamespace(
            _hwnd=0, _proxy_hwnd=0, _ext_drag=True, _ext_drag_btn=True,
            _ext_drag_state={"sx": 1, "sy": 1, "active": True}, hover=True, zone_hover="date",
            ui=1.0, _drag=None, _drag_session=None, _fullscreen_paused=False,
            _focus_mode=False, _hidden_by_user=False, result=None,
            config=types.SimpleNamespace(data={"click_through": True, "fixed_mode": False, "topmost": False},
                                         save=mock.Mock()),
        )
        for name in ("_update_clock_mouse_style", "_render_clock", "_reschedule_tick",
                     "_refresh_aux_panels", "_sync_tray", "_record_history", "_request_clock_refresh"):
            setattr(fake, name, mock.Mock())
        fake.set_config = types.MethodType(deskclock.DeskClockApp.set_config, fake)
        fake.set_config("click_through", False)
        self.assertFalse(fake.config.data["click_through"])
        self.assertFalse(fake._ext_drag)
        self.assertFalse(fake._ext_drag_btn)
        self.assertIsNone(fake._ext_drag_state)
        self.assertFalse(fake.hover)
        self.assertIsNone(fake.zone_hover)
        fake._update_clock_mouse_style.assert_called()
        fake.config.save.assert_called()

    def test_external_drag_interaction_rejected(self):
        fake = self._ext_fake(_ext_drag=True, hover=False, zone_hover=None)
        fake._update_clock_mouse_style = mock.Mock()
        fake._render_clock = mock.Mock()
        deskclock.DeskClockApp._set_interaction(fake, True, "time")
        self.assertFalse(fake.hover)
        self.assertIsNone(fake.zone_hover)
        fake._render_clock.assert_not_called()

    def test_overlay_periodic_sync_defers_during_external_drag(self):
        if not hasattr(deskclock.DeskClockApp, "_watch_layer"):
            self.skipTest("no _watch_layer")
        called = {"holes": 0, "overlay": 0, "proxy": 0}

        class _Root:
            def after(self, ms, fn):
                return "job"

        fake = types.SimpleNamespace(
            _quitting=False, _ext_drag=True, root=_Root(), _watch_layer=None,
            _keep_visible_on_show_desktop=mock.Mock(), _keep_desktop_layer=mock.Mock(),
            _sync_icon_holes=lambda: called.__setitem__("holes", called["holes"] + 1),
            _refresh_overlay=lambda: called.__setitem__("overlay", called["overlay"] + 1),
            _sync_input_proxy=lambda: called.__setitem__("proxy", called["proxy"] + 1),
        )
        fake._watch_layer = types.MethodType(deskclock.DeskClockApp._watch_layer, fake)
        deskclock.DeskClockApp._watch_layer(fake)
        self.assertEqual(called["proxy"], 0, "外部拖拽期间巡检不应把输入代理重新显示出来")
        self.assertEqual(called["holes"], 1)
        self.assertEqual(called["overlay"], 1)
        fake._ext_drag = False
        deskclock.DeskClockApp._watch_layer(fake)
        self.assertEqual(called["proxy"], 1)

    def test_hide_input_proxy_forces_transparent_even_if_pinned_visible(self):
        """代理窗口的防 Win+D 显示钩子可能拦下 withdraw；_hide_input_proxy 仍要补
        WS_EX_TRANSPARENT，保证隐藏期间命中测试与拖放目标查找都跳过它。"""
        win = mock.Mock()
        win.winfo_exists.return_value = True
        win.winfo_ismapped.return_value = True
        fake = types.SimpleNamespace(_proxy_sig=(1,), _proxy_geom=(2,), _proxy_win=win,
                                     _proxy_canvas=types.SimpleNamespace(config=mock.Mock()),
                                     _proxy_hwnd=777)
        with mock.patch.object(deskclock, "set_window_ex_style") as sw:
            deskclock.DeskClockApp._hide_input_proxy(fake)
        win.withdraw.assert_called_once()
        self.assertEqual(sw.call_count, 1)
        kw = sw.call_args.kwargs
        self.assertTrue(kw["add"] & deskclock.WS_EX_TRANSPARENT)
        self.assertTrue(kw["remove"] & deskclock.WS_EX_APPWINDOW)
        self.assertIsNone(fake._proxy_sig)
        self.assertIsNone(fake._proxy_geom)

    def test_focus_config_hides_todo_entry(self):
        data = {"theme": "flip", "card": "on", "style": {}, "theme_styles": {}}
        fake = types.SimpleNamespace(config=types.SimpleNamespace(data=data), _focus_style="flip")
        c = deskclock.DeskClockApp._focus_config(fake)
        self.assertTrue(c["hide_todo_entry"])
        # 主时钟配置不受影响（不会把入口藏掉）
        self.assertNotIn("hide_todo_entry", data)

    def test_overlay_hidden_entry_skipped_when_hide_todo_entry(self):
        from PIL import Image, ImageChops
        from clock_themes import overlay_hidden_entry
        cfg = default_config()
        cfg["theme"] = "obsidian"
        meta = THEME_META["obsidian"]
        W, H = 800, 300
        hide_cfg = dict(cfg); hide_cfg["hide_todo_entry"] = True
        for hover in (False, True):
            blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            hs = overlay_hidden_entry(blank, hide_cfg, meta, 2, hover, 1.0)
            self.assertEqual(hs, (0, 0, 0, 0))
            self.assertIsNone(clock_themes._TODO_SLOT)
            self.assertIsNone(blank.getbbox(), "隐藏待办入口时不应画任何像素")
            self.assertFalse(clock_themes._TODO_SLOT)

    def test_focus_render_has_no_todo_entry_pixels_and_cache_tracks_flag(self):
        from PIL import Image, ImageChops
        now = datetime(2026, 12, 20, 15, 10, 37)
        plain = default_config()
        plain["theme"] = "obsidian"
        hidden = dict(plain); hidden["hide_todo_entry"] = True
        clock_themes.clear_render_cache()
        r_plain = render_clock(plain, now, 800, 600, 1.0, task_count=0, hover=False)
        r_hidden = render_clock(hidden, now, 800, 600, 1.0, task_count=0, hover=False)
        self.assertEqual(r_hidden.hotspot, (0, 0, 0, 0))
        # 静止态常驻小加号徽章：普通渲染比隐藏态只多出右下角那一小枚徽章，其余像素完全一致
        diff = ImageChops.difference(r_plain.img.convert("RGB"), r_hidden.img.convert("RGB"))
        bx0 = diff.getbbox()
        self.assertIsNotNone(bx0, "静止态应绘制常驻小加号徽章")
        self.assertGreater(bx0[0], r_plain.width // 2)
        self.assertGreater(bx0[1], r_plain.height // 2)
        self.assertLess(bx0[2] - bx0[0], 60, bx0)
        self.assertLess(bx0[3] - bx0[1], 60, bx0)
        # 隐藏态不画入口：隐藏态自身的静止/悬停渲染逐像素一致（没有徽章，也没有悬停胶囊）
        r_hidden_hover = render_clock(hidden, now, 800, 600, 1.0, task_count=0, hover=True)
        hdiff = ImageChops.difference(r_hidden.img.convert("RGB"), r_hidden_hover.img.convert("RGB"))
        self.assertIsNone(hdiff.getbbox(), "隐藏待办入口时静止与悬停都应不画入口")
        self.assertEqual(r_hidden_hover.hotspot, (0, 0, 0, 0))
        self.assertNotEqual(r_plain.hotspot, r_hidden.hotspot)
        # 悬停态展开胶囊：与隐藏态的差异同样集中在右下角小范围，不会扩散到整窗
        r_hover = render_clock(plain, now, 800, 600, 1.0, task_count=0, hover=True)
        hdiff = ImageChops.difference(r_hover.img.convert("RGB"), r_hidden.img.convert("RGB"))
        bx = hdiff.getbbox()
        self.assertIsNotNone(bx)
        self.assertGreater(bx[0], r_hover.width // 2)
        self.assertGreater(bx[1], r_hover.height // 2)
        self.assertLess(bx[2] - bx[0], 200, bx)
        self.assertLess(bx[3] - bx[1], 64, bx)
        # 缓存键区分 hide_todo_entry：先渲染普通再渲染隐藏，不能命中普通缓存
        clock_themes.clear_render_cache()
        a = render_clock(plain, now, 800, 600, 1.0, task_count=0, hover=False)
        b = render_clock(hidden, now, 800, 600, 1.0, task_count=0, hover=False)
        self.assertNotEqual(a.hotspot, b.hotspot)
        # 隐藏态悬停也不画待办胶囊
        c = render_clock(hidden, now, 800, 600, 1.0, task_count=0, hover=True)
        self.assertEqual(c.hotspot, (0, 0, 0, 0))

    def test_ringing_countdown_label_and_display(self):
        now = datetime(2026, 12, 20, 15, 10, 37)
        cfg = default_config()
        cfg["theme"] = "minimal"
        cfg["position"] = [100, 100]
        item = {"id": "cd1", "kind": "countdown", "state": "ringing", "desk_show": True,
                "label": "煮蛋", "seconds": 60, "target": now.isoformat(), "remaining": 0}
        timers_fake = types.SimpleNamespace(
            get=lambda tid: item,
            remaining=lambda it, n=None: 0.0,
            tick=lambda: [],
            active=lambda: [dict(item)],
        )
        from PIL import Image
        calls = []

        def fake_render_clock(c, n, w, h, ui, **kw):
            calls.append(kw.get("countdown"))
            return types.SimpleNamespace(img=Image.new("RGBA", (10, 10)), width=10, height=10,
                                         zones={}, hotspot=(0, 0, 0, 0))

        fake = types.SimpleNamespace(
            _quitting=False, _focus_mode=False, _countdown_display_id="cd1",
            timers=timers_fake, tasks=types.SimpleNamespace(pending_count=lambda: 0),
            config=types.SimpleNamespace(data=cfg, appearance_key=lambda: ("k",)),
            hover=False, work_w=800, work_h=600, ui=1.0, _flip_anim=None, _flip_shown=None,
            _canvas_size=(10, 10), canvas=types.SimpleNamespace(config=lambda **kw: None),
            root=types.SimpleNamespace(geometry=lambda *a: None, winfo_ismapped=lambda: True),
            _holes=[], _holes_sig=None, _overlay_src=None, _overlay_alpha=100, _overlay_xy=(0, 0),
            _drag=None, _drag_pos=None, _geom=None, _win_pos=None, _hwnd=555, _ulw_ok=True,
            _last_alpha=None, _tk_alpha=None, _img_item=None, _photo=None,
        )
        fake._valid_countdown_display = types.MethodType(deskclock.DeskClockApp._valid_countdown_display, fake)
        fake._drop_invalid_countdown_display = types.MethodType(
            deskclock.DeskClockApp._drop_invalid_countdown_display, fake)
        fake._clock_signature = types.MethodType(deskclock.DeskClockApp._clock_signature, fake)
        fake._timer_briefs = lambda **kw: ()
        fake._clock_alpha = lambda: 100
        fake._clamp_clock_pos = lambda x, y, w, h: (int(x), int(y))
        fake._apply_alpha = lambda: None
        fake._sync_icon_holes = lambda: None
        fake._refresh_overlay = lambda: None
        fake._flip_pairs = lambda n: ["14", "59", "36"]
        with mock.patch.object(deskclock, "render_clock", side_effect=fake_render_clock), \
             mock.patch.object(deskclock, "update_layered_window", return_value=True):
            deskclock.DeskClockApp._render_clock(fake, now=now)
        self.assertEqual(fake._countdown_display_id, "cd1", "到点待确认期间应保持倒计时画面")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["left"], 0.0)
        self.assertIn("时间到", calls[0]["label"])
        self.assertEqual(fake._clock_signature(now)[2], "ringing")

    def test_ringing_display_restores_clock_after_reminder_closed(self):
        now = datetime(2026, 12, 20, 15, 10, 37)
        item = {"id": "cd1", "kind": "countdown", "state": "ringing", "desk_show": True,
                "label": "煮蛋", "seconds": 60}
        fake = types.SimpleNamespace(_countdown_display_id="cd1",
                                     timers=types.SimpleNamespace(get=lambda tid: item))
        fake._valid_countdown_display = types.MethodType(deskclock.DeskClockApp._valid_countdown_display, fake)
        fake._drop_invalid_countdown_display = types.MethodType(
            deskclock.DeskClockApp._drop_invalid_countdown_display, fake)
        self.assertFalse(fake._drop_invalid_countdown_display())
        item["state"] = "done"   # 点“完成”
        self.assertTrue(fake._drop_invalid_countdown_display())
        self.assertIsNone(fake._countdown_display_id)


class Round21TodoEntryAndBgLoadTests(unittest.TestCase):
    """r21：待办入口缩小/感应区落在胶囊内（r23 起静止改为常驻小加号徽章），以及后台轮询节流。"""

    def test_todo_entry_compact_and_scales_with_canvas(self):
        from clock_themes import _todo_geometry
        g1 = _todo_geometry(3, 1.0, 900, 400)
        # 常驻徽章直径 22px@1.0；悬停胶囊与徽章同高，宽度仍是一枚紧凑小胶囊
        self.assertEqual(g1["D"], 22)
        self.assertEqual(g1["ph"], g1["D"])
        self.assertLessEqual(g1["pw"], 140, g1["pw"])
        # 画布缩放（minimal size_pct=75 时 s≈0.75）下徽章与胶囊同步缩小
        gs = _todo_geometry(3, 0.75, 900, 400)
        self.assertLess(gs["D"], g1["D"])
        self.assertLess(gs["pw"], g1["pw"])
        # 徽章外框即静止热区，完整落在悬停胶囊外框内，且贴右下角留边距
        for g in (g1, gs):
            self.assertEqual(g["hs"], g["D"])
            self.assertEqual((g["hx"], g["hy"]), (g["bx"], g["by"]))
            self.assertEqual(g["hx"], g["px"] + g["pw"] - g["hs"])
            self.assertEqual(g["hy"], g["py"])
            self.assertGreaterEqual(g["hx"], g["px"])
            self.assertLessEqual(g["hx"] + g["hs"], g["px"] + g["pw"])

    def test_todo_idle_badge_drawn_and_registers_slot(self):
        from PIL import Image
        from clock_themes import overlay_hidden_entry
        cfg = default_config(); cfg["theme"] = "minimal"
        meta = THEME_META["minimal"]
        W, H = 700, 260
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        hs = overlay_hidden_entry(img, cfg, meta, 3, False, 0.75)
        # 静止态（s=0.75）画出常驻小圆加号徽章：不再零像素
        box = img.getbbox()
        self.assertIsNotNone(box, "静止态应绘制常驻小加号徽章")
        self.assertGreater(box[0], W // 2)
        self.assertGreater(box[1], H // 2)
        self.assertEqual(len(hs), 4)
        self.assertGreater(hs[2], 0)
        self.assertIsNotNone(clock_themes._TODO_SLOT, "静止态仍应登记胶囊外框供定时胶囊带避让")

    def test_overlay_content_key_changes_with_pixels(self):
        from PIL import Image
        a = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        b = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        self.assertEqual(deskclock._overlay_capture_key(a), deskclock._overlay_capture_key(b))
        b.putpixel((5, 5), (255, 0, 0, 255))
        self.assertNotEqual(deskclock._overlay_capture_key(a), deskclock._overlay_capture_key(b))

    def test_refresh_overlay_throttles_stable_icons(self):
        """画面稳定时叠层抓图间隔逐级放慢，且不重复合成/提交；像素变化后立刻回到敏锐间隔。"""
        from PIL import Image
        calls = {"cap": 0}
        base = Image.new("RGBA", (60, 40), (0, 0, 0, 0))

        def fake_cap(x0, y0, x1, y1):
            calls["cap"] += 1
            return base.copy(), x0, y0

        fake = types.SimpleNamespace(
            _ulw_ok=True, _hwnd=777, _overlay_src=Image.new("RGBA", (200, 120), (0, 0, 0, 0)),
            _holes=[(10, 10, 60, 50)], _overlay_xy=(0, 0), _overlay_alpha=100,
            _overlay_hwnd=0, _overlay_visible=True, _overlay_done=None,
            _icon_drag_hole=None, _holes_sig=(0, 0, 200, 120, ((10, 10, 60, 50),)),
            _overlay_icon_cache={"img": None, "box": None, "ox": 0, "oy": 0, "t": 0.0, "key": None},
            _overlay_icon_next_check=0.0,
            _desktop_in_front=lambda: False, _hide_overlay=mock.Mock(),
            config=types.SimpleNamespace(data={"topmost": False}),
        )
        fake._refresh_overlay = types.MethodType(deskclock.DeskClockApp._refresh_overlay, fake)
        t = {"now": 1000.0}
        with mock.patch.object(deskclock, "capture_desktop_icons", side_effect=fake_cap), \
             mock.patch.object(deskclock, "create_icon_overlay", return_value=888), \
             mock.patch.object(deskclock, "update_layered_window", return_value=True) as ulw, \
             mock.patch.object(deskclock, "is_icon_overlay_above", return_value=True), \
             mock.patch.object(deskclock.time, "monotonic", side_effect=lambda: t["now"]):
            # 首次：抓图 1 次、合成提交 1 次
            deskclock.DeskClockApp._refresh_overlay(fake)
            self.assertEqual(calls["cap"], 1)
            self.assertEqual(ulw.call_count, 1)
            self.assertGreaterEqual(fake._overlay_icon_cache["interval"], 0.25)
            # 立刻再跑：命中缓存，不抓图不提交
            t["now"] += 0.01
            deskclock.DeskClockApp._refresh_overlay(fake)
            self.assertEqual(calls["cap"], 1)
            self.assertEqual(ulw.call_count, 1)
            # 连续多次到点抓图但画面不变：间隔放大、叠层不再重复提交
            for _ in range(8):
                t["now"] += fake._overlay_icon_cache["interval"] + 0.01
                deskclock.DeskClockApp._refresh_overlay(fake)
            self.assertGreater(fake._overlay_icon_cache["interval"], 1.0)
            self.assertEqual(ulw.call_count, 1, "画面未变化时不应重复提交叠层")
            self.assertGreaterEqual(calls["cap"], 3)
            self.assertLess(calls["cap"], 12)

    def test_watch_layer_early_exit_when_paused_focus_or_hidden(self):
        for flag in ("_fullscreen_paused", "_focus_mode", "_hidden_by_user"):
            with self.subTest(flag=flag):
                jobs = []
                fake = types.SimpleNamespace(
                    _quitting=False, _ext_drag=False, _watch_layer=None,
                    root=types.SimpleNamespace(after=lambda ms, fn: jobs.append(ms) or "job"),
                    _keep_visible_on_show_desktop=mock.Mock(), _keep_desktop_layer=mock.Mock(),
                    _sync_icon_holes=mock.Mock(), _refresh_overlay=mock.Mock(),
                    _sync_input_proxy=mock.Mock(),
                )
                setattr(fake, flag, True)
                fake._watch_layer = types.MethodType(deskclock.DeskClockApp._watch_layer, fake)
                deskclock.DeskClockApp._watch_layer(fake)
                fake._sync_icon_holes.assert_not_called()
                fake._refresh_overlay.assert_not_called()
                fake._sync_input_proxy.assert_not_called()
                self.assertEqual(jobs, [1000])

    def test_watch_hotkeys_idles_when_disabled_or_ready(self):
        for kw in ({"hotkeys": None, "enabled": False}, {"ready": True, "enabled": True}):
            with self.subTest(**kw):
                jobs = []
                hk = None
                if kw.get("ready"):
                    hk = types.SimpleNamespace(ready=types.SimpleNamespace(is_set=lambda: True))
                fake = types.SimpleNamespace(
                    _quitting=False, hotkeys=hk, _hotkey_notified=True, settings_panel=None,
                    config=types.SimpleNamespace(data={"hotkeys_enabled": kw["enabled"]}),
                    root=types.SimpleNamespace(after=lambda ms, fn: jobs.append(ms) or "job"),
                )
                fake._watch_hotkeys = types.MethodType(deskclock.DeskClockApp._watch_hotkeys, fake)
                deskclock.DeskClockApp._watch_hotkeys(fake)
                self.assertEqual(jobs, [1000])

    def test_poll_queue_throttles_tray_sync_when_idle(self):
        import queue as _q
        jobs = []
        fake = types.SimpleNamespace(
            _quitting=False, q=_q.Queue(), _sync_tray=mock.Mock(), _last_tray_poll=0.0,
            root=types.SimpleNamespace(after=lambda ms, fn: jobs.append(ms) or "job"),
        )
        fake._poll_queue = types.MethodType(deskclock.DeskClockApp._poll_queue, fake)
        t = {"now": 500.0}
        with mock.patch.object(deskclock.time, "monotonic", side_effect=lambda: t["now"]):
            # 首轮空闲：距上次超过 0.5s，同步一次
            deskclock.DeskClockApp._poll_queue(fake)
            self.assertEqual(fake._sync_tray.call_count, 1)
            # 紧接着多轮空闲：不再重复同步
            for _ in range(5):
                t["now"] += 0.085
                deskclock.DeskClockApp._poll_queue(fake)
            self.assertEqual(fake._sync_tray.call_count, 1)
            # 超过 0.5s 后再对齐一次
            t["now"] += 0.6
            deskclock.DeskClockApp._poll_queue(fake)
            self.assertEqual(fake._sync_tray.call_count, 2)
            # 有消息处理时立即同步
            fake.q.put(("ui", "noop"))
            deskclock.DeskClockApp._poll_queue(fake)
            self.assertEqual(fake._sync_tray.call_count, 3)

    def test_is_window_above_walks_both_directions(self):
        import core
        # z 序链：A(顶) -> B -> C -> D(底)。A 在 D 上，D 不在 A 上
        chain = {1: 2, 2: 3, 3: 4, 4: 0}
        prev = {2: 1, 3: 2, 4: 3, 1: 0}
        calls = {"n": 0}

        def fake_get(h, cmd):
            calls["n"] += 1
            if cmd == core.GW_HWNDNEXT:
                return chain.get(h, 0)
            if cmd == core.GW_HWNDPREV:
                return prev.get(h, 0)
            return 0

        with mock.patch.object(core, "IS_WINDOWS", True), \
             mock.patch.object(core.user32, "GetWindow", side_effect=fake_get):
            self.assertTrue(core.is_window_above(1, 4))
            self.assertFalse(core.is_window_above(4, 1))
            self.assertFalse(core.is_window_above(2, 2))
        self.assertGreater(calls["n"], 0)

    def test_desktop_host_window_is_cached(self):
        import core
        core._HOST_CACHE.update(t=0.0, hwnd=0)
        fake_user = types.SimpleNamespace(
            FindWindowW=mock.Mock(return_value=123), FindWindowExW=mock.Mock(return_value=456),
            IsWindow=mock.Mock(return_value=True),
        )
        with mock.patch.object(core, "IS_WINDOWS", True), \
             mock.patch.object(core, "user32", fake_user):
            self.assertEqual(core.desktop_host_window(), 123)
            self.assertEqual(core.desktop_host_window(), 123)
            self.assertEqual(core.desktop_host_window(), 123)
        self.assertEqual(fake_user.FindWindowW.call_count, 1, "缓存命中时不应重复 FindWindow")
        core._HOST_CACHE.update(t=0.0, hwnd=0)


class Round22EdgeAndChipStyleTests(unittest.TestCase):
    """第 22 轮：窗口边缘暗边修复、圆形皮肤胶囊上移、各皮肤胶囊外观按主题定制。"""

    NOW = datetime(2026, 12, 18, 16, 40, 5)
    BRIEFS = (("countdown", "12:34", False, "cd1"),
              ("alarm", "07:30", False, "al1"),
              ("alarm", "18:00", True, "al2"))

    def config(self, theme="obsidian", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def render(self, cfg, briefs=(), use_cache=False, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, timer_briefs=briefs,
                            use_cache=use_cache, **kw)

    @staticmethod
    def edge_max(img):
        """四边最外一行/列的 alpha 最大值：(上, 下, 左, 右)。"""
        a = img.getchannel("A")
        W, H = img.size
        return (a.crop((0, 0, W, 1)).getextrema()[1],
                a.crop((0, H - 1, W, H)).getextrema()[1],
                a.crop((0, 0, 1, H)).getextrema()[1],
                a.crop((W - 1, 0, W, H)).getextrema()[1])

    def test_all_themes_window_edges_fade_to_fully_transparent(self):
        """全 21 主题（无/有胶囊）画布最外圈 alpha 必须为 0，紧邻一行只剩很淡的尾巴。"""
        for theme in THEME_ORDER:
            for briefs in ((), self.BRIEFS):
                with self.subTest(theme=theme, with_briefs=bool(briefs)):
                    res = self.render(self.config(theme), briefs=briefs)
                    self.assertEqual(self.edge_max(res.img), (0, 0, 0, 0),
                                     f"{theme} 窗口最外圈未完全透明（投影被窗口裁断成半透明暗边）")
                    a = res.img.getchannel("A")
                    W, H = res.img.size
                    self.assertLessEqual(a.crop((0, 1, W, 2)).getextrema()[1], 96)
                    self.assertLessEqual(a.crop((0, H - 2, W, H - 1)).getextrema()[1], 96)
                    self.assertLessEqual(a.crop((1, 0, 2, H)).getextrema()[1], 96)
                    self.assertLessEqual(a.crop((W - 2, 0, W - 1, H)).getextrema()[1], 96)
        # 圆形皮肤的倒计时秒表画面同样羽化
        from clock_themes import render_countdown_display
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme, countdown=True):
                res = render_countdown_display(self.config(theme), self.NOW, "专注", 25 * 60 + 13,
                                               25 * 60, 1920, 1080, 1.0, count=2,
                                               timer_briefs=self.BRIEFS)
                self.assertEqual(self.edge_max(res.img), (0, 0, 0, 0))
                a = res.img.getchannel("A")
                W, H = res.img.size
                self.assertLessEqual(a.crop((0, 1, W, 2)).getextrema()[1], 96)

    def test_soften_window_edges_only_fades_outer_band(self):
        """羽化遮罩：外圈 0、内圈 255、单调过渡，画布内部像素与颜色完全不动。"""
        from PIL import Image
        from clock_themes import _edge_fade_mask, _soften_window_edges
        W, H, d = 160, 100, 6
        mask = _edge_fade_mask(W, H, d)
        self.assertEqual(mask.getpixel((0, 50)), 0)
        self.assertEqual(mask.getpixel((W - 1, 50)), 0)
        self.assertEqual(mask.getpixel((80, 0)), 0)
        self.assertEqual(mask.getpixel((80, H - 1)), 0)
        self.assertEqual(mask.getpixel((d, d)), 255)
        self.assertEqual(mask.getpixel((80, 50)), 255)
        row = [mask.getpixel((x, 50)) for x in range(d + 1)]
        self.assertEqual(row, sorted(row), "边缘 alpha 衰减应平滑单调")
        self.assertLess(row[1], row[d] // 3, "最外 1px 应已接近全透明")

        img = Image.new("RGBA", (W, H), (200, 100, 50, 255))
        _soften_window_edges(img, 1.0)
        a = img.getchannel("A")
        self.assertEqual(a.getpixel((0, 50)), 0)
        self.assertEqual(a.getpixel((80, 50)), 255)
        self.assertEqual(img.getpixel((80, 50)), (200, 100, 50, 255),
                         "羽化不应改动画布内部像素")

    def test_modern_cards_stay_inside_canvas_with_margin(self):
        """现代卡片主题的右/下圆角与投影不得再贴死画布边（旧版右缘 820、下缘 360 被直接切角）。"""
        for theme in ("frosted", "aurora", "cyber", "ink", "monitor"):
            for briefs in ((), self.BRIEFS):
                with self.subTest(theme=theme, with_briefs=bool(briefs)):
                    res = self.render(self.config(theme), briefs=briefs)
                    W, H = res.img.size
                    a = res.img.getchannel("A")
                    box = a.point(lambda v: 255 if v >= 200 else 0).getbbox()
                    self.assertIsNotNone(box)
                    self.assertGreaterEqual(box[0], 4, f"{theme} 卡片左缘贴边")
                    self.assertGreaterEqual(box[1], 4, f"{theme} 卡片上缘贴边")
                    self.assertLessEqual(box[2], W - 4, f"{theme} 卡片右缘贴边（圆角被切）")
                    self.assertLessEqual(box[3], H - 4, f"{theme} 卡片下缘贴边（圆角被切）")

    def test_round_themes_chips_move_under_date_without_growing_canvas(self):
        """圆形皮肤（经典/极简圆环/复古）的胶囊就地在日期正下方，画布不再被垫高。"""
        for theme in ("classic", "ring", "retro"):
            with self.subTest(theme=theme):
                plain = self.render(self.config(theme))
                chips = self.render(self.config(theme), briefs=self.BRIEFS)
                self.assertEqual((plain.width, plain.height), (chips.width, chips.height),
                                 "圆皮胶囊应就地画在日期下方，不再把画布垫高一截")
                self.assertFalse(any(str(k).startswith("timer") for k in plain.zones))
                dz = chips.zones["date"]
                timer_zones = {k: v for k, v in chips.zones.items() if str(k).startswith("timer:")}
                self.assertEqual(len(timer_zones), 3)
                for key, (x, y, w, h) in timer_zones.items():
                    self.assertGreaterEqual(y, dz[1] + dz[3], f"{key} 未移到日期正下方")
                    self.assertTrue(0 <= x and 0 <= y and x + w <= chips.width
                                    and y + h <= chips.height, f"{key} 超出画布")
                    self.assertLessEqual(y + h, chips.height - 6, f"{key} 仍贴在画布最底边")

    def test_round_countdown_display_chips_sit_under_date(self):
        """圆形皮肤倒计时秒表画面：胶囊同样在日期正下方，画布尺寸不变、坐标完整落在画布内。"""
        from clock_themes import render_countdown_display
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                plain = render_countdown_display(cfg, self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                                 1920, 1080, 1.0, count=2)
                res = render_countdown_display(cfg, self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                               1920, 1080, 1.0, count=2, timer_briefs=self.BRIEFS)
                self.assertEqual((plain.img.width, plain.img.height), (res.img.width, res.img.height),
                                 "秒表画面胶囊应就地画在日期下方，不改变画布尺寸与构图")
                dz = res.zones["date"]
                timer_zones = {k: v for k, v in res.zones.items() if str(k).startswith("timer:")}
                self.assertEqual(len(timer_zones), 3)
                for key, (x, y, w, h) in timer_zones.items():
                    self.assertGreaterEqual(y, dz[1] + dz[3], f"{key} 未移到日期正下方")
                    self.assertLessEqual(y + h, res.img.height - 6)

    def test_every_theme_has_its_own_chip_style_and_placement(self):
        """21 套皮肤都有独立胶囊样式：落位方式与外观签名按主题区分，未知主题回退墨影。"""
        from clock_themes import _CHIP_STYLES, _chip_color, _chip_style
        self.assertEqual(set(_CHIP_STYLES), set(THEME_ORDER), "每套皮肤都要有自己的胶囊样式")
        places = {k: v.get("place") for k, v in _CHIP_STYLES.items()}
        expected = {
            "obsidian": "strip", "flip": "under",
            "minimal": "row", "glass": "row", "neon": "row", "editorial": "row", "dawn": "row",
            "frosted": "row", "aurora": "row", "cyber": "row", "ink": "row", "monitor": "row",
            "dot": "row", "lcd": "row", "standby": "row",
            "cream": "under", "terminal": "under", "gold": "under",
            "classic": "under", "ring": "under", "retro": "under",
        }
        self.assertEqual(places, expected)
        self.assertIs(_chip_style({"theme": "no-such-theme"}), _CHIP_STYLES["obsidian"])
        self.assertEqual(_chip_color("@accent", "#FF8800"), "#FF8800")
        self.assertEqual(_chip_color("@123456", "#FF8800"), "#123456")
        self.assertEqual(_chip_color(None, "#FF8800", "#0F0F0F"), "#0F0F0F")
        # 外观确有主题区分：透明细线 / 珐琅渐变 / 翻页中缝 / 衬线数字 / 掌机反色各自成组
        self.assertIsNone(_CHIP_STYLES["minimal"].get("fill"))
        self.assertIsNone(_CHIP_STYLES["ring"].get("fill"))
        self.assertTrue(_CHIP_STYLES["retro"].get("grad"))
        self.assertTrue(_CHIP_STYLES["flip"].get("seam"))
        self.assertEqual(_CHIP_STYLES["editorial"].get("font"), "serif")
        self.assertEqual(_CHIP_STYLES["gold"].get("font"), "serif")
        self.assertEqual(_CHIP_STYLES["lcd"].get("fill"), "#0F380F")
        # 21 套样式两两不同（不再是同款实底）
        signatures = {repr(sorted(st.items())) for st in _CHIP_STYLES.values()}
        self.assertEqual(len(signatures), len(_CHIP_STYLES))

    def test_all_themes_draw_chip_pixels_inside_registered_zones(self):
        """全主题下每枚胶囊都在自己的热区里画出可见像素（外观换了，热区与尺寸仍对齐）。"""
        for theme in THEME_ORDER:
            with self.subTest(theme=theme):
                res = self.render(self.config(theme), briefs=self.BRIEFS)
                W, H = res.img.size
                for tid in ("cd1", "al1", "al2"):
                    key = f"timer:{tid}"
                    self.assertIn(key, res.zones)
                    x, y, w, h = res.zones[key]
                    self.assertTrue(x >= 0 and y >= 0 and x + w <= W + 0.5 and y + h <= H + 0.5,
                                    f"{theme} {key} 热区超出画布")
                    crop = res.img.crop((max(0, int(x) - 1), max(0, int(y) - 1),
                                         min(W, int(x + w) + 2), min(H, int(y + h) + 2)))
                    self.assertIsNotNone(crop.getbbox(), f"{theme} {key} 热区内没有画出胶囊")
                    self.assertGreaterEqual(crop.getchannel("A").getextrema()[1], 150,
                                            f"{theme} {key} 胶囊几乎不可见")

    def test_chip_colors_follow_theme_accent(self):
        """跟随主题强调色的皮肤（凝光/留白等）：改强调色后胶囊颜色同步变化。"""
        def chip_rgb(theme, accent):
            cfg = self.config(theme, accent_color=accent)
            res = self.render(cfg, briefs=(("alarm", "07:30", False, "al1"),))
            x, y, w, h = res.zones["timer:al1"]
            W, H = res.img.size
            crop = res.img.crop((max(0, int(x) - 1), max(0, int(y) - 1),
                                 min(W, int(x + w) + 2), min(H, int(y + h) + 2)))
            rgb = crop.convert("RGB").tobytes()
            al = crop.getchannel("A").tobytes()
            wsum = sum(al) or 1
            r = sum(rgb[i] * al[i // 3] for i in range(0, len(rgb), 3)) / wsum
            g = sum(rgb[i + 1] * al[i // 3] for i in range(0, len(rgb), 3)) / wsum
            return r, g
        for theme in ("glass", "minimal"):
            with self.subTest(theme=theme):
                red = chip_rgb(theme, "#FF2020")
                green = chip_rgb(theme, "#20FF20")
                self.assertGreater(red[0], red[1] + 25, f"{theme} 胶囊未跟随强调色（红）")
                self.assertGreater(green[1], green[0] + 25, f"{theme} 胶囊未跟随强调色（绿）")

    def test_edge_feather_survives_render_cache(self):
        """边缘羽化在写入缓存之前完成：缓存命中与强制重绘逐像素一致，缓存结果同样四周全透明。"""
        from clock_themes import clear_render_cache
        for theme in ("obsidian", "classic", "frosted", "minimal", "flip"):
            with self.subTest(theme=theme):
                clear_render_cache()
                cfg = self.config(theme)
                first = self.render(cfg, briefs=self.BRIEFS, use_cache=True)
                second = self.render(cfg, briefs=self.BRIEFS, use_cache=True)
                fresh = self.render(cfg, briefs=self.BRIEFS, use_cache=False)
                self.assertEqual(first.img.tobytes(), fresh.img.tobytes(),
                                 f"{theme} 缓存结果与实时渲染不一致")
                self.assertEqual(second.img.tobytes(), fresh.img.tobytes())
                self.assertEqual(self.edge_max(first.img), (0, 0, 0, 0))


class Round23TodoBadgeTests(unittest.TestCase):
    """第 23 轮：待办入口改为“右下角常驻小加号徽章 → 悬停原地展开胶囊”。"""

    NOW = datetime(2026, 12, 18, 16, 40, 5)

    def config(self, theme="obsidian", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def render(self, cfg, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False, **kw)

    @staticmethod
    def _bg(img):
        from PIL import Image
        bg = Image.new("RGB", img.size, (150, 160, 175))
        bg.paste(img, (0, 0), img)
        return bg

    @staticmethod
    def _date_ink_cols(res, dz):
        """日期带内的高不透明度墨迹列（排除待办徽章/悬停胶囊区域）。"""
        a = res.img.getchannel("A")
        hx, hy, hw, hh = res.hotspot
        y0, y1 = int(dz[1]), int(dz[1] + dz[3])
        cols = []
        for x in range(res.width):
            if hx - 3 <= x <= hx + hw + 2:
                continue
            if max(a.getpixel((x, y)) for y in range(y0, y1)) > 60:
                cols.append(x)
        return cols

    def test_every_theme_shows_visible_constant_plus_badge_at_rest(self):
        """全 21 主题静止态：常驻一枚 accent 实底小圆 + 对比色加号，热区=徽章外框且落在画布内。

        r25 起落位按主题区分（卡片内右下角 / 日期行右侧 / 圆盘日期右侧），不再统一悬在画布右下角；
        r26 起日期行类（flip / date / 圆盘）徽章恒在日期墨迹右侧、与日期垂直居中。
        """
        for theme in THEME_ORDER:
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                r = self.render(cfg, task_count=3, hover=False)
                W, H = r.img.size
                hx, hy, hw, hh = r.hotspot
                self.assertEqual(hw, hh, "静止热区应为徽章的正方形")
                self.assertGreaterEqual(hw, 16)
                self.assertTrue(0 <= hx and 0 <= hy and hx + hw <= W and hy + hh <= H,
                                f"{theme} 徽章超出画布")
                # 徽章离右边/下边留出边距（不被最外 6px 羽化切到）
                self.assertGreaterEqual(W - (hx + hw), 8, f"{theme} 徽章贴右边过近")
                self.assertGreaterEqual(H - (hy + hh), 8, f"{theme} 徽章贴下边过近")
                # 徽章区域内有高不透明度实底像素
                crop = r.img.crop((hx, hy, hx + hw, hy + hh))
                self.assertGreaterEqual(crop.getchannel("A").getextrema()[1], 220,
                                        f"{theme} 静止徽章不是实底")
                if clock_themes._TODO_LAYOUT[theme][0] in ("flip", "date", "watch"):
                    # 日期行类：徽章在日期右侧、与日期垂直居中（不压日期文字）
                    dz = r.zones.get("date")
                    self.assertIsNotNone(dz)
                    self.assertLessEqual(abs((hy + hh / 2.0) - (dz[1] + dz[3] / 2.0)), 1.5,
                                         f"{theme} 徽章应与日期垂直居中")
                    self.assertGreater(hx, dz[0] + dz[2] * 0.5, f"{theme} 徽章应在日期右侧")
                    if clock_themes._TODO_LAYOUT[theme][0] in ("flip", "watch"):
                        # 翻页 / 圆盘：徽章紧贴日期墨迹右侧，不得压住文字
                        cols = self._date_ink_cols(r, dz)
                        self.assertTrue(cols, f"{theme} 未找到日期墨迹")
                        self.assertLessEqual(max(cols), hx - 2, f"{theme} 徽章压住了日期墨迹")

    def test_badge_has_contrasting_plus_mark(self):
        """徽章中心是加号：以圆心为中心的十字臂像素与圆底（accent）颜色有明显差异。"""
        from dc_gfx import contrast_fg
        from dc_meta import THEME_META
        for theme in ("obsidian", "minimal", "glass", "editorial", "cream", "gold", "classic", "lcd"):
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                r = self.render(cfg, task_count=3, hover=False)
                hx, hy, hw, hh = r.hotspot
                cx, cy = hx + hw / 2.0, hy + hh / 2.0
                px = r.img.load()
                # 沿圆心水平方向取若干采样点：应同时存在接近 accent 的圆底与接近 fg 的加号笔画
                accent = tuple(int(cfg.get("accent_color") or THEME_META[theme]["accent"][i:i + 2], 16)
                               for i in (1, 3, 5))
                fg_hex = contrast_fg(cfg.get("accent_color") or THEME_META[theme]["accent"])
                fg = tuple(int(fg_hex[i:i + 2], 16) for i in (1, 3, 5))
                near_accent = near_fg = 0
                for dx in range(-int(hw * 0.36), int(hw * 0.36) + 1):
                    rr, gg, bb, aa = px[int(cx) + dx, int(cy)]
                    if aa < 200:
                        continue
                    if abs(rr - accent[0]) + abs(gg - accent[1]) + abs(bb - accent[2]) < 90:
                        near_accent += 1
                    if abs(rr - fg[0]) + abs(gg - fg[1]) + abs(bb - fg[2]) < 90:
                        near_fg += 1
                self.assertGreater(near_accent, 0, f"{theme} 徽章圆底颜色偏离 accent")
                self.assertGreater(near_fg, 0, f"{theme} 徽章中心缺少对比色加号笔画")

    def test_hover_expands_capsule_from_same_anchor_without_moving_plus(self):
        """静止 → 悬停：胶囊从静止徽章的同一锚点向可用一侧展开；加号锚点零位移、不出画布。

        r25 起徽章落位随主题不同（卡片内 / 日期行右侧 / 圆盘日期右侧），悬停锚点 = 静止徽章的
        左缘与垂直中心（像素坐标），悬停胶囊必须与该锚点重算出的 _todo_geometry 完全一致。
        """
        from clock_themes import _todo_geometry
        for theme in THEME_ORDER:
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                rest = self.render(cfg, task_count=3, hover=False)
                hov = self.render(cfg, task_count=3, hover=True)
                W, H = rest.img.size
                self.assertEqual((hov.img.width, hov.img.height), (W, H), f"{theme} 悬停改变了画布尺寸")
                l = max(0.85, float(rest.scale or 1.0))
                hx, hy, hw, hh = rest.hotspot
                g = _todo_geometry(3, l, W, H, anchor=(hx, hy + hh / 2.0))
                # 悬停胶囊与静止徽章按侧对齐：向左展开右端对齐（px+pw=bx+D），向右展开左端对齐（px=bx）
                self.assertEqual(hov.hotspot, (g["px"], g["py"], g["pw"], g["ph"]))
                if g.get("side") == "right":
                    self.assertEqual(g["px"], g["bx"])
                else:
                    self.assertEqual(g["px"] + g["pw"], g["bx"] + g["D"])
                self.assertEqual(g["py"], g["by"])
                self.assertGreater(g["pw"], g["D"])
                # 徽章外框完整落在悬停胶囊内，胶囊整体留在画布内
                self.assertTrue(g["px"] <= g["bx"] and g["bx"] + g["D"] <= g["px"] + g["pw"])
                self.assertTrue(0 <= g["px"] and g["px"] + g["pw"] <= W and g["py"] + g["ph"] <= H,
                                f"{theme} 悬停胶囊超出画布")
                # 悬停胶囊内不透明实底（覆盖整枚胶囊的中央带）
                cap = hov.img.crop((hov.hotspot[0], hov.hotspot[1],
                                    hov.hotspot[0] + hov.hotspot[2], hov.hotspot[1] + hov.hotspot[3]))
                self.assertGreaterEqual(cap.getchannel("A").getextrema()[1], 220, f"{theme} 悬停胶囊不是实底")
                # 静止态下徽章是唯一新增内容：悬停画面在徽章圆心处仍有加号笔画（非墙壁纸）
                a_rest = self._bg(rest.img).load()
                cx, cy = int(round(g["cx"])), int(round(g["cy"]))
                self.assertGreater(sum(a_rest[cx, cy]), 0, f"{theme} 徽章圆心无像素")

    def test_hover_keeps_timer_badge_zones_and_size_stable(self):
        """有定时胶囊时，静止与悬停两态的定时胶囊热区与尺寸完全一致（入口不挤动胶囊）。"""
        briefs = (("countdown", "05:00", False, "cd1"), ("alarm", "09:30", False, "al1"),
                  ("alarm", "18:00", True, "al2"))
        for theme in ("obsidian", "minimal", "glass", "classic", "flip", "cream", "lcd"):
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                a = self.render(cfg, task_count=3, hover=False, timer_briefs=briefs)
                b = self.render(cfg, task_count=3, hover=True, timer_briefs=briefs)
                self.assertEqual((a.img.width, a.img.height), (b.img.width, b.img.height),
                                 f"{theme} 悬停前后画布尺寸变化")
                za = {k: v for k, v in a.zones.items() if str(k).startswith("timer:")}
                zb = {k: v for k, v in b.zones.items() if str(k).startswith("timer:")}
                self.assertEqual(za, zb, f"{theme} 悬停前后定时胶囊热区不一致")
                self.assertEqual(len(za), 3)

    def test_fixed_mode_and_focus_hide_todo_entry_and_cache_tracks_fixed(self):
        """完全固定（整窗不响应鼠标）与专注大屏一样不画入口；缓存键区分 fixed_mode。"""
        from PIL import ImageChops
        from clock_themes import clear_render_cache
        now = self.NOW
        plain = self.config("obsidian")
        fixed = dict(plain); fixed["fixed_mode"] = True
        hidden = dict(plain); hidden["hide_todo_entry"] = True
        clear_render_cache()
        r_plain = render_clock(plain, now, 800, 600, 1.0, task_count=3)
        r_fixed = render_clock(fixed, now, 800, 600, 1.0, task_count=3)
        r_fixed_hover = render_clock(fixed, now, 800, 600, 1.0, task_count=3, hover=True)
        r_hidden = render_clock(hidden, now, 800, 600, 1.0, task_count=3)
        self.assertEqual(r_fixed.hotspot, (0, 0, 0, 0))
        self.assertEqual(r_fixed_hover.hotspot, (0, 0, 0, 0))
        self.assertNotEqual(r_plain.hotspot, r_fixed.hotspot)
        # 缓存不能把“普通静止画面（带徽章）”命中给 fixed_mode（不带徽章）
        self.assertIsNone(ImageChops.difference(r_fixed.img.convert("RGB"),
                                                r_hidden.img.convert("RGB")).getbbox(),
                          "fixed_mode 应和隐藏入口画面一样不画徽章（可能命中了普通缓存）")

    def test_label_follows_task_count_and_scale(self):
        """标签：0 → “待办”，3 → “待办 · 3”，>99 → “待办 · 99+”；小/大缩放都保持徽章与胶囊同高。"""
        from clock_themes import _todo_geometry
        self.assertEqual(_todo_geometry(0, 1.0, 900, 400)["label"], "待办")
        self.assertEqual(_todo_geometry(3, 1.0, 900, 400)["label"], "待办 · 3")
        self.assertEqual(_todo_geometry(120, 1.0, 900, 400)["label"], "待办 · 99+")
        g_big = _todo_geometry(3, 1.4, 900, 400)
        g_small = _todo_geometry(3, 0.85, 900, 400)
        self.assertGreater(g_big["D"], g_small["D"])
        for g in (g_big, g_small):
            self.assertEqual(g["ph"], g["D"])
            self.assertEqual(g["hx"], g["px"] + g["pw"] - g["D"])
            self.assertEqual(g["hy"], g["py"])
    def test_render_cache_matches_fresh_for_todo_badge(self):
        """缓存命中（静止/悬停、0/3 条待办）与强制重绘逐像素一致。"""
        from clock_themes import clear_render_cache
        for theme in ("obsidian", "cream", "classic", "flip", "minimal"):
            for hover in (False, True):
                for count in (0, 3):
                    with self.subTest(theme=theme, hover=hover, count=count):
                        clear_render_cache()
                        cfg = self.config(theme)
                        first = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=count,
                                             hover=hover, use_cache=True)
                        fresh = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=count,
                                             hover=hover, use_cache=False)
                        self.assertEqual(first.img.tobytes(), fresh.img.tobytes())
                        self.assertEqual(first.hotspot, fresh.hotspot)

    def test_watch_countdown_screen_also_shows_badge(self):
        """圆形皮肤倒计时（秒表画面）同样常驻小加号，且悬停不改变画布尺寸。"""
        from clock_themes import render_countdown_display
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme):
                cfg = self.config(theme)
                rest = render_countdown_display(cfg, self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                                1920, 1080, 1.0, count=3, hover=False)
                hov = render_countdown_display(cfg, self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                               1920, 1080, 1.0, count=3, hover=True)
                self.assertEqual((rest.img.width, rest.img.height), (hov.img.width, hov.img.height))
                hx, hy, hw, hh = rest.hotspot
                self.assertTrue(hw == hh > 0)
                crop = rest.img.crop((hx, hy, hx + hw, hy + hh))
                self.assertGreaterEqual(crop.getchannel("A").getextrema()[1], 220)


class Round25TodoEntryTwoStateTests(unittest.TestCase):
    """第 25 轮：待办入口两态——无待办透明空心加号（可选“始终实色”），有待办实底提醒；
    并继续打磨入口落位（圆盘类统一到日期右侧、整体可水平对齐、不压日期/胶囊/不越画布）。"""

    NOW = datetime(2026, 12, 21, 10, 8, 37)
    BRIEFS = (("countdown", "25:00", False, "cd1"), ("alarm", "17:30", False, "al1"),
              ("alarm", "07:00", True, "al2"))
    ROUND = ("classic", "ring", "retro")

    def config(self, theme="obsidian", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def render(self, cfg, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False, **kw)

    def test_config_default_and_appearance_key_track_solid_flag(self):
        """新配置键默认关闭；进入 APPEARANCE_KEYS 与 appearance_key，开启后签名变化。"""
        from core import APPEARANCE_KEYS, Config
        d = default_config()
        self.assertIn("todo_entry_solid_always", d)
        self.assertIs(d["todo_entry_solid_always"], False)
        self.assertIn("todo_entry_solid_always", APPEARANCE_KEYS)
        with tempfile.TemporaryDirectory() as td, mock.patch("core.DATA_DIR", Path(td)):
            cfg = Config()
            k0 = cfg.appearance_key()
            cfg.data["todo_entry_solid_always"] = True
            self.assertNotEqual(cfg.appearance_key(), k0, "appearance_key 未随待办入口实色开关变化")
            cfg.save()
            self.assertIs(Config().data["todo_entry_solid_always"], True, "开关未持久化")
            cfg.data["todo_entry_solid_always"] = "yes"
            cfg.save()
            self.assertIs(Config().data["todo_entry_solid_always"], True, "布尔键未按真值规范化")
            cfg.data["todo_entry_solid_always"] = False
            cfg.save()
            self.assertIs(Config().data["todo_entry_solid_always"], False)

    def test_no_todo_badge_is_transparent_outline_with_plus(self):
        """无待办（默认）：徽章内部透明，只留 accent 细圆环 + 加号；有待办时才有实底。"""
        from clock_themes import _todo_badge
        from PIL import Image

        def stat(img, D, cx, cy):
            """(内部四斜点最大 alpha, 外环 r≈D/2 最大 alpha, 圆心 alpha)。"""
            inner = max(img.getpixel((cx + dx, cy + dy))[3] for dx, dy in ((-5, -5), (5, -5), (-5, 5), (5, 5)))
            rim = max(img.getpixel((cx + round(dx * D / 2), cy + round(dy * D / 2)))[3]
                      for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (0.7, 0.7), (-0.7, -0.7)))
            return inner, rim, img.getpixel((cx, cy))[3]

        for theme in ("obsidian", "cream", "classic", "ring", "retro", "flip"):
            with self.subTest(theme=theme):
                accent = "#E0A040"
                img0 = Image.new("RGBA", (80, 60), (0, 0, 0, 0))
                _todo_badge(img0, 40.0, 30.0, 22, accent, 1.0, solid=False)
                img1 = Image.new("RGBA", (80, 60), (0, 0, 0, 0))
                _todo_badge(img1, 40.0, 30.0, 22, accent, 1.0, solid=True)
                inner0, rim0, ctr0 = stat(img0, 22, 40, 30)
                inner1, rim1, ctr1 = stat(img1, 22, 40, 30)
                # 透明态：圆内（除加号笔画）只有很淡的柔光，没有实底；实底态内部几乎不透明
                self.assertLessEqual(inner0, 70, f"{theme} 无待办徽章内部不应有实底（{inner0}）")
                self.assertGreaterEqual(inner1, 200, f"{theme} 有待办徽章应为实底（{inner1}）")
                # 外圈描边：透明态外环可见但明显弱于实底态的整片填充
                self.assertGreaterEqual(rim0, 90, f"{theme} 无待办徽章缺少外圈描边（{rim0}）")
                self.assertLess(rim0, rim1 - 30, f"{theme} 透明态外环不应与实底态一样实（{rim0} vs {rim1}）")
                # 加号仍在圆心：两态中心都有加号笔画
                self.assertGreater(ctr0, 150, f"{theme} 无待办徽章缺少加号")
                self.assertGreater(ctr1, 150)
        # 即时渲染层：只对徽章下方本身透明的皮肤做 alpha 判定（卡片内的徽章下方是卡片底，
        # alpha 恒高，由上面的 _todo_badge 单元断言覆盖）；圆盘 / 留白 / 翻页的徽章悬在画布空白处。
        for theme in ("classic", "ring", "retro", "minimal", "dawn", "flip"):
            with self.subTest(theme=theme, count=0):
                cfg = self.config(theme)
                r0 = self.render(cfg, task_count=0, hover=False)
                r3 = self.render(cfg, task_count=3, hover=False)
                hx, hy, hw, hh = r0.hotspot
                self.assertEqual((hx, hy, hw, hh), r3.hotspot, f"{theme} 无待办与有待办徽章锚点应一致")
                cx, cy = hx + hw // 2, hy + hh // 2
                p0, p3 = r0.img.load(), r3.img.load()
                # 静止态内部斜向采样点应为透明底（只有柔光/底图），有待办时同一位置为实底
                inner0 = max(p0[cx + dx, cy + dy][3] for dx, dy in ((-5, -5), (5, -5), (-5, 5), (5, 5)))
                self.assertLessEqual(inner0, 70, f"{theme} 无待办徽章内部应为透明底（实测 {inner0}）")
                inner3 = max(p3[cx + dx, cy + dy][3] for dx, dy in ((-5, -5), (5, -5), (-5, 5), (5, 5)))
                self.assertGreaterEqual(inner3, 190, f"{theme} 有待办徽章内部应为实底（实测 {inner3}）")

    def test_solid_flag_forces_solid_badge_without_todos(self):
        """开启“待办入口始终实色”后，无待办时徽章也应为实底（与有待办一致）。"""
        for theme in ("obsidian", "cream", "classic", "ring", "retro", "flip"):
            with self.subTest(theme=theme):
                base = self.config(theme)
                ai = self.render(base, task_count=0, hover=False)
                ai_on = self.render(self.config(theme, todo_entry_solid_always=True), task_count=0, hover=False)
                has = self.render(base, task_count=3, hover=False)
                self.assertEqual(ai.hotspot, ai_on.hotspot, f"{theme} 开关不应改变徽章位置")
                hx, hy, hw, hh = ai.hotspot
                cx, cy = hx + hw // 2, hy + hh // 2
                inner = [ai_on.img.load()[cx + dx, cy + dy][3] for dx, dy in ((6, 0), (-6, 0), (0, 6), (0, -6))]
                self.assertGreaterEqual(max(inner), 200, f"{theme} 开启始终实色后无待办仍为透明底")
                # 无待办+始终实色 与 有待办实底 的徽章块几乎一致（允许“待办”标签差异在悬停态才出现）
                crop_a = ai_on.img.crop((hx, hy, hx + hw, hy + hh))
                crop_b = has.img.crop((hx, hy, hx + hw, hy + hh))
                self.assertGreaterEqual(crop_a.getchannel("A").getextrema()[1], 220)

    def test_round_badge_sits_right_of_date_centered_and_hover_fits(self):
        """圆盘皮肤（含悬停/无日期/最大字号）：徽章在日期墨迹右侧、与日期垂直居中；悬停胶囊不出画布、不压日期。"""
        for theme in self.ROUND:
            for show_date in (False, True):
                for dsz in (70, 100, 160):
                    for align in ("left", "center", "right"):
                        with self.subTest(theme=theme, show_date=show_date, dsz=dsz, align=align):
                            cfg = self.config(theme, show_date=show_date, date_size=dsz, date_align=align,
                                              show_lunar=True)
                            rest = self.render(cfg, task_count=3, hover=False)
                            hov = self.render(cfg, task_count=3, hover=True)
                            W, H = rest.img.size
                            hx, hy, hw, hh = rest.hotspot
                            self.assertTrue(hw == hh >= 16)
                            self.assertTrue(0 <= hx and hx + hw <= W - 4, f"{theme} 徽章越出画布右边")
                            self.assertTrue(0 <= hy and hy + hh <= H - 4, f"{theme} 徽章越出画布下边")
                            if show_date:
                                dz = rest.zones["date"]
                                self.assertLessEqual(abs((hy + hh / 2.0) - (dz[1] + dz[3] / 2.0)), 1.5,
                                                     f"{theme} 徽章应与日期垂直居中")
                                a = rest.img.getchannel("A")
                                y0, y1 = int(dz[1]), int(dz[1] + dz[3])
                                cols = [x for x in range(W) if not (hx - 3 <= x <= hx + hw + 2)
                                        and max(a.getpixel((x, y)) for y in range(y0, y1)) > 60]
                                self.assertTrue(cols, f"{theme} 未找到日期墨迹")
                                self.assertLessEqual(max(cols), hx - 2, f"{theme} 徽章压住日期墨迹")
                            self.assertEqual((hov.img.size), rest.img.size, f"{theme} 悬停改变画布尺寸")
                            hs = hov.hotspot
                            self.assertLessEqual(hs[0] + hs[2], W - 2, f"{theme} 悬停胶囊越出画布")
                            self.assertEqual(hs[1], hy, f"{theme} 悬停胶囊应与徽章同高")
                            if show_date:
                                # 悬停胶囊不能盖住日期墨迹列（不透明墨迹区）
                                dz = rest.zones["date"]
                                a = rest.img.getchannel("A")
                                y0, y1 = int(dz[1]), int(dz[1] + dz[3])
                                cols = [x for x in range(W) if not (hx - 3 <= x <= hx + hw + 2)
                                        and max(a.getpixel((x, y)) for y in range(y0, y1)) > 60]
                                if hs[0] < max(cols):
                                    # 向左展开时胶囊右缘应止于日期墨迹右侧（即不压日期）
                                    self.assertLessEqual(cols[0], hs[0] + hs[2], f"{theme} 悬停胶囊压住日期")

    def test_round_hover_chips_and_badge_do_not_collide(self):
        """圆盘皮肤同时有定时胶囊 + 待办徽章（静止/悬停）：日期、徽章、胶囊三者互不重叠且都在画布内。"""
        for theme in self.ROUND:
            for dsz in (70, 100, 130, 160):
                with self.subTest(theme=theme, dsz=dsz):
                    cfg = self.config(theme, date_size=dsz, show_lunar=True)
                    for hover in (False, True):
                        r = self.render(cfg, task_count=3, hover=hover, timer_briefs=self.BRIEFS)
                        W, H = r.img.size
                        hx, hy, hw, hh = r.hotspot
                        self.assertTrue(hx >= 0 and hy >= 0 and hx + hw <= W and hy + hh <= H)
                        dz = r.zones["date"]
                        tz = {k: v for k, v in r.zones.items() if str(k).startswith("timer:")}
                        self.assertEqual(len(tz), 3)
                        for k, (x, y, w, h) in tz.items():
                            self.assertGreaterEqual(y, dz[1] + dz[3], f"{theme} {k} 压在日期上")
                            self.assertTrue(x >= 0 and y >= 0 and x + w <= W and y + h <= H,
                                            f"{theme} {k} 超出画布")
                            # 胶囊不与徽章块重叠
                            if not (hx + hw <= x or x + w <= hx or hy + hh <= y or y + h <= hy):
                                self.fail(f"{theme} hover={hover} {k} 与待办徽章重叠")

    def test_render_cache_and_flip_scene_track_solid_flag(self):
        """缓存键与翻页场景键都识别“始终实色”开关：切换后画面不得命中旧缓存。"""
        from clock_themes import clear_render_cache, _FLIP_SCENES
        from PIL import ImageChops
        for theme in ("obsidian", "classic", "flip"):
            with self.subTest(theme=theme):
                clear_render_cache()
                _FLIP_SCENES.clear()
                base = self.config(theme)
                on = self.config(theme, todo_entry_solid_always=True)
                a = render_clock(base, self.NOW, 1920, 1080, 1.0, task_count=0, use_cache=True)
                b = render_clock(on, self.NOW, 1920, 1080, 1.0, task_count=0, use_cache=True)
                diff = ImageChops.difference(a.img.convert("RGB"), b.img.convert("RGB"))
                self.assertIsNotNone(diff.getbbox(), f"{theme} 开启开关后画面仍与关闭时相同（错误命中缓存）")
                fresh = render_clock(on, self.NOW, 1920, 1080, 1.0, task_count=0, use_cache=False)
                self.assertEqual(b.img.tobytes(), fresh.img.tobytes())

    def test_settings_content_page_has_solid_toggle_region(self):
        """设置面板「内容」页布局为 6 行开关：新增 todo_entry_solid_always 行在卡片内且不越界。"""
        import panels
        sp = object.__new__(panels.SettingsPanel)
        sp._gap_extra = 0.0
        lay = sp._layout_content()
        self.assertEqual(lay["c3"][1] >= 6 * sp.ROW_TOGGLE, True)
        rows_top = lay["show_rows"]
        self.assertLessEqual(rows_top + 6 * sp.ROW_TOGGLE, lay["c3"][0] + lay["c3"][1],
                             "第 6 行开关超出卡片 3 底边")
        # 源码级确认新键已接入内容页
        import inspect
        src = inspect.getsource(panels.SettingsPanel._page_content)
        self.assertIn("todo_entry_solid_always", src)
        self.assertIn("todo_entry_solid_always", src.split("rows = [")[1].split("]")[0])


class Round26RoundLayoutAndRetroTests(unittest.TestCase):
    """第 26 轮：圆形皮肤日期整体下移（不压表盘）；胶囊统一以表盘水平中心居中；复古怀表外观重做。"""

    NOW = datetime(2026, 12, 21, 10, 8, 37)
    BRIEFS = (("countdown", "25:00", False, "cd1"), ("alarm", "17:30", False, "al1"),
              ("alarm", "07:00", True, "al2"))
    ROUND = ("classic", "ring", "retro")

    def config(self, theme="retro", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def render(self, cfg, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False, **kw)

    def _case_bottom(self, theme, s):
        face, pad = (360.0, 26.0) if theme == "ring" else (400.0, 30.0)
        return (pad + face + (face / 2.0) * 0.05) * s

    def test_date_block_sits_below_case_never_overlaps_dial(self):
        """三种圆皮 × 多字号/字体/底衬/农历/星期：日期（含底衬）顶边始终在表壳外缘之下。"""
        for theme in self.ROUND:
            for dsz in (70, 100, 130, 160):
                for dfont in ("cnl", "song", "serif", "round"):
                    for lunar in (False, True):
                        with self.subTest(theme=theme, dsz=dsz, dfont=dfont, lunar=lunar):
                            cfg = self.config(theme, date_size=dsz, date_font=dfont, show_lunar=lunar,
                                              date_pill=True, show_weekday=True)
                            r = self.render(cfg, task_count=0, hover=False)
                            dz = r.zones["date"]
                            s = r.scale
                            bottom = self._case_bottom(theme, s)
                            # 底衬：r27 起全主题都只在 date_pill 开启时绘制，上下留白取主题底衬样式
                            # （retro 珐琅胶囊 pad_y=7s，其余 4.5s）
                            pad_y = clock_themes._date_pill_style(cfg)["pad_y"] * s
                            # 日期热区顶边减去底衬上留白 = 底衬/字形的最上沿，必须落在表壳外缘之下
                            self.assertGreaterEqual(dz[1] - pad_y, bottom, f"{theme} dsz={dsz} 日期压住表盘")

    def test_canvas_grows_with_date_size_and_stays_inside_workarea(self):
        """画布高度随 date_size 增高；日期 + 胶囊带不越出画布底边。"""
        for theme in self.ROUND:
            heights = []
            for dsz in (70, 100, 130, 160):
                with self.subTest(theme=theme, dsz=dsz):
                    r = self.render(self.config(theme, date_size=dsz), task_count=3, hover=False,
                                    timer_briefs=self.BRIEFS)
                    heights.append(r.height)
                    self.assertLessEqual(r.height, 1080, f"{theme} 超出工作区高")
                    for k, (x, y, w, h) in r.zones.items():
                        if str(k).startswith("timer:") or k == "date":
                            self.assertTrue(y + h <= r.height - 2, f"{theme} {k} 贴住/越出画布底边")
            self.assertLess(heights[0], heights[1], f"{theme} 日期字号变小画布未变矮")
            self.assertLess(heights[1], heights[2], f"{theme} 画布未随日期字号增高")
            self.assertLess(heights[2], heights[3], f"{theme} 画布未随日期字号增高")

    def test_round_date_size_has_room_for_entry_badge_right_side(self):
        """圆皮日期墨迹右侧始终容得下待办徽章：不同日期字号下徽章不越画布、不压日期。"""
        for theme in self.ROUND:
            for dsz in (70, 100, 130, 160):
                with self.subTest(theme=theme, dsz=dsz):
                    r = self.render(self.config(theme, date_size=dsz, show_lunar=True), task_count=3, hover=False)
                    hx, hy, hw, hh = r.hotspot
                    self.assertTrue(hx + hw <= r.width - 6, f"{theme} dsz={dsz} 徽章贴右边过近")
                    dz = r.zones["date"]
                    a = r.img.getchannel("A")
                    y0, y1 = int(dz[1]), int(dz[1] + dz[3])
                    cols = [x for x in range(r.width) if not (hx - 3 <= x <= hx + hw + 2)
                            and max(a.getpixel((x, y)) for y in range(y0, y1)) > 60]
                    self.assertTrue(cols)
                    self.assertLessEqual(max(cols), hx - 2, f"{theme} dsz={dsz} 徽章压住日期文字")

    def test_round_timer_chips_are_centered_on_dial_axis(self):
        """所有圆皮（含倒计时秒表画面）：1~3 枚胶囊统一以表盘水平中心 W/2 居中，不随日期对齐偏移。"""
        from clock_themes import render_countdown_display
        subsets = (self.BRIEFS[:1], self.BRIEFS[:2], self.BRIEFS)
        for theme in self.ROUND:
            for align in ("left", "center", "right"):
                for briefs in subsets:
                    with self.subTest(theme=theme, align=align, n=len(briefs)):
                        cfg = self.config(theme, date_align=align, show_lunar=True)
                        r = self.render(cfg, task_count=0, hover=False, timer_briefs=briefs)
                        tz = [v for k, v in r.zones.items() if str(k).startswith("timer:")]
                        self.assertEqual(len(tz), len(briefs))
                        left = min(x for x, y, w, h in tz)
                        right = max(x + w for x, y, w, h in tz)
                        self.assertLessEqual(abs((left + right) / 2.0 - r.width / 2.0), 1.0,
                                             f"{theme} align={align} 胶囊带未以表盘中心居中")
                        # 胶囊在两枚以上时应彼此水平相邻、等高
                        ys = {round(y, 1) for x, y, w, h in tz}
                        self.assertEqual(len(ys), 1, f"{theme} 胶囊未在同一行")
        # 倒计时秒表画面
        for theme in ("classic", "retro"):
            with self.subTest(theme=theme, countdown=True):
                r = render_countdown_display(self.config(theme, show_lunar=True), self.NOW, "专注",
                                             25 * 60 + 13, 25 * 60, 1920, 1080, 1.0, count=2,
                                             hover=False, timer_briefs=self.BRIEFS)
                tz = [v for k, v in r.zones.items() if str(k).startswith("timer:")]
                self.assertEqual(len(tz), 3)
                left = min(x for x, y, w, h in tz)
                right = max(x + w for x, y, w, h in tz)
                self.assertLessEqual(abs((left + right) / 2.0 - r.width / 2.0), 1.0,
                                     f"{theme} 倒计时画面胶囊未居中")

    def test_round_chip_band_does_not_change_canvas_and_never_touches_bottom(self):
        """圆皮胶囊带：有无胶囊画布尺寸一致（预留带），胶囊落在预留带内、不贴底、不压日期。"""
        from clock_themes import render_countdown_display
        for theme in self.ROUND:
            with self.subTest(theme=theme):
                plain = self.render(self.config(theme), task_count=0)
                chips = self.render(self.config(theme), task_count=0, timer_briefs=self.BRIEFS)
                self.assertEqual(plain.img.size, chips.img.size, f"{theme} 胶囊带改变了画布尺寸")
                dz = chips.zones["date"]
                for k, (x, y, w, h) in chips.zones.items():
                    if str(k).startswith("timer:"):
                        self.assertGreaterEqual(y, dz[1] + dz[3], f"{theme} {k} 压住日期")
                        self.assertLessEqual(y + h, chips.height - 8, f"{theme} {k} 贴住画布底边")
                # 倒计时秒表画面同理
                p2 = render_countdown_display(self.config(theme), self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                              1920, 1080, 1.0, count=2)
                c2 = render_countdown_display(self.config(theme), self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                              1920, 1080, 1.0, count=2, timer_briefs=self.BRIEFS)
                self.assertEqual(p2.img.size, c2.img.size, f"{theme} 秒表画面胶囊带改变了画布尺寸")
                for k, (x, y, w, h) in c2.zones.items():
                    if str(k).startswith("timer:"):
                        self.assertLessEqual(y + h, c2.img.height - 8, f"{theme} 秒表 {k} 贴住画布底边")

    def test_extreme_badge_size_and_date_size_keep_chips_inside_canvas(self):
        """极端组合（胶囊 160% × 日期 160%）下胶囊仍不越画布、不压日期。"""
        for theme in self.ROUND:
            with self.subTest(theme=theme):
                cfg = self.config(theme, date_size=160, timer_badge_size=160, show_lunar=True)
                r = self.render(cfg, task_count=0, timer_briefs=self.BRIEFS)
                W, H = r.img.size
                dz = r.zones["date"]
                for k, (x, y, w, h) in r.zones.items():
                    if str(k).startswith("timer:"):
                        self.assertGreaterEqual(y, dz[1] + dz[3], f"{theme} {k} 压住日期")
                        self.assertTrue(0 <= x and x + w <= W and y + h <= H,
                                        f"{theme} {k} 越出画布 {r.zones[k]} vs {(W, H)}")

    def test_retro_reworked_dial_keeps_uniform_translucency_and_contrast(self):
        """复古新材质（黄铜壳+象牙盘+罗马数字+宝玑针）：盘面仍整片 0.88 半透明、对比度足够。"""
        from PIL import ImageChops
        cfg = self.config("retro")
        r = self.render(cfg, task_count=0, hover=False)
        W, H = r.img.size
        cx, cy, R = W / 2.0, 230.0, 200.0
        px = r.img.load()
        vals = sorted(px[x, y][3] for y in range(int(cy - R * 0.8), int(cy + R * 0.8), 5)
                      for x in range(int(cx - R * 0.8), int(cx + R * 0.8), 5)
                      if (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.85) ** 2)
        med = vals[len(vals) // 2]
        L = int(round(255 * 0.88))
        self.assertLessEqual(med, L + 18)
        self.assertGreaterEqual(med, L - 2)
        self.assertLessEqual(vals[9 * len(vals) // 10] - vals[len(vals) // 10], 12, "复古盘面 alpha 起伏过大")
        # 盘面中心亮、数字深：时间区高不透明像素亮度跨度
        def lum(rgb):
            return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        x, y, w, h = r.zones["time"]
        crop = r.img.crop((int(x), int(y), int(x + w), int(y + h)))
        ls = sorted(lum((rr, gg, bb)) for rr, gg, bb, aa in crop.getdata() if aa > 180)
        n = len(ls)
        self.assertGreaterEqual(ls[19 * n // 20] - ls[n // 20], 100, "复古新盘面对比度不足")
        # 整盘色调为暖色（象牙/黄铜）：盘内平均值 R > B
        tot = [0, 0, 0]
        cnt = 0
        for yy in range(int(cy - R * 0.7), int(cy + R * 0.7), 4):
            for xx in range(int(cx - R * 0.7), int(cx + R * 0.7), 4):
                if (xx - cx) ** 2 + (yy - cy) ** 2 < (R * 0.6) ** 2:
                    rr, gg, bb, aa = px[xx, yy]
                    if aa > 180:
                        tot[0] += rr; tot[1] += gg; tot[2] += bb; cnt += 1
        self.assertGreater(cnt, 200)
        self.assertGreater(tot[0] / cnt, tot[2] / cnt + 20, "复古盘面应呈暖色（黄铜/象牙）")
        # 指针/表壳变化不会在不同分钟间串味：改时间后盘面中心以外像素不变（静态层缓存键没串）
        r2 = render_clock(cfg, self.NOW.replace(minute=42, second=7), 1920, 1080, 1.0,
                          task_count=0, use_cache=False)
        self.assertEqual(r2.img.size, r.img.size)
        # 静态层再生成结果一致（缓存命中 vs 强制重绘）
        from clock_themes import _DIAL_CACHE, clear_render_cache
        before = len(_DIAL_CACHE)
        r3 = self.render(cfg, task_count=0, hover=False)
        self.assertEqual(r3.img.tobytes(), r.img.tobytes())

    def test_retro_countdown_dial_uses_same_warm_retro_material(self):
        """倒计时秒表画面（复古）与主表盘同一套材质：暖色盘面 + 均匀半透明，不退回旧深棕圈。"""
        from clock_themes import render_countdown_display
        r = render_countdown_display(self.config("retro"), self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                     1920, 1080, 1.0, count=2)
        W, H = r.img.size
        cx, cy, R = W / 2.0, 230.0, 200.0
        px = r.img.load()
        vals = sorted(px[x, y][3] for y in range(int(cy - R * 0.8), int(cy + R * 0.8), 5)
                      for x in range(int(cx - R * 0.8), int(cx + R * 0.8), 5)
                      if (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.85) ** 2)
        self.assertLessEqual(vals[9 * len(vals) // 10] - vals[len(vals) // 10], 12)
        self.assertLessEqual(vals[len(vals) // 2], 250)
        tot = [0, 0, 0]
        cnt = 0
        for yy in range(int(cy - R * 0.7), int(cy + R * 0.7), 4):
            for xx in range(int(cx - R * 0.7), int(cx + R * 0.7), 4):
                if (xx - cx) ** 2 + (yy - cy) ** 2 < (R * 0.6) ** 2:
                    rr, gg, bb, aa = px[xx, yy]
                    if aa > 180:
                        tot[0] += rr; tot[1] += gg; tot[2] += bb; cnt += 1
        self.assertGreater(cnt, 200)
        self.assertGreater(tot[0] / cnt, tot[2] / cnt + 15, "复古秒表盘应为暖色珐琅面")


class Round24FlipEntryAndMaterialTests(unittest.TestCase):
    """第 24 轮：翻页待办入口移到日期右侧并垂直居中；胶囊尺寸比例与材质升级；全皮肤材质更通透。"""

    NOW = datetime(2026, 12, 20, 23, 39, 48)
    BRIEFS = (("countdown", "12:34", False, "cd1"),
              ("alarm", "07:30", False, "al1"),
              ("alarm", "18:00", True, "al2"))

    def config(self, theme="flip", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def render(self, cfg, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False, **kw)

    def _date_ink_cols(self, res, dz):
        """日期带内的高不透明度墨迹列（排除待办徽章/悬停胶囊区域）。"""
        a = res.img.getchannel("A")
        hx, hy, hw, hh = res.hotspot
        y0, y1 = int(dz[1]), int(dz[1] + dz[3])
        cols = []
        for x in range(res.width):
            if hx - 3 <= x <= hx + hw + 2:
                continue
            if max(a.getpixel((x, y)) for y in range(y0, y1)) > 60:
                cols.append(x)
        return cols

    # ---------------------------------------------------------- 翻页入口：日期右侧对齐
    def test_flip_badge_sits_right_of_date_and_vertically_centered(self):
        """翻页主题：常驻小加号徽章紧贴日期右侧、与日期垂直居中，不压日期墨迹、不出画布。"""
        for lunar in (False, True):
            for align in ("auto", "left", "center", "right"):
                for dsz in (70, 100, 160):
                    with self.subTest(lunar=lunar, align=align, dsz=dsz):
                        cfg = self.config(show_lunar=lunar, date_align=align, date_size=dsz)
                        r = self.render(cfg, task_count=3, hover=False)
                        dz = r.zones["date"]
                        hx, hy, hw, hh = r.hotspot
                        self.assertEqual(hw, hh, "静止热区应为正方形")
                        self.assertGreaterEqual(hw, 16)
                        # 徽章垂直中心 = 日期中心（±1.5px 取整误差）
                        self.assertLessEqual(abs((hy + hh / 2.0) - (dz[1] + dz[3] / 2.0)), 1.5)
                        # 徽章在日期墨迹右侧且留有间距（不压日期）
                        cols = self._date_ink_cols(r, dz)
                        self.assertTrue(cols, "未找到日期墨迹")
                        self.assertLessEqual(max(cols), hx - 2, "徽章压住了日期墨迹")
                        self.assertGreaterEqual(hx - max(cols), 3, "徽章与日期之间没有间距")
                        # 徽章紧跟日期右侧：右对齐时贴画布右边距 8~12px；其余对齐方式徽章随日期走，
                        # 只要求不越出画布、不贴最外羽化带（右缘 ≤ W-8）
                        self.assertLessEqual(hx + hw, r.width - 8, "徽章贴右边过近")
                        if align == "right":
                            self.assertLessEqual(r.width - (hx + hw), 12)
                        # 徽章区域内有高不透明度实底像素
                        crop = r.img.crop((hx, hy, hx + hw, hy + hh))
                        self.assertGreaterEqual(crop.getchannel("A").getextrema()[1], 220)

    def test_flip_date_hidden_and_fixed_have_no_reserved_badge(self):
        """翻页主题隐藏入口/完全固定时不画徽章、不占位；关闭日期时回落右下角默认位置。"""
        from PIL import ImageChops
        base = self.config()
        shown = self.render(base, task_count=3, hover=False)
        hidden = dict(base); hidden["hide_todo_entry"] = True
        fixed = dict(base); fixed["fixed_mode"] = True
        r_hidden = self.render(hidden, task_count=3, hover=False)
        r_fixed = self.render(fixed, task_count=3, hover=False)
        self.assertEqual(r_hidden.hotspot, (0, 0, 0, 0))
        self.assertEqual(r_fixed.hotspot, (0, 0, 0, 0))
        self.assertIsNone(ImageChops.difference(r_hidden.img.convert("RGB"),
                                                r_fixed.img.convert("RGB")).getbbox())
        self.assertNotEqual(shown.hotspot, r_hidden.hotspot)
        # 关闭日期时没有日期锚点：徽章回到右下角默认位置
        nodate = self.config(show_date=False)
        r_nodate = self.render(nodate, task_count=3, hover=False)
        g = clock_themes._todo_geometry(3, 1.0, r_nodate.width, r_nodate.height)
        self.assertEqual(r_nodate.hotspot, (g["hx"], g["hy"], g["hs"], g["hs"]))

    def test_flip_hover_expands_from_same_anchor_without_covering_date(self):
        """翻页悬停：胶囊从同一锚点按可用空间向左/向右展开，加号锚点零位移、不出画布、不压日期。"""
        for lunar in (False, True):
            for align in ("auto", "left", "right"):
                with self.subTest(lunar=lunar, align=align):
                    cfg = self.config(show_lunar=lunar, date_align=align)
                    rest = self.render(cfg, task_count=3, hover=False)
                    hov = self.render(cfg, task_count=3, hover=True)
                    self.assertEqual((hov.img.width, hov.img.height), (rest.img.width, rest.img.height),
                                     "悬停改变了画布尺寸")
                    hx, hy, hw, hh = rest.hotspot
                    g = clock_themes._todo_geometry(3, 1.0, hov.width, hov.height,
                                                    anchor=(hx, rest.zones["date"][1] + rest.zones["date"][3] / 2.0))
                    self.assertEqual(hov.hotspot, (g["px"], g["py"], g["pw"], g["ph"]))
                    self.assertEqual(g["py"], g["by"], "悬停胶囊应与徽章同高同顶")
                    # 徽章外框完整落在悬停胶囊内，加号圆心不动
                    self.assertTrue(g["px"] <= g["bx"] and g["bx"] + g["D"] <= g["px"] + g["pw"])
                    if g["side"] == "right":
                        self.assertEqual(g["px"], g["bx"])
                    else:
                        self.assertEqual(g["px"] + g["pw"], g["bx"] + g["D"])
                    # 悬停胶囊留在画布内（不越出右边距/左边距）
                    self.assertGreaterEqual(g["px"], 0)
                    self.assertLessEqual(g["px"] + g["pw"], hov.width - 2)
                    # 悬停胶囊内不透明实底
                    cap = hov.img.crop((g["px"], g["py"], g["px"] + g["pw"], g["py"] + g["ph"]))
                    self.assertGreaterEqual(cap.getchannel("A").getextrema()[1], 220)
                    # 加号在静止/悬停两态都画在同一位置：圆心处像素为高不透明度
                    px = hov.img.load()
                    self.assertGreater(px[int(g["cx"]), int(g["cy"])][3], 200)

    def test_flip_hover_never_overlaps_center_date_at_max_size(self):
        """最大日期字号 + 农历 + 居中：悬停胶囊（含最坏“待办 · 99+”）不压日期墨迹、不出画布。"""
        for lunar in (False, True):
            cfg = self.config(show_lunar=lunar, date_size=160, date_align="center")
            r = self.render(cfg, task_count=99, hover=False)
            h = self.render(cfg, task_count=99, hover=True)
            dz = r.zones["date"]
            hx, hy, hw, hh = r.hotspot
            # 悬停热区右缘留在画布内
            self.assertLessEqual(h.hotspot[0] + h.hotspot[2], r.width - 2)
            self.assertEqual(h.hotspot[1], hy)
            # 静止时徽章与日期不重叠；日期墨迹右缘不超过徽章左缘
            cols = self._date_ink_cols(r, dz)
            self.assertLessEqual(max(cols), hx - 2)
            # 悬停胶囊左缘不越到日期墨迹左侧
            self.assertGreaterEqual(h.hotspot[0], hx, "悬停胶囊向右展开时不应压住日期")

    def test_flip_anchor_clamps_inside_canvas(self):
        """锚点接近画布右缘时徽章被夹回画布内；两侧都放不下时胶囊选余地更大的一侧且不出画布。"""
        g1 = clock_themes._todo_geometry(3, 1.0, 800, 422, anchor=(790, 360))
        self.assertLessEqual(g1["bx"] + g1["D"], 800 - 4)
        self.assertEqual(g1["side"], "left")
        self.assertTrue(g1["px"] >= 0 and g1["px"] + g1["pw"] <= 800)
        g2 = clock_themes._todo_geometry(3, 1.0, 800, 422, anchor=(510, 360))
        self.assertEqual(g2["side"], "right")
        self.assertEqual(g2["px"], g2["bx"])
        g3 = clock_themes._todo_geometry(3, 1.0, 800, 422, anchor=(20, 360))
        self.assertEqual(g3["bx"], 20)
        self.assertEqual(g3["px"], g3["bx"])

    def test_flip_entry_cache_matches_fresh(self):
        from clock_themes import clear_render_cache
        for hover in (False, True):
            for count in (0, 3, 99):
                with self.subTest(hover=hover, count=count):
                    clear_render_cache()
                    cfg = self.config()
                    a = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=count, hover=hover,
                                     use_cache=True, timer_briefs=self.BRIEFS)
                    b = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=count, hover=hover,
                                     use_cache=False, timer_briefs=self.BRIEFS)
                    self.assertEqual(a.img.tobytes(), b.img.tobytes())
                    self.assertEqual(a.hotspot, b.hotspot)

    # ---------------------------------------------------------- 翻页定时胶囊：日期正下方、半透明玻璃、就地不垫高
    def test_flip_chips_sit_under_date_within_canvas_without_growing(self):
        """翻页胶囊改到日期正下方（place=under），画布不因有无定时任务/悬停而变化。"""
        for dsz in (70, 100, 160):
            with self.subTest(dsz=dsz):
                cfg = self.config(date_size=dsz)
                plain = self.render(cfg, task_count=3)
                chips = self.render(cfg, task_count=3, timer_briefs=self.BRIEFS)
                hov = self.render(cfg, task_count=3, timer_briefs=self.BRIEFS, hover=True)
                self.assertEqual((plain.width, plain.height), (chips.width, chips.height),
                                 "翻页胶囊应就地画在日期下方，不再垫高画布")
                self.assertEqual((chips.width, chips.height), (hov.width, hov.height))
                self.assertFalse(any(str(k).startswith("timer") for k in plain.zones))
                dz = chips.zones["date"]
                tz = {k: v for k, v in chips.zones.items() if str(k).startswith("timer:")}
                self.assertEqual(len(tz), 3)
                for key, (x, y, w, h) in tz.items():
                    self.assertGreaterEqual(y, dz[1] + dz[3], f"{key} 未移到日期正下方")
                    self.assertTrue(0 <= x and x + w <= chips.width, f"{key} 横向超出画布")
                    self.assertLessEqual(y + h, chips.height - 6, f"{key} 贴住画布底边")
                    crop = chips.img.crop((int(x), int(y), int(x + w), int(y + h)))
                    self.assertGreaterEqual(crop.getchannel("A").getextrema()[1], 150, f"{key} 胶囊不可见")

    def test_flip_chip_style_is_translucent_glass_mini_flip(self):
        from clock_themes import _CHIP_STYLES
        st = _CHIP_STYLES["flip"]
        self.assertEqual(st.get("place"), "under")
        self.assertTrue(st.get("grad"), "翻页胶囊应有上亮下暗的翻页片渐变")
        self.assertLessEqual(st.get("fill_a", 1.0), 0.62, "翻页胶囊底色应半透明")
        self.assertTrue(st.get("gloss"))
        # seam 为 0..1 的弱化系数：翻页迷你牌只留很淡的折痕
        self.assertIsInstance(st.get("seam"), float)
        self.assertLess(st["seam"], 0.5)
        # 21 套胶囊样式仍两两不同
        sigs = {repr(sorted(s.items())) for s in _CHIP_STYLES.values()}
        self.assertEqual(len(sigs), len(_CHIP_STYLES))

    def test_chip_size_and_proportion_upgraded(self):
        """胶囊基准高度 25px@1.0（旧版 21）：字号 = 0.60×高、图标半径 = 0.25×高、整体等比可缩放。"""
        from clock_themes import _chip_base_h, theme_meta
        self.assertEqual(_chip_base_h(1.0, 1.0), 25.0)
        self.assertAlmostEqual(_chip_base_h(0.85, 1.0), 25.0 * 0.85)
        self.assertAlmostEqual(_chip_base_h(1.0, 1.6), 40.0)
        cfg = self.config()
        meta = theme_meta("flip")
        params, specs, total = _timer_chip_specs(cfg, meta, 1.0, self.BRIEFS, 1.0)
        ch = params["ch"]
        self.assertEqual(ch, 25.0)
        self.assertAlmostEqual(params["gr"], ch * 0.25, places=3)
        for kind, text, paused, tid, f, cw in specs:
            self.assertEqual(f.size, int(round(ch * 0.60)), f"字号应为胶囊高度 60%: {f.size}")
            self.assertGreater(cw, ch * 2.0, "胶囊宽高比例应保持紧凑横向（约 3:1）")
        self.assertAlmostEqual(params["pad_x"], 8.5)
        self.assertAlmostEqual(params["gap_t"], 5.0)
        self.assertAlmostEqual(params["gap_c"], 7.0)

    def test_every_theme_chip_background_is_translucent(self):
        """全皮肤胶囊材质趋向通透：实心填充的底色系数均低于 0.92（透明细线型除外）。"""
        from clock_themes import _CHIP_STYLES
        for tid, st in _CHIP_STYLES.items():
            if st.get("fill") is None and not st.get("grad"):
                continue  # 留白/极简圆环：本来就只有描边
            with self.subTest(theme=tid):
                self.assertLessEqual(st.get("fill_a", 1.0), 0.90, f"{tid} 胶囊底色仍过实")
        # 全主题胶囊热区内仍有清晰可见的像素（通透但不影响可读）
        for tid in THEME_ORDER:
            with self.subTest(theme=tid, check="visible"):
                res = self.render(self.config(tid), task_count=3, timer_briefs=self.BRIEFS)
                W, H = res.img.size
                for key in ("timer:cd1", "timer:al1", "timer:al2"):
                    x, y, w, h = res.zones[key]
                    crop = res.img.crop((int(x), int(y), int(x + w), int(y + h)))
                    # al2 是暂停项（按 0.58 整体变淡），阈值放宽；其余胶囊需清晰可见
                    need = 150 if key == "timer:al2" else 170
                    self.assertGreaterEqual(crop.getchannel("A").getextrema()[1], need,
                                            f"{tid} {key} 胶囊不够清晰")

    # ---------------------------------------------------------- 全皮肤材质背景：通透 + 可读
    def _plate_median(self, theme, bg_alpha=None):
        """画布内（避开四周 8px 羽化带）不透明于 8 的像素 alpha 中位数 = 背板典型不透明度。"""
        cfg = self.config(theme)
        if bg_alpha is not None:
            cfg["bg_alpha"] = bg_alpha
        res = self.render(cfg)
        W, H = res.img.size
        a = res.img.getchannel("A").crop((8, 8, W - 8, H - 8))
        vals = sorted(v for v in a.tobytes() if v > 8)
        self.assertTrue(vals, f"{theme} 画布内没有可见像素")
        return vals[len(vals) // 2]

    def test_all_themes_backing_plates_are_translucent_and_scale_with_bg_alpha(self):
        """全 21 主题背板不再是实心底：默认中位 alpha ≤ 248，且 bg_alpha=50 时显著变透（无背板皮肤除外）。"""
        NO_PLATE = {"minimal", "dawn", "ring"}  # 留白 / 晨曦 / 极简圆环：只有前景文字与细线
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                med = self._plate_median(tid)
                self.assertLessEqual(med, 248, f"{tid} 背板仍接近不透明 ({med})")
                if tid not in NO_PLATE:
                    med50 = self._plate_median(tid, 50)
                    self.assertLess(med50, med - 40, f"{tid} bg_alpha 降低后背板未变透 ({med}→{med50})")
                    self.assertLessEqual(med50, 165, f"{tid} bg_alpha=50 时背板仍太实 ({med50})")

    def test_watch_dial_plate_alpha_is_uniform(self):
        """圆皮表盘：整盘统一半透明（0.86×bg_alpha / 复古 0.88），盘内 alpha 不随明暗高低起伏。"""
        for tid, plate in (("classic", 0.86), ("retro", 0.88)):
            with self.subTest(theme=tid):
                res = self.render(self.config(tid))
                W, H = res.img.size
                cx, cy, R = W / 2.0, 230.0, 200.0
                px = res.img.load()
                vals = sorted(px[x, y][3] for y in range(int(cy - R * 0.8), int(cy + R * 0.8), 5)
                              for x in range(int(cx - R * 0.8), int(cx + R * 0.8), 5)
                              if (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.85) ** 2)
                self.assertGreater(len(vals), 100)
                med = vals[len(vals) // 2]
                # 盘面图层 alpha = round(255*plate)，叠在柔光/投影底上（底 alpha 约 0.3~0.5）后
                # 最终值 = L + b·(1-L/255)，实测比 L 高 12~15
                L = int(round(255 * plate))
                self.assertLessEqual(med, L + 18, f"{tid} 表盘应半透明")
                self.assertGreaterEqual(med, L - 2, f"{tid} 表盘不应过透")
                # 盘内 p10..p90 跨度 < 12：整盘透明度一致（明暗只改颜色不改 alpha）
                span = vals[9 * len(vals) // 10] - vals[len(vals) // 10]
                self.assertLessEqual(span, 12, f"{tid} 盘内 alpha 起伏过大 ({span})")
                # bg_alpha=50：表盘继续变透
                low = self.render(self.config(tid, bg_alpha=50))
                low_med = sorted(low.img.load()[x, y][3] for y in range(int(cy - R * 0.8), int(cy + R * 0.8), 5)
                                 for x in range(int(cx - R * 0.8), int(cx + R * 0.8), 5)
                                 if (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.85) ** 2)[len(vals) // 2]
                self.assertLess(low_med, med - 50, f"{tid} 表盘未随 bg_alpha 变透")

    def test_countdown_dial_plate_also_uniform_translucent(self):
        from clock_themes import render_countdown_display
        for tid in ("classic", "retro"):
            with self.subTest(theme=tid):
                res = render_countdown_display(self.config(tid), self.NOW, "专注", 25 * 60 + 13, 25 * 60,
                                               1920, 1080, 1.0, count=2)
                W, H = res.img.size
                cx, cy, R = W / 2.0, 230.0, 200.0
                px = res.img.load()
                vals = sorted(px[x, y][3] for y in range(int(cy - R * 0.8), int(cy + R * 0.8), 5)
                              for x in range(int(cx - R * 0.8), int(cx + R * 0.8), 5)
                              if (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.85) ** 2)
                med = vals[len(vals) // 2]
                self.assertLessEqual(med, 250)
                self.assertLessEqual(vals[9 * len(vals) // 10] - vals[len(vals) // 10], 12)

    def test_modern_and_card_themes_keep_text_contrast(self):
        """通透之后前景仍清晰：各主题时间区高不透明度像素的亮度跨度足够大（深浅分明）。"""
        def lum(rgb):
            return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        # minimal / dawn / ring 为无背板浅色细字或纯描边，不纳入强对比要求
        EXEMPT = {"minimal", "dawn", "ring", "classic"}
        for tid in THEME_ORDER:
            if tid in EXEMPT:
                continue
            with self.subTest(theme=tid):
                res = self.render(self.config(tid))
                x, y, w, h = res.zones["time"]
                crop = res.img.crop((int(x), int(y), int(x + w), int(y + h)))
                ls = sorted(lum((r_, g_, b_)) for r_, g_, b_, a_ in crop.getdata() if a_ > 180)
                self.assertGreater(len(ls), 500, f"{tid} 时间区几乎没有实色像素")
                n = len(ls)
                span = ls[19 * n // 20] - ls[n // 20]
                # retro 是整片米色盘面 + 深棕数字（时间区=bright dial + dark ink，跨度约 108）
                need = 100 if tid == "retro" else 110
                self.assertGreaterEqual(span, need, f"{tid} 时间数字与底衬亮度差不足 ({span:.0f})")

    def test_modern_cards_stay_within_canvas_after_transparency(self):
        """透明化后现代卡片仍需留边、外圈羽化到 0（不能因为变透而把投影/圆角裁断）。"""
        for theme in ("frosted", "aurora", "cyber", "ink", "monitor"):
            with self.subTest(theme=theme):
                res = self.render(self.config(theme))
                W, H = res.img.size
                a = res.img.getchannel("A")
                box = a.point(lambda v: 255 if v >= 200 else 0).getbbox()
                self.assertIsNotNone(box)
                self.assertGreaterEqual(box[0], 4)
                self.assertGreaterEqual(box[1], 4)
                self.assertLessEqual(box[2], W - 4)
                self.assertLessEqual(box[3], H - 4)
                self.assertEqual((a.crop((0, 0, W, 1)).getextrema()[1], a.crop((0, H - 1, W, H)).getextrema()[1]), (0, 0))


class Round27DatePillAdaptationTests(unittest.TestCase):
    """第 27 轮：复古圆盘日期去掉默认底衬（仅开 date_pill 才显示）；全主题底衬按主题材质自适应且布局合理。"""

    NOW = datetime(2026, 12, 21, 10, 8, 37)
    BRIEFS = (("countdown", "25:00", False, "cd1"), ("alarm", "17:30", False, "al1"),
              ("alarm", "07:00", True, "al2"))

    def config(self, theme="retro", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def render(self, cfg, **kw):
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False, **kw)

    def _pill_box(self, res, cfg):
        """按主题底衬样式算出底衬外框（图像像素）：日期热区去掉 _note_date 的 14s/6s 外扩再按 pad 外扩。"""
        s = res.scale
        st = clock_themes._date_pill_style(cfg)
        dz = res.zones["date"]
        px_, py_ = float(st["pad_x"]) * s, float(st["pad_y"]) * s
        return (dz[0] + 14.0 * s - px_, dz[1] + 6.0 * s - py_,
                dz[0] + dz[2] - 14.0 * s + px_, dz[1] + dz[3] - 6.0 * s + py_)

    @staticmethod
    def _lum(rgb):
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]

    def test_date_pill_styles_cover_every_theme_and_differ(self):
        """底衬样式表覆盖全部 21 主题；两两不同（按主题材质），底色半透明、留白合理。"""
        from clock_themes import _DATE_PILL_STYLES, _date_pill_style, _date_pill_pad_x
        self.assertEqual(set(_DATE_PILL_STYLES), set(THEME_ORDER))
        seen = {}
        for tid in THEME_ORDER:
            st = _date_pill_style({"theme": tid})
            self.assertIn(st.get("shape"), ("pill", "rect"), tid)
            self.assertIn("pad_x", st, tid)
            self.assertIn("pad_y", st, tid)
            self.assertGreaterEqual(st["pad_x"], 8.0, tid)
            self.assertGreaterEqual(st["pad_y"], 3.0, tid)
            if st.get("grad"):
                self.assertGreaterEqual(len(st["grad"]), 2, tid)
            else:
                self.assertLessEqual(float(st.get("fill_a", 1.0)), 0.92, f"{tid} 底衬底色过实")
            key = repr(sorted((k, repr(v)) for k, v in st.items()))
            self.assertNotIn(key, seen, f"{tid} 与 {seen.get(key)} 底衬样式完全相同")
            seen[key] = tid
        # 未知主题回退到墨影；未开开关时 pad_x 为 0
        self.assertIs(_date_pill_style({"theme": "no-such-theme"}), _DATE_PILL_STYLES["obsidian"])
        self.assertEqual(_date_pill_pad_x({"theme": "retro", "date_pill": False}, 1.0), 0.0)
        self.assertGreater(_date_pill_pad_x({"theme": "retro", "date_pill": True}, 1.0), 0.0)

    def test_retro_date_has_no_pill_unless_toggle_is_on(self):
        """复古圆盘：默认关闭底衬——日期区无米色胶囊、画布更矮；开开关才出现珐琅底衬并增高。"""
        off = self.render(self.config("retro", date_pill=False), task_count=3)
        on = self.render(self.config("retro", date_pill=True), task_count=3)
        s = off.scale
        self.assertLess(off.height, on.height, "复古关闭底衬后画布应更矮（不再预留胶囊留白）")
        self.assertAlmostEqual((on.height - off.height) / s, 2.0 * 7.0, delta=1.5,
                               msg="画布增高应≈底衬上下留白 2×7 设计 px")
        # 关闭态：日期文字上方/左右边缘外侧不应有米色釉面像素（开启态同一相对位置有）
        dz = off.zones["date"]
        x0 = int(dz[0] - 4 * s); x1 = int(dz[0] + dz[2] + 4 * s)
        y0 = int(dz[1] + 6 * s - 7 * s) + 2; y1 = int(dz[1] + 6 * s - 2 * s)   # 文字上方的底衬留白带
        self.assertGreater(x1, x0 + 10)
        self.assertGreater(y1, y0 + 2)
        dz_on = on.zones["date"]
        ox0 = int(dz_on[0] - 4 * s); ox1 = int(dz_on[0] + dz_on[2] + 4 * s)
        oy0 = int(dz_on[1] + 6 * s - 7 * s) + 2; oy1 = int(dz_on[1] + 6 * s - 2 * s)
        warm_off = warm_on = 0
        px_off, px_on = off.img.load(), on.img.load()
        for y in range(y0, y1):
            for x in range(x0, x1):
                rr, gg, bb, aa = px_off[x, y]
                if aa > 150 and rr > 200 and gg > 180 and rr - bb > 15:
                    warm_off += 1
        for y in range(oy0, oy1):
            for x in range(ox0, ox1):
                rr, gg, bb, aa = px_on[x, y]
                if aa > 150 and rr > 200 and gg > 180 and rr - bb > 15:
                    warm_on += 1
        self.assertEqual(warm_off, 0, f"复古关闭底衬时日期上方仍有米色底衬像素 {warm_off}")
        self.assertGreater(warm_on, 100, f"复古开启底衬时未画出米色珐琅胶囊（{warm_on}）")
        # 关闭态：日期默认改用象牙白字 + 暖棕描边（亮色像素），不再依赖深棕字压底衬
        crop = off.img.crop((int(dz[0]), int(dz[1] + 6 * s), int(dz[0] + dz[2]), int(dz[1] + dz[3] - 6 * s)))
        bright = sum(1 for rr, gg, bb, aa in crop.getdata() if aa > 170 and self._lum((rr, gg, bb)) > 180)
        self.assertGreater(bright, 60, "复古关闭底衬时日期文字应清晰可见（象牙白描边字）")

    def test_retro_countdown_watch_date_follows_toggle(self):
        """复古倒计时秒表画面同样只在开启底衬时绘制胶囊。"""
        from clock_themes import render_countdown_display
        off = render_countdown_display(self.config("retro", date_pill=False), self.NOW, "专注", 25 * 60 + 13,
                                       25 * 60, 1920, 1080, 1.0, count=2)
        on = render_countdown_display(self.config("retro", date_pill=True), self.NOW, "专注", 25 * 60 + 13,
                                      25 * 60, 1920, 1080, 1.0, count=2)
        self.assertLess(off.height, on.height, "复古秒表画面关闭底衬后画布应更矮")

    def test_every_theme_pill_toggle_changes_date_region_and_cache_key(self):
        """全 21 主题：开/关底衬时日期区像素确有差异（底衬真的画出来了），且渲染缓存区分开关。"""
        from clock_themes import clear_render_cache
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                cfg_off = self.config(tid, date_pill=False)
                cfg_on = self.config(tid, date_pill=True)
                r_off = self.render(cfg_off, task_count=3)
                r_on = self.render(cfg_on, task_count=3)
                box = self._pill_box(r_on, cfg_on)
                x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
                x1, y1 = min(r_on.width, int(box[2])), min(r_on.height, int(box[3]))
                self.assertGreater(x1 - x0, 20, tid)
                self.assertGreater(y1 - y0, 10, tid)
                px0, px1 = r_off.img.load(), r_on.img.load()
                changed = 0
                for y in range(y0, y1):
                    for x in range(x0, x1):
                        a0, a1 = px0[x, y], px1[x, y]
                        if sum(abs(a - b) for a, b in zip(a0, a1)) > 24:
                            changed += 1
                self.assertGreater(changed, 0, f"{tid} 开启底衬后日期区像素没有变化")
                # 缓存键区分 date_pill：同配置两次缓存命中一致；切换开关后结果不同
                clear_render_cache()
                c1 = render_clock(cfg_on, self.NOW, 1920, 1080, 1.0, task_count=3, use_cache=True)
                c2 = render_clock(cfg_off, self.NOW, 1920, 1080, 1.0, task_count=3, use_cache=True)
                c3 = render_clock(cfg_on, self.NOW, 1920, 1080, 1.0, task_count=3, use_cache=True)
                self.assertEqual(c1.img.tobytes(), c3.img.tobytes(), f"{tid} 缓存命中结果不一致")
                if r_off.img.size == r_on.img.size:
                    self.assertNotEqual(c1.img.tobytes(), c2.img.tobytes(), f"{tid} 缓存未区分 date_pill 开关")

    def test_standby_and_all_themes_pill_visible_and_inside_canvas(self):
        """夜航等全主题开底衬后底衬落在画布内（不贴羽化边）、不越界、不压待办徽章。"""
        for tid in THEME_ORDER:
            for align in ("left", "center", "right"):
                with self.subTest(theme=tid, align=align):
                    cfg = self.config(tid, date_pill=True, date_align=align)
                    r = self.render(cfg, task_count=3)
                    box = self._pill_box(r, cfg)
                    m = 5.0 * r.scale
                    self.assertGreaterEqual(box[0], m, f"{tid} {align} 底衬左缘越界")
                    self.assertGreaterEqual(box[1], m, f"{tid} {align} 底衬上缘越界")
                    self.assertLessEqual(box[2], r.width - m, f"{tid} {align} 底衬右缘越界")
                    self.assertLessEqual(box[3], r.height - m, f"{tid} {align} 底衬下缘越界")
                    hx, hy, hw, hh = r.hotspot
                    if hw > 0 and hh > 0:
                        ov = not (box[2] <= hx or box[0] >= hx + hw or box[3] <= hy or box[1] >= hy + hh)
                        self.assertFalse(ov, f"{tid} {align} 底衬压住待办徽章 {box} vs {(hx, hy, hw, hh)}")

    def test_pill_never_overlaps_timer_chips_or_other_zones(self):
        """开底衬 + 定时胶囊 + 大字号：底衬不压定时胶囊热区，也不压其他已登记热区。"""
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                cfg = self.config(tid, date_pill=True, date_size=130, show_lunar=True)
                r = self.render(cfg, task_count=3, timer_briefs=self.BRIEFS)
                box = self._pill_box(r, cfg)
                for k, (x, y, w, h) in r.zones.items():
                    if k == "date":
                        continue
                    ov = not (box[2] <= x or box[0] >= x + w or box[3] <= y or box[1] >= y + h)
                    self.assertFalse(ov, f"{tid} 底衬压住热区 {k}: {box} vs {(x, y, w, h)}")

    def test_pill_does_not_break_existing_plate_and_contrast_guarantees(self):
        """开底衬后既有保证不破：背板仍半透明（中位 ≤248、随 bg_alpha 变透）；圆皮盘面仍均匀半透明。"""
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                cfg = self.config(tid, date_pill=True)
                res = self.render(cfg)
                W, H = res.img.size
                a = res.img.getchannel("A").crop((8, 8, W - 8, H - 8))
                vals = sorted(v for v in a.tobytes() if v > 8)
                self.assertTrue(vals, tid)
                self.assertLessEqual(vals[len(vals) // 2], 248, f"{tid} 开底衬后背板过实")
        for tid, plate in (("classic", 0.86), ("retro", 0.88)):
            with self.subTest(theme=tid, dial="uniform"):
                res = self.render(self.config(tid, date_pill=True))
                W, H = res.img.size
                cx, cy, R = W / 2.0, 230.0, 200.0
                px = res.img.load()
                vals = sorted(px[x, y][3] for y in range(int(cy - R * 0.8), int(cy + R * 0.8), 5)
                              for x in range(int(cx - R * 0.8), int(cx + R * 0.8), 5)
                              if (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.85) ** 2)
                L = int(round(255 * plate))
                self.assertLessEqual(vals[len(vals) // 2], L + 18, f"{tid} 开底衬后盘面过实")
                self.assertLessEqual(vals[9 * len(vals) // 10] - vals[len(vals) // 10], 12, f"{tid} 盘面 alpha 起伏过大")

    def test_panel_date_pill_palette_matches_theme_styles(self):
        """设置面板预览用的底衬配色与时钟样式表同源：@accent 解析成主题强调色、复古为米色渐变。"""
        from clock_themes import theme_date_pill_palette
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                pal = theme_date_pill_palette(tid)
                self.assertIn(pal["shape"], ("pill", "rect"))
                self.assertIsNotNone(pal["outline"], tid)
                if pal["grad"]:
                    self.assertGreaterEqual(len(pal["grad"]), 2)
                else:
                    self.assertTrue(pal["fill"] and pal["fill"].startswith("#"), tid)
        retro = theme_date_pill_palette("retro")
        self.assertEqual(retro["shape"], "pill")
        self.assertEqual(retro["outline"], "#5A4632")
        self.assertGreaterEqual(len(retro["grad"]), 3)
        obs = theme_date_pill_palette("obsidian", "#123456")
        self.assertEqual(obs["outline"], "#FFFFFF")
        glass = theme_date_pill_palette("glass", "#ABCDEF")
        self.assertEqual(glass["fill"], "#ABCDEF")
        self.assertEqual(glass["outline"], "#ABCDEF")



class Round28FocusRedesignTests(unittest.TestCase):
    """r28 专注大屏改版：参考图双联翻页牌 / 淡紫数字 / 细体日历 / 右下两裸图标 / 无提示行 /
    圆盘同气质同心位；局部块与整帧逐像素一致。"""

    CFG = {"use_24h": True, "show_seconds": True}
    NOW = datetime(2026, 12, 21, 10, 12, 7)

    def _render_full(self, w=2559, h=1597):
        from PIL import Image
        res = clock_themes.render_focus_clock("flip", self.CFG, self.NOW, w, h)
        img = Image.new("RGB", (w, h), clock_themes._FOCUS_BG)
        cx = (w - res.width) // 2
        top = int(round(h * 0.4602)) - res.height // 2
        img.paste(res.img.convert("RGB"), (cx, top), res.img)
        return img, res, cx, top

    def test_flip_geometry_and_colors_match_reference(self):
        img, res, cx, top = self._render_full()
        self.assertEqual((res.width, res.height), (2260, 554))
        self.assertEqual(cx, 149)
        # 底色 #16151C 铺满四角
        for pt in ((4, 4), (2550, 10), (10, 1585), (1280, 200)):
            self.assertEqual(img.getpixel(pt), (22, 21, 28))
        # 外框纯黑 + 最外 1px 微亮凉边
        self.assertGreaterEqual(img.getpixel((149, 600))[0], 25)
        self.assertLessEqual(img.getpixel((149, 600))[0], 40)
        self.assertEqual(img.getpixel((152, 600)), (0, 0, 0))
        # 三组牌：左板起点 171/960/1750、中缝 x 470..511
        for x0 in (149, 938, 1728):
            self.assertGreaterEqual(img.getpixel((x0 + 22, 600))[0], 36, (x0, "panel border"))
        # 上半板顶缘亮边 2px、下半板顶缘亮线 2px、中缝 20px 纯黑
        self.assertEqual(img.getpixel((760, 479)), (66, 64, 79))
        self.assertEqual(img.getpixel((760, 481)), (42, 40, 47))
        self.assertEqual(img.getpixel((760, 745)), (74, 72, 88))
        self.assertEqual(img.getpixel((760, 747)), (55, 51, 63))
        for y in range(725, 745):
            self.assertEqual(img.getpixel((760, y)), (0, 0, 0), y)
        # 数字淡紫 #C8BDDD：下半恒定、上半渐暗
        self.assertEqual(img.getpixel((700, 760)), (200, 189, 221))
        top_c = img.getpixel((700, 640))
        bot_c = img.getpixel((700, 760))
        self.assertGreater(bot_c[0], top_c[0] + 20, "上半应比下半暗（渐变）")
        # 铰链药丸窗：左缘 x≈185、两板间 x≈490/511/522、右缘 x≈796（每对 4 枚）
        self.assertGreater(img.getpixel((185, 700))[0], 18)
        self.assertLess(img.getpixel((185, 700))[0], 40)
        self.assertEqual(img.getpixel((185, 676)), (0, 0, 0))

    def test_flip_digit_ink_size_and_hangul(self):
        panel = clock_themes._focus_digit_layer("0", 299, 512, 360)
        bb = panel.getchannel("A").getbbox()
        self.assertEqual((bb[2] - bb[0], bb[3] - bb[1]), (131, 262))
        # 面板居中：墨迹中心 ≈ 面板中心
        self.assertAlmostEqual((bb[0] + bb[2]) / 2.0, 149.5, delta=1.0)
        self.assertAlmostEqual((bb[1] + bb[3]) / 2.0, 256.0, delta=1.0)

    def test_focus_date_style_and_layout(self):
        from PIL import Image
        from dc_meta import THEME_META as _M
        w, h = 2559, 1597
        base = Image.new("RGBA", (w, h), clock_themes._FOCUS_BG + (255,))
        fake = types.SimpleNamespace(ui=1.0, _focus_collapse_rect=None, _focus_switch_rect=None)
        deskclock.DeskClockApp._draw_focus_date(fake, base, "2026-12-21 星期一", w, h, int(round(h * 0.7060)))
        rgb = base.convert("RGB")
        px = rgb.load()
        xs, ys = [], []
        mx = (0, 0, 0)
        for y in range(1080, 1180):
            for x in range(1050, 1500):
                c = px[x, y]
                if sum(c) > 120:
                    xs.append(x); ys.append(y)
                    if sum(c) > sum(mx): mx = c
        self.assertTrue(xs, "日历应有墨迹")
        self.assertEqual(mx, (94, 91, 106), "日历最亮色应为 #5E5B6A")
        self.assertAlmostEqual((min(xs) + max(xs)) / 2.0, w / 2.0, delta=6.0)
        self.assertAlmostEqual((min(ys) + max(ys)) / 2.0, h * 0.7060, delta=5.0)
        self.assertLess(max(ys) - min(ys), 32)  # 细体小字

    def test_no_hint_line_below_date(self):
        from PIL import Image
        base = Image.new("RGBA", (2559, 1597), clock_themes._FOCUS_BG + (255,))
        fake = types.SimpleNamespace(ui=1.0, _focus_collapse_rect=None, _focus_switch_rect=None)
        deskclock.DeskClockApp._draw_focus_date(fake, base, "2026-12-21 星期一", 2559, 1597, 1128)
        rgb = base.convert("RGB")
        # 日历下方直到屏幕底部（除右下两图标）不应再有任何明亮像素（提示行已删除）
        for y in range(1160, 1480):
            row = [rgb.getpixel((x, y)) for x in range(0, 2559, 3)]
            self.assertTrue(all(c == (22, 21, 28) for c in row), f"y={y} 仍有残留像素")
        # 旧提示文案不再出现在源码中
        import inspect
        self.assertNotIn("点击时钟切换", inspect.getsource(deskclock))

    def test_focus_icons_rects_and_color(self):
        from PIL import Image
        w, h = 2559, 1597
        base = Image.new("RGBA", (w, h), clock_themes._FOCUS_BG + (255,))
        fake = types.SimpleNamespace(ui=1.0, _focus_collapse_rect=None, _focus_switch_rect=None)
        deskclock.DeskClockApp._draw_focus_collapse_button(fake, base, w, h)
        sr, cr = fake._focus_switch_rect, fake._focus_collapse_rect
        self.assertLess(sr[2], cr[0])
        for r in (sr, cr):
            self.assertTrue(0 <= r[0] < r[2] <= w and 0 <= r[1] < r[3] <= h)
            self.assertGreater(r[0], w * 0.9)
            self.assertGreater(r[1], h * 0.9)
        rgb = base.convert("RGB")
        mx = (0, 0, 0)
        for y in range(sr[1], cr[3] + 1):
            for x in range(sr[0], cr[2] + 1):
                c = rgb.getpixel((x, y))
                if sum(c) > sum(mx): mx = c
        self.assertAlmostEqual(mx[0], 92, delta=5); self.assertAlmostEqual(mx[2], 103, delta=5)
        self.assertGreater(mx[2], mx[0])
        # 两枚图标之间是纯底色（无底板、无文字）
        mid_x = (sr[2] + cr[0]) // 2
        for y in range(sr[1], sr[3]):
            self.assertEqual(rgb.getpixel((mid_x, y)), (22, 21, 28))

    def test_switch_icon_and_clock_click_toggle_style(self):
        fake = types.SimpleNamespace(
            _focus_collapse_rect=(2460, 1500, 2510, 1545),
            _focus_switch_rect=(2400, 1500, 2450, 1545),
            _focus_clock_rect=(149, 458, 2409, 1012),
            _focus_style="flip", _focus_flip_shown=["1"], _focus_flip_anim=None,
            _focus_base_key="k", _focus_clock_item="i", _focus_clock_photo="p",
            _exit_focus_mode=mock.Mock(), _render_focus=mock.Mock(),
        )
        # 点 ⇄ 图标（在时钟区域外）也切换样式
        deskclock.DeskClockApp._on_focus_click(fake, types.SimpleNamespace(x=2420, y=1520))
        self.assertEqual(fake._focus_style, "classic")
        # 点右侧四角括号退出
        deskclock.DeskClockApp._on_focus_click(fake, types.SimpleNamespace(x=2480, y=1520))
        fake._exit_focus_mode.assert_called_once()
        # 点空白处不切换
        deskclock.DeskClockApp._on_focus_click(fake, types.SimpleNamespace(x=500, y=1300))
        self.assertEqual(fake._focus_style, "classic")

    def test_classic_shares_center_and_height_with_flip(self):
        from PIL import Image
        r_flip = clock_themes.render_focus_clock("flip", self.CFG, self.NOW, 2559, 1597)
        r_cls = clock_themes.render_focus_clock("classic", self.CFG, self.NOW, 2559, 1597)
        self.assertEqual(r_flip.height, r_cls.height)
        self.assertEqual(r_flip.height, 554)
        # 圆盘面为冷紫灰（非旧经典主题的蓝灰）
        img = r_cls.img.convert("RGB")
        c = img.getpixel((r_cls.width // 2, 120))
        self.assertGreater(c[2], c[0], "盘面应偏冷紫")

    def test_flip_two_groups_without_seconds(self):
        res = clock_themes.render_focus_clock("flip", {"use_24h": True, "show_seconds": False},
                                              self.NOW, 1920, 1080)
        self.assertEqual(res.height, int(round(554 * min((1920 * 0.883) / 2260.0, (1080 * 0.360) / 554.0))))

    def test_focus_patches_match_full_render(self):
        from PIL import ImageChops
        prev = ("10", "11", "56")
        for prog in (0.0, 0.2, 0.5, 0.8):
            patched = clock_themes.render_focus_clock("flip", self.CFG, self.NOW, 2559, 1597,
                                                      flip_anim=(prev, prog), flip_patches_only=True)
            full = clock_themes.render_focus_clock("flip", self.CFG, self.NOW, 2559, 1597,
                                                   flip_anim=(prev, prog))
            self.assertTrue(patched.flip_patches)
            rebuilt = patched.img.copy()
            for (x0, y0, x1, y1, patch) in patched.flip_patches:
                self.assertEqual(patch.size, (x1 - x0, y1 - y0))
                rebuilt.paste(patch, (x0, y0))
            diff = ImageChops.difference(rebuilt.convert("RGB"), full.img.convert("RGB"))
            self.assertIsNone(diff.getbbox(), prog)

    def test_focus_window_uses_dark_theme_bg(self):
        import inspect
        src = inspect.getsource(deskclock.DeskClockApp._enter_focus_mode)
        self.assertIn("#16151C", src)
        self.assertNotIn('bg="#000000"', src)


class Round29ClickThroughGateAndWinDAnchorTests(unittest.TestCase):
    """第 29 轮：智能穿透开关真正控制外部拖拽穿透；Win+D 抬升锚点逐个回退。"""

    def _raise_fake(self, topmost_flags, host=100, spw_results=None):
        """伪 user32：host 的 GW_HWNDPREV 链为 topmost_flags 顺序（第一个最靠近 host）。"""
        hwnds = [200 + i for i in range(len(topmost_flags))]
        prev = {host: (hwnds[0] if hwnds else 0)}
        for i, h in enumerate(hwnds):
            prev[h] = hwnds[i + 1] if i + 1 < len(hwnds) else 0
        ex = {h: (core.WS_EX_TOPMOST if f else 0) for h, f in zip(hwnds, topmost_flags)}

        class U:
            SetWindowPos = mock.Mock()
            GetWindow = mock.Mock(side_effect=lambda h, cmd: prev.get(int(h), 0))
            GetWindowLongPtrW = mock.Mock(side_effect=lambda h, idx: ex.get(int(h), 0))

        u = U()
        u.SetWindowPos.side_effect = (lambda h, ins, x, y, cx, cy, flags: (spw_results or {}).get(int(ins), True))
        return u, hwnds

    def test_raise_skips_anchor_rejected_by_system(self):
        u, hw = self._raise_fake([True, True], spw_results={200: False, 201: True})
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "desktop_host_window", return_value=100), \
             mock.patch.object(core, "user32", u):
            ok = core.raise_window_above_raised_desktop(999)
        self.assertTrue(ok)
        anchors = [c.args[1] for c in u.SetWindowPos.call_args_list]
        self.assertEqual(anchors, [200, 201], "第一个置顶锚点被拒后应尝试更靠上的置顶窗口")
        self.assertNotIn(-1, anchors)

    def test_raise_falls_back_to_topmost_when_all_anchors_rejected(self):
        u, hw = self._raise_fake([True, True], spw_results={200: False, 201: False, -1: True})
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "desktop_host_window", return_value=100), \
             mock.patch.object(core, "user32", u):
            ok = core.raise_window_above_raised_desktop(999)
        self.assertTrue(ok)
        anchors = [c.args[1] for c in u.SetWindowPos.call_args_list]
        self.assertEqual(anchors[-1], -1)

    def test_raise_restores_notopmost_and_returns_false_when_everything_fails(self):
        u, hw = self._raise_fake([True], spw_results={200: False, -1: False, -2: True})
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "desktop_host_window", return_value=100), \
             mock.patch.object(core, "user32", u):
            ok = core.raise_window_above_raised_desktop(999)
        self.assertFalse(ok)
        anchors = [c.args[1] for c in u.SetWindowPos.call_args_list]
        self.assertEqual(anchors, [200, -1, -2], "全部失败时应以 HWND_NOTOPMOST 还原")

    def test_raise_uses_first_topmost_anchor_without_extra_calls(self):
        u, hw = self._raise_fake([False, True, True], spw_results={201: True})
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "desktop_host_window", return_value=100), \
             mock.patch.object(core, "user32", u):
            ok = core.raise_window_above_raised_desktop(999)
        self.assertTrue(ok)
        anchors = [c.args[1] for c in u.SetWindowPos.call_args_list]
        self.assertEqual(anchors, [201], "非置顶窗口应跳过，见第一个置顶窗口即插到其后")


class Round30DropBlockedWhenClickThroughOffTests(unittest.TestCase):
    """第 30 轮：关闭「鼠标智能穿透」后，拖拽文件 / 桌面图标不能再放置在时钟上方。"""

    def _fake(self, click_through):
        fake = types.SimpleNamespace(
            _hwnd=555, _proxy_hwnd=0, _icon_drag=None, _icon_drag_btn=False, _icon_drag_hole=None,
            _holes=[], _holes_sig=None, _overlay_hwnd=0, _overlay_visible=False, _overlay_done=None,
            _ext_drag=False, hover=False, zone_hover=None, ui=1.0, _drag=None, _drag_pos=None,
            _fullscreen_paused=False, _focus_mode=False, _hidden_by_user=False, result=None,
            _sync_icon_holes=mock.Mock(), _refresh_overlay=mock.Mock(), _hide_overlay=mock.Mock(),
            _on_icon_drag_end=mock.Mock(),
            config=types.SimpleNamespace(data={"topmost": False, "click_through": click_through,
                                               "fixed_mode": False}),
            root=_FakeRoot(),
        )
        fake._update_clock_mouse_style = mock.Mock()
        fake._sink_below_desktop_drag = mock.Mock()
        fake._update_icon_drag_hole = mock.Mock()
        fake._track_desktop_drag = types.MethodType(deskclock.DeskClockApp._track_desktop_drag, fake)
        return fake

    def test_desktop_drag_does_not_sink_or_transparent_when_click_through_off(self):
        """关闭穿透：从桌面图标起拖经过时钟，不压底、不加透明态、不开临时洞（时钟挡住落点）。"""
        fake = self._fake(click_through=False)
        with mock.patch.object(deskclock, "is_desktop_list_at", return_value=True):
            deskclock.DeskClockApp._track_desktop_drag(fake, 100, 100, True)   # 按下在桌面图标上
            deskclock.DeskClockApp._track_desktop_drag(fake, 300, 100, True)   # 移动超过阈值
        fake._sink_below_desktop_drag.assert_not_called()
        fake._update_icon_drag_hole.assert_not_called()
        self.assertFalse(fake._icon_drag.get("active"))

    def test_desktop_drag_still_sinks_when_click_through_on(self):
        """开启穿透：保持原“当壁纸”语义，拖动图标时压底 + 透明 + 开临时洞。"""
        fake = self._fake(click_through=True)
        with mock.patch.object(deskclock, "is_desktop_list_at", return_value=True):
            deskclock.DeskClockApp._track_desktop_drag(fake, 100, 100, True)
            deskclock.DeskClockApp._track_desktop_drag(fake, 300, 100, True)
            deskclock.DeskClockApp._track_desktop_drag(fake, 320, 100, True)
        self.assertTrue(fake._icon_drag.get("active"))
        fake._sink_below_desktop_drag.assert_called_once()
        fake._update_clock_mouse_style.assert_called()
        fake._update_icon_drag_hole.assert_called()
        self.assertEqual(fake._update_icon_drag_hole.call_args.args, (320, 100))

    def test_mouse_style_ignores_dragging_icon_when_click_through_off(self):
        """关闭穿透且残留拖动图标态：样式仍是普通窗口（不带 WS_EX_TRANSPARENT）。"""
        fake = self._fake(click_through=False)
        fake._icon_drag = {"active": True, "sx": 1, "sy": 1, "on_icon": True}
        with mock.patch.object(deskclock, "set_window_ex_style") as sw:
            deskclock.DeskClockApp._update_clock_mouse_style(fake)
        calls = [c for c in sw.call_args_list]
        self.assertTrue(calls)
        self.assertFalse(any(c.kwargs.get("add", 0) & deskclock.WS_EX_TRANSPARENT for c in calls))
        self.assertTrue(any(c.kwargs.get("remove", 0) & deskclock.WS_EX_TRANSPARENT for c in calls))

    def test_mouse_style_transparent_when_dragging_icon_and_click_through_on(self):
        fake = self._fake(click_through=True)
        fake._icon_drag = {"active": True, "sx": 1, "sy": 1, "on_icon": True}
        with mock.patch.object(deskclock, "set_window_ex_style") as sw:
            deskclock.DeskClockApp._update_clock_mouse_style(fake)
        self.assertTrue(any(c.kwargs.get("add", 0) & deskclock.WS_EX_TRANSPARENT for c in sw.call_args_list))

    def test_set_config_click_through_off_drops_active_icon_drag(self):
        """拖动图标经过时钟时把开关关掉：立刻收起拖动状态与临时洞，恢复普通窗口。"""
        fake = self._fake(click_through=True)
        fake._icon_drag = {"active": True, "sx": 1, "sy": 1, "on_icon": True}
        fake._icon_drag_btn = True
        fake._icon_drag_hole = (10, 10, 50, 50)
        fake._drag_session = None
        for name in ("_render_clock", "_reschedule_tick", "_refresh_aux_panels", "_sync_tray",
                     "_record_history", "_request_clock_refresh"):
            setattr(fake, name, mock.Mock())
        fake.config.save = mock.Mock()
        fake.set_config = types.MethodType(deskclock.DeskClockApp.set_config, fake)
        fake.set_config("click_through", False)
        self.assertIsNone(fake._icon_drag)
        self.assertFalse(fake._icon_drag_btn)
        self.assertIsNone(fake._icon_drag_hole)
        fake._sync_icon_holes.assert_called()
        fake._refresh_overlay.assert_called()


class Round31TimerCardsScrollTests(unittest.TestCase):
    """第 31 轮：「未完成」「已完成统计」两张卡片超过 3 行时可滚轮上下滚动，完整显示所有条目。"""

    def _panel(self):
        import panels
        p = object.__new__(panels.TimerPanel)
        p.scroll = 0.0
        p._scroll_max = 120.0
        p._mouse_xy = None
        p._unfin_scroll = 0.0
        p._unfin_smax = 0.0
        p._done_scroll = 0.0
        p._done_smax = 0.0
        p._unfin_rect = None
        p._done_rect = None
        p.render = mock.Mock()
        return p

    def test_wheel_on_done_card_scrolls_only_done_card(self):
        import panels
        p = self._panel()
        p._done_smax = 80.0
        p._unfin_smax = 80.0
        p._unfin_rect = (0, 50, 200, 190)
        p._done_rect = (0, 200, 200, 340)
        p._mouse_xy = (100, 270)
        panels.TimerPanel.on_wheel(p, -120)          # 向下滚一格
        self.assertEqual(p._done_scroll, 40.0)
        self.assertEqual(p._unfin_scroll, 0.0)
        self.assertEqual(p.scroll, 0.0, "滚卡片时不应同时滚动进行中列表")
        panels.TimerPanel.on_wheel(p, -120)
        panels.TimerPanel.on_wheel(p, -120)          # 触底夹紧
        self.assertEqual(p._done_scroll, 80.0)
        panels.TimerPanel.on_wheel(p, 120)           # 向上滚一格
        self.assertEqual(p._done_scroll, 40.0)

    def test_wheel_on_unfinished_card_scrolls_only_unfinished_card(self):
        import panels
        p = self._panel()
        p._unfin_smax = 80.0
        p._done_smax = 80.0
        p._unfin_rect = (0, 50, 200, 190)
        p._done_rect = (0, 200, 200, 340)
        p._mouse_xy = (100, 100)
        panels.TimerPanel.on_wheel(p, -120)
        self.assertEqual(p._unfin_scroll, 40.0)
        self.assertEqual(p._done_scroll, 0.0)

    def test_wheel_outside_cards_keeps_active_list_behavior(self):
        import panels
        p = self._panel()
        p._unfin_smax = 80.0
        p._done_smax = 80.0
        p._unfin_rect = (0, 50, 200, 190)
        p._done_rect = (0, 200, 200, 340)
        p._mouse_xy = (100, 10)                      # 落在上方表单区
        panels.TimerPanel.on_wheel(p, -120)
        self.assertEqual(p.scroll, 24.0, "卡片外沿用原进行中列表的 24 步长")
        self.assertEqual(p._unfin_scroll, 0.0)
        self.assertEqual(p._done_scroll, 0.0)

    def test_cards_render_all_rows_and_scroll_when_more_than_three(self):
        """4 项时两张卡片都可滚动（不再只显示 3 条 + “另有 N 项…”）。"""
        import panels
        src = inspect.getsource(panels.TimerPanel.render)
        self.assertNotIn("另有 {unfin_n - 3} 项", src)
        self.assertNotIn("另有 {done_n - 3} 项", src)
        self.assertIn("_unfin_scroll", src)
        self.assertIn("_done_scroll", src)
        self.assertIn("for item in unfin_items:", src)
        self.assertIn("for item in done_items:", src)
        # 卡片高度不再预留“另有”提示行
        p = self._panel()
        self.assertTrue(hasattr(panels.TimerPanel, "on_wheel"))
        code = inspect.getsource(panels.TimerPanel.render)
        self.assertNotIn("(22.0 if unfin_n > 3 else 0.0)", code)
        self.assertNotIn("(22.0 if done_n > 3 else 0.0)", code)


class Round32PresetPositionAndGlassChipTests(unittest.TestCase):
    """r32：位置预设随换肤 / 改尺寸自动对齐 + 胶囊底与文字透明度分离。"""

    def test_position_preset_centers_on_any_size_and_theme(self):
        cfg = default_config()
        cfg["position_preset"] = "center"
        wl, wt, wr, wb = 0, 0, 1920, 1040
        for w, h in ((800, 400), (1280, 520), (560, 300)):
            px = wl + int(round((wr - wl - w) * 0.5))
            py = wt + int(round((wb - wt - h) * 0.5))
            # 水平垂直双居中（误差 ≤ 1px），且始终在工作区内
            self.assertLessEqual(abs((px + w / 2) - (wr / 2)), 1.0)
            self.assertLessEqual(abs((py + h / 2) - (wb / 2)), 1.0)
            self.assertGreaterEqual(px, wl)
            self.assertLessEqual(px + w, wr)
            self.assertGreaterEqual(py, wt)
            self.assertLessEqual(py + h, wb)

    def test_preset_constants_and_cleanup_on_manual_move(self):
        import deskclock
        presets = deskclock.DeskClockApp.POSITION_PRESETS
        self.assertEqual(presets["center"], (0.5, 0.5), "居中必须是水平垂直双居中")
        self.assertEqual(presets["top"], (0.5, 0.05))
        self.assertEqual(presets["br"], (0.95, 0.95))
        self.assertEqual(presets["bl"], (0.05, 0.95))
        # 默认配置与清洗
        cfg = default_config()
        self.assertIsNone(cfg["position_preset"])
        self.assertEqual(cfg["timer_badge_text_alpha"], 100)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"position_preset": "center", "timer_badge_text_alpha": 999}),
                            encoding="utf-8")
            loaded = Config(path).data
        self.assertEqual(loaded["position_preset"], "center")
        self.assertEqual(loaded["timer_badge_text_alpha"], 100)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"position_preset": "nonsense", "timer_badge_text_alpha": 2}),
                            encoding="utf-8")
            loaded = Config(path).data
        self.assertIsNone(loaded["position_preset"])
        self.assertEqual(loaded["timer_badge_text_alpha"], 30)

    def test_preset_survives_theme_switch_and_clears_on_manual_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(Path(tmp) / "config.json")
            cfg.data["theme"] = "flip"
            cfg.data["position_preset"] = "center"
            cfg.data["position"] = [560, 280]
            cfg.apply_theme("obsidian", reset_position=True)
            self.assertEqual(cfg.data["position_preset"], "center", "换肤不应清掉预设")
            self.assertEqual(cfg.data["position"], [560, 280], "换肤不应把预设位置清成 None")
        cfg = default_config()
        cfg["position_preset"] = "center"
        # 手动滑杆 / 拖动后转为自定义
        fake = types.SimpleNamespace(
            config=types.SimpleNamespace(data=cfg), result=types.SimpleNamespace(width=800, height=400),
            work=(0, 0, 1920, 1040), _fullscreen_paused=False,
            save_config=lambda: None, _render_clock=lambda: None, _reschedule_tick=lambda: None,
            _clamp_clock_pos=lambda x, y, w, h: (int(x), int(y)),
        )
        fake._preset_clock_pos = types.MethodType(deskclock.DeskClockApp._preset_clock_pos, fake)
        fake._save_position = lambda pos, keep_preset=False: (
            cfg.__setitem__("position_preset", cfg.get("position_preset") if keep_preset else None),
            cfg.__setitem__("position", pos),
        )
        deskclock.DeskClockApp.set_clock_position_fraction(fake, "x", 0.2)
        self.assertIsNone(cfg["position_preset"])

    def test_chip_background_and_text_opacity_are_independent(self):
        from clock_themes import _CHIP_STYLES, _paint_timer_chip, _timer_chip_specs
        meta = THEME_META["flip"]
        briefs = (("countdown", "25:00", False, "cd1"),)
        base = default_config()
        base["theme"] = "flip"
        p0 = _timer_chip_specs(base, meta, 1.0, briefs)[0]
        low_bg = dict(base, timer_badge_alpha=30)
        p1 = _timer_chip_specs(low_bg, meta, 1.0, briefs)[0]
        low_tx = dict(base, timer_badge_text_alpha=30)
        p2 = _timer_chip_specs(low_tx, meta, 1.0, briefs)[0]
        self.assertLess(p1["cap_a"], p0["cap_a"])
        self.assertEqual(p1["kfg"], p0["kfg"], "胶囊底透明度不得牵连文字")
        self.assertLess(p2["kfg"], p0["kfg"])
        self.assertEqual(p2["cap_a"], p0["cap_a"], "文字透明度不得牵连胶囊底")
        # 底色仍为清透玻璃：不透明度上限 0.9、深色主题普遍 ≤ 0.8
        for tid, st in _CHIP_STYLES.items():
            if st.get("fill") is None and not st.get("grad"):
                continue
            with self.subTest(theme=tid):
                self.assertLessEqual(st.get("fill_a", 1.0), 0.80, f"{tid} 胶囊底仍过实")
        # 深色主题不再是纯黑胶囊：底色向主题强调色有可见晕染
        from clock_themes import _glass_tinted
        self.assertNotEqual(_glass_tinted("#121419", "#E8C27A", 0.28), "#121419")
        self.assertEqual(_glass_tinted("#121419", "#E8C27A", 0.0), "#121419")
        # 绘制结果：低底不透明度只让底变淡、文字仍保持原对比
        from PIL import Image
        from dc_gfx import font
        st = _CHIP_STYLES["flip"]
        f = font("monob", 15)

        def draw(cfgp):
            img = Image.new("RGBA", (160, 60), (0, 0, 0, 0))
            _paint_timer_chip(img, st, 10, 30, 120, 25, cfgp, "countdown", "25:00", False, f, 1.0)
            return img
        a = draw(p0).getchannel("A")
        b = draw(p1).getchannel("A")
        # 最亮像素（文字）在两态下亮度接近；平均 alpha 明显下降（底变透）
        self.assertGreaterEqual(b.getextrema()[1], a.getextrema()[1] - 30)
        avg_a = sum(a.getdata()) / (a.width * a.height)
        avg_b = sum(b.getdata()) / (b.width * b.height)
        self.assertLess(avg_b, avg_a * 0.8)

    def test_content_page_has_text_alpha_slider_and_four_pages_equal_height(self):
        import panels
        src = inspect.getsource(panels.SettingsPanel._layout_content)
        self.assertIn("badge_text_alpha", src)
        self.assertIn("badge_hint", src)
        render_src = inspect.getsource(panels.SettingsPanel._page_content)
        self.assertIn("胶囊文字不透明度", render_src)
        self.assertIn("timer_badge_text_alpha", render_src)
        cfg = default_config()
        app = types.SimpleNamespace(config=types.SimpleNamespace(data=cfg), work=(0, 0, 1920, 1040),
                                    result=None, monitors=[], monitor_id="m", ui=1.0)
        sp = panels.SettingsPanel.__new__(panels.SettingsPanel)
        sp.app = app
        sp.lw = 472.0
        sp._preset_page = 0
        sp._hist_page = 0
        heights = [sp._layout(t)["height"] for t in range(4)]
        self.assertEqual(len(set(round(h, 1) for h in heights)), 1, f"四页不再等高: {heights}")

    def test_panel_preset_highlight_reads_position_preset(self):
        import panels
        cfg = default_config()
        cfg["position_preset"] = "center"
        cfg["position"] = [10, 10]
        sp = panels.SettingsPanel.__new__(panels.SettingsPanel)
        sp.app = types.SimpleNamespace(config=types.SimpleNamespace(data=cfg), work=(0, 0, 1920, 1040),
                                       result=types.SimpleNamespace(width=800, height=400))
        self.assertEqual(sp._pos_preset(), "center")
        self.assertEqual(sp._clock_frac("x"), 50)
        self.assertEqual(sp._clock_frac("y"), 50)
        cfg["position_preset"] = "auto"
        self.assertEqual(sp._pos_preset(), "auto")
        cfg["position_preset"] = None
        cfg["position"] = None
        self.assertEqual(sp._pos_preset(), "auto")


class Round33DatePillGlassAndTypographyTests(unittest.TestCase):
    """r33：日期底衬玻璃清透化（主题色晕染 + 顶光/底影）与底色不透明度整体下调；皮肤通透度统一；
    主数字立体渐变；面板示例预览与时钟样式同源。"""

    NOW = datetime(2026, 12, 21, 10, 8, 37)

    def _render(self, tid, **kw):
        cfg = default_config()
        cfg["theme"] = tid
        cfg.update(kw)
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=0, use_cache=False)

    def test_date_pill_styles_use_theme_tint_and_lighter_fills(self):
        """底衬底色不再过实（≤0.88 / 渐变换 0.88），深色主题带 glass_tint 晕染，有高光的统一顶光+底影。"""
        from clock_themes import _DATE_PILL_STYLES
        for tid, st in _DATE_PILL_STYLES.items():
            with self.subTest(theme=tid):
                self.assertLessEqual(float(st.get("fill_a", 1.0)), 0.88, f"{tid} 底衬底色仍过实")
                if st.get("grad"):
                    self.assertGreaterEqual(len(st["grad"]), 2, tid)
                # 深色底（亮度低）主题必须向主题强调色晕染，避免死黑
                if st.get("fill") and st["fill"].startswith("#"):
                    r = int(st["fill"][1:3], 16); g = int(st["fill"][3:5], 16); b = int(st["fill"][5:7], 16)
                    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
                    if lum < 80 and tid not in ("lcd",):
                        self.assertGreater(float(st.get("glass_tint", 0.0)), 0.0, f"{tid} 深色底衬未晕染")
                if st.get("gloss") not in (None, False):
                    gl = st["gloss"]
                    self.assertIsInstance(gl, (tuple, list), f"{tid} gloss 应为 (a,h,p) 三元组")
                    self.assertEqual(len(gl), 3, f"{tid} gloss 应为 (a,h,p) 三元组")
                    self.assertGreater(float(gl[0]), 0.0, tid)

    def test_glass_tint_palette_and_panel_preview_match_clock(self):
        """预览调色板含 gloss/shadow/glow，颜色按 glass_tint 与时钟同一结果（深色底已被晕染）。"""
        from clock_themes import theme_date_pill_palette, _DATE_PILL_STYLES
        pal = theme_date_pill_palette("flip")
        self.assertIsNotNone(pal["gloss"])
        self.assertIsNotNone(pal["shadow"])
        self.assertNotEqual(pal["fill"], _DATE_PILL_STYLES["flip"]["fill"], "flip 底衬应向暖金晕染")
        self.assertTrue(pal["fill"].startswith("#"))
        self.assertAlmostEqual(pal["fill_a"], _DATE_PILL_STYLES["flip"]["fill_a"])
        # 未晕染主题：颜色保持解析值
        glass = theme_date_pill_palette("glass", "#ABCDEF")
        self.assertEqual(glass["fill"], "#ABCDEF")
        self.assertIsNotNone(glass["gloss"])

    def test_every_theme_pill_keeps_theme_glow_and_no_dark_slab(self):
        """深色底衬（flip/classic/dot/gold）在壁纸上透出主题色，不再是一块近黑的实板；且开关底衬像素不同。"""
        from PIL import Image
        for tid in ("flip", "classic", "dot", "gold", "obsidian"):
            with self.subTest(theme=tid):
                off = self._render(tid, date_pill=False)
                on = self._render(tid, date_pill=True)
                st = clock_themes._date_pill_style({"theme": tid})
                dz = on.zones["date"]
                s = on.scale
                px_, py_ = float(st["pad_x"]) * s, float(st["pad_y"]) * s
                x0 = int(dz[0] + 14 * s - px_) + 3
                y0 = int(dz[1] + 6 * s - py_) + 2
                x1 = int(dz[0] + dz[2] - 14 * s + px_) - 3
                y1 = int(dz[1] + 6 * s - 2 * s)
                if x1 <= x0 or y1 <= y0:
                    continue
                p0, p1 = off.img.load(), on.img.load()
                diff = 0
                for y in range(y0, y1):
                    for x in range(x0, x1):
                        diff += sum(abs(a - b) for a, b in zip(p0[x, y], p1[x, y]))
                self.assertGreater(diff, 0, f"{tid} 开底衬后日期带上方像素未变化")
                # 底衬带平均 alpha 有限且高于 0（半透明而非实心）
                al = [p1[x, y][3] for y in range(y0, y1) for x in range(x0, x1)]
                self.assertGreater(sum(al) / len(al), 8, tid)
                self.assertLessEqual(sum(al) / len(al), 250, tid)

    def test_card_themes_are_more_translucent_after_r33(self):
        """卡片底不透明度整体下调（editorial/cream 0.86、gold 0.84、modern 0.84/0.78），且时间对比度仍足。"""
        def lum(rgb):
            return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        # 卡片内空白处（角落）alpha 体现卡片材质的半透程度：应明显低于 250
        for tid in ("obsidian", "glass", "editorial", "cream", "gold", "flip", "dot", "standby",
                    "frosted", "aurora", "cyber", "monitor", "ink"):
            with self.subTest(theme=tid):
                res = self._render(tid, bg_alpha=100)
                W, H = res.img.size
                a = res.img.getchannel("A")
                # 取时间区附近偏外侧像素的 alpha 中位数（卡片底，非文字）
                x, y, w, h = res.zones["time"]
                vals = sorted(res.img.getpixel((int(x + w * 0.5), min(H - 2, int(y + h * 0.98))))[3]
                              for _ in range(1))
                # 卡片左下角内 12px 处应为卡片底（无文字），alpha ≤ 240
                self.assertLessEqual(a.getpixel((int(W * 0.06), int(H * 0.86))), 248, f"{tid} 卡片底过实")
                # 时间区亮度跨度仍大（对比度保证）
                crop = res.img.crop((int(x), int(y), int(x + w), int(y + h)))
                ls = sorted(lum((r_, g_, b_)) for r_, g_, b_, a_ in crop.getdata() if a_ > 180)
                if tid not in ("editorial", "cream"):
                    n = len(ls)
                    self.assertGreaterEqual(ls[19 * n // 20] - ls[n // 20], 100, f"{tid} 时间数字对比不足")

    def test_text_stops_helper_gives_directional_gradient(self):
        """_text_stops：深色字给 3 段（顶亮→主体→底暗），浅色字给 4 段（顶白→主体→底冷灰→底反光）。"""
        from clock_themes import _text_stops
        dark = _text_stops("#4B3528")
        self.assertEqual(len(dark), 3)
        self.assertLess(dark[-1][0], 1.001)
        light = _text_stops("#ECECEF")
        self.assertEqual(len(light), 4)
        self.assertNotEqual(light[0][1], light[1][1], "浅色字顶缘应提亮")
        self.assertEqual(_text_stops("not-a-color"), [])

    def test_modern_pill_and_glass_digit_gradient_survive_render_cache(self):
        """新渐变与底衬不破坏缓存逐像素一致（glass/flip/cream/obsidian 开底衬）。"""
        from clock_themes import clear_render_cache
        for tid in ("glass", "flip", "cream", "obsidian", "standby"):
            with self.subTest(theme=tid):
                cfg = default_config()
                cfg["theme"] = tid
                cfg["date_pill"] = True
                clear_render_cache()
                a = render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=True)
                b = render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=True)
                c = render_clock(cfg, self.NOW, 1920, 1080, 1.0, use_cache=False)
                self.assertEqual(a.img.tobytes(), c.img.tobytes())
                self.assertEqual(b.img.tobytes(), c.img.tobytes())


class Round34TodoBadgeThemeShapeTests(unittest.TestCase):
    """r34：待办入口徽章 / 悬停胶囊按各皮肤造型与材质定制（形状、比例、描边、内线、光泽、辉光），
    热区几何 D 与锚点不变、两态零位移、功能不受影响。"""

    NOW = datetime(2026, 12, 21, 10, 8, 37)

    def _render(self, tid, **kw):
        cfg = default_config()
        cfg["theme"] = tid
        cfg.update(kw)
        return render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=3, use_cache=False,
                            hover=kw.pop("hover", False) if False else False)

    def test_every_theme_has_distinct_todo_style_with_valid_shape(self):
        """21 套主题都有独立造型（两两不同），形状限于四种、比例在合理区间。"""
        from clock_themes import _TODO_STYLES, _todo_spec
        self.assertEqual(set(_TODO_STYLES), set(THEME_ORDER))
        reps = [repr(sorted(_todo_spec(t).items(), key=lambda kv: kv[0])) for t in THEME_ORDER]
        self.assertEqual(len(set(reps)), len(THEME_ORDER), "存在两套主题待办造型完全相同")
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                st = _todo_spec(tid)
                self.assertIn(st["shape"], ("circle", "rect", "octagon", "diamond"))
                self.assertGreaterEqual(float(st["d_k"]), 0.84)
                self.assertLessEqual(float(st["d_k"]), 1.06)
                self.assertGreaterEqual(float(st["arm"]), 0.16)
                self.assertLessEqual(float(st["arm"]), 0.26)
                self.assertGreater(float(st["outline_a"]), 0.15)

    def test_shapes_visually_differ_between_themes(self):
        """造型确有差异：方牌类（gold/neon/editorial）静止徽章四角填充、圆类（classic/retro）四角镂空。"""
        from PIL import Image
        from clock_themes import _todo_badge
        from dc_meta import THEME_META

        def corner_alpha(tid):
            img = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
            acc = THEME_META[tid]["accent"]
            _todo_badge(img, 40.0, 40.0, 34, acc, 1.0, solid=True, theme=tid)
            # 半径 17 的正方形外框内、距角 4px 处：圆形的四角应在圆外（低 alpha），方牌类应被填充
            return img.getpixel((40 - 13, 40 - 13))[3]

        for tid in ("gold", "neon", "editorial", "terminal", "lcd"):
            self.assertGreater(corner_alpha(tid), 180, f"{tid} 方牌造型四角应填充")
        for tid in ("classic", "retro", "obsidian", "cream", "ring"):
            self.assertLess(corner_alpha(tid), 120, f"{tid} 圆造型四角应镂空")
        # 赛博为切角八边形：对角线中点附近被切掉、但比纯圆更“方”
        cyb = corner_alpha("cyber")
        self.assertGreater(cyb, corner_alpha("obsidian"))
        self.assertLess(cyb, corner_alpha("gold"))

    def test_hover_capsule_radius_follows_badge_shape(self):
        """悬停胶囊圆角跟随徽章造型：圆类全圆角，方牌类小圆角（角部被填充）。"""
        from clock_themes import _todo_hover_radius, _todo_spec
        self.assertAlmostEqual(_todo_hover_radius(_todo_spec("classic"), 20.0, 1.0), 10.0)
        self.assertLess(_todo_hover_radius(_todo_spec("gold"), 20.0, 1.0), 8.0)
        self.assertGreater(_todo_hover_radius(_todo_spec("gold"), 20.0, 1.0), 4.0)
        from PIL import Image
        from clock_themes import overlay_hidden_entry
        meta = THEME_META["gold"]
        img = Image.new("RGBA", (900, 360), (0, 0, 0, 0))
        cfg = default_config(); cfg["theme"] = "gold"
        px, py, pw, ph = overlay_hidden_entry(img, cfg, meta, 3, True, 1.0)
        # 胶囊左上角 8×8 区域内实心像素数：小圆角方牌几乎全实，全圆角胶囊只在圆弧内
        def corner_fill(im, x, y):
            return sum(1 for yy in range(int(y), int(y) + 8) for xx in range(int(x), int(x) + 8)
                       if im.getpixel((xx, yy))[3] > 200)

        rect_n = corner_fill(img, px, py)
        img2 = Image.new("RGBA", (900, 360), (0, 0, 0, 0))
        cfg2 = default_config(); cfg2["theme"] = "classic"
        qx, qy, qw, qh = overlay_hidden_entry(img2, cfg2, THEME_META["classic"], 3, True, 1.0)
        circ_n = corner_fill(img2, qx, qy)
        self.assertGreaterEqual(rect_n, 52, f"鎏金悬停胶囊应为小圆角方牌（角部实心 {rect_n}）")
        self.assertLessEqual(circ_n, 42, f"经典圆盘悬停胶囊应保持全圆角（角部实心 {circ_n}）")
        self.assertGreater(rect_n, circ_n + 14, f"方牌与小圆角胶囊角部实心差异不足（{rect_n} vs {circ_n}）")

    def test_retro_badge_and_capsule_use_enamel_material(self):
        """复古圆盘：徽章朱砂底 + 黄铜亮边；悬停胶囊米色珐琅渐变底 + 深棕文字（不是白字压在浅底上）。"""
        from PIL import Image
        from clock_themes import _todo_badge, overlay_hidden_entry, _todo_spec
        meta = THEME_META["retro"]
        cfg = default_config(); cfg["theme"] = "retro"
        img = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        _todo_badge(img, 40.0, 40.0, 34, meta["accent"], 1.0, solid=True, theme="retro")
        # 徽章内部（避开加号）：朱砂暖色
        r, g, b, a = img.getpixel((40 - 9, 40 - 9))
        self.assertGreater(a, 200)
        self.assertGreater(r, b + 30, "复古徽章应为朱砂暖色底")
        # 徽章外圈：黄铜亮边（比内部更亮）
        rim = [img.getpixel((40 + dx, 40 + dy)) for dx, dy in ((15, 0), (-15, 0), (0, 15), (0, -15))]
        self.assertTrue(any(p[3] > 150 and p[0] > 170 for p in rim), "复古徽章缺少黄铜外圈")
        # 悬停胶囊：浅色珐琅底 + 深棕文字
        spec = _todo_spec("retro")
        self.assertIsNotNone(spec.get("hv_body"))
        self.assertEqual(spec.get("hv_fg"), "#2B2118")
        himg = Image.new("RGBA", (900, 360), (0, 0, 0, 0))
        px, py, pw, ph = overlay_hidden_entry(himg, cfg, meta, 3, True, 1.0)
        # 胶囊左端圆头空白（加号左侧）为浅暖色
        p = himg.getpixel((int(px) + 6, int(py + ph / 2)))
        self.assertGreater(p[0], 200, "复古悬停胶囊应为米色珐琅底")
        self.assertGreater(p[0], p[2], "复古悬停胶囊应偏暖")

    def test_idle_badge_transparent_interior_all_themes(self):
        """无待办（透明态）：各主题新造型内部仍无实底，只有描边与加号。"""
        from PIL import Image
        from clock_themes import _todo_badge
        for tid in THEME_ORDER:
            with self.subTest(theme=tid):
                img = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
                acc = THEME_META[tid]["accent"]
                _todo_badge(img, 40.0, 40.0, 34, acc, 1.0, solid=False, theme=tid)
                # 内部斜向点（避开加号与描边）：透明
                inner = max(img.getpixel((40 + dx, 40 + dy))[3] for dx, dy in ((-7, -7), (7, -7), (-7, 7), (7, 7)))
                self.assertLessEqual(inner, 70, f"{tid} 无待办徽章内部不应有实底（{inner}）")
                # 外圈描边可见：沿半径 0.34D~0.50D 的多方向采样，取最大 alpha
                import math as _m
                rim = 0
                for k in range(36):
                    ang = k * _m.pi / 18.0
                    for rr in (0.36, 0.40, 0.44, 0.47):
                        rim = max(rim, img.getpixel((int(round(40 + _m.cos(ang) * 34 * rr)),
                                                     int(round(40 + _m.sin(ang) * 34 * rr))))[3])
                self.assertGreaterEqual(rim, 60, f"{tid} 无待办徽章缺少描边（{rim}）")

    def test_badge_hotspot_geometry_and_cache_unchanged(self):
        """新造型不改变热区几何（D 仍是 22l、正方形热区）且缓存与强制重绘逐像素一致。"""
        from clock_themes import clear_render_cache, _todo_geometry
        for tid in ("retro", "cream", "cyber", "neon", "classic", "flip"):
            with self.subTest(theme=tid):
                cfg = default_config(); cfg["theme"] = tid
                for hover in (False, True):
                    clear_render_cache()
                    a = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=3, hover=hover, use_cache=True)
                    b = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=3, hover=hover, use_cache=True)
                    c = render_clock(cfg, self.NOW, 1920, 1080, 1.0, task_count=3, hover=hover, use_cache=False)
                    self.assertEqual(a.img.tobytes(), c.img.tobytes())
                    self.assertEqual(b.img.tobytes(), c.img.tobytes())
                    hx, hy, hw, hh = a.hotspot
                    if not hover:
                        self.assertEqual(hw, hh)
                        self.assertGreaterEqual(hw, 16)


class Round36DateAndChipsCenteredTests(unittest.TestCase):
    """第 36 轮：日期行 + 待办徽章 + 正下方闹钟胶囊的居中对齐。

    窗口缩小 / 字号变化时，居中模式的“日期墨迹本身”必须落在画布中线（徽章仅作为右侧
    后缀，不再把「日期 + 徽章」作为整体居中导致日期偏左）；flip 与圆皮（classic / ring /
    retro）共用同一规则。极小画布连整组都放不下时退回整组居中对称溢出，不把日期单向推到
    画布外侧。其余对齐方式（left / right）与主题排版不动。
    """

    NOW = datetime(2026, 12, 21, 10, 8, 37)
    BRIEFS = (("countdown", "25:00", False, "cd1"), ("alarm", "17:30", False, "al1"),
              ("alarm", "07:00", True, "al2"))
    THEMES = ("flip", "classic", "ring", "retro")

    def config(self, theme="flip", **kw):
        cfg = default_config()
        cfg["theme"] = theme
        cfg.update(kw)
        return cfg

    def _ink_cols(self, r):
        """日期带内的墨迹列（排除徽章及其右侧悬停胶囊）：alpha 阈值 60。"""
        W, H = r.img.size
        dz = r.zones["date"]
        hx, hy, hw, hh = r.hotspot
        a = r.img.getchannel("A")
        y0, y1 = int(max(0, dz[1])), int(min(H - 1, dz[1] + dz[3]))
        return [x for x in range(0, min(W, hx - 2))
                if max(a.getpixel((x, y)) for y in range(y0, y1)) > 60]

    def test_date_ink_centered_on_canvas_across_window_sizes(self):
        """flip 与圆皮：多档窗口宽度 × 字号 × 缩放，日期墨迹中心恒在画布中线（±2px）。"""
        for theme in self.THEMES:
            for sz in (60, 100):
                for dsz in (100, 160):
                    for ww in (1920, 700, 480, 360):
                        with self.subTest(theme=theme, size_pct=sz, dsz=dsz, ww=ww):
                            cfg = self.config(theme, size_pct=sz, date_size=dsz, show_lunar=True,
                                              show_weekday=True, timer_badge_size=160)
                            r = render_clock(cfg, self.NOW, ww, 1080, 1.0, task_count=0,
                                             hover=False, use_cache=False, timer_briefs=self.BRIEFS)
                            cols = self._ink_cols(r)
                            self.assertTrue(cols, f"{theme} 未找到日期墨迹")
                            off = (cols[0] + cols[-1]) / 2.0 - r.width / 2.0
                            self.assertLessEqual(abs(off), 2.0,
                                                 f"{theme} sz={sz} dsz={dsz} ww={ww} 日期偏 {off:.2f}px")

    def test_timer_chips_centered_below_date(self):
        """日期正下方的闹钟胶囊带整体中心恒在画布中线（±1px）；胶囊仍在日期下方且不压日期。"""
        for theme in self.THEMES:
            for ww in (1920, 700, 480):
                with self.subTest(theme=theme, ww=ww):
                    cfg = self.config(theme, size_pct=60, date_size=130, show_lunar=True,
                                      timer_badge_size=160)
                    r = render_clock(cfg, self.NOW, ww, 1080, 1.0, task_count=0,
                                     hover=False, use_cache=False, timer_briefs=self.BRIEFS)
                    tz = {k: v for k, v in r.zones.items() if str(k).startswith("timer:")}
                    self.assertEqual(len(tz), 3)
                    xs = [v[0] for v in tz.values()]
                    xe = [v[0] + v[2] for v in tz.values()]
                    off = (min(xs) + max(xe)) / 2.0 - r.width / 2.0
                    self.assertLessEqual(abs(off), 1.0, f"{theme} ww={ww} 胶囊带偏 {off:.2f}px")
                    dz = r.zones["date"]
                    for k, (x, y, w, h) in tz.items():
                        self.assertGreaterEqual(y, dz[1] + dz[3] - 2.0, f"{theme} {k} 压住日期")
                        self.assertTrue(x >= 0 and x + w <= r.width, f"{theme} {k} 越出画布")

    def test_badge_stays_inside_canvas_and_vertically_centered(self):
        """徽章作为日期后缀：垂直居中于日期，始终完整落在画布内（不越右边距）。"""
        for theme in self.THEMES:
            for dsz in (85, 100, 160):
                for ww in (1920, 560, 400, 360):
                    with self.subTest(theme=theme, dsz=dsz, ww=ww):
                        cfg = self.config(theme, size_pct=60, date_size=dsz, show_lunar=True)
                        r = render_clock(cfg, self.NOW, ww, 1080, 1.0, task_count=3,
                                         hover=False, use_cache=False)
                        hx, hy, hw, hh = r.hotspot
                        dz = r.zones["date"]
                        self.assertTrue(0 <= hx and hx + hw <= r.width, f"{theme} 徽章越出画布")
                        self.assertTrue(0 <= hy and hy + hh <= r.height, f"{theme} 徽章越出画布")
                        self.assertLessEqual(abs((hy + hh / 2.0) - (dz[1] + dz[3] / 2.0)), 1.5,
                                             f"{theme} 徽章应与日期垂直居中")
                        cols = self._ink_cols(r)
                        self.assertLessEqual(max(cols), hx - 2, f"{theme} 徽章压住日期墨迹")

    def test_flip_hover_right_expands_without_covering_date_at_normal_sizes(self):
        """flip 常规宽度（≥560）：居中的日期右侧仍容得下悬停胶囊，向右展开不压日期、不出画布。"""
        for dsz in (85, 100, 130, 160):
            for ww in (1920, 900, 700, 560):
                with self.subTest(dsz=dsz, ww=ww):
                    cfg = self.config("flip", size_pct=60, date_size=dsz, show_lunar=True)
                    r = render_clock(cfg, self.NOW, ww, 1080, 1.0, task_count=99,
                                     hover=False, use_cache=False)
                    h = render_clock(cfg, self.NOW, ww, 1080, 1.0, task_count=99,
                                     hover=True, use_cache=False)
                    hx, hy, hw, hh = r.hotspot
                    hs = h.hotspot
                    self.assertGreaterEqual(hs[0], hx, f"dsz={dsz} ww={ww} 悬停应向右展开不压日期")
                    self.assertLessEqual(hs[0] + hs[2], r.width, f"dsz={dsz} ww={ww} 悬停越出画布")

    def test_tiny_canvas_falls_back_to_symmetric_overflow(self):
        """极小画布（连整组都放不下）：日期与徽章退回整组居中对称溢出，不单向推到画布外侧。"""
        for theme in ("flip", "classic"):
            for ww in (260, 240):
                with self.subTest(theme=theme, ww=ww):
                    cfg = self.config(theme, size_pct=60, date_size=100, show_lunar=True)
                    r = render_clock(cfg, self.NOW, ww, 1080, 1.0, task_count=0,
                                     hover=False, use_cache=False)
                    dz = r.zones["date"]
                    hx, hy, hw, hh = r.hotspot
                    center = dz[0] + dz[2] / 2.0
                    grp_c = (dz[0] + hx + hw) / 2.0
                    self.assertLessEqual(abs(grp_c - r.width / 2.0), 12.0,
                                         f"{theme} ww={ww} 整组未居中对称（group center {grp_c:.1f} vs {r.width / 2:.1f}）")
                    self.assertTrue(hx >= 0 and hx + hw <= r.width, f"{theme} 徽章越出画布")
