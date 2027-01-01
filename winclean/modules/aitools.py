"""AI 工具瘦身：大模型、agent 工具占了多少空间，哪些能清、哪些要自己决定、哪些不能动。

规则库（winclean/rules）只说“东西在哪、属于哪一类”；能不能删由这里把关，规则改不了：
对话、任务成果、账号只显示；没在真实电脑上核对过的规则只显示；带凭据、数据库的整项不删；
系统目录不删；不删目录联接，也不进联接里面；软件开着不清；清理前重新核对；一律进回收站，
路径太长进不了回收站的不清（不然 Windows 会改成永久删除）。
"""
from __future__ import annotations

import fnmatch
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .. import progress as _P
from .. import rules as R
from ..backend.base import Backend
from ..common import human_size
from ..i18n import LANG, tr
from .diskspace import on_disk_size
from .registry import UNINSTALL_ROOTS
from .shred import is_protected

DAY = 86400
# 路径里有这样的一层：是用户的对话、记忆、成果或账号
PRIVATE = re.compile(r"^(sessions?|projects?|history|file-history|conversations?|chats?|memory|memories|attachments?|worktrees?|workspaces?|"
                     r"workspacestorage|globalstorage|skills|agents|rules|\.?auth|\.ssh|credentials?|secrets?)$", re.I)
MINE = {"documents", "desktop", "downloads", "pictures", "videos", "music", "onedrive"}        # 用户文件夹里自己的东西
VERSION = re.compile(r"^v?(\d+(?:\.\d+)+)([-+_ ].*)?$", re.I)
# 里面有这样的文件：凭据或数据库，整项不删
SECRET = re.compile(r"^(\.?credentials?(\..*)?|auth\.json|tokens?\.json|\.env|id_(rsa|ed25519|ecdsa)|machine_id|.*\.(vscdb|sqlite3?|kdbx))$", re.I)
# Electron 做的软件：缓存和日志的位置都一样
ELECTRON = [("cache", "cache", ["Cache", "Code Cache", "GPUCache", "DawnCache", "DawnWebGPUCache", "DawnGraphiteCache", "GraphiteDawnCache", "GrShaderCache",
                                "ShaderCache", "CachedData\\*", "Partitions\\*\\Cache", "Partitions\\*\\Code Cache", "Partitions\\*\\GPUCache"], 0),
            ("logs", "log", ["logs\\*"], 7)]
MIN_UNKNOWN = 50 * 2**20
MAX_PATH = 259                                   # 里面最长的路径超过它，就进不了回收站


def say(x) -> str:
    """规则里的文字：字符串，或者 {"zh": …, "en": …}。"""
    return x if isinstance(x, str) else (x or {}).get(LANG) or (x or {}).get("en", "")


