# -*- coding: utf-8 -*-
"""Create Desktop / folder shortcuts for DeskClock via WScript.Shell COM (pywin32).

Usage:  python tools/make_shortcut.py [path-to-pywin32-target-dir]
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if len(sys.argv) > 1:
    sys.path.insert(0, sys.argv[1])

import pythoncom  # type: ignore  # noqa: E402
from win32com.client import Dispatch  # type: ignore  # noqa: E402

WSCRIPT = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"
LAUNCHER = BASE_DIR / "启动桌面时钟.vbs"
ICON = BASE_DIR / "assets" / "deskclock.ico"
DESKTOP = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"


def make_lnk(path: Path, target: Path, args: str, workdir: Path, desc: str, icon: Path) -> None:
    pythoncom.CoInitialize()
    shell = Dispatch("WScript.Shell")
    sc = shell.CreateShortcut(str(path))
    sc.TargetPath = str(target)
    sc.Arguments = args
    sc.WorkingDirectory = str(workdir)
    sc.Description = desc
    sc.IconLocation = f"{icon},0"
    sc.WindowStyle = 1
    sc.Save()
    print("created", path, "->", target, args)


def main() -> int:
    for p in (LAUNCHER, ICON, WSCRIPT):
        if not p.exists():
            print("missing:", p)
            return 1
    make_lnk(DESKTOP / "桌面时钟.lnk", WSCRIPT, f'"{LAUNCHER}"', BASE_DIR,
             "桌面时钟 DeskClock：轻量桌面时钟 + 右下角常驻小加号待办入口", ICON)
    make_lnk(BASE_DIR / "桌面时钟.lnk", WSCRIPT, f'"{LAUNCHER}"', BASE_DIR,
             "桌面时钟 DeskClock：轻量桌面时钟 + 右下角常驻小加号待办入口", ICON)
    return 0


if __name__ == "__main__":
    sys.exit(main())
