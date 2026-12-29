# -*- coding: utf-8 -*-
"""DeskClock 的共享元数据：主题清单、面板配色、字体映射。

只放不会产生循环依赖的常量，供 core / clock_themes / panels / deskclock 共用。
"""
from __future__ import annotations

THEME_ORDER = [
    "obsidian", "minimal", "glass", "neon", "editorial",
    "cream", "dawn", "terminal", "gold",
    "frosted", "aurora", "cyber", "ink", "monitor",
    "flip", "dot", "lcd", "standby",
    "classic", "ring", "retro",
]

# swatch: [底色, 数字色, 强调色]，用于设置面板里的小色卡
THEME_META = {
    "obsidian": {
        "name": "墨影", "en": "OBSIDIAN", "tag": "三联巨幕 · 呼应你的桌面",
        "mode": "dark", "accent": "#9AA8FF", "alpha": 96, "anchor": "center",
        "swatch": ["#1B1D22", "#ECECEF", "#9AA8FF"],
    },
    "minimal": {
        "name": "留白", "en": "MINIMAL", "tag": "超大细体 · 透明无背板",
        "mode": "dark", "accent": "#E8C27A", "alpha": 76, "anchor": "right",
        "swatch": ["#0B0C0E", "#F4F3EF", "#E8C27A"],
    },
    "glass": {
        "name": "凝光", "en": "GLASS", "tag": "毛玻璃卡片 · 流光进度",
        "mode": "dark", "accent": "#7C9CFF", "alpha": 97, "anchor": "center",
        "swatch": ["#141826", "#F3F5FF", "#7C9CFF"],
    },
    "neon": {
        "name": "霓虹", "en": "NEON", "tag": "赛博辉光 · 64 格秒谱",
        "mode": "dark", "accent": "#1FF0D0", "alpha": 98, "anchor": "center",
        "swatch": ["#060A0F", "#EAFFFB", "#1FF0D0"],
    },
    "editorial": {
        "name": "纸刊", "en": "EDITORIAL", "tag": "铅字印刷 · 杂志封面感",
        "mode": "light", "accent": "#C2452D", "alpha": 98, "anchor": "center",
        "swatch": ["#F2EDE3", "#1F1B16", "#C2452D"],
    },
    "cream": {
        "name": "奶油", "en": "CREAM", "tag": "暖奶油底 · 软萌手账",
        "mode": "light", "accent": "#F0805A", "alpha": 98, "anchor": "center",
        "swatch": ["#FFEBD8", "#4B3528", "#F0805A"],
    },
    "dawn": {
        "name": "晨曦", "en": "DAWN", "tag": "珊瑚到金的渐变光晕",
        "mode": "dark", "accent": "#FFA36C", "alpha": 96, "anchor": "center",
        "swatch": ["#1A0F12", "#FFB07A", "#FF7A7A"],
    },
    "terminal": {
        "name": "终端", "en": "TERMINAL", "tag": "磷光绿 · 极客命令行",
        "mode": "dark", "accent": "#6CFF9A", "alpha": 98, "anchor": "center",
        "swatch": ["#050806", "#6CFF9A", "#2FBF68"],
    },
    "gold": {
        "name": "鎏金", "en": "AURUM", "tag": "黑金衬线 · 典藏仪式感",
        "mode": "dark", "accent": "#D9B45B", "alpha": 97, "anchor": "center",
        "swatch": ["#0D0C0A", "#F0D488", "#D9B45B"],
    },
    "frosted": {
        "name": "霜玻", "en": "FROSTED", "tag": "透亮玻璃 · 磨砂高光",
        "mode": "light", "accent": "#4C8DFF", "alpha": 92, "anchor": "center",
        "swatch": ["#DCE9F5", "#17324D", "#4C8DFF"],
    },
    "aurora": {
        "name": "极光", "en": "AURORA", "tag": "流光极光 · 深空渐变",
        "mode": "dark", "accent": "#64F5C8", "alpha": 96, "anchor": "center",
        "swatch": ["#07182A", "#E8FFFA", "#64F5C8"],
    },
    "cyber": {
        "name": "赛博", "en": "CYBER", "tag": "霓虹网格 · 粉青撞色",
        "mode": "dark", "accent": "#FF4FD8", "alpha": 97, "anchor": "center",
        "swatch": ["#0B0618", "#F2E9FF", "#FF4FD8"],
    },
    "ink": {
        "name": "水墨", "en": "INK", "tag": "宣纸留白 · 淡墨笔触",
        "mode": "light", "accent": "#2F4F4F", "alpha": 96, "anchor": "center",
        "swatch": ["#F3F1EA", "#1C2523", "#2F4F4F"],
    },
    "monitor": {
        "name": "仪表", "en": "MONITOR", "tag": "极简仪表 · 系统负载",
        "mode": "dark", "accent": "#66D9EF", "alpha": 95, "anchor": "center",
        "swatch": ["#0B1117", "#E6F6FA", "#66D9EF"],
    },
    "flip": {
        "name": "翻页", "en": "FLIP", "tag": "经典翻页牌 · 铰链中缝",
        "mode": "dark", "accent": "#E8C27A", "alpha": 96, "fg_alpha": 100, "bg_alpha": 92, "anchor": "center",
        "swatch": ["#191A1D", "#F4F2EC", "#E8C27A"],
    },
    "dot": {
        "name": "点阵", "en": "DOT MATRIX", "tag": "Nothing 风 · 点阵数字与一抹红",
        "mode": "dark", "accent": "#FF3B30", "alpha": 97, "fg_alpha": 100, "bg_alpha": 94, "anchor": "center",
        "swatch": ["#0A0A0A", "#F2F2F2", "#FF3B30"],
    },
    "lcd": {
        "name": "掌机", "en": "LCD", "tag": "复古掌机 · 橄榄绿点阵屏",
        "mode": "light", "accent": "#306230", "alpha": 98, "fg_alpha": 100, "bg_alpha": 96, "anchor": "center",
        "swatch": ["#9BBC0F", "#0F380F", "#306230"],
    },
    "standby": {
        "name": "夜航", "en": "STANDBY", "tag": "夜景地球 · 大字待机屏",
        "mode": "dark", "accent": "#FFB340", "alpha": 96, "fg_alpha": 100, "bg_alpha": 92, "anchor": "center",
        "swatch": ["#061428", "#FFFFFF", "#FFB340"],
    },
    "classic": {
        "name": "经典圆盘", "en": "CLASSIC", "tag": "机械指针 · 精工刻度表盘",
        "mode": "dark", "accent": "#C9A45C", "alpha": 96, "anchor": "center",
        "swatch": ["#111318", "#E8EAF0", "#C9A45C"],
    },
    "ring": {
        "name": "极简圆环", "en": "RING", "tag": "细圆环 · 极简数字表盘",
        "mode": "dark", "accent": "#6FA8FF", "alpha": 92, "anchor": "center",
        "swatch": ["#0B0C0E", "#F2F2F2", "#6FA8FF"],
    },
    "retro": {
        "name": "复古圆盘", "en": "RETRO", "tag": "罗马刻度 · 复古米色表盘",
        "mode": "light", "accent": "#8A4B2D", "alpha": 97, "anchor": "center",
        "swatch": ["#F3E9D2", "#2B2118", "#8A4B2D"],
    },
}

