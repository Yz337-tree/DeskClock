# -*- coding: utf-8 -*-
"""日历用节日与法定节假日数据。

法定放假 / 调休安排内置 2025-2027 年国务院办公厅通知整理的数据；
启动后与跨年时会自动从社区维护的 holiday-cn 镜像拉取最新安排，缓存到
``data/holidays.json``（按年覆盖内置表，文件变化后自动热加载）。
尚未公布的年份只显示节日，并在日历详情标注「放假安排待公布」，不会出现错误的休 / 班角标。
农历除夕、春节等由随包的 lunardate 推算。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from dc_paths import APP_DIR, RES_DIR

_VENDOR = RES_DIR / "vendor"
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

_DATA_DIR = Path(os.environ.get("DESKCLOCK_DATA_DIR") or (APP_DIR / "data"))
HOLIDAY_CACHE_PATH = _DATA_DIR / "holidays.json"

_HOLIDAY_FULL = {
    "元旦": "元旦", "春节": "春节", "清明": "清明节", "劳动节": "劳动节",
    "端午": "端午节", "中秋": "中秋节", "国庆": "国庆节",
}

# 公历节日：major 为法定 / 传统大节，先于 minor 判断
_SOLAR_MAJOR = {
    (1, 1): "元旦", (5, 1): "劳动节", (10, 1): "国庆节",
}
_SOLAR_MINOR = {
    (2, 14): "情人节", (3, 8): "妇女节", (3, 12): "植树节", (4, 1): "愚人节",
    (5, 4): "青年节", (6, 1): "儿童节", (7, 1): "建党节", (8, 1): "建军节",
    (9, 10): "教师节", (12, 24): "平安夜", (12, 25): "圣诞节",
}
# 农历节日（闰月不重复过节）
_LUNAR_FEST = {
    (1, 15): "元宵", (5, 5): "端午", (7, 7): "七夕",
    (8, 15): "中秋", (9, 9): "重阳", (12, 8): "腊八",
}

_QINGMING_OVERRIDE = {2024: 4, 2025: 4, 2026: 5, 2027: 5, 2028: 4}


def _qingming_day(year: int) -> int:
    if year in _QINGMING_OVERRIDE:
        return _QINGMING_OVERRIDE[year]
    yy = year % 100
    day = int(yy * 0.2422 + 4.81 - int(yy / 4))
    return day if 1 <= day <= 30 else 5


def _lunar(d: date):
    try:
        from lunardate import LunarDate
        return LunarDate.from_solar_date(d.year, d.month, d.day)
    except Exception:
        return None


@lru_cache(maxsize=1024)
def festival_of(d: date) -> str:
    """返回公历 / 农历节日名（短名，适合日历格），没有返回空串。"""
    # 农历除夕：次日为农历正月初一
    try:
        nxt = d + timedelta(days=1)
        ln = _lunar(nxt)
        if ln is not None and not ln.isLeapMonth and ln.month == 1 and ln.day == 1:
            return "除夕"
    except Exception:
        pass
    if d.month == 4 and d.day == _qingming_day(d.year):
        return "清明"
    ld = _lunar(d)
    if ld is not None and not ld.isLeapMonth:
        if ld.month == 1 and ld.day == 1:
            return "春节"
        name = _LUNAR_FEST.get((ld.month, ld.day))
        if name:
            return name
    name = _SOLAR_MAJOR.get((d.month, d.day)) or _SOLAR_MINOR.get((d.month, d.day))
    return name or ""


# ---------------------------------------------------------------------------
# 法定节假日：off=放假，work=调休上班；value 为所属节日（用于说明文案）
# ---------------------------------------------------------------------------
_BUILTIN: dict[date, tuple[str, str]] = {}
_STATE: dict[date, tuple[str, str]] = {}
_BUILTIN_YEARS: set[int] = set()
_OVERRIDE_YEARS: set[int] = set()
_CACHE_META: dict[str, Any] = {}
_FILE_SIG: Optional[tuple[int, int]] = None
_LAST_STAT = 0.0
_STAT_INTERVAL = 1.0


def _off(year: int, month: int, d1: int, d2: int, name: str) -> None:
    for day in range(d1, d2 + 1):
        _BUILTIN[date(year, month, day)] = ("off", name)
        _BUILTIN_YEARS.add(year)


def _work(year: int, month: int, days: tuple[int, ...], name: str) -> None:
    for day in days:
        _BUILTIN[date(year, month, day)] = ("work", name)
        _BUILTIN_YEARS.add(year)


def _build_schedule() -> None:
    # 2025 年（国办发明电〔2024〕12 号）
    _off(2025, 1, 1, 1, "元旦")
    _off(2025, 1, 28, 31, "春节")
    _off(2025, 2, 1, 4, "春节")
    _work(2025, 1, (26,), "春节")
    _work(2025, 2, (8,), "春节")
    _off(2025, 4, 4, 6, "清明")
    _off(2025, 5, 1, 5, "劳动节")
    _work(2025, 4, (27,), "劳动节")
    _off(2025, 5, 31, 31, "端午")
    _off(2025, 6, 1, 2, "端午")
    _off(2025, 10, 1, 8, "国庆")
    _work(2025, 9, (28,), "国庆")
    _work(2025, 10, (11,), "国庆")

    # 2026 年（国办发明电〔2025〕7 号）
    _off(2026, 1, 1, 3, "元旦")
    _work(2026, 1, (4,), "元旦")
    _off(2026, 2, 15, 23, "春节")
    _work(2026, 2, (14, 28), "春节")
    _off(2026, 4, 4, 6, "清明")
    _off(2026, 5, 1, 5, "劳动节")
    _work(2026, 5, (9,), "劳动节")
    _off(2026, 6, 19, 21, "端午")
    _off(2026, 9, 25, 27, "中秋")
    _off(2026, 10, 1, 7, "国庆")
    _work(2026, 9, (20,), "国庆")
    _work(2026, 10, (10,), "国庆")

    # 2027 年（国务院办公厅 2026-11-05 发布）
    _off(2027, 1, 1, 3, "元旦")
    _off(2027, 2, 5, 13, "春节")
    _work(2027, 1, (31,), "春节")
    _work(2027, 2, (14,), "春节")
    _off(2027, 4, 3, 5, "清明")
    _off(2027, 5, 1, 5, "劳动节")
    _work(2027, 5, (8,), "劳动节")
    _off(2027, 6, 9, 9, "端午")
    _off(2027, 9, 15, 15, "中秋")
    _off(2027, 10, 1, 7, "国庆")
    _work(2027, 9, (26,), "国庆")
    _work(2027, 10, (9,), "国庆")


_build_schedule()
_STATE = dict(_BUILTIN)

# 在线数据里的节日全称 -> 内部短名（与内置表保持一致）
_FEED_NAME_SHORT = {
    "元旦": "元旦", "春节": "春节",
    "清明节": "清明", "清明": "清明",
    "劳动节": "劳动节", "劳动": "劳动节",
    "端午节": "端午", "端午": "端午",
    "中秋节": "中秋", "中秋": "中秋",
    "国庆节": "国庆", "国庆": "国庆",
}


def _norm_feed_name(raw: Any) -> str:
    """把 holiday-cn 的 name（如「国庆节、中秋节」）规范成内部短名（如「国庆」）。"""
    text = str(raw or "").strip()
    if not text:
        return "节假日"
    first = re.split(r"[、,，/及和]", text)[0].strip() or text
    return _FEED_NAME_SHORT.get(first, first)


def _rebuild_state() -> None:
    """按「内置表 < 本地在线缓存」重建合并表，整表替换保证读线程安全。"""
    global _STATE, _OVERRIDE_YEARS
    merged = dict(_BUILTIN)
    override_years: set[int] = set()
    for y_str, payload in _CACHE_YEARS.items():
        try:
            year = int(y_str)
        except (TypeError, ValueError):
            continue
        days = payload.get("days") if isinstance(payload, dict) else None
        if not isinstance(days, list):
            continue
        # 同一年份以内置表为基础整体覆盖：先去掉该年内置条目
        for d in [k for k in merged if k.year == year]:
            del merged[d]
        wrote = False
        for item in days:
            if not isinstance(item, dict):
                continue
            try:
                d = date.fromisoformat(str(item.get("date") or ""))
            except ValueError:
                continue
            if d.year != year:
                continue
            st = "off" if item.get("isOffDay") else "work"
            merged[d] = (st, _norm_feed_name(item.get("name")))
            wrote = True
        if wrote:
            override_years.add(year)
    _OVERRIDE_YEARS = override_years
    _STATE = merged


_CACHE_YEARS: dict[str, Any] = {}


def _read_cache_file() -> bool:
    """读取 data/holidays.json；文件变化时返回 True。"""
    global _CACHE_YEARS, _CACHE_META, _FILE_SIG
    try:
        st = HOLIDAY_CACHE_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        if _FILE_SIG is not None or _CACHE_YEARS:
            _FILE_SIG = None
            _CACHE_YEARS = {}
            _CACHE_META = {}
            _rebuild_state()
            return True
        return False
    if sig == _FILE_SIG:
        return False
    _FILE_SIG = sig
    try:
        with open(HOLIDAY_CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    years = data.get("years")
    _CACHE_YEARS = years if isinstance(years, dict) else {}
    _CACHE_META = {
        "source": str(data.get("source") or ""),
        "updated": str(data.get("updated") or ""),
        "checked_at": float(data.get("checked_at") or 0.0),
        "missing": data.get("missing") if isinstance(data.get("missing"), dict) else {},
    }
    _rebuild_state()
    return True


def reload_holidays(force: bool = False) -> bool:
    """重新读取本地缓存文件（外部更新数据后调用）；返回合并表是否发生变化。"""
    global _LAST_STAT
    if force:
        _FILE_SIG = None
    _LAST_STAT = time.monotonic()
    return _read_cache_file()


def _maybe_reload() -> None:
    global _LAST_STAT
    now = time.monotonic()
    if now - _LAST_STAT < _STAT_INTERVAL:
        return
    _LAST_STAT = now
    _read_cache_file()


_read_cache_file()


def holiday_state(d: date) -> tuple[str, str]:
    """返回 (状态, 节日名)：状态为 "off"（放假）、"work"（调休上班）或 ""。"""
    _maybe_reload()
    return _STATE.get(d, ("", ""))


def holiday_badge(d: date) -> str:
    """日历数字上的角标：休 / 班 / 空。"""
    st, _name = holiday_state(d)
    return "休" if st == "off" else ("班" if st == "work" else "")


def covered_years() -> list[int]:
    """当前已有放假安排的年份（内置 + 在线缓存）。"""
    _maybe_reload()
    return sorted(set(_BUILTIN_YEARS) | set(_OVERRIDE_YEARS))


def holiday_pending(d: date) -> bool:
    """该日期所在年份的放假安排是否尚未公布（内置表与在线缓存都没有）。"""
    _maybe_reload()
    y = d.year
    if y in _BUILTIN_YEARS or y in _OVERRIDE_YEARS:
        return False
    # 早于内置最早年份的历史日期不提示「待公布」
    if _BUILTIN_YEARS and y < min(_BUILTIN_YEARS):
        return False
    return True


def holiday_data_info() -> dict[str, Any]:
    """当前生效数据的概况（供设置页与更新模块显示状态）。"""
    _maybe_reload()
    return {
        "builtin_years": sorted(_BUILTIN_YEARS),
        "override_years": sorted(_OVERRIDE_YEARS),
        "covered_years": sorted(set(_BUILTIN_YEARS) | set(_OVERRIDE_YEARS)),
        "source": _CACHE_META.get("source", ""),
        "updated": _CACHE_META.get("updated", ""),
        "checked_at": float(_CACHE_META.get("checked_at") or 0.0),
        "missing": dict(_CACHE_META.get("missing") or {}),
    }


def day_info(d: date) -> dict[str, str]:
    """日历格与详情区共用：festival / status / holiday / badge / text / pending。"""
    fest = festival_of(d)
    st, name = holiday_state(d)
    badge = "休" if st == "off" else ("班" if st == "work" else "")
    full = _HOLIDAY_FULL.get(name, name)
    if st == "off":
        text = f"{full}假期 · 放假"
    elif st == "work":
        text = f"{full}调休 · 上班"
    else:
        text = ""
    pending = holiday_pending(d) if not st else False
    if pending:
        # 放假安排尚未公布：只给提示，不显示休 / 班角标
        text = "放假安排待公布"
    elif fest and fest not in text:
        text = f"{text} · {fest}" if text else fest
    return {"festival": fest, "status": st, "holiday": name, "badge": badge, "text": text,
            "pending": "1" if pending else ""}


def calendar_label(d: date) -> tuple[str, str, str]:
    """日历格第二行文字与语义：(label, tone, badge)，tone 为 off / work / fest / none。"""
    info = day_info(d)
    st = info["status"]
    if st == "off":
        return (info["festival"] or "放假"), "off", "休"
    if st == "work":
        return "调休", "work", "班"
    if info["festival"]:
        return info["festival"], "fest", ""
    return "", "none", ""
