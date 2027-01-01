"""没在 Windows 里登记卸载信息的软件（很多输入法、绿色软件、捆绑软件）。

“设置 → 应用”和软件卸载列表只认卸载记录，没登记的两边都看不到。但它们总会在别处留下线索：
  正在运行的进程、开机启动（启动项、计划任务、服务）、开始菜单和桌面图标、输入法登记、程序文件夹。
按软件所在的文件夹把线索合成一项，再去掉：登记过的（按安装目录或名字对上）、Windows 和微软自带的、
应用商店的、开发环境里的、拂尘自己。没登记不等于有问题，所以只说“凭什么找到的”，不下结论。

处理：有自带卸载程序就运行它；没有的，只有装在标准程序文件夹里的才能移除
（停运行、关自启动、图标和文件夹进回收站、输入法登记先备份再删）。放在别处的只列出，不删。
"""
from __future__ import annotations

import os
import re
import sys

from .. import progress as _P
from ..backend.base import Backend
from ..common import RegBackup, extract_path, human_size
from ..i18n import tr
from .leftovers import GENERIC_DIRS, START_MENUS, WHITELIST, _norm
from .registry import UNINSTALL_ROOTS
from .startup import StartupManager, parse_lnk
from .uninstaller import PROTECTED, _clean_name

KBD = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Keyboard Layouts"
PRELOAD, SUBST = "HKCU\\Keyboard Layout\\Preload", "HKCU\\Keyboard Layout\\Substitutes"
TIP = "HKLM\\SOFTWARE\\Microsoft\\CTF\\TIP"
CLSID = ("HKLM\\SOFTWARE\\Classes\\CLSID", "HKLM\\SOFTWARE\\Classes\\WOW6432Node\\CLSID")
# 微软自带的老式输入法文件；键盘布局一律是 kbd*.dll
MS_IME = re.compile(r"^(kbd.*|imjp.*|imkr.*|imtc.*|imsc.*|imech.*|pintlgnt\.ime|tintlgnt\.ime|msctf.*|input\.dll|msscip.*|wxpye\.ime)$", re.I)
UNINST = re.compile(r"^(unins\w*|uninst\w*|uninstall.*|卸载.*)\.exe$", re.I)
UN_NAME = re.compile(r"卸载|uninstall|remove ", re.I)
# 路径里不代表软件名字的一层：bin、x64、版本号……
SUB = re.compile(r"^(bin|x64|x86|win32|win64|app|apps|application|program|core|current|release|resources|lib|office\d+|app-.*|v?\d+(\.\d+)*)$", re.I)
SKIP = re.compile(r"\\(windowsapps|\.?venv|node_modules|site-packages|package cache|packages|temp|tmp|\$recycle\.bin|_mei\w+)\\", re.I)
LINK = re.compile(r"(\.exe)?( ?- ?(快捷方式|shortcut).*)?$", re.I)          # “xx.exe - 快捷方式” → “xx”
DATA = re.compile(r"\\(appdata|programdata)\\|\\\.[^\\]+\\", re.I)                 # 软件放数据的地方
WHY = ("ime", "run", "boot", "menu", "folder")
APP_BASES = ["%LOCALAPPDATA%\\Programs", "%LOCALAPPDATA%", "%APPDATA%", "%PROGRAMDATA%"]