# 时钟数字字体：精挑的 8 种（跟随主题 + 7 种适合数字显示的字体风格）
FONT_CHOICES = [
    ("auto", "跟随主题"),
    ("light", "纤细"),
    ("sans", "现代"),
    ("bold", "粗体"),
    ("mono", "等宽"),
    ("serif", "衬线"),
    ("din", "工业"),
    ("round", "圆体"),
]
FONT_KEYS = tuple(k for k, _ in FONT_CHOICES)

DATE_FORMATS = [
    ("cn", "中文", "2026年12月15日 星期二"),
    ("dot", "点分", "2026.12.15 · 星期二"),
    ("slash", "斜杠", "2026/12/15 · 星期二"),
    ("en", "英文", "TUE · 15 DEC 2026"),
    ("custom", "自定义", "2026-12-15 星期二"),
]

# 日期字体：全部内置中文回退，避免拉丁字体把中文渲染成方框
DATE_FONT_CHOICES = [
    ("auto", "跟随主题"),
    ("sans", "现代"),
    ("song", "宋体"),
    ("kai", "楷体"),
    ("serif", "衬线"),
    ("mono", "等宽"),
]
DATE_FONT_KEYS = tuple(k for k, _ in DATE_FONT_CHOICES)

# 日期在时钟里的水平位置
DATE_ALIGN_CHOICES = [
    ("auto", "自动"),
    ("left", "居左"),
    ("center", "居中"),
    ("right", "居右"),
]
DATE_ALIGN_KEYS = tuple(k for k, _ in DATE_ALIGN_CHOICES)

