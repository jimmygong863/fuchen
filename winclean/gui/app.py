"""Windows 图形界面入口（pywebview + 系统自带 WebView2）。打包后就是“拂尘.exe”。"""
from __future__ import annotations

from ..i18n import tr

import os
import sys
import threading


def _web_dir():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "web")
    return d if os.path.isdir(d) else os.path.join(base, "winclean", "gui", "web")


def _write_lang(web: str) -> None:
    """界面要的文字写成 lang.js 放在界面文件旁边。打包后界面文件在 exe 运行时自己解压的临时目录里，
    退出就删，exe 旁边不会多出文件。"""
    from ..i18n import js
    try:
        with open(os.path.join(web, "lang.js"), "w", encoding="utf-8") as f:
            f.write(js())
    except OSError:
        pass


def close_question(api) -> tuple[str, bool]:
    """关窗口前问的话，以及要不要默认选“否”（正在干活时默认不退出）。"""
    if api._progress.get("busy"):
        from .. import progress as _P
        doing = (_P.snapshot().get("text") or tr("gui.app.1")).rstrip("…. ")
        return (tr("gui.app.2", doing), True)
    return tr("gui.app.3"), False


def main():
    import webview  # pywebview

    from ..backend import get_backend
    from .api import Api

    api = Api(get_backend())
    web = _web_dir()
    _write_lang(web)
    win = webview.create_window(tr("gui.app.4"), url=os.path.join(web, "index.html"),
                                js_api=api, width=1180, height=760, min_size=(980, 640))

    def pick_folder():
        r = win.create_file_dialog(webview.FOLDER_DIALOG)
        return r[0] if r else None

    def pick_files():
        r = win.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True)
        return list(r or [])

    api.pick_folder = pick_folder
    api.pick_files = pick_files

    def _quit():
        # 窗口一关就彻底退出。不能等 webview.start() 返回：扫描还在后台跑时它不会返回，
        # 进程就会没窗口地留在后台（真机上见过），还占着 exe。绿色软件不常驻。
        api.stop()
        threading.Timer(0.3, lambda: os._exit(0)).start()

    def _closing():
        # 关窗口前先问一句，免得误点关掉（正在干活时提醒会中断）。返回 False 就不关。
        if sys.platform != "win32":
            return True
        try:
            import ctypes
            text, default_no = close_question(api)
            try:
                owner = int(win.native.Handle.ToInt64())
            except Exception:  # noqa: BLE001
                owner = 0
            # MB_YESNO | MB_ICONQUESTION（正在干活时用感叹号）| MB_DEFBUTTON2（默认“否”）
            flags = 0x4 | (0x30 if default_no else 0x20) | (0x100 if default_no else 0)
            return ctypes.windll.user32.MessageBoxW(owner, text, tr("gui.app.5"), flags) == 6   # 6 = 是
        except Exception:  # noqa: BLE001  弹不出来就照常关
            return True

    win.events.closing += _closing
    win.events.closed += _quit
    # 不开调试、不保存浏览数据到系统（绿色）
    try:
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, debug=False, private_mode=True)
    finally:
        # 窗口关了就彻底退出：后台可能还有没跑完的扫描线程，不能让程序没窗口地留在后台（绿色：不常驻）
        api.stop()
        sys.stdout and sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    main()
