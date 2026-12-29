# -*- coding: utf-8 -*-
"""构建 Windows 免安装便携版：PyInstaller 单文件 exe → 便携目录 → zip。

用法：
    python tools/build_exe.py

产物：
    dist/DesktopClock.exe                     PyInstaller 原始单文件产物
    dist/桌面时钟-便携版/桌面时钟.exe           可直接双击运行的便携版
    dist/桌面时钟-免安装便携版.zip               交付压缩包（同时复制一份到项目上一级目录）
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"
APP_NAME = "DesktopClock"
PORTABLE_DIR_NAME = "桌面时钟-便携版"
ZIP_NAME = "桌面时钟-免安装便携版.zip"

USAGE_TEXT = """桌面时钟 DeskClock · 免安装便携版
================================

【本产品完全免费】
本产品免费，一切收费并非本人意愿，请在正规平台（GitHub 仓库 Yz337-tree/DeskClock 或官方发布页）下载，莫被欺骗。
激活/解锁/付费版等说法均与本项目无关，本产品不提供任何付费功能。

【怎么用】
1. 把压缩包整个解压到一个固定文件夹（例如 D:\\桌面时钟），不要直接在压缩包里双击运行。
2. 双击「桌面时钟.exe」即可启动，没有黑框，不需要安装 Python。
3. 首次启动会在 exe 旁边自动生成 data 文件夹，保存设置、待办、定时与节假日缓存；
   以后整个文件夹拷走即可迁移（换机器也无需重新配置）。

【常用操作】
- 托盘图标：左键开关待办清单，双击打开设置；右键可快速切换 21 套主题、
  回到右下角、切换自启动/快捷键/锁定/完全固定/显隐、重置位置、退出。
- 全局快捷键：Ctrl+Alt+T 待办清单，Ctrl+Alt+C 外观设置（可在 设置 → 行为 中开关）。
- 常驻一枚加号待办入口：无待办时背景透明只留细描边加号，有待办时才亮起为强调色实底（可在
  设置 → 内容 →「待办入口始终实色」改为始终实底）；徽章造型与材质按皮肤定制（圆形 / 圆角方牌 /
  切角八边形，转角、描边、内细线、光泽与辉光各随皮肤，复古圆盘为朱砂圆徽 + 黄铜亮边），热区与
  锚点不变；翻页与三款圆盘皮肤紧贴日期右侧对齐，居中模式下以日期墨迹本身对齐时钟中线（徽章为后缀），
  正下方的闹钟胶囊随日期一起居中。鼠标移上去原地展开为「待办 · N ＋」小胶囊（圆角
  跟随徽章造型，复古为米色珐琅底 + 深棕字），点击即可打开待办清单。
- 三款圆形表盘（经典圆盘 / 极简圆环 / 复古怀表）：日期排在表壳下方不压表盘，提醒胶囊在日期下方
  以表盘水平中心居中；复古圆盘为黄铜表壳 + 象牙珐琅盘 + 罗马数字 + 烤蓝宝玑镂空针，日期默认不垫
  底衬（象牙白字 + 暖棕描边），打开「日期底衬胶囊」开关才显示米色珐琅胶囊。
- 点击时钟上的日期打开月历，点击时间打开定时与闹钟；右键时钟可打开菜单。
- 单击倒计时胶囊编辑那一条任务；双击则在时钟原位放大显示该倒计时（不会再弹出编辑面板）。
- 倒计时画面里仍保留胶囊带，再双击同一枚胶囊即可恢复原时钟；
  到点后画面停在 00:00:00 并标注“时间到”，点提醒窗「完成 / 关闭」后才恢复原时钟。
- 双击时钟空白进入专注大屏：深色 #16151C 背景，三组双联翻页牌（淡紫粗窄数字、纯黑外框、铰链药丸窗）
  与同气质冷紫灰圆盘可点击时钟区域或右下角 ⇄ 图标切换（两者同高同心，切换不跳位），保留 0.30s 翻页动效；
  日历为细体灰紫。右下角两枚裸图标：左 ⇄ 切换 翻页 / 圆盘，右 四角括号 退出；按 Esc 也可退出。
- 设置 → 风格「时钟位置」：居中为水平垂直双居中，预设随换肤 / 改尺寸自动重新对齐；
  手动拖滑块或拖动即转自定义位置。
- 设置 → 内容「提醒胶囊样式」：胶囊底不透明度只管胶囊本体，胶囊文字不透明度只管数字与图标，互不牵连。
- 设置里可切换 跟随桌面 / 置顶显示、开机自启、完全固定、全屏节能等。
- 完全固定后整窗穿透：直接在时钟上拖拽桌面文件 / 图标不会受阻；
  跟随桌面模式下拖动图标时，图标影像始终绘制在时钟之上。
