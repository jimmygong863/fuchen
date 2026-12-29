"""重复图片查找（基于图片内容）。

每张图算两个“感知哈希”：
  - pHash：缩到 32x32 灰度，做二维 DCT，取左上 8x8 低频与中位数比较，得 64 位。
           对缩放、JPEG 重压缩、轻微调色很稳。
  - dHash：缩到 9x8，比较相邻像素明暗，得 64 位。用作第二道确认，减少误判。
两张图 pHash 汉明距离 ≤ 阈值 且 dHash 距离 ≤ 阈值，只算“候选”。候选还要过细比对才算同一张图：
  - 宽高比基本一样（差 3% 以内）；
  - 放大到 128×128 灰度、分成 8×8=64 块逐块比：哪怕只有一块差得多（同一模板换了标题文字、
    同一场景里人换了动作）也判为不同的图；再比 16×16 彩色，颜色不同（红瓶子和黑瓶子）也不算。
分组不串联：组里每一张都必须和组里其它每一张都通过细比对（A 像 B、B 像 C，不代表 A 像 C）。
宁可漏掉几组，也不能把不同的图当成重复的移走。
近邻搜索用 BK 树，几万张图也能很快分组。
每组建议保留分辨率最高、其次文件最大的一张。
"""
from __future__ import annotations

from ..i18n import tr

import os
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps
from .. import progress as _P

try:
    from pillow_heif import register_heif_opener  # 可选：支持手机 HEIC
    register_heif_opener()
except Exception:  # noqa: BLE001
    pass

Image.MAX_IMAGE_PIXELS = 200_000_000
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".heic", ".heif"}


def _dct_matrix(n: int) -> np.ndarray:
    k = np.arange(n)
    m = np.cos(np.pi * (2 * k[None, :] + 1) * k[:, None] / (2 * n)) * np.sqrt(2 / n)
    m[0] /= np.sqrt(2)
    return m


_D32 = _dct_matrix(32)


def _load_rgb(path: str, draft=256) -> tuple[Image.Image, tuple[int, int]]:
    im = Image.open(path)
    size = im.size
    # 有 EXIF 旋转时宽高互换
    if im.getexif().get(0x0112, 1) in (5, 6, 7, 8):
        size = (size[1], size[0])
    im.draft("RGB", (draft, draft))  # JPEG 直接按小尺寸解码，快很多
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P", "PA"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    return im.convert("RGB"), size


def _load_gray(path: str) -> tuple[Image.Image, tuple[int, int]]:
    im, size = _load_rgb(path)
    return im.convert("L"), size


# ---------- 细比对 ----------
# 阈值来自用户真机上 9000 多张微信图片和 900 多张老照片的实测（2026-12-28）：
#   缩小一半/四分之一、重压缩、转 PNG、加小水印的同一张图：整体差 ≤ 0.02（缩到很小 ≤ 0.085）
#   连拍、视频相邻帧、同一模板换了文字：整体差从 0.03 左右开始
# 所以分两档：“完全相同”默认勾选删除；“相似”只放在一起给你看，默认一张都不删。
FINE = 128            # 灰度比对尺寸
BLOCK = 16            # 每块 16×16 像素，共 8×8=64 块
SAME_MEAN = 0.03      # “完全相同”：整图平均差上限（按标准差归一）
SAME_BLOCK = 0.20     # “完全相同”：最差那一块的上限（挡住换了文字、加了大水印的）
SAME_COLOR = 8.0      # “完全相同”：16×16 彩色（去掉整体偏色后）平均差上限（0~255）
SIM_COLOR = 12.5      # “相似”：颜色差太多（红瓶子和黑瓶子 14.7）连相似都不算；调亮/加饱和度的副本最多 11.8
RATIO_MAX = 0.03      # 宽高比相差超过 3% 不算同一张，也不算相似（裁剪过的另当别论）


def fine_sig(path: str):
    """细比对用的特征：(128×128 归一化灰度, 16×16 彩色)。读不了返回 None。"""
    try:
        rgb, _ = _load_rgb(path, draft=512)
    except Exception:  # noqa: BLE001
        return None
    g = np.asarray(rgb.convert("L").resize((FINE, FINE), Image.BILINEAR), dtype=np.float32)
    # 轻微模糊：抹掉 JPEG 噪点和缩放锯齿，文字、轮廓这些真正的差别还在
    g = (g + np.roll(g, 1, 0) + np.roll(g, -1, 0) + np.roll(g, 1, 1) + np.roll(g, -1, 1)) / 5
    z = (g - g.mean()) / (g.std() + 8.0)
    c = np.asarray(rgb.resize((16, 16), Image.BILINEAR), dtype=np.float32)
    c -= c.reshape(-1, 3).mean(axis=0)  # 去掉整体偏色/调亮：只比“哪里是什么颜色”
    return z, c