DATE_SIZE_MIN = 70
DATE_SIZE_MAX = 160
DATE_SIZE_DEFAULT = 100

# 面板配色。每套主题都有与之气质匹配的暗色或亮色 UI。
UI_PALETTES = {
    "obsidian": {
        "bg": "#17181C", "surface": "#202228", "surface2": "#282B33",
        "text": "#F0F1F4", "muted": "#9A9FAD", "faint": "#6E7484",
        "line": "#2E323C", "accent": "#9AA8FF", "accent2": "#C6CEFF",
        "on_accent": "#0D0F1A", "danger": "#FF7A85", "ok": "#72E0A6",
        "field": "#1D1F25", "hover": "#272A32",
    },
    "minimal": {
        "bg": "#141416", "surface": "#1D1D20", "surface2": "#26262A",
        "text": "#F5F4F0", "muted": "#A3A19B", "faint": "#73716C",
        "line": "#2C2C30", "accent": "#E8C27A", "accent2": "#F4DBA8",
        "on_accent": "#1B160D", "danger": "#FF8B8B", "ok": "#8FD9A8",
        "field": "#1A1A1D", "hover": "#252529",
    },
    "glass": {
        "bg": "#111522", "surface": "#1A2033", "surface2": "#232B44",
        "text": "#F2F5FF", "muted": "#98A4C4", "faint": "#66718E",
        "line": "#2A3350", "accent": "#7C9CFF", "accent2": "#A9BFFF",
        "on_accent": "#0A1024", "danger": "#FF8296", "ok": "#79E2C0",
        "field": "#161C2D", "hover": "#222A42",
    },
    "neon": {
        "bg": "#070B10", "surface": "#0D141C", "surface2": "#14202A",
        "text": "#E9FFFB", "muted": "#7BA8A6", "faint": "#4C6C6D",
        "line": "#16323A", "accent": "#1FF0D0", "accent2": "#FF4FD8",
        "on_accent": "#02110F", "danger": "#FF5C8A", "ok": "#7DFFB2",
        "field": "#0B1219", "hover": "#12212B",
    },
    "editorial": {
        "bg": "#F2EDE3", "surface": "#E9E2D5", "surface2": "#DFD6C5",
        "text": "#211D17", "muted": "#766D5F", "faint": "#A29785",
        "line": "#D5CCBB", "accent": "#C2452D", "accent2": "#9E3522",
        "on_accent": "#FFF9F1", "danger": "#B3362A", "ok": "#3F7A4E",
        "field": "#FBF8F2", "hover": "#E6DECD",
    },
    "cream": {
        "bg": "#FFF4E8", "surface": "#FBE7D4", "surface2": "#F5D9C1",
        "text": "#4B3528", "muted": "#93735F", "faint": "#B99E8B",
        "line": "#EDD3BC", "accent": "#F0805A", "accent2": "#D96A46",
        "on_accent": "#FFF9F4", "danger": "#D9534F", "ok": "#4F9B72",
        "field": "#FFFBF6", "hover": "#F7E2CE",
    },
    "dawn": {
        "bg": "#1A1215", "surface": "#261A1D", "surface2": "#332327",
        "text": "#FFEFE4", "muted": "#BE9C90", "faint": "#856A63",
        "line": "#3D2B2D", "accent": "#FFA36C", "accent2": "#FF7A8A",
        "on_accent": "#2A130D", "danger": "#FF7C7C", "ok": "#F2C57C",
        "field": "#211619", "hover": "#302125",
    },
    "terminal": {
        "bg": "#050A07", "surface": "#0A140D", "surface2": "#102016",
        "text": "#CFFFE0", "muted": "#6EA584", "faint": "#406B51",
        "line": "#163323", "accent": "#6CFF9A", "accent2": "#B4FFCB",
        "on_accent": "#03140A", "danger": "#FF7B7B", "ok": "#6CFF9A",
        "field": "#070F0A", "hover": "#0E1D13",
    },
    "gold": {
        "bg": "#12100C", "surface": "#1C1812", "surface2": "#272117",
        "text": "#F7EFD9", "muted": "#AD9C78", "faint": "#7A6C52",
        "line": "#352D1F", "accent": "#D9B45B", "accent2": "#F0D488",
        "on_accent": "#1A1407", "danger": "#FF8B7E", "ok": "#C8D68A",
        "field": "#18150F", "hover": "#252016",
    },
    "frosted": {
        "bg": "#E7F0F8", "surface": "#F5F9FD", "surface2": "#DCE9F5",
        "text": "#17324D", "muted": "#5B7793", "faint": "#8FA7BD",
        "line": "#C6D9EA", "accent": "#4C8DFF", "accent2": "#7FB2FF",
        "on_accent": "#FFFFFF", "danger": "#E4616B", "ok": "#2E9E7B",
        "field": "#FFFFFF", "hover": "#E5EFF9",
    },
    "aurora": {
        "bg": "#07182A", "surface": "#0E2538", "surface2": "#153549",
        "text": "#E8FFFA", "muted": "#78AFAE", "faint": "#477A80",
        "line": "#1D4456", "accent": "#64F5C8", "accent2": "#8A8BFF",
        "on_accent": "#06231E", "danger": "#FF7899", "ok": "#7DF0BE",
        "field": "#0A1E30", "hover": "#123047",
    },
    "cyber": {
        "bg": "#0B0618", "surface": "#150C28", "surface2": "#1F1236",
        "text": "#F2E9FF", "muted": "#A68CC5", "faint": "#705B91",
        "line": "#32204D", "accent": "#FF4FD8", "accent2": "#4FF8FF",
        "on_accent": "#18061A", "danger": "#FF5C7A", "ok": "#5BF0C8",
        "field": "#120A22", "hover": "#1D1132",
    },
    "ink": {
        "bg": "#F3F1EA", "surface": "#ECE8DE", "surface2": "#E1DCCF",
        "text": "#1C2523", "muted": "#6B716C", "faint": "#9DA39C",
        "line": "#D6D2C5", "accent": "#2F4F4F", "accent2": "#5A7A72",
        "on_accent": "#F7F6F1", "danger": "#B44B45", "ok": "#4F7A5B",
        "field": "#FAF9F5", "hover": "#E8E4D9",
    },
    "monitor": {
        "bg": "#0B1117", "surface": "#111C25", "surface2": "#172733",
        "text": "#E6F6FA", "muted": "#7EA0AE", "faint": "#4E6C79",
        "line": "#1F3A48", "accent": "#66D9EF", "accent2": "#A7F3D0",
        "on_accent": "#06202B", "danger": "#FF7C8A", "ok": "#7EE0B8",
        "field": "#0E1821", "hover": "#162734",
    },
    "flip": {
        "bg": "#121316", "surface": "#1B1C20", "surface2": "#24262B",
        "text": "#F4F2EC", "muted": "#A6A39B", "faint": "#77756F",
        "line": "#303238", "accent": "#E8C27A", "accent2": "#F6DCA8",
        "on_accent": "#1B160D", "danger": "#FF8B8B", "ok": "#8FD9A8",
        "field": "#17181C", "hover": "#24262B",
    },
    "dot": {
        "bg": "#0B0B0C", "surface": "#141415", "surface2": "#1D1D1F",
        "text": "#F2F2F2", "muted": "#9A9A9E", "faint": "#66666B",
        "line": "#2A2A2D", "accent": "#FF3B30", "accent2": "#FF6B62",
        "on_accent": "#FFFFFF", "danger": "#FF453A", "ok": "#32D74B",
        "field": "#111112", "hover": "#1F1F22",
    },
    "lcd": {
        "bg": "#1B2416", "surface": "#26331F", "surface2": "#334428",
        "text": "#E7F2C4", "muted": "#A7B98A", "faint": "#74855D",
        "line": "#3C4F2E", "accent": "#9BBC0F", "accent2": "#C6DC6A",
        "on_accent": "#16200F", "danger": "#E88B7A", "ok": "#B8D86A",
        "field": "#202B19", "hover": "#2E3D24",
    },
    "standby": {
        "bg": "#0A101C", "surface": "#111B2C", "surface2": "#18263D",
        "text": "#F4F7FC", "muted": "#93A4BE", "faint": "#5F7190",
        "line": "#22344F", "accent": "#FFB340", "accent2": "#FFD08A",
        "on_accent": "#1E1405", "danger": "#FF7E88", "ok": "#7CE0B0",
        "field": "#0D1626", "hover": "#17253C",
    },
    "classic": {
        "bg": "#121216", "surface": "#1A1A20", "surface2": "#232329",
        "text": "#F2EEE6", "muted": "#A79E8D", "faint": "#766E5E",
        "line": "#33302A", "accent": "#C9A45C", "accent2": "#E6C98C",
        "on_accent": "#1A1407", "danger": "#FF8B7E", "ok": "#C8D68A",
        "field": "#17171C", "hover": "#232329",
    },
    "ring": {
        "bg": "#0B0D10", "surface": "#14161A", "surface2": "#1D2026",
        "text": "#F0F3F8", "muted": "#9AA3B0", "faint": "#68717E",
        "line": "#2A2F38", "accent": "#6FA8FF", "accent2": "#A3C7FF",
        "on_accent": "#0A1220", "danger": "#FF7E88", "ok": "#79E0B8",
        "field": "#101318", "hover": "#1E2229",
    },
    "retro": {
        "bg": "#F3E9D2", "surface": "#EADEC2", "surface2": "#E0D2B2",
        "text": "#2B2118", "muted": "#8A7A66", "faint": "#B4A48C",
        "line": "#D6C7A6", "accent": "#8A4B2D", "accent2": "#B5714A",
        "on_accent": "#FFF8EE", "danger": "#B3362A", "ok": "#4F7A5B",
        "field": "#FBF6EA", "hover": "#E7DBBF",
    },
}