class UnlistedApps:
    def __init__(self, be: Backend):
        self.be = be
        self._win = be.expand("%WINDIR%").lower().rstrip("\\")
        try:
            drives = [d.rstrip("\\") for d in be.fixed_drives()]
        except Exception:  # noqa: BLE001
            drives = []
        self._pf = [f"{d}\\{n}" for d in dict.fromkeys(["C:", "D:"] + drives) for n in ("Program Files (x86)", "Program Files")]
        self._bases = sorted(self._pf + [be.expand(b) for b in APP_BASES], key=len, reverse=True)
        self._shared = {be.expand(p).lower().rstrip("\\") for p in PROTECTED} | {b.lower() for b in self._bases}
        self._infos: dict[str, dict] = {}

    # ---------- 小工具 ----------
    def _ls(self, folder: str) -> list[str]:
        try:
            return os.listdir(self.be.host_path(folder))
        except OSError:
            return []

    def _isdir(self, path: str) -> bool:
        return os.path.isdir(self.be.host_path(path))

    def _info(self, exe: str) -> dict:
        k = exe.lower()
        if k not in self._infos:
            try:
                i = self.be.file_info(exe) or {}
                self._infos[k] = {n: "" if str(v).upper().startswith("TODO") else v for n, v in i.items()}   # 开发者没填的占位文字
            except Exception:  # noqa: BLE001
                self._infos[k] = {}
        return self._infos[k]

    def _system(self, path: str) -> bool:
        """Windows、微软自带、应用商店、开发环境、拂尘自己：都不算。"""
        p = path.lower()
        if p.startswith(self._win + "\\") or SKIP.search(p):
            return True
        for b in self._bases:
            if p.startswith(b.lower() + "\\"):
                first = p[len(b) + 1:].split("\\")[0]
                if first.startswith(("windows", "microsoft", "internet explorer")):
                    return True
                break
        if p == sys.executable.lower():
            return True
        i = self._info(path)
        return str(i.get("company", "")).lower().startswith("microsoft") or i.get("product") == "拂尘"

    def root_of(self, exe: str) -> str:
        """程序属于哪个软件文件夹；说不清（直接放在桌面、下载、盘符根目录）时返回空。"""
        for b in self._bases:
            if not exe.lower().startswith(b.lower() + "\\"):
                continue
            rest = exe[len(b) + 1:].split("\\")[:-1]
            if not rest:
                return ""
            n = 1
            if _norm(rest[0]) == "commonfiles":
                n = 2
            elif len(rest) > 1 and not SUB.match(rest[1]) and \
                    not any(f.lower().endswith((".exe", ".dll")) for f in self._ls(f"{b}\\{rest[0]}")):
                n = 2                       # 第一层只是厂商名：Tencent\WeMeet
            return f"{b}\\" + "\\".join(rest[:n]) if len(rest) >= n else ""
        parts = exe.split("\\")[:-1]
        while len(parts) > 2 and SUB.match(parts[-1]):
            parts.pop()
        folder = "\\".join(parts)
        return "" if len(parts) < 2 or folder.lower() in self._shared else folder

    # ---------- 登记过的 ----------
    def _registered(self):
        be, names, dirs = self.be, set(), set()

        def add(p):
            p = be.expand(str(p or "")).strip().strip('"').rstrip("\\").lower()
            if re.match(r"^[a-z]:\\.", p) and p not in self._shared and not p.startswith(self._win) and "\\package cache" not in p:
                dirs.add(p)
        for root in UNINSTALL_ROOTS:
            for sk in be.reg_subkeys(root):
                v = {k.lower(): d for k, (_, d) in be.reg_values(f"{root}\\{sk}").items()}
                if not v.get("displayname"):
                    continue
                names.add(_norm(_clean_name(str(v["displayname"]))))
                add(v.get("installlocation"))
                for c in (str(v.get("displayicon") or "").rsplit(",", 1)[0], v.get("uninstallstring")):
                    exe = extract_path(be.expand(str(c or "")))
                    if exe and "\\" in exe:
                        add(exe.rsplit("\\", 1)[0])
        return {n for n in names if len(n) >= 3}, dirs

    @staticmethod
    def _covered(x: dict, names: set, dirs: set) -> bool:
        where = (x["root"] or x["exe"]).lower()
        if any(where == d or where.startswith(d + "\\") or d.startswith(where + "\\") for d in dirs):
            return True
        for n in {_norm(_clean_name(n)) for n in x["names"]}:
            if n in names:
                return True
            if len(n) >= 4 and any(len(r) >= 4 and (r.startswith(n) or n.startswith(r) or (len(n) >= 5 and n in r)) for r in names):
                return True
        return False

    # ---------- 输入法 ----------
    def _imes(self):
        """(名字, 文件, 老式输入法的登记编号)。新式输入法没有编号。"""
        be = self.be
        for k in be.reg_subkeys(KBD):
            f = str(be.reg_get(f"{KBD}\\{k}", "Layout File", "") or "")
            base = f.rsplit("\\", 1)[-1]
            ime = str(be.reg_get(f"{KBD}\\{k}", "Ime File", "") or "")
            if ime and not MS_IME.match(ime.rsplit("\\", 1)[-1]):
                f = base = ime
            elif not base.lower().endswith(".ime") or MS_IME.match(base):
                continue
            path = be.expand(f) if "\\" in f else be.expand("%WINDIR%") + "\\System32\\" + f
            if str(self._info(path).get("company", "")).lower().startswith("microsoft"):
                continue
            name = str(be.reg_get(f"{KBD}\\{k}", "Layout Text", "") or "") or base
            yield name, path, k
        for c in be.reg_subkeys(TIP):
            dll = next((d for d in (be.reg_get(f"{r}\\{c}\\InprocServer32", "") for r in CLSID) if d), "")
            path = be.expand(str(dll)).strip('"')
            if not path or path.lower().startswith(self._win + "\\") or self._system(path):
                continue
            name = ""
            for lang in be.reg_subkeys(f"{TIP}\\{c}\\LanguageProfile"):
                for p in be.reg_subkeys(f"{TIP}\\{c}\\LanguageProfile\\{lang}"):
                    d = str(be.reg_get(f"{TIP}\\{c}\\LanguageProfile\\{lang}\\{p}", "Description", "") or "")
                    name = name or ("" if d.startswith("@") else d)
            yield name or path.rsplit("\\", 1)[-1], path, ""

    # ---------- 汇总 ----------
    def _shortcuts(self):
        for m in START_MENUS + ["%USERPROFILE%\\Desktop", "%PUBLIC%\\Desktop"]:
            top = self.be.expand(m)
            hp = self.be.host_path(top)
            for dp, _ds, fs in os.walk(hp):
                for f in fs:
                    if f.lower().endswith(".lnk") and "startup" not in dp.lower():
                        try:
                            i = parse_lnk(os.path.join(dp, f))
                        except Exception:  # noqa: BLE001
                            i = None
                        rel = os.path.relpath(dp, hp).replace(os.sep, "\\")
                        if i and i.get("target"):
                            yield f[:-4], self.be.expand(i["target"]), i.get("args") or "", top + ("" if rel == "." else "\\" + rel) + "\\" + f

    def _get(self, apps: dict, exe: str) -> dict:
        root = self.root_of(exe)
        return apps.setdefault((root or exe).lower(), {
            "id": (root or exe).lower(), "root": root, "exe": exe, "names": [], "title": "", "why": set(), "procs": [], "pids": [],
            "boots": [], "links": [], "klids": [], "tip": False, "uninstaller": ""})

    def list(self) -> list[dict]:
        be, apps, up = self.be, {}, {}
        _P.set_text(tr("modules.unlisted.p1"))
        procs = be.processes()
        for p in procs:
            exe = p.get("exe") or ""
            if "\\" not in exe or self._system(exe):
                continue
            x = self._get(apps, exe)
            x["why"].add("run")
            x["pids"].append(p["pid"])
            up[p["pid"]] = p.get("ppid")
            if p["name"] not in x["procs"]:
                x["procs"].append(p["name"])
        _P.set_text(tr("modules.unlisted.p2"))
        for f in StartupManager(be).scan():
            if f.extra.get("kind") not in ("run", "folder", "task", "service") or not f.extra.get("enabled"):
                continue
            exe = extract_path(be.expand(f.detail)) or ""
            if "\\" not in exe or not be.exists(exe) or self._system(exe):
                continue
            x = self._get(apps, exe)
            x["why"].add("boot")
            x["boots"].append(f)
        _P.set_text(tr("modules.unlisted.p3"))
        for name, exe, args, lnk in self._shortcuts():
            if not exe.lower().endswith(".exe") or not be.exists(exe) or self._system(exe):
                continue
            x = self._get(apps, exe)
            x["links"].append(lnk)
            if UN_NAME.search(name):
                x["uninstaller"] = f'"{exe}" {args}'.strip()
            else:
                x["why"].add("menu")
                x["title"] = x["title"] or LINK.sub("", name) or name
        for base in self._pf + [be.expand("%LOCALAPPDATA%\\Programs")]:
            for n in self._ls(base):
                d = f"{base}\\{n}"
                if _norm(n) in WHITELIST | GENERIC_DIRS or not self._isdir(d) or any(k == d.lower() or k.startswith(d.lower() + "\\") for k in apps):
                    continue
                exe = self._main_exe(d)
                if exe and not self._system(exe):
                    self._get(apps, exe)["why"].add("folder")
        for name, path, klid in self._imes():
            exe = path
            if path.lower().startswith(self._win + "\\"):       # 文件在 System32：看是不是上面某个软件的
                n = _norm(name)
                own = next((x for x in apps.values() if any(len(_norm(t)) >= 3 and (_norm(t) in n or n in _norm(t))
                                                            for t in [x["title"], self._info(x["exe"]).get("product", "")] if t)), None)
                x = own or apps.setdefault(path.lower(), {"id": path.lower(), "root": "", "exe": exe, "names": [], "title": name, "why": set(),
                                                          "procs": [], "pids": [], "boots": [], "links": [], "klids": [], "tip": False, "uninstaller": ""})
            else:
                x = self._get(apps, exe)
            x["why"].add("ime")
            x["title"] = name
            if klid:
                x["klids"].append(klid)
            else:
                x["tip"] = True
        names, dirs = self._registered()
        self._merge(apps)
        byid = {p["pid"]: p for p in procs}
        out = []
        for x in apps.values():
            prod = str(self._info(x["exe"]).get("product") or "").strip()
            shell = prod.lower() == "electron"             # 只是套壳工具的名字，不是软件名
            if shell:
                prod = ""
                x["title"] = "" if x["title"].lower() == "electron" else x["title"]
            folder = x["root"].rsplit("\\", 1)[-1] if x["root"] else x["exe"].rsplit("\\", 1)[-1].rsplit(".", 1)[0]
            x["names"] = [n for n in (x["title"], prod, folder) if n]
            if self._covered(x, names, dirs) or self._helper(x, up, byid, names, dirs):
                continue
            if re.fullmatch(r"[0-9a-f]{16,}|[0-9a-f-]{36}", folder, re.I):      # 一串乱码当不了名字
                folder = x["exe"].rsplit("\\", 1)[-1].rsplit(".", 1)[0]
            x["name"] = x["title"] or prod or folder
            if x["why"] == {"folder"} and prod and _norm(folder) not in _norm(prod):
                x["name"] = f"{prod} ({folder})"            # 只靠文件夹找到的，名字取自里面最大的程序，不一定准
            x["company"] = "" if shell else str(self._info(x["exe"]).get("company") or "")
            x["why"] = [w for w in WHY if w in x["why"]]
            if not x["uninstaller"] and x["root"]:
                x["uninstaller"] = self._find_uninstaller(x["root"])
            x["can_remove"] = self._removable(x)
            out.append(x)
        out.sort(key=lambda x: (WHY.index(x["why"][0]) if x["why"] else 9, x["name"].lower()))
        return out

    @staticmethod
    def _merge(apps: dict) -> None:
        """装在别的软件文件夹里的（比如自带的 Java）并进那个软件。"""
        for k in sorted(apps, key=len, reverse=True):
            x = apps[k]
            if x["why"] != {"run"}:
                continue
            o = next((y for y in apps.values() if y is not x and y["root"] and x["exe"].lower().startswith(y["root"].lower() + "\\")), None)
            if o:
                o["why"].add("run")
                o["pids"] += x["pids"]
                o["procs"] += [p for p in x["procs"] if p not in o["procs"]]
                del apps[k]

    def _helper(self, x: dict, up: dict, byid: dict, names: set, dirs: set) -> bool:
        """放在数据文件夹里、由登记过的软件启动的小帮手（比如微信小程序）：属于那个软件，不单列。"""
        if x["why"] != {"run"} or not DATA.search(x["exe"] + "\\"):
            return False
        for pid in x["pids"]:
            p = byid.get(up.get(pid))
            for _ in range(8):
                if not p:
                    break
                exe = p.get("exe") or ""
                if "\\" in exe and not self._system(exe):
                    root = self.root_of(exe)
                    n = [str(self._info(exe).get("product") or ""), root.rsplit("\\", 1)[-1]]
                    if self._covered({"root": root, "exe": exe, "names": [v for v in n if v]}, names, dirs):
                        return True
                p = byid.get(p.get("ppid"))
        return False

    def _main_exe(self, folder: str) -> str:
        """文件夹里最大的 exe（往下最多看一层）。"""
        best = (0, "")
        for d in [folder] + [f"{folder}\\{n}" for n in self._ls(folder)[:60] if self._isdir(f"{folder}\\{n}")]:
            for f in self._ls(d):
                if f.lower().endswith(".exe") and not UNINST.match(f):
                    try:
                        best = max(best, (os.path.getsize(self.be.host_path(f"{d}\\{f}")), f"{d}\\{f}"))
                    except OSError:
                        pass
        return best[1]

    def _find_uninstaller(self, root: str) -> str:
        for d in [root] + [f"{root}\\{n}" for n in self._ls(root)[:60] if self._isdir(f"{root}\\{n}")]:
            for f in sorted(self._ls(d)):
                if UNINST.match(f):
                    return f'"{d}\\{f}"'
        return ""

    def _removable(self, x: dict) -> bool:
        """只有装在标准程序文件夹里的才能整个移除；别处的文件夹里可能还有用户自己的东西。"""
        r = x["root"].lower()
        bases = [b.lower() for b in self._pf + [self.be.expand("%LOCALAPPDATA%\\Programs")]]      # AppData 里常有用户资料，不算
        return bool(r) and not x["tip"] and r not in self._shared and "\\common files\\" not in r and \
            any(r.startswith(b + "\\") for b in bases)

    # ---------- 处理 ----------
    def uninstall(self, x: dict) -> None:
        self.be.launch(x["uninstaller"])

    def _ime_off(self, klids: list[str], backup_dir: str) -> str:
        """删掉老式输入法的登记（先备份）。用户的输入法清单里不能一个都不剩。"""
        be, ids = self.be, {k.lower() for k in klids}
        subst = {n.lower(): str(d).lower() for n, (_t, d) in be.reg_values(SUBST).items()}
        pre = {n: str(d).lower() for n, (_t, d) in be.reg_values(PRELOAD).items()}
        mine = [n for n, d in pre.items() if subst.get(d, d) in ids]
        if mine and len(mine) == len(pre):
            raise RuntimeError(tr("modules.unlisted.last_ime"))
        bk = RegBackup(be, backup_dir)
        for k in klids:
            bk.add_key(f"{KBD}\\{k}")
        gone = [n for n in be.reg_values(SUBST) if subst[n.lower()] in ids]
        for root, ns in ((PRELOAD, mine), (SUBST, gone)):
            for n in ns:
                bk.add_value(root, n)
        path = bk.write()
        for root, ns in ((PRELOAD, mine), (SUBST, gone)):
            for n in ns:
                be.reg_delete_value(root, n)
        for k in klids:
            be.reg_delete_key(f"{KBD}\\{k}")
        return path

    def remove(self, x: dict, backup_dir: str) -> dict:
        if not self._removable(x):
            raise ValueError(tr("modules.unlisted.not_removable"))
        be, errors, backups = self.be, [], []
        if x["klids"]:
            try:
                backups.append(self._ime_off(x["klids"], backup_dir))
            except Exception as e:  # noqa: BLE001  输入法去不掉就什么都不动，免得打不了字
                return {"errors": [str(e)], "backups": [], "done": False}
        for f in x["boots"]:
            f.selected = True
        if x["boots"]:
            r = StartupManager(be).fix(x["boots"], backup_dir)
            errors += r.get("errors") or []
            if r.get("backup"):
                backups.append(r["backup"])
            for f in x["boots"]:
                if f.extra.get("kind") == "service":
                    try:
                        be.stop_service(f.value)
                    except Exception:  # noqa: BLE001  停不下来，下面会直接结束进程
                        pass
        low = x["root"].lower() + "\\"
        for p in be.processes():
            if str(p.get("exe") or "").lower().startswith(low):
                try:
                    be.end_process(p["pid"])
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{p['name']}: {e}")
        done = False
        try:
            be.recycle(x["root"])
            done = not be.exists(x["root"])
        except Exception as e:  # noqa: BLE001
            errors.append(f"{x['root']}: {e}")
        if done:                                   # 文件夹还在就留着图标，用户还能打开它
            for lnk in x["links"]:
                try:
                    be.recycle(lnk)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{lnk}: {e}")
        return {"errors": errors, "backups": [b for b in backups if b], "done": done}