def fine_diff(a, b) -> tuple[float, float, float]:
    """(整图平均差, 最差那一块的差, 彩色平均差)。"""
    d = np.abs(a[0] - b[0])
    n = FINE // BLOCK
    blocks = d.reshape(n, BLOCK, n, BLOCK).mean(axis=(1, 3))
    return float(d.mean()), float(blocks.max()), float(np.abs(a[1] - b[1]).mean())


def is_same(diff) -> bool:
    m, blk, col = diff
    return m <= SAME_MEAN and blk <= SAME_BLOCK and col <= SAME_COLOR


def _ratio_ok(a: "ImgInfo", b: "ImgInfo") -> bool:
    ra, rb = a.width / max(1, a.height), b.width / max(1, b.height)
    return abs(ra - rb) / max(ra, rb) <= RATIO_MAX


def phash(gray: Image.Image) -> int:
    a = np.asarray(gray.resize((32, 32), Image.LANCZOS), dtype=np.float64)
    d = _D32 @ a @ _D32.T
    low = d[:8, :8].flatten()
    med = np.median(low[1:])  # 去掉直流分量
    bits = low > med
    return int("".join("1" if b else "0" for b in bits), 2)


def dhash(gray: Image.Image) -> int:
    a = np.asarray(gray.resize((9, 8), Image.LANCZOS), dtype=np.int16)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


@dataclass
class ImgInfo:
    path: str
    size: int
    width: int
    height: int
    ph: int
    dh: int


@dataclass
class ImgGroup:
    images: list[ImgInfo] = field(default_factory=list)
    keep: str = ""
    same: set = field(default_factory=set)   # 和保留那张“完全相同”的（默认删除）；其余只是相似（默认保留）

    @property
    def wasted(self):
        """默认会删掉的（完全相同的副本）能腾出的空间。"""
        return sum(i.size for i in self.images if i.path in self.same)

    @property
    def kind(self) -> str:
        return "same" if len(self.same) == len(self.images) - 1 else "similar"


class BKTree:
    def __init__(self):
        self.root = None  # (hash, [idx], {dist: child})

    def add(self, h, idx):
        if self.root is None:
            self.root = [h, [idx], {}]
            return
        node = self.root
        while True:
            d = hamming(h, node[0])
            if d == 0:
                node[1].append(idx)
                return
            nxt = node[2].get(d)
            if nxt is None:
                node[2][d] = [h, [idx], {}]
                return
            node = nxt

    def query(self, h, radius):
        out, stack = [], [self.root] if self.root else []
        while stack:
            node = stack.pop()
            d = hamming(h, node[0])
            if d <= radius:
                out += node[1]
            for dist, ch in node[2].items():
                if d - radius <= dist <= d + radius:
                    stack.append(ch)
        return out


def hash_image(path: str) -> ImgInfo | None:
    try:
        gray, (w, h) = _load_gray(path)
        return ImgInfo(path, os.path.getsize(path), w, h, phash(gray), dhash(gray))
    except Exception:  # noqa: BLE001  损坏/不支持的图片直接跳过
        return None


def iter_images(roots, min_bytes=1024, excludes=()):
    for root in roots:
        for dp, dns, fns in os.walk(root):
            low = dp.replace("/", "\\").lower() + "\\"
            if any(e in low for e in excludes):
                dns[:] = []
                continue
            for fn in fns:
                if os.path.splitext(fn)[1].lower() in IMAGE_EXTS:
                    fp = os.path.join(dp, fn)
                    try:
                        if os.path.getsize(fp) >= min_bytes:
                            yield fp
                    except OSError:
                        pass


class Live:
    """扫描途中已经找到的组：界面每秒来取一次新变化，边扫边显示；中途停止时就用它当结果。"""

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self.groups: list[ImgGroup] = []
        self._dirty: set[int] = set()

    def put(self, gid: int, g: ImgGroup) -> None:
        with self._lock:
            if gid == len(self.groups):
                self.groups.append(g)
            else:
                self.groups[gid] = g
            self._dirty.add(gid)

    def take(self) -> list[tuple[int, ImgGroup]]:
        """取走上次以来新出现或变了的组。"""
        with self._lock:
            d = sorted(self._dirty)
            self._dirty.clear()
            return [(i, self.groups[i]) for i in d]

    def result(self) -> list[ImgGroup]:
        with self._lock:
            gs = list(self.groups)
        return sorted(gs, key=lambda g: (g.kind != "same", -g.wasted))


def _best(infos, idx):
    return max(idx, key=lambda i: (infos[i].width * infos[i].height, infos[i].size, -len(infos[i].path)))


