"""磁盘空间分析、大文件查找、空文件夹查找（一次遍历，三样结果）。

- 空间分析：每个文件夹的总大小和文件数，可以一层层点进去看；
- 大文件：大于指定大小的文件，按大小排序；删除是“移到回收站”，用户自己能还原；
  系统文件（pagefile.sys 等、Windows 目录里的文件）只显示不能删；
- 空文件夹：里面（包括子文件夹）一个文件都没有的文件夹，只报最上层；
  删除前记录路径，可在“备份还原”里重新建出来。Windows、Program Files、ProgramData、AppData
  下的空文件夹常是软件预留的，不报。
不跟随符号链接和目录联接（junction），避免重复统计和死循环。
"""
from __future__ import annotations

from ..i18n import tr

import heapq
import os
import re

from ..backend.base import Backend
from ..common import RegBackup, human_size
from .shred import is_protected
from .. import progress as _P

SYSTEM_FILES = re.compile(r"\\(pagefile|hiberfil|swapfile)\.sys$|^[a-z]:\\windows\\", re.I)
EMPTY_SKIP = re.compile(r"^[a-z]:\\(windows|program files( \(x86\))?|programdata|\$recycle\.bin|"
                        r"system volume information|recovery)(\\|$)|\\appdata(\\|$)", re.I)


# 这几种文件“名义大小”和真正占的磁盘空间不一样：稀疏文件、NTFS 压缩文件、
# OneDrive 等“仅在线”的云文件（本机几乎不占空间）。按真实占用算，不然会把删不出空间的文件当大文件。
_SPARSE, _COMPRESSED, _OFFLINE, _RECALL_OPEN, _RECALL_DATA = 0x200, 0x800, 0x1000, 0x40000, 0x400000
_ODD = _SPARSE | _COMPRESSED | _OFFLINE | _RECALL_OPEN | _RECALL_DATA


def on_disk_size(path: str, st: os.stat_result) -> int:
    """真正占用的磁盘空间（字节）。普通文件就是文件大小。"""
    attrs = getattr(st, "st_file_attributes", 0)
    if not attrs & _ODD:
        return st.st_size
    if attrs & (_OFFLINE | _RECALL_OPEN | _RECALL_DATA) and not attrs & (_SPARSE | _COMPRESSED):
        return 0  # 仅在线的云文件：不在本机（不去读，免得触发下载）
    if os.name != "nt":
        return st.st_size
    try:
        import ctypes
        from ctypes import wintypes
        f = ctypes.windll.kernel32.GetCompressedFileSizeW
        f.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        f.restype = wintypes.DWORD
        hi = wintypes.DWORD(0)
        lo = f(path, ctypes.byref(hi))
        if lo == 0xFFFFFFFF and ctypes.GetLastError():
            return st.st_size
        return (hi.value << 32) | lo
    except Exception:  # noqa: BLE001
        return st.st_size


