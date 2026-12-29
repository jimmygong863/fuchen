"""注册表清理：只清“指向的文件/目录已经不存在”的条目，删除前备份。"""
from __future__ import annotations

from ..i18n import tr

import re

from ..backend.base import Backend
from ..common import Finding, RegBackup, extract_path, looks_absolute, path_exists
from .. import progress

# 只有这些值的卸载键算“空”；有版本号、NoRemove 等的是软件故意留给自己更新程序用的
TRIVIAL_VALUES = {"estimatedsize", "installdate", "language", ""}

UNINSTALL_ROOTS = [
    "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
    "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
    "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
]
APP_PATHS = [
    "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths",
    "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\App Paths",
    "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths",
]
SHARED_DLLS = [
    "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\SharedDLLs",
    "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\SharedDLLs",
]
MUICACHE = "HKCU\\Software\\Classes\\Local Settings\\Software\\Microsoft\\Windows\\Shell\\MuiCache"
INSTALLER_FOLDERS = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Installer\\Folders"
RUN_KEYS = [
    "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run",
    "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run",
    "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Run",
]
CLASSES = "HKLM\\SOFTWARE\\Classes"

# 永不删除的键（前缀匹配，小写）
PROTECTED = (
    "hklm\\system",
    "hklm\\software\\microsoft\\windows nt\\currentversion\\winlogon",
    "hklm\\software\\classes\\clsid",
    "hklm\\software\\classes\\exefile",
    "hklm\\software\\classes\\.exe",
)

# 由系统组件托管、即使路径看起来“不存在”也不要删的卸载项
SYSTEM_UNINSTALL_HINTS = re.compile(r"^(KB\d+|\{[0-9A-F-]+\}\.KB\d+)$", re.I)


def _protected(key: str) -> bool:
    k = key.lower()
    return any(k.startswith(p) for p in PROTECTED)


