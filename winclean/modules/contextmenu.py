"""右键菜单管理：列出文件、文件夹、桌面空白处、驱动器的右键菜单项，找出失效项，可关闭/打开。

不删除任何注册表项，关闭方式都是 Windows 自带、随时能恢复的：
- 普通菜单项（shell\\<名字>\\command）：加一个空的 LegacyDisable 值，资源管理器就不显示它；
- 外壳扩展（shellex\\ContextMenuHandlers）：把 CLSID 加入
  “Shell Extensions\\Blocked”列表（和 ShellExView 等工具同一机制），从列表删掉即恢复。
失效判断：命令指向的程序不存在；扩展的 CLSID 没注册或 DLL 不存在。
"""
from __future__ import annotations

from ..i18n import tr

import re

from ..backend.base import Backend, REG_SZ
from ..common import Finding, extract_path, path_exists
from .. import progress

CLASS_ROOTS = [("HKCU\\Software\\Classes", tr("modules.contextmenu.1")), ("HKLM\\SOFTWARE\\Classes", tr("modules.contextmenu.2"))]
LOCATIONS = [
    ("*", tr("modules.contextmenu.3")),
    ("AllFilesystemObjects", tr("modules.contextmenu.4")),
    ("Directory", tr("modules.contextmenu.5")),
    ("Directory\\Background", tr("modules.contextmenu.6")),
    ("DesktopBackground", tr("modules.contextmenu.7")),
    ("Folder", tr("modules.contextmenu.8")),
    ("Drive", tr("modules.contextmenu.9")),
]
BLOCKED = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Shell Extensions\\Blocked"
CLSID_RE = re.compile(r"^\{[0-9A-Fa-f-]{36}\}$")
# 系统自带、关掉会影响基本使用的扩展，不建议动
SYSTEM_CLSIDS = {
    "{09a47860-11b0-4da5-afa5-26d86198a780}",  # Windows 安全中心扫描
    "{a2a9545d-a0c2-42b4-9708-a0b2badd77c8}",  # 固定到开始屏幕
    "{90aa3a4e-1cba-4233-b8bb-535773d48449}",  # 固定到任务栏
    "{b41db860-64e4-11d2-9906-e49fadc173ca}",  # WinRAR（常见）——仅作为“可信”示例，不默认关
}