- 关闭「鼠标智能穿透」后时钟是普通窗口：拖动桌面文件 / 图标经过时钟会被挡住，
  不能放置在时钟上方（热区与交互照常响应）；开启时拖动图标才会像壁纸一样让影像画在时钟之上。
- 把时钟当壁纸：开启「鼠标智能穿透」时，从资源管理器 / 浏览器拖文件、图片经过时钟，
  时钟自动切换为整窗穿透（拖拽影像、落点与放置都交给下方窗口 / 桌面），松手后自动恢复；
  关闭后时钟是普通窗口，拖拽文件经过会被它挡住，热区与交互照常响应。
- 设置 → 内容 可独立开关日期、日期底衬胶囊与提醒胶囊，并调整胶囊大小与不透明度；
  日期底衬胶囊按主题材质自动适配（墨影烟色玻璃薄纱、留白金色细环、霓虹/赛博/终端/仪表/极光深色 HUD 方牌、
  纸刊/水墨米白纸签、奶油/霜玻磨砂白胶囊、鎏金黑金晕染玻璃、翻页半透玻璃片、点阵点缀红小牌、掌机浅屏深绿淡窗、
  夜航橙金边深蓝玻璃、经典圆盘黑金胶囊、极简圆环强调色细环、复古圆盘米色珐琅渐变胶囊），
  深色底衬一律向主题强调色轻微晕染、顶缘受光 + 底部内阴影做出玻璃厚度，与待办徽章、定时胶囊和画布边缘自动避让；
  各皮肤卡片均为半透明材质（卡片系数 0.84、水墨 0.86、霜玻 0.78，圆盘 0.86/0.88、翻页 0.90），
  主数字带竖向立体渐变，背景越透越能看见壁纸。
- 每天 / 工作日 / 每周 / 间隔等重复提醒点「完成」只确认本次，不会取消下一周期。
- 定时与闹钟面板里的「未完成 · 等待重新设置」「已完成统计」两张卡片最多展示 3 条，超过时把鼠标移
  到该卡片上用滚轮上下滚动即可逐条看全并操作；鼠标在卡片之外时滚轮仍滚动「进行中」列表。

【说明】
- 单文件打包，首次启动需解压运行库，约 3–5 秒后出现时钟。
- 默认贴在桌面层（壁纸之上、普通窗口之下），按 Win+D 显示桌面时与设置等窗口一样保持显示、不被清屏，
  退出显示桌面后自动降回桌面层。
- 单实例：重复双击不会多开，只会唤出已运行实例的设置面板。
- 开机自启写入当前用户的启动项并指向 exe 所在路径；移动文件夹后请在设置里重新开启一次。
- 待办、定时等数据仅保存在本地 data 文件夹；只有节假日安排会从公开镜像拉取更新。
- 若杀毒软件对打包程序误报，请选择信任 / 放行后再运行。

素材授权：夜航主题地球图来自 NASA/NOAA（公有领域）；点阵字体 Doto 采用 SIL OFL 1.1，
详见「素材授权.txt」。
"""


def run_pyinstaller() -> Path:
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", APP_NAME,
        "--manifest", str(ROOT / "assets" / "app.manifest"),
        "--icon", str(ROOT / "assets" / "deskclock.ico"),
        "--add-data", f"{ROOT / 'assets'};assets",
        "--add-data", f"{ROOT / 'vendor'};vendor",
        "--hidden-import", "lunardate",
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "pyinstaller"),
        "--specpath", str(BUILD),
        str(ROOT / "deskclock.py"),
    ]
    subprocess.run(args, check=True, cwd=str(ROOT))
    exe = DIST / f"{APP_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"未找到构建产物：{exe}")
    return exe


def stage_portable(exe: Path) -> Path:
    stage = DIST / PORTABLE_DIR_NAME
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    shutil.copy2(exe, stage / "桌面时钟.exe")
    (stage / "使用说明.txt").write_text(USAGE_TEXT.replace("\n", "\r\n"), encoding="utf-8-sig")
    shutil.copy2(ROOT / "assets" / "CREDITS.md", stage / "素材授权.txt")
    return stage


def make_zip(stage: Path) -> Path:
    zip_path = DIST / ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in sorted(stage.rglob("*")):
            if f.is_file():
                zf.write(f, f"{PORTABLE_DIR_NAME}/{f.relative_to(stage).as_posix()}")
    # 同步一份到项目上一级，方便直接取用
    top = ROOT.parent / ZIP_NAME
    if top.exists():
        top.unlink()
    shutil.copy2(zip_path, top)
    return zip_path


def main() -> int:
    exe = run_pyinstaller()
    print(f"[1/3] PyInstaller 完成：{exe} ({exe.stat().st_size / 1048576:.1f} MB)")
    stage = stage_portable(exe)
    print(f"[2/3] 便携目录：{stage}")
    zip_path = make_zip(stage)
    print(f"[3/3] 压缩包：{zip_path} ({zip_path.stat().st_size / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
