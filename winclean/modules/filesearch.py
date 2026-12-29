"""找文件：按文件名秒搜（含拼音首字母），也能搜文件里的文字。

文件名：先把所有盘的文件列一遍做成“索引”（有管理员权限时直接读 NTFS 目录表，几秒；
没有就一个个翻文件夹，慢一些）。索引存在 exe 旁边的数据文件夹里，下次打开直接用，
同时在后台重新列一遍，列完自动换上新的。只在拂尘开着时做，关掉就什么都不留在后台。

搜索时把所有名字连成一个大字符串，用 str.find 找（C 写的，几十万个名字也只要几十毫秒）。

文件里的文字：按需搜，不建全文索引。从文件名索引里挑出文档类文件，多线程逐个读：
文本/代码直接读，Word/Excel/PPT（新格式）解压读 XML，PDF 用 pypdf，
老格式（.doc/.xls/.ppt/.wps/.et/.dps）直接在文件内容里找关键字的 UTF-16/GBK 编码。
"""
from __future__ import annotations

from ..i18n import tr

import bisect
import html
import logging
import marshal
import os
import re
import threading
import time
import zipfile
import zlib
from array import array
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

from ..backend.base import Backend
from .. import progress

logging.getLogger("pypdf").setLevel(logging.ERROR)  # 坏 PDF 很多，别把警告刷满屏

TYPES = {
    "doc": {".doc", ".docx", ".wps", ".wpt", ".xls", ".xlsx", ".et", ".csv", ".ppt", ".pptx", ".dps", ".pdf", ".txt",
            ".rtf", ".md", ".odt", ".ods", ".odp", ".ofd", ".epub"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff", ".svg", ".ico",
              ".raw", ".cr2", ".nef", ".arw", ".dng", ".psd"},
    "video": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".m4v", ".ts", ".webm", ".rmvb", ".rm", ".3gp", ".mpg"},
    "audio": {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma", ".ape", ".amr", ".opus"},
    "zip": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".cab", ".zst"},
    "exe": {".exe", ".msi", ".bat", ".cmd", ".lnk", ".com", ".ps1", ".vbs", ".appx", ".msix"},
}
TEXT_EXT = {".txt", ".md", ".csv", ".log", ".ini", ".cfg", ".conf", ".json", ".xml", ".yaml", ".yml", ".htm", ".html",
            ".css", ".js", ".ts", ".py", ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".php", ".rb",
            ".sh", ".bat", ".cmd", ".ps1", ".sql", ".tex", ".srt", ".ass", ".vue", ".kt", ".swift", ".rtf", ".reg"}
OOXML = {".docx": ("word/document.xml",), ".pptx": ("ppt/slides/",), ".xlsx": ("xl/sharedStrings.xml",),
         ".odt": ("content.xml",), ".ods": ("content.xml",), ".odp": ("content.xml",)}
BINARY_OFFICE = {".doc", ".xls", ".ppt", ".wps", ".et", ".dps"}
CONTENT_EXT = TEXT_EXT | set(OOXML) | BINARY_OFFICE | {".pdf"}
# “全部文档”默认只搜这些（代码、网页、配置文件太多，要搜就点“文本和代码”）
DOC_CONTENT = {".doc", ".docx", ".wps", ".rtf", ".odt", ".xls", ".xlsx", ".et", ".csv", ".ods", ".ppt", ".pptx", ".dps",
               ".odp", ".pdf", ".txt", ".md"}
CONTENT_MAX = 64 << 20
PDF_PAGES = 50  # PDF 只看前 50 页（读 PDF 很慢，一份几百页的能卡十几秒）
# 先搜读得快的，PDF 这类慢的放最后，这样结果出来得快
_COST = {".pdf": 3, ".xlsx": 2, ".pptx": 2, ".ods": 2, ".odp": 2, ".rtf": 2}  # 超过 64MB 的文件不读内容

# 默认不搜的地方（系统文件，普通人用不着；可以在界面上勾“包括系统文件”）
SYSTEM_DIRS = ("\\windows\\", "\\$recycle.bin\\", "\\system volume information\\", "\\$windows.~bt\\",
               "\\$windows.~ws\\", "\\windows.old\\", "\\programdata\\microsoft\\windows\\wer\\",
               "\\recovery\\", "\\config.msi\\", "\\msocache\\")