def _hex_rgb(color) -> tuple[int, int, int] | None:
    try:
        c = str(color).strip().lstrip("#")
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        if len(c) != 6:
            return None
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except Exception:
        return None


def _mix_hex(c1, c2, t: float) -> str:
    a, b = _hex_rgb(c1), _hex_rgb(c2)
    if a is None:
        return c1
    if b is None:
        b = (255, 255, 255)
    t = max(0.0, min(1.0, t))
    return "#%02X%02X%02X" % tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def palette_for(theme_id: str, accent: str | None = None) -> dict:
    """返回面板 UI 配色；accent 非空时把该主题的强调色全局替换为自定义强调色。

    同时派生 accent2（渐变次色）与 on_accent（强调色上的文字色），保证设置、待办、
    日历、定时等所有面板与托盘菜单的强调色都和时钟皮肤保持一致。
    """
    base = UI_PALETTES.get(theme_id, UI_PALETTES["obsidian"])
    rgb = _hex_rgb(accent) if accent else None
    if rgb is None:
        return base
    norm = "#%02X%02X%02X" % rgb
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    pal = dict(base)
    pal["accent"] = norm
    pal["accent2"] = _mix_hex(norm, "#FFFFFF", 0.30) if luma < 170 else _mix_hex(norm, "#000000", 0.22)
    pal["on_accent"] = "#101014" if luma > 150 else "#FFFFFF"
    return pal


def theme_meta(theme_id: str) -> dict:
    return THEME_META.get(theme_id, THEME_META["obsidian"])