class _Stream:
    """一边分析一边比：每来一张新图，就跟已经分析过的图找候选；候选的细比对特征在另一组线程里算，
    算好一对比一对，相同/相似的马上放进 Live（同样不串联：进组要和组里每一张都相似）。"""

    def __init__(self, p_thresh, d_thresh, live: Live, pool):
        self.pt, self.dt, self.live, self.pool = p_thresh, d_thresh, live, pool
        self.infos: list[ImgInfo] = []
        self.tree = BKTree()
        self.sigs: dict[int, object] = {}
        self.futs: dict = {}
        self.pairs: list[tuple[int, int]] = []
        self.gid: dict[int, int] = {}
        self.members: list[list[int]] = []
        self.cache: dict[tuple[int, int], tuple | None] = {}

    def add(self, info: ImgInfo) -> None:
        i = len(self.infos)
        self.infos.append(info)
        for j in self.tree.query(info.ph, self.pt):
            b = self.infos[j]
            if hamming(info.dh, b.dh) <= self.dt and _ratio_ok(info, b):
                for k in (i, j):
                    if k not in self.sigs and k not in self.futs:
                        self.futs[k] = self.pool.submit(fine_sig, self.infos[k].path)
                self.pairs.append((j, i))
        self.tree.add(info.ph, i)

    def pending(self) -> int:
        return len(self.futs)

    def pump(self) -> None:
        for k, f in list(self.futs.items()):
            if f.done():
                try:
                    self.sigs[k] = f.result()
                except Exception:  # noqa: BLE001
                    self.sigs[k] = None
                del self.futs[k]
        rest = []
        for a, b in self.pairs:
            if a in self.sigs and b in self.sigs:
                self._pair(a, b)
            else:
                rest.append((a, b))
        self.pairs = rest

    def diff(self, i, j):
        key = (min(i, j), max(i, j))
        if key not in self.cache:
            a, b = self.infos[i], self.infos[j]
            r = None
            if hamming(a.ph, b.ph) <= self.pt and hamming(a.dh, b.dh) <= self.dt and _ratio_ok(a, b):
                sa, sb = self.sigs.get(i), self.sigs.get(j)
                if sa is not None and sb is not None:
                    r = fine_diff(sa, sb)
                    if r[2] > SIM_COLOR:
                        r = None
            self.cache[key] = r
        return self.cache[key]

    def _pair(self, a, b) -> None:
        if self.diff(a, b) is None:
            return
        ga, gb = self.gid.get(a), self.gid.get(b)
        if ga is not None and gb is not None:
            return
        if ga is None and gb is None:
            g = len(self.members)
            self.members.append([a, b])
            self.gid[a] = self.gid[b] = g
        else:
            g, x = (ga, b) if ga is not None else (gb, a)
            if not all(self.diff(m, x) is not None for m in self.members[g]):
                return
            self.members[g].append(x)
            self.gid[x] = g
        mem = self.members[g]
        keep = _best(self.infos, mem)
        grp = ImgGroup(sorted((self.infos[m] for m in mem), key=lambda x: x.path), self.infos[keep].path)
        grp.same = {self.infos[m].path for m in mem if m != keep and self.diff(keep, m) is not None
                    and is_same(self.diff(keep, m))}
        self.live.put(g, grp)


def find_similar(roots, p_thresh=10, d_thresh=12, min_bytes=1024, excludes=(),
                 progress=None, should_stop=None, workers=None, live: Live | None = None) -> list[ImgGroup]:
    """找相同/相似的图片。live：传进来就能在扫描途中看到已经找到的组（界面边扫边显示）。
    用户按停止时抛出 progress.Stopped；这时 live.result() 就是已经找到的那些组。"""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _Timeout
    live = live if live is not None else Live()
    _P.set_text(tr("modules.dupimage.1"))
    _P.note(tr("modules.dupimage.2").join(map(str, roots)))
    paths = []
    for p in iter_images(roots, min_bytes, excludes):
        paths.append(p)
        if len(paths) % 100 == 0:
            _P.note(tr("modules.dupimage.3", len(paths), p))
            _P.frac(0.03 * _P.soft(len(paths), 20000))
    _P.frac(0.03)
    n = len(paths)
    cpu = os.cpu_count() or 2
    hpool = ThreadPoolExecutor(max_workers=workers or min(8, cpu))
    spool = ThreadPoolExecutor(max_workers=min(8, cpu))
    st = _Stream(p_thresh, d_thresh, live, spool)

    def stop_now():
        if should_stop and should_stop():
            raise _P.Stopped()
        _P.check()

    try:
        futs = [hpool.submit(hash_image, p) for p in paths]
        _P.set_text(tr("modules.dupimage.4", n))
        for k, f in enumerate(futs, 1):
            while True:
                try:
                    info = f.result(timeout=0.2)
                    break
                except _Timeout:
                    stop_now()
                    st.pump()
            if info:
                st.add(info)
            st.pump()
            stop_now()
            _P.frac(0.03 + 0.82 * k / max(1, n))
            _P.note(tr("modules.dupimage.5", k, n, paths[k - 1]))
        _P.set_text(tr("modules.dupimage.6"))
        total = st.pending() or 1
        while st.pending():
            stop_now()
            _P.frac(0.85 + 0.07 * (1 - st.pending() / total))
            _P.note(tr("modules.dupimage.7", st.pending()))
            futures_wait = next(iter(st.futs.values()))
            try:
                futures_wait.result(timeout=0.2)
            except Exception:  # noqa: BLE001  包括超时；坏图在 pump 里记成 None
                pass
            st.pump()
        st.pump()
    finally:
        hpool.shutdown(wait=False, cancel_futures=True)
        spool.shutdown(wait=False, cancel_futures=True)
    _P.frac(0.92)
    with _P.span(0.92, 1):
        return group_infos(st.infos, p_thresh, d_thresh, sigs=st.sigs)


