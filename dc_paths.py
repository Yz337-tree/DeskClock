# -*- coding: utf-8 -*-
"""运行路径解析：同时兼容源码运行与 PyInstaller 打包（onefile / onedir）。

- APP_DIR：可执行文件所在目录（源码运行时为项目目录），用于存放可写的 data/ 等
- RES_DIR：只读资源目录（assets/、vendor/）。打包后由 PyInstaller 解压到 _MEIPASS，
  源码运行时与 APP_DIR 相同。
"""
from __future__ import annotations

import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    APP_DIR = Path(sys.executable).resolve().parent
    RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent
    RES_DIR = APP_DIR
