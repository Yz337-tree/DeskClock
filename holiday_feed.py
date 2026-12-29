# -*- coding: utf-8 -*-
"""节假日 / 调休数据联网更新。

数据源为社区维护的 ``NateScarlet/holiday-cn`` 项目，通过 jsDelivr 镜像拉取
（raw.githubusercontent.com 在部分网络下不可达，作为最后备选）。
拉取结果按年写入 ``data/holidays.json``，由 ``holidays.py`` 叠加到内置表之上。

设计约束：
- 只在后台线程联网，不阻塞界面；失败静默回退到内置表 / 旧缓存；
- 已公布年份缓存 24 小时后才重新检查；未公布年份（404）同样 24 小时后再试；
- 结果通过队列交回主线程（``poll_events``），由主线程刷新日历与设置面板。
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Iterable, Optional

import holidays
from core import atomic_write_json

log = logging.getLogger("deskclock.holiday_feed")

PROJECT = "NateScarlet/holiday-cn"
PROJECT_URL = "https://github.com/NateScarlet/holiday-cn"
MIRRORS: tuple[str, ...] = (
    "https://cdn.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
    "https://fastly.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
    "https://gcore.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
    "https://testingcf.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
    "https://raw.githubusercontent.com/NateScarlet/holiday-cn/master/{year}.json",
)
STALE_SECONDS = 24 * 3600
RETRY_MISSING_SECONDS = 24 * 3600
TIMEOUT = 6.0
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DesktopClock/1.0"

_LOCK = threading.RLock()
_EVENTS: "queue.Queue[dict[str, Any]]" = queue.Queue()
_BUSY = False


class _NotFound(Exception):
    """所有镜像均确认该年份数据不存在（尚未公布）。"""


class _NetworkError(Exception):
    """所有镜像均不可达或返回异常内容。"""


def cache_path():
    return holidays.HOLIDAY_CACHE_PATH


def _read_cache() -> dict[str, Any]:
    path = cache_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("years"), dict):
        data["years"] = {}
    if not isinstance(data.get("missing"), dict):
        data["missing"] = {}
    return data


def _valid_days(payload: Any, year: int) -> list[dict[str, Any]]:
    """校验并清洗 holiday-cn 的单年数据，只保留本年内合法日期。"""
    if not isinstance(payload, dict):
        return []
    raw = payload.get("days")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        ds = str(item.get("date") or "").strip()
        try:
            d = datetime.strptime(ds, "%Y-%m-%d").date()
        except ValueError:
            continue
        if d.year != year or ds in seen:
            continue
        seen.add(ds)
        out.append({
            "date": ds,
            "name": str(item.get("name") or "").strip(),
            "isOffDay": bool(item.get("isOffDay")),
        })
    out.sort(key=lambda x: x["date"])
    return out


def _fetch_once(url: str, timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(512 * 1024)
    return json.loads(raw.decode("utf-8"))


def fetch_year(year: int, timeout: float = TIMEOUT) -> tuple[str, list[dict[str, Any]], list[str]]:
    """按镜像顺序拉取某一年数据。

    返回 (命中镜像 URL, 清洗后的 days, papers)；
    所有镜像均 404 时抛 ``_NotFound``；全部网络失败 / 数据非法时抛 ``_NetworkError``。
    """
    not_found = 0
    errors: list[str] = []
    for tpl in MIRRORS:
        url = tpl.format(year=year)
        try:
            payload = _fetch_once(url, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                not_found += 1
                continue
            errors.append(f"{url} HTTP {exc.code}")
            continue
        except Exception as exc:  # 超时 / DNS / TLS / JSON 解析
            errors.append(f"{url} {type(exc).__name__}: {exc}")
            continue
        if not isinstance(payload, dict):
            errors.append(f"{url} 返回格式异常")
            continue
        days = _valid_days(payload, year)
        if not days:
            # 返回了 JSON 但没有有效日期：视为该年未公布
            not_found += 1
            continue
        papers = [str(p) for p in (payload.get("papers") or []) if isinstance(p, str)]
        return url, days, papers
    if not_found == len(MIRRORS):
        raise _NotFound(str(year))
    raise _NetworkError("; ".join(errors[:3]) or "所有镜像不可达")


def _year_state(cache: dict[str, Any], year: int, now: float, force: bool) -> str:
    """返回该年份需要的动作："fetch"（需要联网）、"skip"（缓存仍有效）。"""
    if force:
        return "fetch"
    key = str(year)
    checked_at = float(cache.get("checked_at") or 0.0)
    if checked_at > 0 and now - checked_at < STALE_SECONDS:
        if key in cache["years"] or key in cache["missing"]:
            return "skip"
        return "fetch"
    if key in cache["years"]:
        fetched = float((cache["years"].get(key) or {}).get("fetched") or 0.0)
        return "skip" if (fetched > 0 and now - fetched < STALE_SECONDS) else "fetch"
    if key in cache["missing"]:
        missed = float(cache["missing"].get(key) or 0.0)
        return "skip" if (missed > 0 and now - missed < RETRY_MISSING_SECONDS) else "fetch"
    return "fetch"


def needs_check(years: Iterable[int], force: bool = False) -> bool:
    """是否需要为这些年份发起联网检查（只读本地缓存，不联网）。

    刻意不取 _LOCK：后台线程同步时会在锁内做网络请求（最坏可达数十秒），
    主线程在这里等锁会整块卡住（时钟停更、点击无响应）。
    缓存是原子写入的，读到旧值或新值都安全。
    """
    cache = _read_cache()
    now = time.time()
    return any(_year_state(cache, int(y), now, force) == "fetch" for y in years)


def sync(years: Iterable[int], force: bool = False, timeout: float = TIMEOUT) -> dict[str, Any]:
    """同步执行联网检查与缓存写入（阻塞；界面请用 ``sync_async``）。"""
    years = sorted({int(y) for y in years})
    result: dict[str, Any] = {
        "years": years, "updated_years": [], "missing_years": [], "failed_years": [],
        "source": "", "error": "", "ok": False,
    }
    with _LOCK:
        cache = _read_cache()
        now = time.time()
        todo = [y for y in years if _year_state(cache, y, now, force) == "fetch"]
        if not todo:
            result["ok"] = True
            result["source"] = str(cache.get("source") or "")
            return result
        changed = False
        errors: list[str] = []
        for y in todo:
            try:
                url, days, papers = fetch_year(y, timeout=timeout)
            except _NotFound:
                cache["missing"][str(y)] = now
                cache["years"].pop(str(y), None)
                result["missing_years"].append(y)
                changed = True
                log.info("节假日数据 %s 年尚未公布", y)
                continue
            except _NetworkError as exc:
                result["failed_years"].append(y)
                errors.append(f"{y}: {exc}")
                log.info("节假日数据 %s 年拉取失败：%s", y, exc)
                continue
            except Exception as exc:  # 防御：任何意外都不应影响界面
                result["failed_years"].append(y)
                errors.append(f"{y}: {type(exc).__name__}: {exc}")
                log.debug("节假日数据拉取异常", exc_info=True)
                continue
            cache["years"][str(y)] = {"fetched": now, "days": days, "papers": papers}
            cache["missing"].pop(str(y), None)
            result["updated_years"].append(y)
            result["source"] = url.split("/gh/")[-1].split("@")[0] if "/gh/" in url else url
            changed = True
            log.info("节假日数据 %s 年已更新：%d 天（%s）", y, len(days), url)

        if changed or result["failed_years"]:
            cache["schema"] = 1
            cache["project"] = PROJECT
            cache["project_url"] = PROJECT_URL
            if result["source"]:
                cache["source"] = result["source"]
            cache["checked_at"] = now
            if result["updated_years"]:
                cache["updated"] = datetime.now().astimezone().isoformat(timespec="seconds")
            try:
                atomic_write_json(cache_path(), cache)
            except Exception as exc:
                log.warning("写入节假日缓存失败：%s", exc)
                errors.append(f"缓存写入失败: {exc}")
            holidays.reload_holidays(force=True)

        result["error"] = "; ".join(errors[:2])
        # 只要没有失败年份就认为本次检查成功（未公布年份属于正常结果）
        result["ok"] = not result["failed_years"]
        return result


def _worker(years: list[int], force: bool, timeout: float) -> None:
    global _BUSY
    try:
        res = sync(years, force=force, timeout=timeout)
    except Exception as exc:  # 后台线程绝不抛出
        log.exception("节假日更新线程异常")
        res = {"years": years, "updated_years": [], "missing_years": [], "failed_years": list(years),
               "source": "", "error": f"{type(exc).__name__}: {exc}", "ok": False}
    finally:
        with _LOCK:
            _BUSY = False
    _EVENTS.put(res)


def is_busy() -> bool:
    return _BUSY


def sync_async(years: Iterable[int], force: bool = False, timeout: float = TIMEOUT) -> bool:
    """在后台线程发起更新；已有任务进行中时返回 False。"""
    global _BUSY
    with _LOCK:
        if _BUSY:
            return False
        _BUSY = True
    years_list = sorted({int(y) for y in years})
    t = threading.Thread(target=_worker, args=(years_list, bool(force), float(timeout)),
                         name="holiday-feed", daemon=True)
    try:
        t.start()
    except Exception:
        with _LOCK:
            _BUSY = False
        raise
    return True


def poll_events() -> list[dict[str, Any]]:
    """主线程取回已完成的更新结果（每个结果取一次）。"""
    out: list[dict[str, Any]] = []
    while True:
        try:
            out.append(_EVENTS.get_nowait())
        except queue.Empty:
            break
    return out
