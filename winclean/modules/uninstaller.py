"""软件卸载：列出已装软件 → 运行软件自己的卸载程序 → 卸完只找这个软件留下的残留。

做法和常见清理软件一样，但更小心：
- 卸载一律用软件自带的卸载程序（MSI 软件用 msiexec /x），拂尘不自己去删程序文件；
- 卸载程序在它自己的窗口里运行，用户按它的提示操作；拂尘只在旁边等它结束；
- 等卸载记录从注册表里消失，才算卸完；卸载窗口关了但记录还在（多半是用户点了取消），
  不猜，让用户自己说；
- 卸完再找残留：用“卸载残留”的同一套判断（别的已装软件还在用的目录绝不报），
  再只留下名字和这个软件对得上的；程序目录默认勾选，AppData 里的设置和资料默认不勾选；
  文件夹进回收站、注册表先备份，都能找回；
- 卸载程序已经丢失的，可以“清除记录和残留”：卸载记录先备份再删。
- 卸得更彻底：再找指向这个软件、但程序已经没了的快捷方式（开始菜单、桌面、任务栏）、
  开机启动项、计划任务、服务。只认“指向的程序已经不存在、而且路径是这个软件的”，
  快捷方式进回收站，启动项和服务先备份注册表，计划任务先存一份设置。
"""
from __future__ import annotations

from ..i18n import tr

import os
import re

from ..backend.base import Backend
from ..common import Finding, RegBackup, extract_path, human_size, path_exists
from .leftovers import LeftoverFinder, _norm, _words, ROOT_LABEL
from .registry import UNINSTALL_ROOTS
from .. import progress

# 运行库、驱动这类：很多软件都要用，卸了可能别的软件打不开
RUNTIME = re.compile(r"visual c\+\+|\.net|directx|runtime|redistributable|运行库|驱动|driver|webview2|"
                     r"windows sdk|vcredist|java\(tm\)|python \d|chipset|芯片组", re.I)
UPDATE_TYPES = {"update", "hotfix", "security update", "service pack"}
BIG_VENDORS = {"microsoft", "microsoftcorporation", "windows", "google", "googlellc", "apple", "adobe", "intel",
               "amd", "nvidia", "tencent", tr("modules.uninstaller.1"), "baidu", tr("modules.uninstaller.2"), "alibaba", tr("modules.uninstaller.3"), "realtek", "lenovo", tr("modules.uninstaller.4"),
               "hp", "dell", "huawei", tr("modules.uninstaller.5"), "visual", "update", "setup", "installer", "driver",
               "application", "app", "apps", "program", "programs", "client", "current", "bin", "x64", "x86"}
BIG_LEFTOVER = 200 * 1024 * 1024  # 残留文件夹超过这么大就不默认勾选：可能放着用户自己的资料（比如聊天记录）
# 这些文件夹本身（以及 Windows 目录下的一切）绝不当作某个软件的残留
PROTECTED = ["%WINDIR%", "%PROGRAMFILES%", "%PROGRAMFILES(X86)%", "%PROGRAMDATA%", "%USERPROFILE%",
             "%APPDATA%", "%LOCALAPPDATA%", "%PUBLIC%", "%PROGRAMFILES%\\Common Files",
             "%PROGRAMFILES(X86)%\\Common Files", "%PROGRAMDATA%\\Package Cache", "%LOCALAPPDATA%\\Programs",
             "%USERPROFILE%\\Documents", "%USERPROFILE%\\Desktop", "%USERPROFILE%\\Downloads", "C:\\Users"]


def split_cmd(cmd: str) -> tuple[str, str]:
    """把卸载命令拆成（程序, 参数）。"C:\\a b\\u.exe" /S、C:\\a b\\u.exe /S、MsiExec.exe /I{..} 都能拆。"""
    c = (cmd or "").strip()
    if c.startswith('"'):
        j = c.find('"', 1)
        if j > 0:
            return c[1:j], c[j + 1:].strip()
    m = re.match(r"(.+?\.(?:exe|com|bat|cmd))(?:\s+(.*))?$", c, re.I)
    if m:
        return m.group(1), (m.group(2) or "").strip()
    head, _, tail = c.partition(" ")
    return head, tail.strip()


