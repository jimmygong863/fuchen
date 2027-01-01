# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules
# PyInstaller 配置：单个 exe、无控制台窗口、不用 UPX（UPX 压缩容易被杀毒软件误报）。
# 用法（在项目根目录）：pyinstaller packaging\fuchen.spec --noconfirm
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ICON = os.path.join(SPECPATH, "icon.ico")

# AI 工具规则库：先检查，再压缩成模块放进 exe（规则有错就停止打包）
import sys
sys.path.insert(0, ROOT)
from winclean import rules
PACKED = rules.write_packed()

a = Analysis(
    [os.path.join(ROOT, "launcher.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "winclean", "gui", "web"), "web"),
           (os.path.join(ROOT, "winclean", "i18n", "*.json"), "i18n")],     # 语言资源打进 exe 里
    hiddenimports=["webview.platforms.edgechromium", "winclean.backend.windows", "clr_loader", "pythonnet"]
    + collect_submodules("winclean"),  # 各功能模块是在函数里按需导入的，全部列上保险
    excludes=["tkinter", "matplotlib", "scipy", "pandas", "pytest", "IPython", "PyQt5", "PySide6", "gi"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="拂尘",
    console=False,
    upx=False,
    icon=ICON if os.path.exists(ICON) else None,
    version=os.path.join(SPECPATH, "version_info.txt"),
    manifest=os.path.join(SPECPATH, "fuchen.manifest"),
    uac_admin=True,
)
os.remove(PACKED)     # 只是打包用的中间文件
