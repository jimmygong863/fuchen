"""打包入口：PyInstaller 从这里开始（winclean/gui/app.py 用了相对导入，不能直接当入口）。

不带参数 → 图形界面；带参数 → 命令行（例如 拂尘.exe scan --json）。
"""
import os
import sys


def _attach_console():
    """打包成无控制台的 exe 后 print 会失败：命令行模式下接到启动它的那个命令窗口上。"""
    if sys.platform != "win32" or sys.stdout is not None:
        return
    import ctypes
    if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
        # 按控制台当前代码页输出，不去改用户窗口的代码页
        cp = ctypes.windll.kernel32.GetConsoleOutputCP() or 936
        sys.stdout = open("CONOUT$", "w", encoding=f"cp{cp}", errors="replace")
        sys.stderr = sys.stdout
    else:
        sys.stdout = sys.stderr = open(os.devnull, "w")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        _attach_console()
        from winclean.cli import main as cli_main
        sys.exit(cli_main())
    from winclean.gui.app import main
    main()