def _is_link(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        isj = getattr(os.path, "isjunction", None)
        return bool(isj and isj(entry.path))
    except OSError:
        return True


class DiskScanner:
    name = "diskspace"

    def __init__(self, be: Backend):
        self.be = be
        self.sizes: dict[str, tuple[int, int]] = {}      # 小写 Windows 路径 → (字节, 文件数)
        self.names: dict[str, str] = {}                  # 小写 → 原样路径
        self.kids: dict[str, list[str]] = {}
        self.big: list[tuple[int, str]] = []
        self.empty: list[str] = []
        self.errors = 0

    def scan(self, winroot: str, min_big_mb: float = 100, top: int = 200, progress=None, should_stop=None) -> dict:
        winroot = winroot.rstrip("\\") + ("\\" if re.match(r"^[a-zA-Z]:$", winroot.rstrip("\\")) else "")
        self._min = int(min_big_mb * 2**20)
        self._top = top
        self._prog, self._stop, self._n = progress, should_stop, 0
        self._real = getattr(self.be, "name", "") == "windows"
        _P.set_text(tr("modules.diskspace.1", winroot))
        size, files, _ = self._walk(winroot.rstrip("\\") or winroot, self.be.host_path(winroot))
        self.root = winroot.rstrip("\\")
        self.big.sort(reverse=True)
        return {"root": winroot, "size": size, "files": files, "errors": self.errors}

    def _walk(self, wp: str, hp: str):
        """返回 (大小, 文件数, 是否空)；空 = 整棵子树没有文件。"""
        total = nfiles = 0
        child_dirs = []
        try:
            it = list(os.scandir(hp))
        except OSError:
            self.errors += 1
            return 0, 0, False  # 读不了的当成非空，不去删
        for e in it:
            if self._stop and self._stop():
                break
            try:
                if _is_link(e):
                    continue
                if e.is_dir(follow_symlinks=False):
                    child_dirs.append(e)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    # 真机按真实占用算；模拟环境里用稀疏文件“假装”大文件，按名义大小算
                    sz = on_disk_size(e.path, st) if self._real else st.st_size
                    total += sz
                    nfiles += 1
                    if sz >= self._min:
                        item = (sz, wp + "\\" + e.name)
                        if len(self.big) < self._top:
                            heapq.heappush(self.big, item)
                        else:
                            heapq.heappushpop(self.big, item)
            except OSError:
                self.errors += 1
        self._n += 1
        _P.note(wp)
        if self._n % 50 == 0:
            _P.frac(_P.soft(self._n, 8000))
        if self._prog and self._n % 500 == 0:
            self._prog(tr("modules.diskspace.2", self._n, wp))
        kids, empties = [], []
        for e in child_dirs:
            cw = wp + "\\" + e.name
            s, n, emp = self._walk(cw, e.path)
            total += s
            nfiles += n
            kids.append(cw.lower())
            if emp:
                empties.append(cw)
        key = wp.lower()
        self.sizes[key] = (total, nfiles)
        self.names[key] = wp
        self.kids[key] = kids
        is_empty = nfiles == 0 and len(empties) == len(child_dirs)
        if not is_empty or EMPTY_SKIP.search(wp):
            # 自己不是空的（或不该报）：把空的子文件夹报出来
            self.empty += [c for c in empties if not EMPTY_SKIP.search(c) and not is_protected(c)]
        return total, nfiles, is_empty

    # ---------- 查询 ----------
    def children(self, wp: str) -> list[dict]:
        key = wp.rstrip("\\").lower()
        tot = self.sizes.get(key, (0, 0))[0] or 1
        rows = []
        own = self.sizes.get(key, (0, 0))[0] - sum(self.sizes[k][0] for k in self.kids.get(key, []))
        for k in self.kids.get(key, []):
            s, n = self.sizes[k]
            rows.append({"path": self.names[k], "name": self.names[k].rsplit("\\", 1)[-1], "size": s,
                         "size_text": human_size(s), "files": n, "pct": round(100 * s / tot, 1),
                         "has_kids": bool(self.kids.get(k))})
        rows.sort(key=lambda r: -r["size"])
        if own > 0:
            rows.append({"path": wp, "name": tr("modules.diskspace.3"), "size": own, "size_text": human_size(own),
                         "files": None, "pct": round(100 * own / tot, 1), "has_kids": False})
        return rows

    def big_files(self) -> list[dict]:
        return [{"path": p, "size": s, "size_text": human_size(s), "system": bool(SYSTEM_FILES.search(p))}
                for s, p in self.big]

    # ---------- 操作 ----------
    def _forget(self, winpath: str, size: int) -> None:
        """文件移走后，把它的大小从各级上层文件夹的统计里减掉，界面上的数字随之更新。"""
        parts = winpath.rstrip("\\").split("\\")
        for i in range(len(parts) - 1, 0, -1):
            k = "\\".join(parts[:i]).lower()
            if k in self.sizes:
                s, n = self.sizes[k]
                self.sizes[k] = (max(0, s - size), max(0, n - 1))
            if k == self.root.lower():
                break
        self.big = [b for b in self.big if b[1].lower() != winpath.lower()]

    def total(self) -> tuple[int, int]:
        return self.sizes.get(self.root.lower(), (0, 0))

    def recycle(self, paths: list[str]) -> dict:
        done, freed, errors = 0, 0, []
        for p in _P.track(paths, tr("modules.diskspace.4"), lambda p: p):
            if SYSTEM_FILES.search(p) or is_protected(p):
                errors.append(tr("modules.diskspace.5", p))
                continue
            try:
                hp = self.be.host_path(p)
                st = os.stat(hp)
                sz = on_disk_size(hp, st) if getattr(self.be, "name", "") == "windows" else st.st_size
                self.be.recycle(p)
                done += 1
                freed += sz
                self._forget(p, sz)
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.diskspace.6", p, e))
        return {"done": done, "freed": freed, "freed_text": human_size(freed), "errors": errors}

    def remove_empty(self, paths: list[str], backup_dir: str | None = None) -> dict:
        bk = RegBackup(self.be, backup_dir) if backup_dir else None
        done, errors = 0, []
        for p in _P.track(paths, tr("modules.diskspace.7"), lambda p: p):
            if EMPTY_SKIP.search(p) or is_protected(p):
                errors.append(tr("modules.diskspace.8", p))
                continue
            hp = self.be.host_path(p)
            # 删之前再确认一次确实没有文件（扫描后可能有新文件）
            has_file = any(fs for _r, _d, fs in os.walk(hp))
            if has_file or not os.path.isdir(hp):
                errors.append(tr("modules.diskspace.9", p))
                continue
            for root, dirs, _fs in os.walk(hp, topdown=False):
                rel = os.path.relpath(root, hp)
                wp = p if rel == "." else p + "\\" + rel.replace(os.sep, "\\")
                if bk and not dirs:
                    bk.add_dir(wp)  # 只记最深一层，重建时上层会一起建出来
                os.rmdir(root)
            done += 1
        return {"done": done, "errors": errors, "backup": bk.write() if bk else None}