class ContextMenuCleaner:
    name = "contextmenu"

    def __init__(self, be: Backend):
        self.be = be

    # ---------- 扫描 ----------
    def scan(self) -> list[Finding]:
        out: list[Finding] = []
        blocked = {k.lower() for k in self.be.reg_values(BLOCKED)}
        combos = [(c, w, l, n) for c, w in CLASS_ROOTS for l, n in LOCATIONS]
        for croot, who, loc, loc_name in progress.track(combos, tr("modules.contextmenu.10"), lambda x: x[3]):
            if True:
                base = f"{croot}\\{loc}"
                out += self._verbs(base, loc_name, who)
                out += self._handlers(base, loc_name, who, blocked)
        return out

    def _verbs(self, base, loc_name, who):
        out = []
        for verb in self.be.reg_subkeys(base + "\\shell"):
            key = f"{base}\\shell\\{verb}"
            vals = self.be.reg_values(key)
            cmd = self.be.reg_get(key + "\\command", "", "") or ""
            if not cmd and not self.be.reg_key_exists(key + "\\command"):
                # 只有子菜单（SubCommands/ExtendedSubCommandsKey）或 DelegateExecute 的项不检查命令
                if "DelegateExecute" not in self.be.reg_values(key + "\\command") and not vals.get("SubCommands"):
                    continue
            label = _label(vals, verb)
            enabled = "LegacyDisable" not in {k for k in vals} and "ProgrammaticAccessOnly" not in vals
            why = []
            exe = extract_path(self.be.expand(cmd)) if cmd else None
            if exe and path_exists(self.be, exe) is False:
                why.append(tr("modules.contextmenu.11"))
            out.append(self._f(loc_name, who, label, cmd or tr("modules.contextmenu.12"), key, enabled, "verb", why))
        return out

    def _handlers(self, base, loc_name, who, blocked):
        out = []
        hk = base + "\\shellex\\ContextMenuHandlers"
        for name in self.be.reg_subkeys(hk):
            key = f"{hk}\\{name}"
            clsid = self.be.reg_get(key, "", "") or ""
            if not CLSID_RE.match(clsid):
                clsid = name if CLSID_RE.match(name) else ""
            if not clsid:
                continue
            if clsid.startswith("-"):
                continue
            dll, why = self._clsid_dll(clsid)
            label = self._clsid_name(clsid) or name
            enabled = clsid.lower() not in blocked
            f = self._f(loc_name, who, label, dll or clsid, key, enabled, "handler", why, clsid=clsid)
            out.append(f)
        return out

    def _clsid_dll(self, clsid):
        for croot, _ in CLASS_ROOTS + [("HKLM\\SOFTWARE\\WOW6432Node\\Classes", "")]:
            k = f"{croot}\\CLSID\\{clsid}"
            if self.be.reg_key_exists(k):
                dll = self.be.reg_get(k + "\\InprocServer32", "", "") or ""
                if not dll:
                    return "", []
                p = extract_path(self.be.expand(dll)) or dll
                return dll, ([tr("modules.contextmenu.13")] if path_exists(self.be, p) is False else [])
        return "", [tr("modules.contextmenu.14")]

    def _clsid_name(self, clsid):
        for croot, _ in CLASS_ROOTS:
            n = self.be.reg_get(f"{croot}\\CLSID\\{clsid}", "", None)
            if n:
                return n
        return None

    def _f(self, loc_name, who, label, cmd, key, enabled, kind, why, **extra):
        dead = bool(why)
        system = extra.get("clsid", "").lower() in SYSTEM_CLSIDS
        return Finding("contextmenu", tr("modules.contextmenu.15", loc_name), label, cmd, key,
                       risk="low" if dead else ("high" if system else "medium"),
                       selected=dead and enabled,
                       extra={"enabled": enabled, "kind": kind, "warnings": why, "owner": who,
                              "location": loc_name, **extra})

    # ---------- 开关 ----------
    def set_enabled(self, f: Finding, enabled: bool) -> None:
        if f.extra["kind"] == "verb":
            if enabled:
                self.be.reg_delete_value(f.target, "LegacyDisable")
            else:
                self.be.reg_set(f.target, "LegacyDisable", REG_SZ, "")
        else:
            clsid = f.extra["clsid"]
            if enabled:
                for k in list(self.be.reg_values(BLOCKED)):
                    if k.lower() == clsid.lower():
                        self.be.reg_delete_value(BLOCKED, k)
            else:
                self.be.reg_set(BLOCKED, clsid, REG_SZ, tr("modules.contextmenu.16", f.title))
        f.extra["enabled"] = enabled

    def fix(self, findings, backup_dir=None) -> dict:
        """把选中的项关闭（不删除）。关闭前先备份相关键，可从“备份还原”整体恢复。"""
        from ..common import RegBackup
        sel = [f for f in findings if f.selected and f.extra.get("enabled", True)]
        bk = None
        if backup_dir and sel:
            bk = RegBackup(self.be, backup_dir)
            for f in sel:
                if f.extra["kind"] == "verb":
                    bk.add_value(f.target, "LegacyDisable")
                else:
                    bk.add_value(BLOCKED, f.extra["clsid"])
        done, errors = 0, []
        for f in progress.track(sel, tr("modules.contextmenu.17"), lambda f: f.title):
            try:
                self.set_enabled(f, False)
                done += 1
            except PermissionError:
                errors.append(tr("modules.contextmenu.18", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.contextmenu.19", f.title, e))
        path = bk.write() if bk else None
        self.be.notify_settings_changed()
        return {"fixed": done, "errors": errors, "backup": path}


def _label(vals: dict, verb: str) -> str:
    for k in ("MUIVerb", ""):
        v = vals.get(k)
        if v and isinstance(v[1], str) and v[1] and not v[1].startswith("@"):
            return v[1].replace("&", "")
    return verb