def group_infos(infos: list[ImgInfo], p_thresh=10, d_thresh=12, sigs=None) -> list[ImgGroup]:
    """分组。不串联：组里每一张都要和组里其它每一张都相似。
    每组保留画质最好的一张；和它“完全相同”的标记为默认删除，只是“相似”的默认保留。"""
    tree = BKTree()
    for i, inf in enumerate(infos):
        tree.add(inf.ph, i)
    sigs: dict[int, object] = dict(sigs or {})

    def sig(i):
        if i not in sigs:
            sigs[i] = fine_sig(infos[i].path)
        return sigs[i]

    cache: dict[tuple[int, int], tuple | None] = {}

    def diff(i, j):
        """None = 连相似都不算；否则 (平均差, 最差块, 颜色差)。"""
        key = (min(i, j), max(i, j))
        if key not in cache:
            a, b = infos[i], infos[j]
            r = None
            if hamming(a.ph, b.ph) <= p_thresh and hamming(a.dh, b.dh) <= d_thresh and _ratio_ok(a, b):
                sa, sb = sig(i), sig(j)
                if sa is not None and sb is not None:
                    r = fine_diff(sa, sb)
                    if r[2] > SIM_COLOR:
                        r = None
            cache[key] = r
        return cache[key]

    cand: dict[int, list[int]] = {}
    for i, inf in enumerate(infos):
        for j in tree.query(inf.ph, p_thresh):
            if j != i and hamming(inf.dh, infos[j].dh) <= d_thresh:
                cand.setdefault(i, []).append(j)
    # 细比对要用的特征：候选图一起多线程算好（解码图片时不占 Python 锁，多核能用上）
    need = [i for i in cand if i not in sigs]
    if need:
        from concurrent.futures import ThreadPoolExecutor
        _P.set_text(tr("modules.dupimage.8", len(need)))
        with ThreadPoolExecutor(max_workers=min(16, (os.cpu_count() or 2))) as ex:
            for n, (i, sg) in enumerate(zip(need, ex.map(lambda k: fine_sig(infos[k].path), need)), 1):
                sigs[i] = sg
                _P.note(tr("modules.dupimage.5", n, len(need), infos[i].path))
                _P.frac(0.5 * n / len(need))
    _P.set_text(tr("modules.dupimage.9"))
    quality = lambda i: (infos[i].width * infos[i].height, infos[i].size, -len(infos[i].path))
    order = sorted(cand, key=quality, reverse=True)
    used: set[int] = set()
    groups = []
    for n, i in enumerate(order):
        if n % 20 == 0:
            _P.note(tr("modules.dupimage.10", n, len(order), infos[i].path))
            _P.frac(0.5 + 0.5 * n / max(1, len(order)))
        if i in used:
            continue
        members = [i]
        # 先收和它完全相同的，再收相似的
        rest = [j for j in cand[i] if j not in used and diff(i, j) is not None]
        rest.sort(key=lambda j: (not is_same(diff(i, j)), diff(i, j)[0]))
        for j in rest:
            if all(diff(m, j) is not None for m in members):
                members.append(j)
        if len(members) < 2:
            continue
        used.update(members)
        g = ImgGroup(sorted((infos[m] for m in members), key=lambda x: x.path), infos[i].path)
        g.same = {infos[m].path for m in members[1:] if is_same(diff(i, m))}
        groups.append(g)
    groups.sort(key=lambda g: (g.kind != "same", -g.wasted))
    return groups
