"""AI 工具按项目看：每个项目用了哪些文件夹、多久没动、哪些能重新生成、有哪些大文件。

各工具把“对话属于哪个文件夹”记在不同地方，写在规则库的 projects 里；这里读出来，按真实位置合在一起。
只从记录里取项目路径，不显示、不保存对话内容。能删的只有两种，都要用户亲手勾选：
  能重新生成的（node_modules、虚拟环境……，要有证据，不只看名字）；工具留下的这个项目的记录。
用户自己的文件只列出来。带凭据、数据库的记录只显示。
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from urllib.parse import unquote

from .. import progress as _P
from .. import rules as R
from ..common import human_size
from ..i18n import tr
from .aitools import DAY, MAX_PATH, AiTools, say
from .shred import is_protected

BIG = 50 * 2**20
TINY = 2**20                                      # 能重新生成的，太零碎的不列
ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
CWD = re.compile(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)+)"')
HEAD = 200_000                                    # 每份记录只看开头这么多


def slug(path: str) -> str:
    """各工具把路径变成文件夹名的办法大同小异：字母数字以外的都换成横线。"""
    return re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")


class AiProjects(AiTools):
    def _reset(self) -> None:
        super()._reset()
        self._large: list[tuple[int, str]] = []
        self._again: dict[str, str] = {}          # 能重新生成的文件夹 → 哪条规则
        self._items: dict[str, dict] = getattr(self, "_items", {})

    # ---------- 边量大小边留意 ----------
    def _visit(self, p: str, entries: list) -> None:
        names = {n.lower() for n, _d, _s in entries}
        for n, is_dir, size in entries:
            if not is_dir and size >= BIG:
                self._large.append((size, p + "\\" + n))
            if is_dir:
                for r in self.book.get("rebuild", []):
                    if r.get("dir") == n.lower() and self._proof(r.get("beside"), names):
                        self._again[p + "\\" + n] = r["id"]
        for r in self.book.get("rebuild", []):
            if self._whole(r, names):
                self._again[p] = r["id"]

    @staticmethod
    def _proof(need, names) -> bool:
        return not need or any(fnmatch.fnmatchcase(x, w) for w in R.many(need) for x in names)

    @staticmethod
    def _whole(r: dict, names) -> bool:
        """里面有标志文件，而且没有别的东西（有人直接在项目文件夹里建虚拟环境）。"""
        return bool(r.get("inside")) and r["inside"] in names and not set(names) - set(r["only"])

    def _still_again(self, p: str) -> bool:
        """清理前再看一次：证据还在不在。"""
        up, name = p.rsplit("\\", 1)
        try:
            beside, inside = ({x.lower() for x in os.listdir(self._host(d))} for d in (up, p))
        except OSError:
            return False
        return any(r.get("dir") == name.lower() and self._proof(r.get("beside"), beside) or self._whole(r, inside)
                   for r in self.book.get("rebuild", []))

    # ---------- 记录属于哪个文件夹 ----------
    def _read_cwd(self, rec: str, name: str) -> str:
        """记录里写着的工作文件夹。要和记录的名字对得上，免得把对话里提到的别的文件夹当成它。"""
        files = []
        for top in (rec, *self._subs(rec)):
            try:
                files += [top + "\\" + x for x in os.listdir(self._host(top)) if x.lower().endswith((".jsonl", ".json"))]
            except OSError:
                pass
        for f in files[:12]:
            try:
                with open(self._host(f), encoding="utf-8", errors="replace") as h:
                    head = h.read(HEAD)
            except OSError:
                continue
            for m in dict.fromkeys(CWD.findall(head)):
                try:
                    c = json.loads('"' + m + '"').rstrip("\\")
                except ValueError:
                    continue
                if re.match(r"^[a-zA-Z]:\\", c) and slug(name) in (slug(c), slug(self._true(c))):
                    return c
        return ""

    def _subs(self, p: str) -> list[str]:
        try:
            with os.scandir(self._host(p)) as it:
                return [p + "\\" + e.name for e in it if e.is_dir() and not e.is_symlink() and not e.is_junction()][:12]
        except OSError:
            return []

    def _read_workspace(self, rec: str) -> str:
        try:
            with open(self._host(rec + "\\workspace.json"), encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return ""
        u = str(d.get("folder") or d.get("workspace") or "")
        if u.startswith("file:///"):
            return unquote(u[8:]).replace("/", "\\").rstrip("\\")
        return u

    def _collect(self) -> dict[str, dict]:
        """项目 → {文件夹, 用过它的工具, 记录}。"""
        out: dict[str, dict] = {}
        late = []

        def add(folder: str, tool: dict, recs=(), main="", name="") -> None:
            remote = "://" in folder
            true = folder if remote or not folder else self._true(folder)
            true = true[:1].upper() + true[1:] if not remote else true
            key = true.lower() or f"?{tool['id']}|{name}"
            p = out.setdefault(key, {"folder": true, "name": unquote(true).rstrip("\\/").replace("/", "\\").rsplit("\\", 1)[-1] or name, "tools": {}, "recs": {}, "main": []})
            p["tools"][tool["id"]] = tool
            p["recs"].update({r.lower(): (r, tool) for r in recs})
            if main:
                p["main"].append(main)
        for t in _P.track(self.book["tools"], detail=lambda t: say(t["name"])):
            for w in t.get("projects", []):
                if not (w.get("verified") or t.get("verified")):
                    continue
                for rec in self._find(w["records"]) if w.get("records") else []:
                    name = rec.rsplit("\\", 1)[-1]
                    if name.startswith(".") or not os.path.isdir(self._host(rec)):
                        continue
                    recs = [rec] + self._linked(rec, name, w)
                    folder = self._read_workspace(rec) if w.get("read") == "workspace" else self._read_cwd(rec, name) if w.get("read") == "cwd" else ""
                    if folder:
                        add(folder, t, recs, rec)
                    else:
                        late.append((name, t, recs, rec))
                for pat in R.many(w.get("folders")):
                    for f in self._find(pat):
                        if os.path.isdir(self._host(f)):
                            add(f, t)
        known: dict[str, set] = {}
        for p in out.values():
            known.setdefault(slug(p["folder"]), set()).add(p["folder"])
        for name, t, recs, rec in late:           # 没写明文件夹的：名字和已知的某一个对得上才认
            hit = known.get(slug(name), set())
            add(next(iter(hit)) if len(hit) == 1 else "", t, recs, rec, name)
        return out

    def _linked(self, rec: str, name: str, w: dict) -> list[str]:
        """和这份记录同编号、同名字的其他文件夹（文件历史、修改备份……）。"""
        if not w.get("linked"):
            return []
        try:
            ids = {m.lower() for x in os.listdir(self._host(rec)) for m in ID.findall(x)}
        except OSError:
            ids = set()
        out = []
        for pat in w["linked"]:
            if "{id}" in pat:
                out += [p for i in ids for p in self._find(pat.replace("{id}", i))]
            elif "*" not in name:
                out += self._find(pat.replace("{name}", name))
        return out

    # ---------- 扫描 ----------
    def _state(self, folder: str) -> str:
        if not folder:
            return "unknown"
        if "://" in folder:
            return "remote"
        if os.path.isdir(self._host(folder)):
            return "ok"
        return "gone" if folder[:2].upper() in {d[:2].upper() for d in self.be.fixed_drives()} else "offline"

    def _walkable(self, folder: str) -> bool:
        """用户文件夹、盘符、系统目录这种太大的“项目”，不往里量。"""
        home = self._true(self.be.expand("%USERPROFILE%")).lower()
        low = folder.lower()
        return len(folder) > 3 and not is_protected(folder) and not home.startswith(low)

    def scan(self) -> dict:
        self._reset()
        self._items = {}
        self._watch = True
        _P.set_text(tr("modules.aitools.p4"))
        self._look_running()
        with _P.span(0, 0.2):
            ps = self._collect()
        for p in ps.values():
            p["state"] = self._state(p["folder"])
            p["walk"] = p["state"] == "ok" and self._walkable(p["folder"])
        _P.set_text(tr("modules.aitools.p5"))
        tops = {x.lower(): x for p in ps.values() for x in [r for r, _t in p["recs"].values()] + ([p["folder"]] if p["walk"] else [])}
        with _P.span(0.2, 1):
            self._measure_all([p for k, p in tops.items() if not self._under(k, tops)])
        busy = {t["id"]: self._running(t, self._homes(t)) for p in ps.values() for t in p["tools"].values()}
        folders = {p["folder"].lower() for p in ps.values() if p["walk"]}
        recs = {k for p in ps.values() for k in p["recs"]}
        for q in [q for q in self._again if q.lower() in {x["folder"].lower() for x in ps.values()}]:
            del self._again[q]                    # 项目文件夹自己，不能整个算
        again: dict[str, list[str]] = {}
        tree = {k.lower() for k in self._again}
        skip = [re.compile(x, re.I) for x in self.book.get("rebuild_skip", [])]      # 成品、备份里自带的不能动
        for q in self._again:                     # 一层套一层的只算最外面；归最里面的那个项目
            top = self._under(q.lower(), folders)
            if top and not self._under(q.lower(), tree) and not any(rx.match(x) for rx in skip for x in q[len(top) + 1:].split("\\")[:-1]):
                again.setdefault(top, []).append(q)
        large: dict[str, list] = {}
        for s, q in sorted(set(self._large), reverse=True):
            if not self._under(q.lower(), tree) and not self._under(q.lower(), recs):
                large.setdefault(self._under(q.lower(), folders), []).append({"path": q, "size": s, "size_text": human_size(s)})
        out = [self._view(k, p, busy, again.get(k, []), large.get(k, [])) for k, p in ps.items()]
        out = sorted((p for p in out if p["size"] or p["parts"]), key=lambda p: -p["weight"])
        name = {p["folder"].lower(): p["name"] for p in ps.values() if p["walk"]}
        for p in out:
            p["inside"] = name.get(self._under(p["folder"].lower(), folders), "") if p["size"] else ""
        tot = {k: sum(x["size"] for p in out for x in p["parts"] if x["kind"] == k) for k in ("rebuild", "records")}
        return {"projects": out, "rebuild_text": human_size(tot["rebuild"]), "records_text": human_size(tot["records"]), "version": self.book["version"]}

    @staticmethod
    def _under(k: str, tops) -> str:
        """k 在 tops 里的哪一个下面（最里面的那个，不包括自己）。"""
        while "\\" in k:
            k = k.rsplit("\\", 1)[0]
            if k in tops:
                return k
        return ""

    def _view(self, key: str, p: dict, busy: dict, again: list[str], large: list) -> dict:
        names = [say(t["name"]) for t in p["tools"].values()]
        # 同编号的备份、历史常被软件整体改时间，不拿来判断多久没用
        newest = max([self._measure(m)[2] for m in p["main"]] + [self._measure(p["folder"])[2] if p["walk"] else 0])
        size = self._measure(p["folder"])[0] if p["walk"] else 0
        ok, locked = [], []
        for r, t in p["recs"].values():
            (ok if self._record_ok(r) else locked).append(r)
        parts = [self._part(key, "rebuild", [q for q in again if self._again_ok(q)], p), self._part(key, "records", ok, p), self._part(key, "locked", locked, p)]
        own = sum(x["size"] for x in parts if x and x["kind"] != "rebuild")
        return {"key": key, "name": p["name"], "folder": p["folder"], "state": p["state"], "tools": sorted(names), "busy": any(busy[i] for i in p["tools"]),
                "last": time.strftime("%Y-%m-%d", time.localtime(newest)) if newest else "", "days": round((time.time() - newest) / DAY, 1) if newest else None,
                "size": size, "size_text": human_size(size), "weight": size + own, "weight_text": human_size(size + own), "parts": [x for x in parts if x], "big": large[:5], "nbig": len(large)}

    def _part(self, key: str, kind: str, paths: list[str], p: dict) -> dict | None:
        size = sum(self._measure(x)[0] for x in paths)
        if not size:
            return None
        i = "" if kind == "locked" else f"{kind}|{key}"
        if i:
            self._items[i] = {"kind": kind, "tools": list(p["tools"].values()), "paths": {x: self._measure(x)[2] for x in paths}}
        return {"id": i, "kind": kind, "paths": sorted(paths), "count": len(paths), "size": size, "size_text": human_size(size), "checked": False}

    # ---------- 底线 ----------
    def _record_ok(self, p: str) -> bool:
        _s, _n, _new, secret, far = self._measure(p)
        return len(p.split("\\")) >= 4 and not secret and far < MAX_PATH and not self._is_link(p) and not is_protected(p)

    def _again_ok(self, p: str) -> bool:
        size, _n, _new, _secret, far = self._measure(p)
        return not is_protected(p) and not self._is_link(p) and far < MAX_PATH and size >= (TINY if self._real or TINY < 2**20 else 1)

    def clean(self, ids: list[str]) -> dict:
        """只认上次扫描列出来的编号；每一处动手前都重新核对。"""
        scanned = self._items
        self._reset()
        self._watch = False
        self._look_running()
        busy, todo, done, freed, errors = [], [], 0, 0, []
        for i in dict.fromkeys(ids):
            it = scanned.get(i)
            if not it:
                continue
            on = [say(t["name"]) for t in it["tools"] if self._running(t, self._homes(t))]
            if on:
                busy += [n for n in on if n not in busy]
                continue
            todo += [(p, new, it["kind"]) for p, new in it["paths"].items()]
        for p, new, kind in _P.track(todo, tr("modules.aitools.p3"), lambda x: x[0]):
            if not os.path.lexists(self._host(p)):
                continue
            if any(x.startswith(p.lower() + "\\") for x in self._exes):
                errors.append(tr("modules.aitools.inuse", p))
            elif self._measure(p)[2] > new or not (self._still_again(p) and self._again_ok(p) if kind == "rebuild" else self._record_ok(p)):
                errors.append(tr("modules.aitools.changed", p))
            else:
                size = self._measure(p)[0]
                err = self._bin(p)
                if err:
                    errors.append(err)
                else:
                    done, freed = done + 1, freed + size
        return {"done": done, "freed": freed, "freed_text": human_size(freed), "busy": busy, "errors": errors}