SKIP_CONTENT_DIRS = ("\\program files\\", "\\program files (x86)\\", "\\appdata\\local\\microsoft\\",
                     "\\node_modules\\", "\\.git\\", "\\site-packages\\", "\\appdata\\local\\temp\\")

# ---------- 拼音首字母（GB2312 一级汉字按拼音排序，用编码区间就能查首字母，不用带字典） ----------
_PY = [(45217, "a"), (45253, "b"), (45761, "c"), (46318, "d"), (46826, "e"), (47010, "f"), (47297, "g"),
       (47614, "h"), (48119, "j"), (49062, "k"), (49324, "l"), (49896, "m"), (50371, "n"), (50614, "o"),
       (50622, "p"), (50906, "q"), (51387, "r"), (51446, "s"), (52218, "t"), (52698, "w"), (52980, "x"),
       (53689, "y"), (54481, "z")]
_PY_CODES = [c for c, _ in _PY]
_CJK = re.compile(r"[\u4e00-\u9fff]")


def initials(name: str) -> str:
    """“工作报告.docx” → “gzbg.docx”；不认识的字（生僻字）保留原样。"""
    out = []
    for ch in name.lower():
        if "\u4e00" <= ch <= "\u9fff":
            try:
                b = ch.encode("gb2312")
                code = b[0] * 256 + b[1]
            except UnicodeEncodeError:
                code = 0
            if 45217 <= code < 55290:
                out.append(_PY[bisect.bisect_right(_PY_CODES, code) - 1][1])
                continue
        out.append(ch)
    return "".join(out)


