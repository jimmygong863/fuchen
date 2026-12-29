"""隐私痕迹清理：最近打开的文件、运行框和地址栏输入记录、搜索记录、打开/保存对话框记录、剪贴板。

- 注册表记录删除前整键备份；“最近使用的文件”快捷方式删除前也备份进备份文件，都能还原；
- 剪贴板清空不可还原（本来就是临时内容）；
- 任务栏跳转列表里有用户“固定”的项目，默认不勾选；
- 浏览器历史记录不在这里清（浏览器运行时改它的数据库容易损坏），请用浏览器自带的“清除浏览数据”。
"""
from __future__ import annotations

from ..i18n import tr

import os

from ..backend.base import Backend
from ..common import Finding, RegBackup
from .. import progress

EXP = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer"
REG_TRACES = [
    # (标题, 键, 说明, 整键删除?)
    (tr("modules.privacy.1"), f"{EXP}\\RecentDocs", tr("modules.privacy.2"), True),
    (tr("modules.privacy.3"), f"{EXP}\\RunMRU", tr("modules.privacy.4"), False),
    (tr("modules.privacy.5"), f"{EXP}\\TypedPaths", tr("modules.privacy.6"), False),
    (tr("modules.privacy.7"), f"{EXP}\\WordWheelQuery", tr("modules.privacy.8"), False),
    (tr("modules.privacy.9"), f"{EXP}\\ComDlg32\\OpenSavePidlMRU", tr("modules.privacy.10"), True),
    (tr("modules.privacy.11"), f"{EXP}\\ComDlg32\\LastVisitedPidlMRU", tr("modules.privacy.12"), True),
    (tr("modules.privacy.13"), "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Applets\\Paint\\Recent File List",
     tr("modules.privacy.14"), False),
    (tr("modules.privacy.15"), "HKCU\\Software\\Microsoft\\Terminal Server Client\\Default", tr("modules.privacy.16"), False),
]
RECENT = "%APPDATA%\\Microsoft\\Windows\\Recent"
JUMPLISTS = ["%APPDATA%\\Microsoft\\Windows\\Recent\\AutomaticDestinations",
             "%APPDATA%\\Microsoft\\Windows\\Recent\\CustomDestinations"]


class PrivacyCleaner:
    name = "privacy"

    def __init__(self, be: Backend):
        self.be = be

    def _count_key(self, key):
        n = len([v for v in self.be.reg_values(key) if v and v.lower() != "mrulist" and v.lower() != "mrulistex"])
        for sk in self.be.reg_subkeys(key):
            n += self._count_key(key + "\\" + sk)
        return n

    def _files(self, winfolder, pattern_ext=None):
        hp = self.be.host_path(self.be.expand(winfolder))
        if not os.path.isdir(hp):
            return []
        out = []
        for fn in os.listdir(hp):
            full = os.path.join(hp, fn)
            if os.path.isfile(full) and fn.lower() != "desktop.ini" and (
                    not pattern_ext or fn.lower().endswith(pattern_ext)):
                out.append(self.be.expand(winfolder) + "\\" + fn)
        return out

    def scan(self) -> list[Finding]:
        out = []
        for title, key, note, whole in progress.track(REG_TRACES, tr("modules.privacy.17"), lambda t: t[0]):
            if not self.be.reg_key_exists(key):
                continue
            n = self._count_key(key)
            if n:
                out.append(Finding("privacy", tr("modules.privacy.18"), tr("modules.privacy.19", title, n), note, key, risk="low", selected=True,
                                   extra={"kind": "reg", "whole": whole, "count": n}))
        files = self._files(RECENT, ".lnk")
        if files:
            out.append(Finding("privacy", tr("modules.privacy.20"), tr("modules.privacy.21", len(files)),
                               tr("modules.privacy.22"), self.be.expand(RECENT), risk="low", selected=True,
                               extra={"kind": "files", "files": files, "count": len(files)}))
        jl = [f for d in JUMPLISTS for f in self._files(d)]
        if jl:
            out.append(Finding("privacy", tr("modules.privacy.20"), tr("modules.privacy.23", len(jl)),
                               tr("modules.privacy.24"), self.be.expand(JUMPLISTS[0]),
                               risk="high", selected=False, extra={"kind": "files", "files": jl, "count": len(jl)}))
        out.append(Finding("privacy", tr("modules.privacy.25"), tr("modules.privacy.26"), tr("modules.privacy.27"),
                           "", risk="medium", selected=False, extra={"kind": "clipboard"}))
        return out

    def fix(self, findings, backup_dir=None) -> dict:
        sel = [f for f in findings if f.selected]
        bk = RegBackup(self.be, backup_dir) if backup_dir and sel else None
        done, errors = 0, []
        for f in progress.track(sel, tr("modules.privacy.28"), lambda f: f.title):
            k = f.extra["kind"]
            try:
                if k == "reg":
                    if bk:
                        bk.add_key(f.target)
                    if f.extra["whole"]:
                        self.be.reg_delete_key(f.target)
                    else:
                        for v in list(self.be.reg_values(f.target)):
                            self.be.reg_delete_value(f.target, v)
                elif k == "files":
                    for wp in f.extra["files"]:
                        hp = self.be.host_path(wp)
                        if not os.path.exists(hp):
                            continue
                        if bk and os.path.getsize(hp) < 4 * 2**20:
                            bk.add_file(wp)
                        try:
                            os.remove(hp)
                        except PermissionError:
                            pass  # 正被使用，跳过
                elif k == "clipboard":
                    self.be.clear_clipboard()
                done += 1
            except PermissionError:
                errors.append(tr("modules.privacy.29", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.privacy.30", f.title, e))
        return {"done": done, "errors": errors, "backup": bk.write() if bk else None}
