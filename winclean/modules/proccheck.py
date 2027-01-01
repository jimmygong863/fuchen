"""进程体检：不做第二个任务管理器，只把值得看的进程挑出来，并说清楚为什么。

查什么：
  - 系统列表里看不到、逐个编号去试却活着的进程（藏起来的）
  - 名字和系统程序一样、位置却不对的；svchost 不是由系统服务管理程序启动的
  - 普通内存里藏着一个完整程序的（常见的注入手法）
  - 程序文件已经不在硬盘上、还在运行的
  - 别家软件的组件（DLL）进了哪些程序
  - 没有数字签名，又在临时目录这类地方，还会开机启动的
单独一条小迹象不算数（很多正常软件没签名），攒够分才标“建议检查”。

分两步：先出不用核对签名的结果，再核对签名（慢）补全。
查不出的：驱动级的隐藏。那种木马连系统接口一起骗，只能用 Defender 脱机扫描。
"""
from __future__ import annotations

import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from .. import progress as _P
from ..backend.base import Backend
from ..common import extract_path
from ..i18n import tr
from .startup import StartupManager
from .unlisted import UnlistedApps

SYS32 = {"svchost.exe", "lsass.exe", "csrss.exe", "services.exe", "winlogon.exe", "smss.exe", "wininit.exe", "dllhost.exe",
         "conhost.exe", "taskhostw.exe", "runtimebroker.exe", "spoolsv.exe", "rundll32.exe", "dwm.exe", "ctfmon.exe", "sihost.exe"}
LOOSE = re.compile(r"\\(temp|tmp|downloads|appdata|programdata|public|\$recycle\.bin)\\", re.I)
STORE = re.compile(r"^[a-z]:\\program files\\windowsapps\\", re.I)
# 这些是“运行别人代码”的程序，加载各处的库是它们的本职，不算别家组件进来了
HOSTS = {"java.exe", "javaw.exe", "python.exe", "pythonw.exe", "node.exe", "dotnet.exe"}
CLEAR = 4                       # 冒充系统、藏起来：正规软件不会这样，电脑体检里要扣分
SUGGEST = 3                     # 攒到几分才标“建议检查”