def msi_fix(cmd: str) -> str:
    """MSI 软件的卸载记录常写成 MsiExec.exe /I{GUID}（/I 是“修改/修复”），卸载要用 /X。"""
    return re.sub(r"(?i)(msiexec(?:\.exe)?\s+)/i\s*(\{[0-9a-f-]+\})", r"\1/X\2", cmd or "")


def _clean_name(n: str) -> str:
    n = re.sub(r"\(.*?\)|（.*?）|\bv?\d+(\.\d+)+\b|\bx64\b|\bx86\b|64[- ]?bit|32[- ]?bit", " ", n or "", flags=re.I)
    return n.strip()


class Uninstaller:
    def __init__(self, be: Backend):
        self.be = be

    # ---------- 已装软件 ----------
    def list(self) -> list[dict]:
        be, out, seen = self.be, [], set()
        roots = list(progress.track(UNINSTALL_ROOTS, tr("modules.uninstaller.6")))
        for root in roots:
            for sk in be.reg_subkeys(root):
                key = f"{root}\\{sk}"
                v = {k.lower(): d for k, (_, d) in be.reg_values(key).items()}
                name = str(v.get("displayname") or "").strip()
                if not name:
                    continue
                if v.get("systemcomponent") == 1 or v.get("parentkeyname") or \
                        str(v.get("releasetype") or "").lower() in UPDATE_TYPES or re.fullmatch(r"KB\d{6,}", sk):
                    continue  # 系统组件、补丁：和“设置 → 应用”里一样不显示
                ver = str(v.get("displayversion") or "")
                dup = (name.lower(), ver)
                if dup in seen:
                    continue
                seen.add(dup)
                cmd = str(v.get("uninstallstring") or "")
                quiet = str(v.get("quietuninstallstring") or "")
                msi = v.get("windowsinstaller") == 1 or "msiexec" in cmd.lower()
                exe = split_cmd(be.expand(cmd))[0] if cmd else ""
                broken = not cmd or (not msi and bool(exe) and "\\" in exe and not be.exists(exe))
                d = str(v.get("installdate") or "")
                date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if re.fullmatch(r"\d{8}", d) else ""
                size = v.get("estimatedsize") if isinstance(v.get("estimatedsize"), int) else 0
                inst = be.expand(str(v.get("installlocation") or "")).strip().strip('"').rstrip("\\")
                loc = inst
                if not loc and exe and "\\" in exe and not msi:
                    loc = exe.rsplit("\\", 1)[0]  # 只用来“打开所在文件夹”，不当作安装目录去清理
                out.append({"key": key, "name": name, "publisher": str(v.get("publisher") or ""),
                            "version": ver, "date": date, "size": size * 1024,
                            "size_text": human_size(size * 1024) if size else "",
                            "location": loc if loc and be.exists(loc) else "",
                            "install_location": inst if inst and be.exists(inst) else "",
                            "msi": msi, "broken": broken, "no_remove": v.get("noremove") == 1,
                            "runtime": bool(RUNTIME.search(name)),
                            "per_user": root.startswith("HKCU"), "quiet": bool(quiet)})
        out.sort(key=lambda x: x["name"].lower())
        return out

    def info(self, key: str) -> dict | None:
        return next((x for x in self.list() if x["key"].lower() == key.lower()), None)

    def command(self, key: str) -> str:
        cmd = str(self.be.reg_get(key, "UninstallString", "") or "")
        return msi_fix(self.be.expand(cmd))

    def installed(self, key: str) -> bool:
        return self.be.reg_key_exists(key)

    # ---------- 卸载程序丢了：清除卸载记录 ----------
    def remove_entry(self, key: str, backup_dir: str) -> str:
        bk = RegBackup(self.be, backup_dir)
        bk.add_key(key)
        path = bk.write()
        self.be.reg_delete_key(key)
        return path

    # ---------- 卸完：只找这个软件的残留 ----------
    def _targets(self, info: dict) -> set[str]:
        sk = info["key"].rsplit("\\", 1)[-1]
        names = [info["name"]]
        if not sk.startswith("{"):
            names.append(sk)
        if info.get("install_location"):
            names.append(info["install_location"].rsplit("\\", 1)[-1])
        ts = set()
        for n in names:
            c = _clean_name(n)
            t = _norm(c)
            if len(t) >= 3:
                ts.add(t)
            w = _words(c)
            if w and len(w[0]) >= 4:
                ts.add(_norm(w[0]))
        pub = _norm(_clean_name(info.get("publisher", "")))
        if len(pub) >= 4:
            ts.add(pub)
        return ts

    @staticmethod
    def _hit(name: str, ts: set[str]) -> bool:
        m = _norm(name)
        return any(m == t or (len(m) >= 4 and len(t) >= 4 and (m in t or t in m)) for t in ts)

    def leftovers(self, info: dict) -> list[Finding]:
        """卸完以后：这个软件留下的文件夹和注册表。别的软件还在用的一律不报。"""
        ts = self._targets(info)
        out = []
        prot = self._protected()
        for f in LeftoverFinder(self.be).scan():
            base = f.target.rsplit("\\", 1)[-1]
            if not self._hit(base, ts) or (f.extra.get("kind") == "dir" and not self._safe_dir(f.target, prot)):
                continue
            kind = f.extra.get("kind")
            userdata = kind == "dir" and any(f.title.endswith(tr("modules.uninstaller.7", ROOT_LABEL[r])) for r in ("%APPDATA%", "%LOCALAPPDATA%"))
            if kind == "dir" and not userdata:
                f.selected, f.risk = True, "low"
                f.detail = tr("modules.uninstaller.8", info['name'])
            elif kind == "dir":
                f.selected, f.risk = False, "medium"
                f.detail = tr("modules.uninstaller.9", info['name'])
            else:
                f.selected, f.risk = True, "low"
                f.detail = tr("modules.uninstaller.10", info['name'])
            out.append(f)
        # 安装目录（只认卸载记录里写的，不用卸载程序所在目录去猜）：还在就单独列出来
        loc = info.get("install_location") or ""
        have = {f.target.lower() for f in out}
        if loc and self._safe_dir(loc, prot) and loc.lower() not in have and self.be.exists(loc):
            hp = self.be.host_path(loc)
            size = sum(os.path.getsize(os.path.join(dp, fn)) for dp, _, fns in os.walk(hp) for fn in fns
                       if os.path.isfile(os.path.join(dp, fn)))
            if not self._other_owner(loc, info):
                out.insert(0, Finding("leftovers", tr("modules.uninstaller.11"), tr("modules.uninstaller.12", loc.rsplit(chr(92), 1)[-1]),
                                      tr("modules.uninstaller.13", info['name']),
                                      loc, size=size, risk="low", selected=True,
                                      extra={"kind": "dir", "size_text": human_size(size)}))
        out += self._traces(info, self._trace_tokens(info), loc if self._safe_dir(loc, prot) else "")
        for f in out:  # 很大的文件夹可能有用户自己的资料：不默认勾选
            if f.extra.get("kind") == "dir" and f.size > BIG_LEFTOVER and f.selected:
                f.selected, f.risk = False, "medium"
                f.detail = (tr("modules.uninstaller.14", info['name'], human_size(f.size)))
        return out

    # ---------- 卸得更彻底：失效的快捷方式、启动项、计划任务、服务 ----------
    def _mine(self, path: str, ts: set[str], loc: str) -> bool:
        """这个路径指向的程序已经没了，而且路径是这个软件的（在它的安装目录里，或者某一层文件夹/文件名对得上）。"""
        if not path or path_exists(self.be, path) is not False:
            return False
        p = self.be.expand(path)
        low = p.lower()
        if loc and low.startswith(loc.lower().rstrip("\\") + "\\"):
            return True
        parts = [x for x in re.split(r"[\\/]", p)[1:] if x]
        if parts:
            parts[-1] = os.path.splitext(parts[-1])[0]
        generic = {"program files", "program files (x86)", "programdata", "users", "appdata", "roaming", "local",
                   "windows", "system32", "common files", "bin"}
        return any(self._hit_strict(x, ts) for x in parts if x.lower() not in generic)

    @staticmethod
    def _hit_strict(name: str, ts: set[str]) -> bool:
        """只认“这一层名字里包含这个软件的名字”，不反过来（setup、installer 这种词会被很多软件名包含）。"""
        m = _norm(name)
        return any(m == t or (len(t) >= 5 and t in m) for t in ts)

    def _trace_tokens(self, info: dict) -> set[str]:
        """找快捷方式、启动项用的名字：不用发行商，去掉微软、谷歌这种一家出很多软件的名字。"""
        pub = _norm(_clean_name(info.get("publisher", "")))
        return {t for t in self._targets(info) if t != pub and t not in BIG_VENDORS}

    def _traces(self, info: dict, ts: set[str], loc: str) -> list[Finding]:
        from .startup import RUN_SOURCES, TASKS_DIR, parse_lnk, NS
        import xml.etree.ElementTree as ET
        be, name, out = self.be, info["name"], []
        progress.set_text(tr("modules.uninstaller.15", name))
        # 快捷方式
        sysd = be.expand("%SYSTEMDRIVE%") or "C:"
        roots = [(tr("modules.uninstaller.16"), "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs"),
                 (tr("modules.uninstaller.16"), "%PROGRAMDATA%\\Microsoft\\Windows\\Start Menu\\Programs"),
                 (tr("modules.uninstaller.17"), "%USERPROFILE%\\Desktop"), (tr("modules.uninstaller.17"), f"{sysd}\\Users\\Public\\Desktop"),
                 (tr("modules.uninstaller.18"), "%APPDATA%\\Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar"),
                 (tr("modules.uninstaller.18"), "%APPDATA%\\Microsoft\\Internet Explorer\\Quick Launch")]
        seen = set()
        for where, r in roots:
            base = be.expand(r)
            hp = be.host_path(base)
            if not os.path.isdir(hp):
                continue
            deep = where == tr("modules.uninstaller.16")
            for dp, dns, fns in os.walk(hp):
                if not deep:
                    dns[:] = []
                rel = os.path.relpath(dp, hp)
                folder = base if rel == "." else base + "\\" + rel.replace(os.sep, "\\")
                for fn in fns:
                    if not fn.lower().endswith(".lnk"):
                        continue
                    wp = folder + "\\" + fn
                    if wp.lower() in seen:
                        continue
                    lk = parse_lnk(os.path.join(dp, fn))
                    tgt = lk and lk.get("target")
                    if tgt and self._mine(tgt, ts, loc):
                        seen.add(wp.lower())
                        out.append(Finding("leftovers", tr("modules.uninstaller.19"), tr("modules.uninstaller.20", fn[:-4], where),
                                           tr("modules.uninstaller.21", tgt),
                                           wp, risk="low", selected=True, extra={"kind": "file"}))
        # 开始菜单里这个软件自己的文件夹：里面只剩失效的快捷方式、网址、说明，就整个删掉
        for r in roots[:2]:
            base = be.expand(r[1])
            hp = be.host_path(base)
            if not os.path.isdir(hp):
                continue
            for d in os.listdir(hp):
                full = os.path.join(hp, d)
                if not os.path.isdir(full) or not self._hit_strict(d, ts):
                    continue
                wd = base + "\\" + d
                dead = {x.target.lower() for x in out if x.target.lower().startswith(wd.lower() + "\\")}
                keep_ext = (".url", ".ini", ".txt", ".chm", ".pdf", ".html")
                ok = bool(dead)
                for dp, _, fns in os.walk(full):
                    for fn in fns:
                        wp = (base + "\\" + os.path.relpath(os.path.join(dp, fn), hp).replace(os.sep, "\\")).lower()
                        if wp not in dead and not fn.lower().endswith(keep_ext):
                            ok = False
                if ok:
                    out = [x for x in out if not x.target.lower().startswith(wd.lower() + "\\")]
                    out.append(Finding("leftovers", tr("modules.uninstaller.19"), tr("modules.uninstaller.22", d),
                                       tr("modules.uninstaller.23", name),
                                       wd, risk="low", selected=True, extra={"kind": "dir", "size_text": ""}))
        # 开机启动项
        for label, key, _sa, _once in RUN_SOURCES:
            for vn, (_, data) in be.reg_values(key).items():
                p = extract_path(str(data))
                if p and self._mine(p, ts, loc):
                    out.append(Finding("leftovers", tr("modules.uninstaller.24"), vn,
                                       tr("modules.uninstaller.25", p),
                                       key, value=vn, risk="low", selected=True, extra={"kind": "regval"}))
        # 计划任务
        troot = be.host_path(TASKS_DIR)
        if os.path.isdir(troot):
            for dp, _, fns in os.walk(troot):
                for fn in fns:
                    rel = os.path.relpath(os.path.join(dp, fn), troot).replace(os.sep, "\\")
                    if rel.lower().startswith("microsoft\\"):
                        continue
                    try:
                        ex = ET.parse(os.path.join(dp, fn)).getroot().find("t:Actions/t:Exec", NS)
                    except (ET.ParseError, OSError):
                        continue
                    cmd = (ex.findtext("t:Command", "", NS) if ex is not None else "").strip().strip('"')
                    if cmd and self._mine(cmd, ts, loc):
                        out.append(Finding("leftovers", tr("modules.uninstaller.26"), "\\" + rel,
                                           tr("modules.uninstaller.27", cmd),
                                           "\\" + rel, risk="low", selected=True, extra={"kind": "task"}))
        # 服务
        svc = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
        for sk in be.reg_subkeys(svc):
            img = be.reg_get(f"{svc}\\{sk}", "ImagePath")
            p = extract_path(str(img or ""))
            if p and self._mine(p, ts, loc):
                dn = be.reg_get(f"{svc}\\{sk}", "DisplayName") or sk
                out.append(Finding("leftovers", tr("modules.uninstaller.28"), str(dn),
                                   tr("modules.uninstaller.29", p),
                                   f"{svc}\\{sk}", value=sk, risk="low", selected=True, extra={"kind": "service"}))
        return out

    def _protected(self) -> set[str]:
        return {self.be.expand(p).lower().rstrip("\\") for p in PROTECTED}

    def _safe_dir(self, path: str, prot: set[str]) -> bool:
        """能不能当作残留清理：不是盘符根目录、不是系统和公共文件夹本身、不在 Windows 目录里。"""
        p = (path or "").lower().rstrip("\\")
        if not re.match(r"^[a-z]:\\[^\\]+", p):
            return False  # 盘符根目录、网络路径
        win = self.be.expand("%WINDIR%").lower().rstrip("\\")
        if p == win or p.startswith(win + "\\"):
            return False
        return p not in prot

    def _other_owner(self, loc: str, info: dict) -> bool:
        """安装目录还被别的已装软件用着（装在同一个文件夹里）就不能报。"""
        low = loc.lower().rstrip("\\")
        for x in self.list():
            if x["key"].lower() == info["key"].lower():
                continue
            o = (x.get("location") or "").lower().rstrip("\\")
            if o and (o == low or o.startswith(low + "\\") or low.startswith(o + "\\")):
                return True
        return False