def kind_of(name: str, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    ext = os.path.splitext(name)[1].lower()
    for k, s in TYPES.items():
        if ext in s:
            return k
    return "other"


class _Names:
    """一个盘列出来的名字：全部名字连成一整块 UTF-8（用换行隔开），另记每个名字从哪开始。
    比每个名字一个 Python 字符串省很多内存（几百万个文件时差好几倍）。"""

    def __init__(self, drive):
        self.blob = bytearray(b"\n")
        self.starts = array("I")
        self.parents = array("i")
        self.dirs = bytearray()
        self.add(drive, -1, True)

    def add(self, name, parent, is_dir):
        self.starts.append(len(self.blob))
        self.blob += name.encode("utf-8", "replace")
        self.blob += b"\n"
        self.parents.append(parent)
        self.dirs.append(1 if is_dir else 0)

    def __len__(self):
        return len(self.starts)


class _Index:
    """所有盘的文件，一个文件一项：名字、父文件夹（在本表里的序号，-1=盘根，-3=找不到父目录）、是不是文件夹。"""

    def __init__(self, blob=b"\n", starts=None, parents=None, dirs=None, built=0.0, how="", py=None):
        self.blob = bytes(blob)
        self.low = self.blob.lower()  # 只转英文字母；中文没有大小写
        self.starts = starts if starts is not None else array("I")
        self.parents = parents if parents is not None else array("i")
        self.dirs = dirs if dirs is not None else bytearray()
        self.count = len(self.starts)
        self.built, self.how = built, how
        if py is None:
            py = self._make_py()
        self.py_idx, self.py_blob, self.py_starts = py
        self._paths = {}

    def _make_py(self):
        """名字里有汉字的，另做一份拼音首字母，好让“gzbg”找到“工作报告”。"""
        py_idx, py_starts, out = array("i"), array("I"), bytearray(b"\n")
        for m in re.finditer(rb"[^\n]*[\xe4-\xe9][\x80-\xbf][\x80-\xbf][^\n]*", self.low):
            k = bisect.bisect_right(self.starts, m.start()) - 1
            py_idx.append(k)
            py_starts.append(len(out))
            out += initials(m.group().decode("utf-8", "replace")).encode("utf-8")
            out += b"\n"
        return py_idx, bytes(out), py_starts

    def _end(self, i):
        return self.starts[i + 1] - 1 if i + 1 < self.count else len(self.blob) - 1

    def name(self, i: int) -> str:
        return self.blob[self.starts[i]:self._end(i)].decode("utf-8", "replace")

    def _dir(self, j: int) -> str:
        """文件夹的路径（记住算过的，同一个文件夹下的文件就不用再一层层往上找）。"""
        p = self._paths.get(j)
        if p is None:
            par = self.parents[j]
            p = self.name(j) if par < 0 else self._dir(par) + "\\" + self.name(j)
            if len(self._paths) > 300000:
                self._paths.clear()
            self._paths[j] = p
        return p

    def path(self, i: int) -> str:
        par = self.parents[i]
        if par < 0:
            return self.name(i) + "\\"  # 盘根 “C:\\”
        return self._dir(par) + "\\" + self.name(i)

    def find(self, word: str, cap: int) -> list[int]:
        """名字里含 word 的项（word 已转小写）。关键字里没有换行，所以找到的位置一定在某一个名字里面。"""
        wb = word.encode("utf-8")
        out, seen = [], set()
        low, starts = self.low, self.starts
        pos = low.find(wb)
        while pos >= 0 and len(out) < cap:
            i = bisect.bisect_right(starts, pos) - 1
            seen.add(i)
            out.append(i)
            pos = low.find(wb, self._end(i))
        if word.isascii() and word.isalpha() and len(out) < cap:
            big, ps = self.py_blob, self.py_starts
            pos = big.find(wb)
            while pos >= 0 and len(out) < cap:
                k = bisect.bisect_right(ps, pos) - 1
                i = self.py_idx[k]
                if i not in seen:
                    seen.add(i)
                    out.append(i)
                pos = big.find(wb, ps[k + 1] - 1 if k + 1 < len(ps) else len(big))
        return out

    def with_ext(self, exts) -> list[int]:
        """扩展名在 exts 里的文件（不含文件夹）。"""
        if not exts:
            return []
        alt = b"|".join(re.escape(e.lstrip(".").encode()) for e in sorted(exts))
        out = []
        for m in re.finditer(rb"\.(?:" + alt + rb")\n", self.low):  # 扩展名一定在名字末尾、换行前
            i = bisect.bisect_right(self.starts, m.start()) - 1
            if not self.dirs[i]:
                out.append(i)
        return out

    def folders(self) -> list[int]:
        out, d, pos = [], self.dirs, self.dirs.find(1)
        while pos >= 0:
            out.append(pos)
            pos = d.find(1, pos + 1)
        return out

    @classmethod
    def merge(cls, parts, built, how):
        blob, starts, parents, dirs = bytearray(b"\n"), array("I"), array("i"), bytearray()
        for p in parts:
            base, off = len(blob) - 1, len(starts)
            blob += p.blob[1:]
            starts.extend([x + base for x in p.starts])
            parents.extend([x + off if x >= 0 else x for x in p.parents])
            dirs += p.dirs
        return cls(blob, starts, parents, dirs, built, how)

    # ---------- 存盘 ----------
    def save(self, file: str):
        data = marshal.dumps((3, self.built, self.how, self.blob, self.starts.tobytes(), self.parents.tobytes(),
                              bytes(self.dirs), self.py_idx.tobytes(), self.py_blob, self.py_starts.tobytes()))
        tmp = file + ".tmp"
        with open(tmp, "wb") as f:
            f.write(zlib.compress(data, 1))
        os.replace(tmp, file)

    @classmethod
    def load(cls, file: str):
        with open(file, "rb") as f:
            data = marshal.loads(zlib.decompress(f.read()))
        if data[0] != 3:
            raise ValueError(tr("modules.filesearch.3"))
        _, built, how, blob, st, par, dirs, pyi, pyb, pys = data
        starts, parents, py_idx, py_starts = array("I"), array("i"), array("i"), array("I")
        starts.frombytes(st)
        parents.frombytes(par)
        py_idx.frombytes(pyi)
        py_starts.frombytes(pys)
        return cls(blob, starts, parents, bytearray(dirs), built, how, (py_idx, pyb, py_starts))


class FileSearch:
    def __init__(self, be: Backend, data_dir: str):
        self.be = be
        self.file = os.path.join(data_dir, "找文件索引.dat")
        self.idx: _Index | None = None
        self.lock = threading.Lock()
        self.building = False
        self.build_note = ""
        self.build_count = 0
        self.build_error = ""
        self._stop = False
        if os.path.exists(self.file):
            try:
                self.idx = _Index.load(self.file)
            except Exception:  # noqa: BLE001  坏了就重建
                self.idx = None

    # ---------- 建索引 ----------
    def status(self) -> dict:
        i = self.idx
        return {"ready": i is not None, "count": i.count if i else 0, "building": self.building,
                "note": self.build_note, "progress": self.build_count, "error": self.build_error,
                "built": time.strftime("%m-%d %H:%M", time.localtime(i.built)) if i else "", "how": i.how if i else ""}

    def start_build(self) -> bool:
        with self.lock:
            if self.building:
                return False
            self.building, self.build_error, self.build_count = True, "", 0
        threading.Thread(target=self._build_safe, daemon=True).start()
        return True

    def stop(self):
        self._stop = True

    def _build_safe(self):
        try:
            idx = self.build()
            if idx is not None:
                self.idx = idx
                try:
                    os.makedirs(os.path.dirname(self.file), exist_ok=True)
                    idx.save(self.file)
                except OSError:
                    pass
        except Exception as e:  # noqa: BLE001
            self.build_error = str(e)
        finally:
            self.building = False
            self.build_note = ""

    def build(self) -> _Index | None:
        """每个盘各开一个线程同时列（读目录表时系统调用不占 Python 的锁，几个盘一起读快很多）。"""
        drives = self.be.fixed_drives()
        counts = {d: 0 for d in drives}
        self.build_note = tr("modules.filesearch.6", tr("modules.filesearch.5").join(d[0] for d in drives))

        def one(drive):
            def cnt(n):
                counts[drive] = n
                self.build_count = sum(counts.values())
            try:
                part = _Names(drive)
                self._from_mft(drive, part, cnt)
                how = tr("modules.filesearch.7")
            except InterruptedError:
                raise
            except Exception:  # noqa: BLE001  没管理员权限 / 不是 NTFS：一个个翻文件夹
                part = _Names(drive)
                self._from_walk(drive, part, cnt)
                how = tr("modules.filesearch.8")
            return part, how
        with ThreadPoolExecutor(max_workers=max(1, len(drives))) as pool:
            try:
                parts = list(pool.map(one, drives))
            except InterruptedError:
                return None
        if self._stop:
            return None
        self.build_note = tr("modules.filesearch.9")
        idx = _Index.merge([p for p, _ in parts], time.time(), tr("modules.filesearch.5").join(sorted({h for _, h in parts})))
        self.build_count = idx.count
        return idx

    def _from_mft(self, drive, part, cnt):
        ids, pend = {5: 0}, array("q")
        add_start, blob = part.starts.append, part.blob
        for batch in self.be.volume_entries(drive, on_count=cnt):
            if self._stop:
                raise InterruptedError
            k = len(part.starts)
            for j, (frn, pfrn, name, is_dir) in enumerate(batch, k):
                ids[frn] = j
                add_start(len(blob))
                blob += name.encode("utf-8", "replace")
                blob += b"\n"
            part.dirs.extend([1 if x[3] else 0 for x in batch])
            pend.extend([x[1] for x in batch])
        get = ids.get
        part.parents.extend([get(pf, -3) for pf in pend])  # -3：找不到父目录（系统元文件等），搜索时跳过

    def _from_walk(self, drive, part, cnt):
        top = self.be.host_path(drive + "\\")
        stack = [(top, 0)]
        is_win = self.be.name == "windows"
        while stack:
            if self._stop:
                raise InterruptedError
            folder, pid = stack.pop()
            try:
                it = os.scandir(folder)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        if is_win:
                            st = e.stat(follow_symlinks=False)
                            reparse = bool(getattr(st, "st_file_attributes", 0) & 0x400)
                        else:
                            reparse = e.is_symlink()
                        d = e.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    i = len(part)
                    part.add(e.name, pid, d)
                    if d and not reparse:
                        stack.append((e.path, i))
            cnt(len(part))

    # ---------- 按文件名搜 ----------
    def _ok_path(self, p: str, opts) -> bool:
        low = p.lower() + "\\"
        if not opts.get("system") and any(s in low for s in SYSTEM_DIRS):
            return False
        scope = (opts.get("scope") or "").lower().rstrip("\\")
        if scope and not (low.startswith(scope + "\\")):
            return False
        return True

    def search(self, q: str, opts: dict | None = None, limit: int = 300) -> dict:
        opts = opts or {}
        idx = self.idx
        if idx is None:
            return {"items": [], "total": 0, "more": False, "ready": False}
        t0 = time.time()
        words = [w for w in q.lower().replace("/", "\\").split() if w]
        kind = opts.get("type") or "all"
        if not words and kind == "all" and not opts.get("scope"):
            return {"items": [], "total": 0, "more": False, "ready": True}
        cap = 20000
        if words:
            path_words = [w for w in words if "\\" in w]
            name_words = [w for w in words if "\\" not in w] or [path_words[0].rsplit("\\", 1)[-1]]
            name_words.sort(key=len, reverse=True)
            if len(name_words) == 1:
                cand = idx.find(name_words[0], cap * 3)
            else:
                # 多个词：名字里至少有一个词，其余的词出现在名字或所在文件夹路径里都算（“微信 jpg”“system32 dll”）
                seen, cand = set(), []

                def all_in(i):
                    n = idx.name(i).lower()
                    if all(w in n for w in name_words):
                        return True
                    py = initials(n) if _CJK.search(n) else n
                    if all(w in n or w in py for w in name_words):
                        return True
                    low = idx.path(i).lower()
                    return all(w in low or w in py for w in name_words)
                for w in name_words:
                    for i in idx.find(w, cap):
                        if i not in seen:
                            seen.add(i)
                            if all_in(i):
                                cand.append(i)
                    if len(cand) >= cap:
                        break
        else:
            cand = idx.folders() if kind == "folder" else idx.with_ext(TYPES.get(kind)) if kind != "all" else []
            path_words = []
            if opts.get("scope") and kind == "all":
                cand = range(idx.count)
        hits = []
        for i in cand:
            par = idx.parents[i]
            if par < -1:
                continue
            is_dir = bool(idx.dirs[i])
            if kind == "folder":
                if not is_dir:
                    continue
            elif kind != "all" and (is_dir or kind_of(idx.name(i), False) != kind):
                continue
            if par == -1:
                continue  # 盘根本身
            p = idx.path(i)
            if not self._ok_path(p, opts):
                continue
            if path_words and not all(w in p.lower() for w in path_words):
                continue
            hits.append(i)
            if len(hits) >= cap:
                break
        more = len(hits) >= cap
        first = name_words[0] if words else ""

        def rank(i):
            n = idx.name(i).lower()
            stem = os.path.splitext(n)[0]
            return (0 if stem == first or n == first else 1 if n.startswith(first) else 2 if first in n else 3,
                    len(idx.path(i)))
        sort = opts.get("sort") or "rank"
        if sort == "rank":
            hits.sort(key=rank)
            show = hits[:limit]
            items = [self._item(i) for i in show]
        else:
            with ThreadPoolExecutor(max_workers=16) as ex:  # 大小、时间要一个个看：并行看，最多看 5000 个
                pool = list(ex.map(self._item, hits[:5000]))
            key = {"time": lambda x: -x["mtime"], "size": lambda x: -x["size"], "name": lambda x: x["name"].lower()}[sort]
            pool.sort(key=key)
            items = pool[:limit]
        return {"items": items, "total": len(hits), "more": more, "ready": True, "ms": int((time.time() - t0) * 1000)}

    def _item(self, i) -> dict:
        idx = self.idx
        p = idx.path(i)
        is_dir = bool(idx.dirs[i])
        size, mtime = 0, 0.0
        try:
            st = os.stat(self.be.host_path(p))
            size, mtime = (0 if is_dir else st.st_size), st.st_mtime
        except OSError:
            pass
        n = idx.name(i)
        return {"name": n, "path": p, "dir": is_dir, "kind": kind_of(n, is_dir),
                "size": size, "mtime": mtime}

    # ---------- 搜文件里的文字 ----------
    def content_candidates(self, opts: dict) -> list[str]:
        idx = self.idx
        if idx is None:
            return []
        kinds = opts.get("exts")
        out = []
        for i in idx.with_ext(set(kinds) & CONTENT_EXT if kinds else DOC_CONTENT):
            if idx.parents[i] < 0:
                continue
            p = idx.path(i)
            low = p.lower() + "\\"
            if not self._ok_path(p, opts):
                continue
            if not opts.get("system") and any(s in low for s in SKIP_CONTENT_DIRS):
                continue
            out.append(p)
        return out

    def content_search(self, q: str, opts: dict, live: "ContentLive") -> dict:
        words = [w for w in q.lower().split() if w]
        if not words:
            return {"count": 0}
        progress.set_text(tr("modules.filesearch.10"))
        files = self.content_candidates(opts)
        files.sort(key=lambda p: _COST.get(os.path.splitext(p)[1].lower(), 1))
        total = len(files)
        done = 0
        pool = ThreadPoolExecutor(max_workers=8)
        try:
            it = iter(files)
            futs = {}
            for p in it:
                futs[pool.submit(match_file, self.be.host_path(p), words)] = p
                if len(futs) >= 24:
                    break
            while futs:
                progress.check()
                fin, _ = wait(list(futs), timeout=0.2, return_when=FIRST_COMPLETED)
                for f in fin:
                    p = futs.pop(f)
                    done += 1
                    try:
                        r = f.result()
                    except Exception:  # noqa: BLE001  读不了的文件跳过
                        r = None
                    if r:
                        live.put({"path": p, "name": p.rsplit("\\", 1)[-1], "snippet": r[0], "hits": r[1],
                                  "kind": kind_of(p, False), "size": r[2], "mtime": r[3]})
                    nxt = next(it, None)
                    if nxt is not None:
                        futs[pool.submit(match_file, self.be.host_path(nxt), words)] = nxt
                if total and fin:
                    progress.set_text(tr("modules.filesearch.11", done, total, live.count()))
                    progress.note(p)
                    progress.frac(done / total)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return {"count": live.count(), "files": total}


class ContentLive:
    def __init__(self):
        self.lock = threading.Lock()
        self.items, self.sent = [], 0

    def put(self, x):
        with self.lock:
            self.items.append(x)

    def count(self):
        return len(self.items)

    def take(self):
        with self.lock:
            new = self.items[self.sent:]
            self.sent = len(self.items)
            return new


# ---------- 读文件里的文字 ----------
def _decode(b: bytes) -> str:
    if b[:3] == b"\xef\xbb\xbf":
        return b[3:].decode("utf-8", "replace")
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("gb18030", "replace")


_TAG = re.compile(r"<[^>]+>")


def _xml_text(x: bytes) -> str:
    s = x.decode("utf-8", "replace")
    s = re.sub(r"</w:p>|</a:p>|<w:br/>|<w:tab/>|</si>|</row>|</text:p>", "\n", s)
    return html.unescape(_TAG.sub("", s))


def file_text(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXT_EXT:
        with open(path, "rb") as f:
            b = f.read(CONTENT_MAX)
        if ext == ".rtf":
            return re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", _decode(b))
        return _decode(b)
    if ext in OOXML:
        parts = []
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if any(n.startswith(pre) for pre in OOXML[ext]) and n.endswith(".xml"):
                    parts.append(_xml_text(z.read(n)))
        return "\n".join(parts)
    if ext == ".pdf":
        import pypdf
        r = pypdf.PdfReader(path)
        out = []
        for k, pg in enumerate(r.pages):
            if k >= PDF_PAGES:
                break
            try:
                out.append(pg.extract_text() or "")
            except Exception:  # noqa: BLE001
                continue
        return "\n".join(out)
    return ""


def _snip(text: str, word: str) -> str:
    low = text.lower()
    k = low.find(word)
    if k < 0:
        return ""
    a, b = max(0, k - 30), min(len(text), k + len(word) + 50)
    s = re.sub(r"\s+", " ", text[a:b]).strip()
    return ("…" if a else "") + s + ("…" if b < len(text) else "")


def match_file(path: str, words: list[str]):
    """文件里有没有全部关键字；有就返回 (片段, 出现次数, 大小, 修改时间)。"""
    st = os.stat(path)
    if st.st_size > CONTENT_MAX or st.st_size == 0:
        return None
    ext = os.path.splitext(path)[1].lower()
    if ext in BINARY_OFFICE:
        with open(path, "rb") as f:
            b = f.read()
        low = b.lower()
        found = []
        for w in words:
            enc = [e for e in (w.encode("utf-16-le"), _try_enc(w, "gb18030"), w.encode("utf-8")) if e]
            hit = next((e for e in enc if e in low or e in b), None)
            if hit is None:
                return None
            found.append(hit)
        e = found[0]
        k = b.find(e) if e in b else low.find(e)
        if e == words[0].encode("utf-16-le"):
            a = max(0, k - 60) & ~1
            seg = b[a:k + len(e) + 100]
            text = seg.decode("utf-16-le", "replace")
        else:
            seg = b[max(0, k - 40):k + len(e) + 80]
            text = seg.decode("gb18030", "replace")
        # 老格式文件里文字前后夹着二进制，只留下常见的中英文和标点
        text = re.sub(r"[^\u4e00-\u9fff\u3000-\u303f\uff00-\uffef\x20-\x7e]+", " ", text)
        return _snip(text, words[0]) or words[0], 1, st.st_size, st.st_mtime
    text = file_text(path)
    low = text.lower()
    if not all(w in low for w in words):
        return None
    return _snip(text, words[0]), low.count(words[0]), st.st_size, st.st_mtime


def _try_enc(w, enc):
    try:
        return w.encode(enc)
    except UnicodeEncodeError:
        return b""
