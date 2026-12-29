"""软件卸载残留：卸载后留下的文件夹和注册表键。

判断方法（宁可漏报，不可误删）：
- 先收集“还装着的软件”：卸载记录里的名称、发行商、安装目录、图标/卸载程序所在目录，
  再加上启动项、服务、App Paths 里引用到的目录——这些都算“还在用”；
- 只看几个固定位置的第一层文件夹：Program Files、Program Files (x86)、ProgramData、
  AppData\\Roaming、AppData\\Local；以及 HKCU/HKLM\\Software 下第一层的厂商键；
- 名称和任何已装软件、发行商对不上，且不在系统白名单里，才算“疑似残留”；
- 文件夹里还有 .exe 的，可能是免安装软件，标“谨慎”且默认不勾选；
  30 天内还被改过的，说明可能还有程序在用，也默认不勾选；
- 文件夹删除走回收站，能找回；注册表键删除前备份，能还原。
"""
from __future__ import annotations

from ..i18n import tr

import os
import re
import time

from ..backend.base import Backend
from ..common import Finding, RegBackup, extract_path, human_size
from .registry import UNINSTALL_ROOTS, APP_PATHS, RUN_KEYS
from .. import progress

FOLDER_ROOTS = ["%PROGRAMFILES%", "%PROGRAMFILES(X86)%", "%PROGRAMDATA%", "%APPDATA%", "%LOCALAPPDATA%"]
ROOT_LABEL = {"%PROGRAMFILES%": tr("modules.leftovers.1"), "%PROGRAMFILES(X86)%": tr("modules.leftovers.2"), "%PROGRAMDATA%": tr("modules.leftovers.3"),
              "%APPDATA%": tr("modules.leftovers.4"), "%LOCALAPPDATA%": tr("modules.leftovers.5")}
REG_ROOTS = ["HKCU\\Software", "HKLM\\SOFTWARE", "HKLM\\SOFTWARE\\WOW6432Node"]
SERVICES = "HKLM\\SYSTEM\\CurrentControlSet\\Services"

# 系统和常见公共目录/键，永远不报（小写，比较时去掉空格和符号）
# 路径里的通用文件夹名，不能当作某个软件的名字
GENERIC_DIRS = {"programfiles", "programfilesx86", "programdata", "users", "appdata", "local", "roaming",
                "locallow", "windows", "system32", "syswow64", "temp", "tmp", "bin", "lib", "app", "application",
                "common", "commonfiles", "software", "tools", "program", "programs", "public", "default"}

WHITELIST = {
    "placeholdertilelogofolder", "isolatedstorage", "identities", "speech", "assembly", "installer",
    "downloadedinstallations", "squirreltemp", "crossdevice", "fontcache", "lowregistry", "msedge",
    "edgeupdate", "edgewebview", "onedrive", "teams", "officeclicktorun", "clicktorun", "msi",
    "nvidiacorporationx", "realtekaudio", "intelr", "waves", "dolby", "dts", "conexant", "logitech",
    "oem", "drivers", "driverstore", "windowsterminal", "wsl", "docker", "cache", "caches", "logs",
    "microsoft", "windows", "windowsapps", "modifiablewindowsapps", "commonfiles", "internetexplorer",
    "microsoftnet", "referenceassemblies", "msbuild", "uninstallinformation", "windowsdefender",
    "windowsdefenderadvancedthreatprotection", "windowsmail", "windowsmediaplayer", "windowsnt",
    "windowsphotoviewer", "windowsportabledevices", "windowssecurity", "windowspowershell",
    "windowssidebar", "windowsmultimediaplatform", "dotnet", "temp", "tmp", "programs", "packagecache",
    "packages", "usoshared", "usoprivate", "ssh", "regid19910830commicrosoft", "comms", "crashdumps",
    "d3dscache", "connecteddevicesplatform", "peerdistrepub", "virtualstore", "publishers", "iconcache",
    "history", "desktopini", "applicationdata", "startmenu", "templates", "documents", "desktop",
    "softwaredistribution", "nvidiacorporation", "nvidia", "intel", "amd", "ati", "realtek", "dell",
    "lenovo", "hp", "hewlettpackard", "asus", "acer", "huawei", "synaptics", "elantech", "classes",
    "policies", "clients", "registeredapplications", "odbc", "wow6432node", "partner", "defaultuserenvironment",
    "mozilla", "google", "apple", "applecomputerinc", "oracle", "java", "python", "jetbrains",
    "khronos", "vulkan", "openssh", "wsl", "msys2", "git", "wix", "installshield", "flexera",
    "oem", "drivers", "driverstore", "setup", "boot", "recovery", "users", "public", "appdatalow",
    "mozillaplugins", "chromium", "netscape", "elevateddiagnostics", "placeholdertilelogofolder",
    "squirreltemp", "fontconfig", "pip", "npmcache", "npm", "nuget", "jingdun", "净盾数据", "fuchen", "拂尘数据",
}
HOLD_DAYS = 30
# 用户数据（AppData 下）里是软件的设置和资料：只有很小、而且半年没动过的才默认勾选
USERDATA_ROOTS = ("%APPDATA%", "%LOCALAPPDATA%")
USERDATA_MAX = 1024 * 1024
USERDATA_HOLD_DAYS = 180
START_MENUS = ["%PROGRAMDATA%\\Microsoft\\Windows\\Start Menu\\Programs",
               "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs"]


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", (s or "").lower())


