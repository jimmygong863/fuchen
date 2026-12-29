"""重复文件查找（基于 CRC32）。

流程：按大小分组 → 前 64KB 的 CRC32 → 全文件 CRC32 → 逐字节比对确认。
大小不同的文件一定不同，所以绝大多数文件只需要 stat，不读内容；
CRC32 只有 32 位，大量文件时可能碰撞，所以最后逐字节确认，绝不会把不同文件当成重复。
删除默认移到“隔离区”，可一键还原。
"""
from __future__ import annotations

from ..i18n import tr

import json
import os
import shutil
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from dataclasses import dataclass, field
from .. import progress as _P

HEAD = 64 * 1024
CHUNK = 1024 * 1024
SMALL = 8 * 1024      # 不超过这个大小的文件，读头部时把内容留在内存里，逐字节确认时不再打开
# Windows 上第一次打开新文件时杀毒软件要扫描，开销很大；多线程同时读能快好几倍。
# 真机实测（16 核）：8 线程 30.6 秒 → 16 线程 21.8 秒，再多也不更快
WORKERS = min(32, max(8, os.cpu_count() or 8))
DEFAULT_EXCLUDE = ("\\windows\\", "\\program files", "\\programdata\\", "\\$recycle.bin\\",
                   "\\system volume information\\", "\\appdata\\local\\temp\\", "\\.git\\", "\\node_modules\\")


def crc32_file(path: str, limit: int | None = None) -> int:
    crc = 0
    with open(path, "rb") as f:
        left = limit
        while True:
            n = CHUNK if left is None else min(CHUNK, left)
            if n <= 0:
                break
            b = f.read(n)
            if not b:
                break
            crc = zlib.crc32(b, crc)
            if left is not None:
                left -= len(b)
    return crc & 0xFFFFFFFF


def _safe(fn, *a):
    try:
        return fn(*a)
    except OSError:
        return None


def _head(path: str, size: int):
    """头部 CRC；文件不超过 SMALL 时同时返回全文。读不了返回 None。"""
    try:
        with open(path, "rb") as f:
            data = f.read(HEAD)
    except OSError:
        return None
    return zlib.crc32(data), (data if size <= SMALL and len(data) == size else None)


def _pool_map(fn, items):
    items = list(items)
    if len(items) < 16:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(WORKERS) as ex:
        return list(ex.map(fn, items))


def same_bytes(a: str, b: str) -> bool:
    with open(a, "rb") as fa, open(b, "rb") as fb:
        while True:
            x, y = fa.read(CHUNK), fb.read(CHUNK)
            if x != y:
                return False
            if not x:
                return True


@dataclass
class DupGroup:
    size: int
    crc: int
    files: list[dict] = field(default_factory=list)   # {"path","mtime"}
    keep: str = ""

    @property
    def wasted(self) -> int:
        return self.size * (len(self.files) - 1)


def _excluded(path: str, excludes) -> bool:
    p = path.replace("/", "\\").lower() + "\\"
    return any(e in p for e in excludes)


def collect(roots, min_size=1, excludes=DEFAULT_EXCLUDE, exts=None, progress=None, should_stop=None):
    """遍历目录，返回 {size: [(path, mtime, inode_key)]}。"""
    by_size = defaultdict(list)
    n = 0
    for root in roots:
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not _excluded(os.path.join(dp, d), excludes)]
            for fn in fns:
                if exts and os.path.splitext(fn)[1].lower() not in exts:
                    continue
                fp = os.path.join(dp, fn)
                try:
                    st = os.stat(fp, follow_symlinks=False)
                except OSError:
                    continue
                if not os.path.isfile(fp) or os.path.islink(fp) or st.st_size < min_size:
                    continue
                by_size[st.st_size].append((fp, st.st_mtime, (st.st_dev, st.st_ino)))
                n += 1
                if n % 200 == 0:
                    _P.frac(_P.soft(n, 20000))
                    _P.note(tr("modules.dupfile.1", n, dp))
                if progress and n % 500 == 0:
                    progress(tr("modules.dupfile.2", n))
                if should_stop and should_stop():
                    return by_size
    return by_size


def find_duplicates(roots, min_size=1, excludes=DEFAULT_EXCLUDE, exts=None, keep="oldest",
                    progress=None, should_stop=None) -> list[DupGroup]:
    _P.set_text(tr("modules.dupfile.3"))
    with _P.span(0, 0.35):
        by_size = collect(roots, min_size, excludes, exts, progress, should_stop)
    groups: list[DupGroup] = []
    stats = {"head_crc": 0, "full_crc": 0, "byte_cmp": 0}
    cands_all = [(s, it) for s, it in by_size.items() if len(it) >= 2]
    _P.set_text(tr("modules.dupfile.4"))
    with _P.span(0.35, 1):
        for size, items in _P.track(cands_all, detail=lambda x: x[1][0][0]):
            groups += _group_same_size(size, items, keep, stats)
            if should_stop and should_stop():
                break
    groups.sort(key=lambda g: g.wasted, reverse=True)
    find_duplicates.last_stats = stats
    return groups