class RegistryCleaner:
    name = "registry"

    def __init__(self, be: Backend):
        self.be = be

    # ---------- 扫描 ----------
    def scan(self) -> list[Finding]:
        out = progress.phases([(tr("modules.registry.1"), self._uninstall), (tr("modules.registry.2"), self._app_paths),
                               (tr("modules.registry.3"), self._shared_dlls), (tr("modules.registry.4"), self._muicache),
                               (tr("modules.registry.5"), self._installer_folders), (tr("modules.registry.6"), self._run_entries),
                               (tr("modules.registry.7"), self._file_assoc)])
        return [f for f in out if not _protected(f.target)]

    def _uninstall(self):
        be, out = self.be, []
        for root in UNINSTALL_ROOTS:
            for sk in be.reg_subkeys(root):
                key = f"{root}\\{sk}"
                if SYSTEM_UNINSTALL_HINTS.match(sk):
                    continue
                v = {k.lower(): d for k, (_, d) in be.reg_values(key).items()}
                if v.get("systemcomponent") == 1:
                    continue
                name = v.get("displayname") or sk
                loc = (v.get("installlocation") or "").strip().strip('"')
                unins = v.get("uninstallstring") or v.get("quietuninstallstring") or ""
                exe = extract_path(unins)
                is_msi = bool(re.search(r"msiexec", unins, re.I))
                loc_state = path_exists(be, loc) if loc and looks_absolute(be.expand(loc)) else None
                exe_state = None if is_msi else path_exists(be, exe) if exe else None
                if not unins and not loc:
                    # 只有键里完全没有值、也没有子键才算空记录（有的软件故意留个只有版本号的键给自己的更新程序用）
                    if not (set(v) - TRIVIAL_VALUES) and not be.reg_subkeys(key):
                        out.append(Finding("registry", tr("modules.registry.8"), tr("modules.registry.9", sk), tr("modules.registry.10"),
                                           key, risk="low"))
                    continue
                # 都能判断时，两个都不存在才算失效；只能判断一个时以它为准，但风险升一级
                states = [s for s in (loc_state, exe_state) if s is not None]
                if states and not any(states):
                    risk = "low" if len(states) == 2 else "medium"
                    det = []
                    if loc_state is False:
                        det.append(tr("modules.registry.11", loc))
                    if exe_state is False:
                        det.append(tr("modules.registry.12", exe))
                    out.append(Finding("registry", tr("modules.registry.13"), tr("modules.registry.14", name),
                                       tr("modules.registry.15").join(det), key, risk=risk, selected=risk == "low"))
        return out

    def _app_paths(self):
        out = []
        for root in APP_PATHS:
            for sk in self.be.reg_subkeys(root):
                key = f"{root}\\{sk}"
                p = self.be.reg_get(key, "")
                if not p:
                    continue
                if path_exists(self.be, extract_path(p)) is False:
                    out.append(Finding("registry", tr("modules.registry.16"), tr("modules.registry.17", sk), str(p), key))
        return out

    def _shared_dlls(self):
        out = []
        for root in SHARED_DLLS:
            for name in self.be.reg_values(root):
                if looks_absolute(name) and path_exists(self.be, name) is False:
                    out.append(Finding("registry", tr("modules.registry.18"), tr("modules.registry.19", name), "", root, value=name))
        return out

    def _muicache(self):
        out = []
        for name in self.be.reg_values(MUICACHE):
            m = re.match(r"^(.*?\.(?:exe|dll|com|scr|msc))(\.[A-Za-z]+)?$", name, re.I)
            if m and looks_absolute(m.group(1)) and path_exists(self.be, m.group(1)) is False:
                out.append(Finding("registry", tr("modules.registry.20"), tr("modules.registry.21", m.group(1)), "",
                                   MUICACHE, value=name))
        return out

    def _installer_folders(self):
        out = []
        for name in self.be.reg_values(INSTALLER_FOLDERS):
            if looks_absolute(name) and path_exists(self.be, name.rstrip("\\")) is False:
                out.append(Finding("registry", tr("modules.registry.22"), tr("modules.registry.11", name), "",
                                   INSTALLER_FOLDERS, value=name))
        return out

    def _run_entries(self):
        out = []
        for root in RUN_KEYS:
            for name, (_, data) in self.be.reg_values(root).items():
                exe = extract_path(str(data))
                if exe and path_exists(self.be, exe) is False:
                    out.append(Finding("registry", tr("modules.registry.23"), tr("modules.registry.24", name),
                                       str(data), root, value=name))
        return out

    def _file_assoc(self):
        """.ext -> ProgID 但 ProgID 不存在；ProgID 的打开命令指向不存在的程序。"""
        out, be = [], self.be
        progids_checked = set()
        for sk in be.reg_subkeys(CLASSES):
            if not sk.startswith("."):
                continue
            key = f"{CLASSES}\\{sk}"
            prog = be.reg_get(key, "")
            if not prog:
                continue
            pkey = f"{CLASSES}\\{prog}"
            if not be.reg_key_exists(pkey) and be.reg_key_exists(f"HKCU\\Software\\Classes\\{prog}"):
                continue  # 类型注册在当前用户下，Windows 会合并两处，不算失效
            if not be.reg_key_exists(pkey):
                # 只有扩展名键里什么都没有（没有 OpenWithProgids 等）才建议删整键
                if not be.reg_subkeys(key):
                    out.append(Finding("registry", tr("modules.registry.25"), tr("modules.registry.26", sk, prog), "", key, value=""))
                continue
            if prog.lower() in progids_checked:
                continue
            progids_checked.add(prog.lower())
            cmd = be.reg_get(f"{pkey}\\shell\\open\\command", "")
            if cmd:
                exe = extract_path(be.expand(str(cmd)))
                if exe and path_exists(be, exe) is False:
                    out.append(Finding("registry", tr("modules.registry.27"), tr("modules.registry.28", prog), str(cmd),
                                       f"{pkey}\\shell\\open", risk="medium", selected=False))
        return out

    # ---------- 清理 ----------
    def fix(self, findings: list[Finding], backup_dir: str) -> dict:
        bk = RegBackup(self.be, backup_dir)
        todo = [f for f in findings if f.selected and f.module == "registry" and not _protected(f.target)]
        for f in todo:
            if f.value is None:
                bk.add_key(f.target)
            else:
                bk.add_value(f.target, f.value)
        path = bk.write()
        done, errors = 0, []
        for f in progress.track(todo, tr("modules.registry.29"), lambda f: f.target):
            try:
                if f.value is None:
                    self.be.reg_delete_key(f.target)
                else:
                    self.be.reg_delete_value(f.target, f.value)
                done += 1
            except PermissionError:
                errors.append(tr("modules.registry.30", f.target))
            except OSError as e:
                errors.append(tr("modules.registry.31", f.target, e))
        return {"done": done, "errors": errors, "backup": path}