def reason(x: dict) -> str:
    """一句话说清楚凭什么找到它。"""
    out = []
    for w in x["why"]:
        if w == "run":
            out.append(tr("modules.unlisted.why_run", tr("modules.unlisted.sep").join(x["procs"][:3])))
        elif w == "boot":
            out.append(tr("modules.unlisted.why_boot"))
        elif w == "ime":
            out.append(tr("modules.unlisted.why_ime"))
        elif w == "menu":
            out.append(tr("modules.unlisted.why_menu"))
        else:
            out.append(tr("modules.unlisted.why_folder"))
    return tr("modules.unlisted.semi").join(out)


def folder_size(be: Backend, root: str) -> int:
    n = 0
    for dp, _ds, fs in os.walk(be.host_path(root)) if root else ():
        for f in fs:
            try:
                n += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return n


def view(be: Backend, x: dict) -> dict:
    size = folder_size(be, x["root"])
    return {"id": x["id"], "name": x["name"], "company": x["company"], "path": x["root"] or x["exe"], "inside": bool(x["root"]),
            "reason": reason(x), "ime": "ime" in x["why"], "running": "run" in x["why"], "tip": x["tip"],
            "has_uninstaller": bool(x["uninstaller"]), "can_remove": x["can_remove"], "size": size,
            "size_text": human_size(size) if size else ""}