def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^0-9a-z\u4e00-\u9fff]+", (s or "").lower()) if len(w) >= 3]


class LeftoverFinder:
    name = "leftovers"

    def __init__(self, be: Backend):
        self.be = be

    # ---------- 还装着的软件 ----------
    def _installed(self):
        be = self.be
        names, dirs = set(), set()

        def add_dir(p):
            if not p:
                return
            p = be.expand(str(p)).strip().strip('"').rstrip("\\").lower()
            if re.match(r"^[a-z]:\\", p):
                dirs.add(p)

        def add_cmd(cmd):
            exe = extract_path(be.expand(str(cmd or "")))
            if exe:
                add_dir(exe.rsplit("\\", 1)[0])

        for root in UNINSTALL_ROOTS:
            for sk in be.reg_subkeys(root):
                v = {k.lower(): d for k, (_, d) in be.reg_values(f"{root}\\{sk}").items()}
                for n in (v.get("displayname"), v.get("publisher"), sk):
                    if n and not str(n).startswith("{"):
                        names.add(str(n))
                add_dir(v.get("installlocation"))
                add_cmd(v.get("displayicon", "").split(",")[0] if isinstance(v.get("displayicon"), str) else "")
                add_cmd(v.get("uninstallstring"))
        for root in APP_PATHS:
            for sk in be.reg_subkeys(root):
                add_cmd(be.reg_get(f"{root}\\{sk}", ""))
        for k in RUN_KEYS:
            for _, (_, d) in be.reg_values(k).items():
                add_cmd(d)
        for sk in be.reg_subkeys(SERVICES):
            add_cmd(be.reg_get(f"{SERVICES}\\{sk}", "ImagePath"))
        # 没写卸载记录的软件（很多按用户安装的软件、绿色软件）：开始菜单里有快捷方式、
        # 或者装在 %LOCALAPPDATA%\\Programs 下，也算还装着
        for sm in START_MENUS:
            hp = be.host_path(be.expand(sm))
            if not os.path.isdir(hp):
                continue
            for dp, dns, fns in os.walk(hp):
                for n in dns + [f[:-4] for f in fns if f.lower().endswith((".lnk", ".url"))]:
                    names.add(n)
        lp = be.host_path(be.expand("%LOCALAPPDATA%\\Programs"))
        if os.path.isdir(lp):
            names.update(os.listdir(lp))
        norms = {_norm(n) for n in names if len(_norm(n)) >= 3}
        # 还在用的程序路径上的每一级文件夹名（D:\Program Files (x86)\Tencent\WeMeet → tencent、wemeet）：
        # 厂商文件夹下的软件装在别的盘时，C 盘同名的厂商文件夹也不能当残留
        for d in dirs:
            for comp in d.split("\\")[1:]:
                c = _norm(comp)
                if len(c) >= 3 and c not in GENERIC_DIRS:
                    norms.add(c)
        firsts = {w for n in names for w in _words(n)[:1]}
        return norms, firsts, dirs

    def _matches(self, name, norms, firsts):
        n = _norm(name)
        if len(n) < 3 or n in WHITELIST or n.startswith(("windows", "regid")) or n.startswith("microsoft"):
            return True
        if any(n in x or x in n for x in norms):
            return True
        w = _words(name)
        return bool(w) and w[0] in firsts

    # ---------- 扫描 ----------
    def _folder_stats(self, hp):
        size, has_exe, newest = 0, False, 0.0
        for dp, dns, fns in os.walk(hp):
            dns[:] = [d for d in dns if not os.path.islink(os.path.join(dp, d))]
            for fn in fns:
                fp = os.path.join(dp, fn)
                try:
                    st = os.lstat(fp)
                except OSError:
                    continue
                size += st.st_size
                newest = max(newest, st.st_mtime)
                if fn.lower().endswith((".exe", ".com", ".dll", ".sys", ".ocx", ".msi", ".jar")):
                    has_exe = True
        return size, has_exe, newest

    def scan(self) -> list[Finding]:
        be = self.be
        progress.set_text(tr("modules.leftovers.8"))
        with progress.span(0, 0.3):
            norms, firsts, dirs = self._installed()
        progress.set_text(tr("modules.leftovers.9"))
        out, seen = [], set()
        now = time.time()
        with progress.span(0.3, 0.75):
            for root in progress.track(FOLDER_ROOTS, detail=lambda r: ROOT_LABEL[r]):
                wroot = be.expand(root)
                if wroot.lower() in seen:
                    continue
                seen.add(wroot.lower())
                hroot = be.host_path(wroot)
                if not os.path.isdir(hroot):
                    continue
                for fn in sorted(os.listdir(hroot)):
                    hp = os.path.join(hroot, fn)
                    if not os.path.isdir(hp) or os.path.islink(hp) or fn.startswith((".", "$")):
                        continue
                    wp = f"{wroot}\\{fn}"
                    lw = wp.lower()
                    if any(d == lw or d.startswith(lw + "\\") or lw.startswith(d + "\\") for d in dirs):
                        continue  # 已装软件或启动项、服务还在用这个目录
                    if self._matches(fn, norms, firsts):
                        continue
                    size, has_exe, newest = self._folder_stats(hp)
                    recent = newest and now - newest < HOLD_DAYS * 86400
                    userdata = root in USERDATA_ROOTS
                    if has_exe:
                        risk, sel, why = "high", False, tr("modules.leftovers.10")
                    elif recent:
                        risk, sel, why = "medium", False, tr("modules.leftovers.11", HOLD_DAYS)
                    elif userdata and (size > USERDATA_MAX or (newest and now - newest < USERDATA_HOLD_DAYS * 86400)):
                        risk, sel, why = "medium", False, tr("modules.leftovers.12")
                    else:
                        risk, sel, why = "low", True, tr("modules.leftovers.13")
                    out.append(Finding("leftovers", tr("modules.leftovers.14"), tr("modules.leftovers.15", fn, ROOT_LABEL[root]),
                                       tr("modules.leftovers.16", why), wp, size=size, risk=risk, selected=sel,
                                       extra={"kind": "dir", "size_text": human_size(size)}))
        folder_names = {_norm(f.target.rsplit("\\", 1)[-1]) for f in out if f.selected}
        progress.set_text(tr("modules.leftovers.17"))
        with progress.span(0.75, 1):
            for root in progress.track(REG_ROOTS):
                for sk in be.reg_subkeys(root):
                    if self._matches(sk, norms, firsts):
                        continue
                    key = f"{root}\\{sk}"
                    if root == "HKLM\\SOFTWARE" and sk.lower() == "wow6432node":
                        continue
                    n = self._count(key)
                    # 同名残留文件夹也找到了，更能确定是卸载残留
                    both = _norm(sk) in folder_names
                    out.append(Finding("leftovers", tr("modules.leftovers.18"), tr("modules.leftovers.15", sk, root),
                                       tr("modules.leftovers.19", n) + (tr("modules.leftovers.20") if both else "") +
                                       tr("modules.leftovers.21"), key, risk="low" if both else "medium",
                                       selected=both, extra={"kind": "key", "count": n}))
        return out

    def _save_task(self, tpath, backup_dir):
        """删计划任务前，把它的设置文件存一份（需要时用 schtasks /Create /XML 导回去）。"""
        from .startup import TASKS_DIR
        src = self.be.host_path(TASKS_DIR + tpath)
        if os.path.isfile(src):
            d = os.path.join(backup_dir, "计划任务")
            os.makedirs(d, exist_ok=True)
            with open(src, "rb") as a, open(os.path.join(d, tpath.strip("\\").replace("\\", "_") + ".xml"), "wb") as b:
                b.write(a.read())

    def _count(self, key, depth=0):
        n = len(self.be.reg_values(key))
        if depth < 6:
            for sk in self.be.reg_subkeys(key):
                n += self._count(f"{key}\\{sk}", depth + 1)
        return n

    # ---------- 清理 ----------
    def fix(self, findings, backup_dir=None) -> dict:
        sel = [f for f in findings if f.selected and f.module == "leftovers"]
        keys = [f for f in sel if f.extra.get("kind") in ("key", "regval", "service")]
        bk = RegBackup(self.be, backup_dir) if backup_dir and keys else None
        done, freed, errors = 0, 0, []
        for f in progress.track(sel, tr("modules.leftovers.23"), lambda f: f.title):
            try:
                kind = f.extra.get("kind")
                if kind == "dir":
                    if not os.path.isdir(self.be.host_path(f.target)):
                        continue
                    self.be.recycle(f.target)
                    freed += f.size
                elif kind == "file":
                    if not os.path.isfile(self.be.host_path(f.target)):
                        continue
                    self.be.recycle(f.target)
                elif kind == "regval":
                    if bk:
                        bk.add_value(f.target, f.value)
                    self.be.reg_delete_value(f.target, f.value)
                elif kind == "task":
                    if backup_dir:
                        self._save_task(f.target, backup_dir)
                    self.be.delete_task(f.target)
                elif kind == "service":
                    if bk:
                        bk.add_key(f.target)
                    self.be.delete_service(f.value)
                else:
                    if bk:
                        bk.add_key(f.target)
                    self.be.reg_delete_key(f.target)
                done += 1
            except PermissionError:
                errors.append(tr("modules.leftovers.24", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.leftovers.25", f.title, e))
        return {"done": done, "errors": errors, "backup": bk.write() if bk else None,
                "freed": freed, "freed_text": human_size(freed),
                "note": tr("modules.leftovers.26") if freed else ""}