class AiTools:
    def __init__(self, be: Backend, book: dict | None = None):
        self.be = getattr(be, "_b", be)
        self.book = book or R.load()
        self._real = getattr(self.be, "name", "") == "windows"
        self._watch = False                       # 量大小时要不要顺便留意里面有什么（按项目看时用）
        self._reset()

    def _reset(self) -> None:
        self._dirs: dict[str, tuple] = {}         # 真实位置（小写）→ (大小, 文件数, 最新时间, 有没有凭据, 里面最长的路径)
        self._installs: list | None = None

    # ---------- 位置 ----------
    def _host(self, p: str) -> str:
        return "\\\\?\\" + p if self._real else self.be.host_path(p)

    def _true(self, p: str) -> str:
        """上级文件夹可能被搬到了别的盘（目录联接）：换成真实位置。"""
        try:
            h = os.path.realpath(self.be.host_path(p))
        except OSError:
            return p
        if self._real:
            return h[4:] if h.startswith("\\\\?\\") else h
        return self.be.win_path(h)

    def _install(self, name: str) -> list[str]:
        if self._installs is None:
            self._installs = []
            for root in UNINSTALL_ROOTS:
                for sk in self.be.reg_subkeys(root):
                    k = root + "\\" + sk
                    n = str(self.be.reg_get(k, "DisplayName") or "").lower()
                    d = str(self.be.reg_get(k, "InstallLocation") or "").strip('" ').rstrip("\\")
                    for v in ("UninstallString", "DisplayIcon"):       # 有的只写了卸载程序或图标的位置
                        m = None if d else re.match(r'^"?([a-zA-Z]:\\[^"]*?)\\[^\\"]+\.(exe|ico)', str(self.be.reg_get(k, v) or ""), re.I)
                        d = m.group(1) if m else d
                    if n and re.match(r"^[a-zA-Z]:\\.", d):
                        self._installs.append((n, d))
        w = name.lower()
        return [d for n, d in self._installs if n == w or n.startswith(w + " ")]

    def _starts(self, pattern: str) -> list[str]:
        if pattern.startswith("~"):
            pattern = "%USERPROFILE%" + pattern[1:]
        if pattern.startswith("*:"):
            return [d.rstrip("\\") + pattern[2:] for d in self.be.fixed_drives()]
        m = re.match(r"^\{install:([^}]+)\}(.*)$", pattern)
        if m:
            return [d + m.group(2) for d in self._install(m.group(1))]
        p = self.be.expand(pattern)
        return [p] if "%" not in p and re.match(r"^[a-zA-Z]:\\", p) else []

    def _find(self, pattern: str, links: bool = False) -> list[str]:
        """符合写法的现有文件和文件夹（真实位置）。目标自己是联接的不要，除非只是拿来显示（links）。"""
        out = []
        for start in self._starts(pattern):
            parts = start.split("\\")
            found = [parts[0]]
            for part in parts[1:]:
                nxt = []
                for base in found:
                    if "*" not in part:
                        if os.path.lexists(self._host(base + "\\" + part)):
                            nxt.append(base + "\\" + part)
                        continue
                    try:
                        with os.scandir(self._host(base + "\\")) as it:
                            nxt += [base + "\\" + e.name for e in it if fnmatch.fnmatchcase(e.name.lower(), part.lower())]
                    except OSError:
                        pass
                found = nxt
            out += [p for p in found if links or not self._is_link(p)]
        return list({x.lower(): x for x in map(self._true, out)}.values())

    def _is_link(self, p: str) -> bool:
        h = self._host(p)
        return os.path.islink(h) or os.path.isjunction(h)

    # ---------- 大小 ----------
    def _measure(self, p: str) -> tuple:
        """(大小, 文件数, 最新修改时间, 有没有凭据或数据库, 里面最长的路径)。不进目录联接。"""
        key = p.lower()
        if key in self._dirs:
            return self._dirs[key]
        host = self._host(p)
        if not os.path.isdir(host):
            try:
                st = os.stat(host, follow_symlinks=False)
            except OSError:
                return 0, 0, 0.0, False, len(p)
            sz = on_disk_size(host, st) if self._real else st.st_size
            return sz, 1, st.st_mtime, bool(SECRET.match(p.rsplit("\\", 1)[-1])), len(p)
        return self._walk(p, host)

    def _measure_all(self, tops: list[str]) -> None:
        """先把大文件夹拆成很多小块，几个线程同时看，再由下往上加起来。"""
        front = list(tops)
        for _ in range(8):
            if len(front) >= 400:
                break
            nxt = []
            for p in front:
                try:
                    with os.scandir(self._host(p)) as it:
                        nxt += [p + "\\" + e.name for e in it if e.is_dir() and not e.is_symlink() and not e.is_junction()]
                except OSError:
                    pass
            if not nxt:
                break
            front = nxt
        with ThreadPoolExecutor(max_workers=min(12, 2 * (os.cpu_count() or 4))) as ex:
            for i, _ in enumerate(ex.map(self._measure, front), 1):
                _P.frac(0.8 * i / len(front))
        for p in tops:
            self._measure(p)

    def _walk(self, p: str, host: str) -> tuple:
        if p.lower() in self._dirs:
            return self._dirs[p.lower()]
        _P.note(p)
        size, n, new, sec, far = 0, 0, 0.0, False, len(p)
        seen = []
        try:
            with os.scandir(host) as it:
                for e in it:
                    try:
                        if e.is_symlink() or e.is_junction():
                            continue
                        if e.is_dir():
                            s, c, m, x, f = self._walk(p + "\\" + e.name, e.path)
                        else:
                            st = e.stat(follow_symlinks=False)
                            s, c, m, x, f = (on_disk_size(e.path, st) if self._real else st.st_size), 1, st.st_mtime, bool(SECRET.match(e.name)), len(p) + 1 + len(e.name)
                    except OSError:
                        continue
                    if self._watch:
                        seen.append((e.name, e.is_dir(), s))
                    size, n, new, sec, far = size + s, n + c, max(new, m), sec or x, max(far, f)
        except OSError:
            sec = True                            # 看不到里面有什么，就不能说它能删
        if seen:
            self._visit(p, seen)
        self._dirs[p.lower()] = r = (size, n, new, sec, far)
        return r

    def _visit(self, p: str, entries: list) -> None:
        """[(名字, 是不是文件夹, 大小)]。按项目看时用来找大文件和能重新生成的文件夹。"""

    # ---------- 能不能删 ----------
    def _allowed(self, p: str, rule: dict) -> bool:
        """底线。p 是真实位置。"""
        parts = p.split("\\")
        home = self._true(self.be.expand("%USERPROFILE%")).lower()
        if is_protected(p) or is_protected(p + "\\x") and not p.lower().startswith(home + "\\") or home.startswith(p.lower()):
            return False
        if len(parts) < 4 and not (rule.get("has") and len(parts) >= 2):      # 太靠近盘符；有特征文件能确认身份的除外
            return False
        if any(PRIVATE.match(x) for x in parts[1:]) or self._is_link(p):
            return False
        if p.lower().startswith(home + "\\") and p[len(home) + 1:].split("\\")[0].lower() in MINE:
            return False
        # 下载缓存里是别人的软件包，里面的同名文件不是用户的凭据
        return rule["kind"] == "pkg" or not self._measure(p)[3]

    def _rules(self, tool: dict) -> list[dict]:
        out = [dict(r) for r in tool.get("rules", [])]
        for base in R.many(tool.get("electron")):
            for rid, kind, subs, age in ELECTRON:
                out.append({"id": "app-" + rid, "kind": kind, "path": [base + "\\" + s for s in subs], "age": age})
        for base in R.many(tool.get("updater")):
            out.append({"id": "updater", "kind": "installer", "path": [base + "\\installer.exe", base + "\\package.7z", base + "\\pending"], "age": 3})
        merged: dict[str, dict] = {}
        for r in out:                             # 一个工具有几个数据文件夹时合成一条
            r["path"] = R.many(r["path"])
            if r["id"] in merged:
                merged[r["id"]]["path"] += r["path"]
            else:
                merged[r["id"]] = r
        return list(merged.values())

    def _targets(self, rule: dict) -> list[str]:
        if any(not self._find(n) for n in R.many(rule.get("needs"))):
            return []
        xs = list({p.lower(): p for pat in rule["path"] for p in self._find(pat, R.KINDS[rule["kind"]] == "show")}.values())
        xs = [p for p in xs if all(self._find_in(p, h) for h in R.many(rule.get("has")))]

        def newest(p):
            return self._measure(p if not rule.get("age_up") else "\\".join(p.split("\\")[:-rule["age_up"]]))[2]
        if rule.get("keep"):
            # 只认名字是版本号的文件夹，按版本号留最新的。不看时间：状态文件、被碰过的老版本都可能更“新”
            vs = [(tuple(map(int, m.group(1).split("."))), p) for p in xs if (m := VERSION.match(p.rsplit("\\", 1)[-1])) and os.path.isdir(self._host(p))]
            xs = [p for _v, p in sorted(vs, reverse=True)[rule["keep"]:]]
        if rule.get("age"):
            xs = [p for p in xs if time.time() - newest(p) > rule["age"] * DAY]
        return xs

    def _find_in(self, p: str, name: str) -> bool:
        try:
            return any(fnmatch.fnmatchcase(x.lower(), name.lower()) for x in os.listdir(self._host(p)))
        except OSError:
            return False

    def _row(self, tool: dict, rule: dict) -> dict | None:
        """一条规则的结果。能删和不能删的混在一起时，只留能删的；全都不能删就只显示。"""
        xs = self._targets(rule)
        if not xs:
            return None
        level = R.stricter(R.KINDS[rule["kind"]], rule.get("level") or "clean")
        if not (rule.get("verified") or tool.get("verified")):
            level, why = "show", "unverified"
        else:
            why = "private" if level == "show" else ""
        if level != "show":
            ok = [p for p in xs if self._allowed(p, rule)]
            fit = [p for p in ok if self._measure(p)[4] < MAX_PATH]
            if fit:
                xs = fit
            else:
                level, why = "show", "long" if ok else "guard"
        size = sum(self._measure(p)[0] for p in xs)
        if not size:
            return None
        return {"id": f"{tool['id']}.{rule['id']}", "kind": rule["kind"], "level": level, "why": why, "checked": level == "clean",
                "paths": sorted(xs), "count": len(xs), "size": size, "size_text": human_size(size), "note": say(rule.get("note"))}

    # ---------- 扫描 ----------
    def _running(self, tool: dict, homes: list[str]) -> bool:
        exes = self._exes
        tops = tuple(h.lower() + "\\" for h in homes)
        return any(x.rsplit("\\", 1)[-1] in tool.get("exe", []) or tops and x.startswith(tops) for x in exes)

    def _look_running(self) -> None:
        self._exes = [x.lower() for x in self.be.running_exes()]

    def _homes(self, tool: dict) -> list[str]:
        xs = {p.lower(): p for h in R.many(tool.get("homes")) + R.many(tool.get("electron")) + R.many(tool.get("updater")) for p in self._starts_real(h)}
        return [p for k, p in xs.items() if not any(k.startswith(o + "\\") for o in xs)]      # 套在里面的不重复算

    def _starts_real(self, pattern: str) -> list[str]:
        out = []
        for p in self._starts(pattern):
            if "*" in p[3:]:
                out += self._find(pattern)
            elif os.path.isdir(self._host(p)):
                out.append(self._true(p))
        return out

    def scan(self) -> dict:
        self._reset()
        _P.set_text(tr("modules.aitools.p1"))
        self._look_running()
        tools = self.book["tools"]
        homes = {t["id"]: self._homes(t) for t in tools}
        todo = list({h.lower(): h for hs in homes.values() for h in hs}.values())
        self._measure_all(todo)
        _P.set_text(tr("modules.aitools.p2"))
        out = []
        for t in tools:
            hs = homes[t["id"]]
            rows = [r for r in (self._row(t, x) for x in self._rules(t)) if r]
            size = sum(self._measure(h)[0] for h in hs)
            if not hs or not size:
                continue
            rows.sort(key=lambda r: (R.LEVELS.index(r["level"]), -r["size"]))
            out.append({"id": t["id"], "name": say(t["name"]), "vendor": say(t.get("vendor", "")), "size": size, "size_text": human_size(size),
                        "homes": sorted(hs, key=lambda h: -self._measure(h)[0]), "running": self._running(t, hs), "rows": rows})
        out.sort(key=lambda t: -t["size"])
        sums = {lv: sum(r["size"] for t in out for r in t["rows"] if r["level"] == lv) for lv in R.LEVELS}
        total = sum(t["size"] for t in out)
        return {"version": self.book["version"], "known": len(tools), "tools": out, "unknown": self._unknown(todo), "size": total, "size_text": human_size(total),
                "clean": sums["clean"], "clean_text": human_size(sums["clean"]), "review": sums["review"], "review_text": human_size(sums["review"])}

    def _unknown(self, known: list[str]) -> list[dict]:
        """名单里没有、但名字像 AI 工具的文件夹。只列出来。"""
        rx = [re.compile(h, re.I) for h in self.book.get("hints", [])]
        if not rx:
            return []
        out, seen = [], [k.lower() for k in known]
        for base in ("~\\.*", "%LOCALAPPDATA%\\*", "%APPDATA%\\*", "*:\\*"):
            for p in self._find(base):
                low = p.lower()
                if not any(r.search(p.rsplit("\\", 1)[-1]) for r in rx) or is_protected(p) or not os.path.isdir(self._host(p)):
                    continue
                if any(low == k or low.startswith(k + "\\") or k.startswith(low + "\\") for k in seen):
                    continue
                size = self._measure(p)[0]
                seen.append(low)
                if size >= (MIN_UNKNOWN if self._real else 1):
                    out.append({"path": p, "name": p.rsplit("\\", 1)[-1], "size": size, "size_text": human_size(size)})
        return sorted(out, key=lambda x: -x["size"])

    # ---------- 清理 ----------
    def _bin(self, p: str) -> str:
        """移到回收站；没成功就返回原因。"""
        try:
            self.be.recycle(p)
        except Exception as e:  # noqa: BLE001
            return tr("modules.aitools.fail", p, e)
        return tr("modules.aitools.fail", p, "") if os.path.lexists(self._host(p)) else ""

    def clean(self, ids: list[str]) -> dict:
        """按规则重新找一遍、核对一遍再动手，不用扫描时的旧结论。"""
        self._reset()
        self._look_running()
        want, done, freed, busy, errors = set(ids), 0, 0, [], []
        todo = []
        for t in self.book["tools"]:
            rules = [r for r in self._rules(t) if f"{t['id']}.{r['id']}" in want]
            if not rules:
                continue
            if self._running(t, self._homes(t)):
                busy.append(say(t["name"]))
                continue
            for r in rules:
                row = self._row(t, r)
                if row and row["level"] != "show":
                    todo += [(p, r) for p in row["paths"]]
        for p, r in _P.track(todo, tr("modules.aitools.p3"), lambda x: x[0]):
            if any(x.startswith(p.lower() + "\\") for x in self._exes):        # 有程序正从这里运行
                errors.append(tr("modules.aitools.inuse", p))
                continue
            size = self._measure(p)[0]
            err = self._bin(p)
            if err:
                errors.append(err)
                continue
            done, freed = done + 1, freed + size
        return {"done": done, "freed": freed, "freed_text": human_size(freed), "busy": busy, "errors": errors}