def _group_same_size(size, items, keep, stats) -> list[DupGroup]:
    groups: list[DupGroup] = []
    # 同一个文件的硬链接只算一个
    seen, uniq = set(), []
    for it in items:
        if it[2] in seen and it[2][1] != 0:
            continue
        seen.add(it[2])
        uniq.append(it)
    if len(uniq) < 2:
        return groups
    # 第一轮：头部 CRC（小文件顺便留下全文，后面逐字节确认直接在内存里比）
    by_head = defaultdict(list)
    for it, res in zip(uniq, _pool_map(lambda it: _head(it[0], size), uniq)):
        if res is None:
            continue
        hc, data = res
        by_head[hc].append((it[0], it[1], it[2], data))
        stats["head_crc"] += 1
    for hc, cands in by_head.items():
        if len(cands) < 2:
            continue
        # 第二轮：全文件 CRC（文件不超过 64KB 时头部 CRC 就是全文 CRC）
        if size <= HEAD:
            by_full = {hc: cands}
        else:
            by_full = defaultdict(list)
            for it, c in zip(cands, _pool_map(lambda it: _safe(crc32_file, it[0]), cands)):
                if c is not None:
                    by_full[c].append(it)
                    stats["full_crc"] += 1
        for crc, same in by_full.items():
            if len(same) < 2:
                continue
            # 第三轮：逐字节确认，按真实内容再分组（防 CRC 碰撞）
            buckets: list[list] = []
            for it in same:
                for bk in buckets:
                    stats["byte_cmp"] += 1
                    try:
                        eq = (bk[0][3] == it[3]) if (it[3] is not None and bk[0][3] is not None) \
                            else same_bytes(bk[0][0], it[0])
                        if eq:
                            bk.append(it)
                            break
                    except OSError:
                        break
                else:
                    buckets.append([it])
            for bk in buckets:
                if len(bk) >= 2:
                    g = DupGroup(size, crc, [{"path": x[0], "mtime": x[1]} for x in bk])
                    g.keep = choose_keep(g.files, keep)
                    groups.append(g)
    return groups


def choose_keep(files, strategy="oldest") -> str:
    if strategy == "newest":
        return max(files, key=lambda f: f["mtime"])["path"]
    if strategy == "shortest":
        return min(files, key=lambda f: (len(f["path"]), f["path"]))["path"]
    return min(files, key=lambda f: (f["mtime"], len(f["path"])))["path"]


class Quarantine:
    """隔离区：被删的文件移到这里并记录原路径，可还原。"""

    def __init__(self, folder: str):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.manifest = os.path.join(folder, "manifest.json")

    def _load(self):
        if os.path.exists(self.manifest):
            with open(self.manifest, encoding="utf-8") as f:
                return json.load(f)
        return []

    def _save(self, items):
        with open(self.manifest, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)

    def put(self, path: str, reason: str = "") -> str:
        items = self._load()
        name = f"{int(time.time() * 1000)}_{len(items)}_{os.path.basename(path)}"
        dst = os.path.join(self.folder, name)
        shutil.move(path, dst)
        items.append({"orig": path, "stored": name, "time": time.time(), "reason": reason})
        self._save(items)
        return dst

    def restore_all(self) -> int:
        items, n, left = self._load(), 0, []
        for it in _P.track(items, tr("modules.dupfile.5"), lambda it: it["orig"]):
            src = os.path.join(self.folder, it["stored"])
            if os.path.exists(src) and not os.path.exists(it["orig"]):
                os.makedirs(os.path.dirname(it["orig"]), exist_ok=True)
                shutil.move(src, it["orig"])
                n += 1
            else:
                left.append(it)
        self._save(left)
        return n


def remove_duplicates(groups: list[DupGroup], quarantine: Quarantine | None) -> dict:
    freed = moved = 0
    errors = []
    for g in _P.track(groups, tr("modules.dupfile.6"), lambda g: g.files[0]["path"]):
        keep = g.keep or choose_keep(g.files)
        for f in g.files:
            if f["path"] == keep or f.get("keep"):
                continue
            # 删除前再确认一次内容仍与保留文件相同（扫描后文件可能被改）
            try:
                if not same_bytes(keep, f["path"]):
                    errors.append(tr("modules.dupfile.7", f['path']))
                    continue
                if quarantine:
                    quarantine.put(f["path"], tr("modules.dupfile.8", keep))
                else:
                    os.remove(f["path"])
                freed += g.size
                moved += 1
            except OSError as e:
                errors.append(tr("modules.dupfile.9", f['path'], e))
    return {"removed": moved, "freed": freed, "errors": errors}