class ProcCheck:
    def __init__(self, be: Backend):
        self.be = getattr(be, "_b", be)
        self._win = self.be.expand("%WINDIR%").lower().rstrip("\\") + "\\"
        self._apps = UnlistedApps(self.be)
        self.raw: dict = {"procs": [], "hidden": []}
        self.boots: dict[str, list] = {}
        self.sigs: dict[str, dict] = {}
        self._gone: set[str] = set()
        self._case: dict[str, str] = {}
        self.signed = False
        self.at = ""

    def in_windows(self, path: str) -> bool:
        return path.lower().startswith(self._win)

    # ---------- 收集 ----------
    def scan(self) -> None:
        _P.set_text(tr("modules.proccheck.p1"))

        def tick(f, name):
            _P.frac(f * 0.7)
            _P.note(name)
        self.raw = self.be.proc_scan(tick)
        _P.set_text(tr("modules.proccheck.p2"))
        self.boots = {}
        for f in StartupManager(self.be).scan():
            if f.extra.get("kind") in ("run", "folder", "task", "service") and f.extra.get("enabled"):
                exe = (extract_path(self.be.expand(f.detail)) or "").lower()
                if "\\" in exe:
                    self.boots.setdefault(exe, []).append(f)
        self._gone = {e.lower() for e in {p["exe"] for p in self.raw["procs"]} if e and not self.be.exists(e)}
        self.sigs, self.signed = {}, False
        self.at = time.strftime("%H:%M")

    def sign(self) -> None:
        """核对签名：运行的程序，加上进了别家程序的组件。多线程，只读文件。"""
        paths = {p["exe"].lower(): p["exe"] for p in self.raw["procs"] if p["exe"] and not STORE.match(p["exe"])}
        paths.update({m: self._case[m] for m in self._foreign()})
        todo = [p for k, p in paths.items() if k not in self.sigs]

        def one(p):
            try:
                return p.lower(), self.be.signature(p)
            except Exception:  # noqa: BLE001
                return p.lower(), {"state": "unknown", "signer": ""}
        with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as ex:
            self.sigs.update(ex.map(one, todo))
        self.signed = True

    # ---------- 判断 ----------
    def _sig(self, path: str) -> dict:
        if STORE.match(path):
            return {"state": "ok", "signer": ""}          # 商店应用整包签名，文件夹受系统保护
        return self.sigs.get(path.lower(), {"state": "unknown", "signer": ""})

    def _company(self, path: str) -> str:
        return self._sig(path)["signer"] or str(self._apps._info(path).get("company") or "")

    def _home(self, path: str) -> str:
        return (self._apps.root_of(path) or path.rsplit("\\", 1)[0]).lower()

    def _tree(self, path: str) -> str:
        """不在标准程序文件夹里的软件，用盘符下两层当它的地盘：D:\\tools\\某软件\\ 里的 jre、temp 都是它自己的。"""
        low = path.lower()
        parts = low.split("\\")
        if len(parts) < 4 or parts[1] == "users" or any(low.startswith(b.lower() + "\\") for b in self._apps._bases):
            return ""
        return "\\".join(parts[:3]) + "\\"

    def _foreign(self) -> dict[str, set[str]]:
        """{组件文件: 进了哪些程序文件}。Windows、商店、软件自己文件夹里的不算。"""
        out: dict[str, set[str]] = {}
        for p in self.raw["procs"]:
            if not p["exe"] or p["name"].lower() in HOSTS:
                continue
            home = (self._home(p["exe"]) + "\\", self._tree(p["exe"]) or "\0")
            for m in p["modules"]:
                low = m.lower()
                if low == p["exe"].lower() or low.startswith((self._win, *home)) or STORE.match(m):
                    continue
                out.setdefault(low, set()).add(p["exe"])
                self._case[low] = m
        return out

    def _marks(self, p: dict, byid: dict) -> list[tuple[int, str]]:
        """这个进程的迹象：[(分数, 说明)]"""
        exe, low, out = p["exe"], p["exe"].lower(), []
        name = low.rsplit("\\", 1)[-1]
        folder = low.rsplit("\\", 1)[0] + "\\"
        if name in SYS32 and folder not in (self._win + "system32\\", self._win + "syswow64\\") or \
                name == "explorer.exe" and folder not in (self._win, self._win + "syswow64\\"):
            out.append((CLEAR, tr("modules.proccheck.fake", name)))
        par = byid.get(p["ppid"])
        if name == "svchost.exe" and not out and par and par["start"] <= p["start"] and par["name"].lower() != "services.exe":
            out.append((CLEAR, tr("modules.proccheck.parent", par["name"])))
        if p["inmem"]:
            out.append((3, tr("modules.proccheck.inmem")))
        if low in self._gone:
            out.append((2, tr("modules.proccheck.gone")))
        st = self._sig(exe)["state"]
        if st == "changed":
            out.append((3, tr("modules.proccheck.changed")))
        elif st in ("none", "bad"):
            out.append((1, tr("modules.proccheck.nosig" if st == "none" else "modules.proccheck.badsig")))
        if st in ("none", "bad", "missing"):               # 签名有效的，放在哪、是否自启动都不算迹象
            if LOOSE.search(low):
                out.append((1, tr("modules.proccheck.loose")))
            if low in self.boots:
                out.append((1, tr("modules.proccheck.boot")))
        return out

    def _programs(self) -> list[dict]:
        byid = {p["pid"]: p for p in self.raw["procs"]}
        rows: dict[str, dict] = {}
        for p in self.raw["procs"]:
            if not p["exe"]:
                continue
            k = p["exe"].lower()
            i = self._apps._info(p["exe"])
            x = rows.setdefault(k, {
                "id": k, "kind": "proc", "name": p["name"], "product": str(i.get("product") or ""), "path": p["exe"], "pids": [],
                "by": [], "denied": False, "marks": [], "boot": k in self.boots, "windows": self.in_windows(k),
                "company": self._company(p["exe"]), "sig": self._sig(p["exe"])["state"], "self": k == sys.executable.lower()})
            x["pids"].append(p["pid"])
            x["denied"] = x["denied"] or p["denied"]
            par = byid.get(p["ppid"])
            if par and par["start"] <= p["start"] and par["name"] != p["name"] and par["name"] not in x["by"]:
                x["by"].append(par["name"])
            x["marks"] += [m for m in self._marks(p, byid) if m not in x["marks"]]
        for h in self.raw["hidden"]:
            k = f"pid:{h['pid']}"
            rows[k] = {"id": k, "kind": "hidden", "name": (h["exe"].rsplit("\\", 1)[-1] or tr("modules.proccheck.noname", h["pid"])), "product": "",
                       "path": h["exe"], "pids": [h["pid"]], "by": [], "denied": True, "marks": [(CLEAR, tr("modules.proccheck.hidden"))], "boot": False,
                       "windows": False, "company": "", "sig": "unknown", "self": False}
        return list(rows.values())

    def _parts(self) -> list[dict]:
        """别家组件，按所属软件合成一项。"""
        rows: dict[str, dict] = {}
        for low, into in self._foreign().items():
            m = self._case[low]
            s, who = self._sig(m), self._company(m)
            if s["state"] in ("ok", "unknown") and who.lower().startswith("microsoft"):
                continue
            good = s["state"] in ("ok", "unknown")
            if good:                                                  # 同一家的软件互相用，不算别家
                own = str(self._apps._info(m).get("company") or "")
                into = {e for e in into if not (own and self._apps._info(e).get("company") == own or
                                                s["signer"] and self._sig(e)["signer"] == s["signer"])}
            else:                                                     # 程序自己都没签名，带个没签名的组件不说明什么
                into = {e for e in into if self._sig(e)["state"] in ("ok", "unknown")}
            if not into:
                continue
            into = {e.rsplit("\\", 1)[-1] for e in into}
            home = self._apps.root_of(m) or m.rsplit("\\", 1)[0]
            prod = str(self._apps._info(m).get("product") or "")
            base = next((b for b in self._apps._bases if home.lower().startswith(b.lower() + "\\")), "")
            # 签名有效的合并：标准位置按软件文件夹，别处按厂商和产品；没签名的单独列，不混在同一软件的好组件里
            k = "dll:" + ((f"{who}|{prod}" if who and prod and not base else home) if good else m).lower()
            x = rows.setdefault(k, {"id": k, "kind": "part", "name": "", "product": "", "path": home if good else m, "files": [], "into": set(),
                                    "company": who, "sig": s["state"], "marks": [], "pids": [], "by": [], "boot": False,
                                    "denied": False, "windows": False, "self": False})
            x["files"].append(m)
            x.setdefault("prods", set()).add(prod)
            x["into"] |= into
            x["name"] = prod if prod and len(x["prods"]) == 1 else home[len(base) + 1:] if base else home.rsplit("\\", 1)[-1]
            x["company"] = x["company"] or who
            if s["state"] == "changed":
                x["marks"].append((3, tr("modules.proccheck.changed")))
            elif s["state"] in ("none", "bad", "missing"):
                x["marks"].append((1, tr("modules.proccheck.nosig" if s["state"] == "none" else "modules.proccheck.badsig")))
                if LOOSE.search(m):
                    x["marks"].append((2, tr("modules.proccheck.loose")))
        for x in rows.values():
            x.pop("prods")
            x["into"] = sorted(x["into"], key=str.lower)
        return sorted(rows.values(), key=lambda x: -len(x["into"]))

    def view(self) -> dict:
        check, parts, rest = [], [], []
        for x in self._programs() + self._parts():
            score = sum(n for n, _t in x["marks"])
            x["clear"] = any(n >= CLEAR for n, _t in x["marks"])
            x["why"] = [t for _n, t in x.pop("marks")]
            own = not x["windows"] and not x["self"] and x["kind"] != "part"
            x["can_end"] = own
            x["can_boot_off"] = own and x["boot"]
            (check if score >= SUGGEST else parts if x["kind"] == "part" else rest).append(x)
        rest.sort(key=lambda x: (x["windows"], not x["why"], x["name"].lower()))
        return {"check": check, "parts": parts, "rest": rest, "signed": self.signed, "at": self.at,
                "total": len(self.raw["procs"]) + len(self.raw["hidden"]),
                "denied": sum(1 for p in self.raw["procs"] if p["denied"])}

    # ---------- 处理 ----------
    def _row(self, rid: str) -> dict:
        v = self.view()
        x = next((x for g in ("check", "parts", "rest") for x in v[g] if x["id"] == rid), None)
        if not x:
            raise ValueError(tr("modules.proccheck.lost"))
        return x

    def end(self, rid: str) -> dict:
        """结束这个程序的所有进程。编号可能已经换了主人，所以动手前再核对一次程序文件。"""
        x = self._row(rid)
        if not x["can_end"]:
            raise ValueError(tr("modules.proccheck.sys"))
        errors, n = [], 0
        if x["kind"] == "hidden":
            pids = x["pids"]
        else:
            pids = [p["pid"] for p in self.be.processes() if str(p.get("exe") or "").lower() == rid]
        for pid in pids:
            try:
                self.be.end_process(pid)
                n += 1
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
        return {"done": n, "errors": errors}

    def boot_off(self, rid: str, backup_dir: str) -> dict:
        x = self._row(rid)
        if not x["can_boot_off"]:
            raise ValueError(tr("modules.proccheck.sys"))
        fs = self.boots[rid]
        for f in fs:
            f.selected = True
        r = StartupManager(self.be).fix(fs, backup_dir)
        if not r.get("errors"):
            self.boots.pop(rid, None)
        return r
