# -*- coding: utf-8 -*-
"""定时与闹钟数据层：倒计时 / 闹钟 / 循环提醒。

纯标准库实现，不依赖 tkinter。所有时间均使用本机时区的 naive datetime，
持久化到 data/timers.json（原子写）。
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, time as dtime
from pathlib import Path
from typing import Any, Optional

from core import TIMERS_PATH, atomic_write_json

log = logging.getLogger("deskclock.timers")

REPEATS = {
    "once": "仅一次",
    "daily": "每天",
    "weekdays": "工作日",
    "weekly": "每周",
    "interval": "循环间隔",
}
WEEK_CN = ["一", "二", "三", "四", "五", "六", "日"]


_FW_TRANS = str.maketrans("０１２３４５６７８９．：", "0123456789.:")


def normalize_hhmm(text: Any) -> Optional[str]:
    """把常见时间写法规范成 ``HH:MM``：``07:30`` / ``7:30`` / ``7：30`` / ``730`` / ``0730``。

    无法识别时返回 None。
    """
    s = str(text or "").translate(_FW_TRANS).strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2})\s*:\s*(\d{1,2})", s)
    if m is None and re.fullmatch(r"\d{3,4}", s):
        s2 = s.zfill(4)
        m = re.fullmatch(r"(\d{2})(\d{2})", s2)
    if m is None:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mi <= 59:
        return f"{h:02d}:{mi:02d}"
    return None


def parse_hhmm(text: str) -> Optional[dtime]:
    norm = normalize_hhmm(text)
    if norm is None:
        return None
    h, m = norm.split(":")
    return dtime(int(h), int(m))


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_iso(text: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None


def format_left(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h >= 24:
        return f"{h // 24}天 {h % 24:02d}:{m:02d}"
    if h:
        return f"{h:02d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


def _next_by_repeat(now: datetime, tm: dtime, repeat: str, days: list[int]) -> datetime:
    """求出严格晚于 now 的下一次触发时间。"""
    if repeat == "interval":
        return now + timedelta(minutes=1)
    for offset in range(0, 15):
        day = (now.date() + timedelta(days=offset))
        if repeat == "weekdays" and day.weekday() >= 5:
            continue
        if repeat == "weekly" and days and day.weekday() not in days:
            continue
        target = datetime.combine(day, tm)
        if target > now + timedelta(seconds=2):
            return target
    return now + timedelta(days=1)


class TimerStore:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else TIMERS_PATH
        self.items: list[dict[str, Any]] = []
        self.load()

    # ---------------------------------------------------------------- 存储
    def load(self) -> None:
        try:
            raw = __import__("json").loads(self.path.read_text(encoding="utf-8"))
            items = raw.get("items", []) if isinstance(raw, dict) else []
            self.items = [i for i in items if isinstance(i, dict) and i.get("id")]
        except FileNotFoundError:
            self.items = []
        except Exception:
            log.warning("读取定时器失败", exc_info=True)
            self.items = []
        # 兼容旧数据与进程被强退的场景：到点后还没点“完成/关闭”的一次性任务，
        # 重启后记为“未完成”，不会在下一秒又弹一遍提醒；重复任务继续按新周期运行。
        for item in self.items:
            item.setdefault("done_count", 0)
            item.setdefault("completed_at", None)
            item.setdefault("closed_at", None)
            item.setdefault("desk_show", True)
            if item.get("state") == "ringing":
                item["state"] = "running" if item.get("repeat", "once") != "once" else "unfinished"
                # 上次进程被强退时停在“提醒中”：记下关闭时间，面板里能看到“关闭于”
                item["closed_at"] = item.get("closed_at") or _iso(datetime.now())

    def save(self) -> None:
        try:
            atomic_write_json(self.path, {"version": 1, "items": self.items})
        except Exception:
            log.warning("保存定时器失败", exc_info=True)

    # ---------------------------------------------------------------- 增删改
    def _base(self, kind: str, label: str, repeat: str = "once", sound: bool = True) -> dict[str, Any]:
        return {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "label": (label or "提醒").strip()[:40],
            "repeat": repeat if repeat in REPEATS else "once",
            "days": [],
            "time": None,
            "seconds": 0,
            "target": None,
            "remaining": 0,
            "state": "running",
            "sound": bool(sound),
            "created": _iso(datetime.now()),
            "last_fired": None,
            # 统计区使用：完成次数 / 最近完成时间 / 最近关闭（未完成）时间
            "done_count": 0,
            "completed_at": None,
            "closed_at": None,
            # 桌面时钟上双击倒计时胶囊进入“倒计时替换显示”的独立开关（仅倒计时有效）
            "desk_show": True,
        }

    def add_countdown(self, seconds: int, label: str = "倒计时", sound: bool = True) -> dict[str, Any]:
        item = self._base("countdown", label, "once", sound)
        item["seconds"] = max(1, int(seconds))
        item["target"] = _iso(datetime.now() + timedelta(seconds=item["seconds"]))
        self.items.append(item)
        self.save()
        return item

    def add_alarm(self, hhmm: str, label: str = "闹钟", repeat: str = "once",
                  days: Optional[list[int]] = None, sound: bool = True) -> Optional[dict[str, Any]]:
        norm = normalize_hhmm(hhmm)
        if norm is None:
            return None
        item = self._base("alarm", label, repeat, sound)
        item["time"] = norm
        item["days"] = sorted(set(int(d) for d in (days or []) if 0 <= int(d) <= 6))
        if repeat == "interval":
            item["seconds"] = 15 * 60
            item["target"] = _iso(datetime.now() + timedelta(minutes=15))
        else:
            tm = parse_hhmm(norm)
            item["target"] = _iso(_next_by_repeat(datetime.now(), tm, repeat, item["days"]))
        self.items.append(item)
        self.save()
        return item

    def add_interval(self, minutes: int, label: str = "循环提醒", sound: bool = True) -> dict[str, Any]:
        item = self._base("interval", label, "interval", sound)
        item["seconds"] = max(1, int(minutes)) * 60
        item["target"] = _iso(datetime.now() + timedelta(seconds=item["seconds"]))
        self.items.append(item)
        self.save()
        return item

    def add_alarm_at(self, target: datetime, label: str = "闹钟", repeat: str = "once",
                     days: Optional[list[int]] = None, sound: bool = True,
                     task_id: Optional[str] = None) -> dict[str, Any]:
        """在指定的具体日期时间创建闹钟（用于待办到期提醒等一次性的绝对时间）。"""
        item = self._base("alarm", label, repeat, sound)
        item["time"] = target.strftime("%H:%M")
        item["days"] = sorted(set(int(d) for d in (days or []) if 0 <= int(d) <= 6))
        item["target"] = _iso(target)
        item["task_id"] = str(task_id) if task_id else None
        self.items.append(item)
        self.save()
        return item

    def update_alarm_at(self, tid: str, target: datetime, label: Optional[str] = None) -> Optional[dict[str, Any]]:
        """把已有闹钟改到新的日期时间（保持“仅一次”，重新开始计时）。"""
        item = self.get(tid)
        if not item:
            return None
        item["time"] = target.strftime("%H:%M")
        item["target"] = _iso(target)
        item["repeat"] = "once"
        item["days"] = []
        item["state"] = "running"
        item["remaining"] = 0
        item["last_fired"] = None
        if label is not None:
            item["label"] = (label or "闹钟").strip()[:40]
        self.save()
        return item

    def delete_by_task(self, task_id: str) -> int:
        """删除所有关联到某条待办的闹钟，返回删除数量。"""
        if not task_id:
            return 0
        keep = [i for i in self.items if i.get("task_id") != task_id]
        removed = len(self.items) - len(keep)
        if removed:
            self.items = keep
            self.save()
        return removed

    def get(self, tid: str) -> Optional[dict[str, Any]]:
        return next((i for i in self.items if i.get("id") == tid), None)

    def pause(self, tid: str) -> None:
        item = self.get(tid)
        if item and item["state"] == "running":
            target = _parse_iso(item.get("target"))
            item["remaining"] = max(0.0, (target - datetime.now()).total_seconds()) if target else 0
            item["state"] = "paused"
            self.save()

    def resume(self, tid: str) -> None:
        item = self.get(tid)
        if item and item["state"] == "paused":
            item["target"] = _iso(datetime.now() + timedelta(seconds=float(item.get("remaining") or 0)))
            item["state"] = "running"
            self.save()

    def finish(self, tid: str) -> None:
        """确认本次提醒：一次性任务归档，重复任务保留并等待已排好的下一周期。

        重复任务在 tick() 触发时就已经推进到下一次目标时间，这里不能再次推进，
        否则每天 / 工作日 / 每周闹钟会多推进一次并跳过下一周期。
        """
        item = self.get(tid)
        if not item or item.get("state") != "ringing":
            return
        now = datetime.now()
        item["done_count"] = int(item.get("done_count") or 0) + 1
        item["completed_at"] = _iso(now)
        item["closed_at"] = None
        item["remaining"] = 0
        if item.get("repeat", "once") != "once":
            target = _parse_iso(item.get("target"))
            if target is None or target <= now:
                self._advance(item, now)
            item["state"] = "running"
            log.info("重复提醒完成本次，下一周期保留 id=%s repeat=%s target=%s",
                     tid, item.get("repeat"), item.get("target"))
        else:
            item["state"] = "done"
            log.info("一次性提醒完成 id=%s kind=%s", tid, item.get("kind"))
        self.save()

    def dismiss(self, tid: str) -> None:
        """点击「关闭」/ Esc：只关掉这次提醒，不对任务做“完成”处理。

        一次性任务记为 unfinished（未完成），不再提醒，等待用户下次设置；
        循环 / 间隔任务直接暂停，等待用户点「继续」重新开始下一轮。
        """
        item = self.get(tid)
        if not item or item.get("state") != "ringing":
            return
        now = datetime.now()
        if item.get("repeat", "once") == "once":
            item["state"] = "unfinished"
            item["closed_at"] = _iso(now)
            item["remaining"] = 0
        else:
            target = _parse_iso(item.get("target"))
            item["state"] = "paused"
            item["remaining"] = max(0.0, (target - now).total_seconds()) if target else 0.0
        self.save()

    def snooze(self, tid: str, seconds: int = 300) -> None:
        """稍后提醒：从“待确认”恢复为进行中，按新目标时间等待。"""
        item = self.get(tid)
        if not item:
            return
        item["target"] = _iso(datetime.now() + timedelta(seconds=max(1, int(seconds))))
        item["state"] = "running"
        item["remaining"] = 0
        self.save()

    def edit(self, tid: str, value: str, repeat: Optional[str] = None,
             days: Optional[list[int]] = None, sound: Optional[bool] = None,
             label: Optional[str] = None, desk_show: Optional[bool] = None) -> Optional[dict[str, Any]]:
        """调整已有任务的设置；进行中 / 已暂停 / 待确认任务的状态保持不变。

        只有被“关闭”而记成 unfinished 的任务，在重新设置后才恢复为 running。
        """
        item = self.get(tid)
        if not item:
            return None
        old_state = item.get("state")
        keep_state = old_state in ("running", "paused", "ringing")
        now = datetime.now()
        kind = item.get("kind")
        if kind == "alarm":
            norm = normalize_hhmm(value)
            if norm is None:
                return None
            tm = parse_hhmm(norm)
            item["time"] = norm
            item["repeat"] = repeat if repeat in REPEATS else "once"
            item["days"] = sorted(set(int(d) for d in (days or []) if 0 <= int(d) <= 6))
            if item["repeat"] == "interval":
                item["seconds"] = 15 * 60
                item["target"] = _iso(now + timedelta(minutes=15))
            else:
                item["target"] = _iso(_next_by_repeat(now, tm, item["repeat"], item["days"]))
        else:
            try:
                text = str(value).strip().lower().replace("分钟", "").replace("min", "").strip()
                seconds = int(float(text[:-1]) if text.endswith("秒") else round(float(text) * 60))
                if seconds <= 0:
                    return None
            except (ValueError, TypeError):
                return None
            item["seconds"] = seconds
            item["repeat"] = "interval" if kind == "interval" else "once"
            item["target"] = _iso(now + timedelta(seconds=seconds))
        if sound is not None:
            item["sound"] = bool(sound)
        if desk_show is not None:
            item["desk_show"] = bool(desk_show)
        if label is not None and str(label).strip():
            item["label"] = str(label).strip()[:40]
        # 进行中 / 暂停：只换参数，不动状态。
        # 「待确认(ringing)」例外：改了时间等于重新设定，必须回到进行中，
        # 否则它会永远卡在“提醒中”，既不会再响也无法完成 / 关闭。
        if old_state == "ringing":
            item["state"] = "running"
        else:
            item["state"] = old_state if keep_state else "running"
        target = _parse_iso(item.get("target"))
        new_left = max(0.0, (target - now).total_seconds()) if target else 0.0
        item["remaining"] = new_left if old_state == "paused" else 0.0
        item["last_fired"] = None
        item["closed_at"] = None
        self.save()
        return item

    def reuse(self, tid: str) -> Optional[dict[str, Any]]:
        """从已完成记录再建一条同样设置的新任务（原记录保留在统计区）。"""
        old = self.get(tid)
        if not old:
            return None
        item = dict(old)
        item["id"] = uuid.uuid4().hex[:12]
        item["state"] = "running"
        item["created"] = _iso(datetime.now())
        item["last_fired"] = None
        item["closed_at"] = None
        item["completed_at"] = None
        item["done_count"] = 0
        now = datetime.now()
        if item.get("kind") == "alarm":
            tm = parse_hhmm(item.get("time") or "08:00") or dtime(8, 0)
            item["target"] = _iso(_next_by_repeat(now, tm, item.get("repeat", "once"), item.get("days") or []))
        else:
            item["target"] = _iso(now + timedelta(seconds=max(1, int(item.get("seconds") or 60))))
        self.items.insert(0, item)
        self.save()
        return item

    def delete(self, tid: str) -> Optional[dict[str, Any]]:
        for idx, item in enumerate(self.items):
            if item.get("id") == tid:
                removed = self.items.pop(idx)
                self.save()
                return removed
        return None

    def restore(self, item: dict[str, Any], index: Optional[int] = None) -> None:
        self.items.insert(index if index is not None else len(self.items), item)
        self.save()

    def toggle_sound(self, tid: str) -> None:
        item = self.get(tid)
        if item:
            item["sound"] = not bool(item.get("sound"))
            self.save()

    def clear_done(self) -> int:
        before = len(self.items)
        self.items = [i for i in self.items if i.get("state") != "done"]
        self.save()
        return before - len(self.items)

    def remaining(self, item: dict[str, Any], now: Optional[datetime] = None) -> float:
        if item.get("state") in ("done", "unfinished", "ringing"):
            return 0.0
        if item.get("state") == "paused":
            return float(item.get("remaining") or 0)
        target = _parse_iso(item.get("target"))
        return max(0.0, (target - (now or datetime.now())).total_seconds()) if target else 0.0

    def active(self) -> list[dict[str, Any]]:
        """进行中 / 已暂停 / 待确认（提醒窗已弹出还没点按钮）都算活跃项。"""
        now = datetime.now()
        items = [i for i in self.items if i.get("state") in ("running", "paused", "ringing")]
        return sorted(items, key=lambda i: (i.get("state") != "running", self.remaining(i, now)))

    def done_items(self) -> list[dict[str, Any]]:
        """已完成统计区：只列真正归档（state == done）的一次性 / 已结束任务。

        重复任务（每天 / 工作日 / 每周 / 循环间隔）完成后保留为 running 继续下一周期，
        它们已显示在「进行中」列表里；绝不能再混进已完成统计区，否则在统计区点
        「删除」会把仍在运行的闹钟删掉，点「再来一次」也会多建一条重复任务。
        """
        items = [i for i in self.items if i.get("state") == "done"]
        return sorted(items, key=lambda i: str(i.get("completed_at") or ""), reverse=True)

    def unfinished_items(self) -> list[dict[str, Any]]:
        """已到点但被“关闭”的一次性任务：只等下次设置，不再提醒。"""
        items = [i for i in self.items if i.get("state") == "unfinished"]
        return sorted(items, key=lambda i: str(i.get("closed_at") or ""), reverse=True)

    def next_summary(self, now: Optional[datetime] = None) -> Optional[tuple[dict[str, Any], float]]:
        now = now or datetime.now()
        best: Optional[tuple[dict[str, Any], float]] = None
        for item in self.items:
            if item.get("state") != "running":
                continue
            left = self.remaining(item, now)
            if best is None or left < best[1]:
                best = (item, left)
        return best

    def _advance(self, item: dict[str, Any], now: datetime) -> None:
        repeat = item.get("repeat", "once")
        if repeat == "once":
            item["state"] = "done"
            return
        if repeat == "interval":
            step = max(60, int(item.get("seconds") or 900))
            nxt = _parse_iso(item.get("target")) or now
            while nxt <= now:
                nxt += timedelta(seconds=step)
            item["target"] = _iso(nxt)
            return
        tm = parse_hhmm(item.get("time") or "08:00") or dtime(8, 0)
        item["target"] = _iso(_next_by_repeat(now + timedelta(seconds=1), tm, repeat, item.get("days") or []))

    def tick(self, now: Optional[datetime] = None) -> list[dict[str, Any]]:
        """检查到期项；返回本次触发的事件列表（每项含 item 副本）。

        一次性任务到点后进入 ringing（待确认），由提醒窗的“完成 / 关闭 / 稍后”
        决定最终状态；重复任务仍自动排到下一周期。
        """
        now = now or datetime.now()
        fired: list[dict[str, Any]] = []
        changed = False
        for item in self.items:
            if item.get("state") != "running":
                continue
            target = _parse_iso(item.get("target"))
            if not target or target > now:
                continue
            item["last_fired"] = _iso(now)
            if item.get("repeat", "once") != "once":
                self._advance(item, now)
            # 所有到点任务都先进入“待确认”，由提醒窗的按钮决定最终状态：
            # 完成=done，关闭=一次性 unfinished / 循环 paused，稍后=重新 running
            item["state"] = "ringing"
            changed = True
            fired.append(dict(item))
        if changed:
            self.save()
        return fired
