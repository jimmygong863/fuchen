"""读 FAT12/16/32 和 exFAT 盘（U 盘、存储卡、移动硬盘常用的格式）——只读。

FAT32 删文件：目录里那一条的第一个字节改成 0xE5，文件占的簇链在 FAT 表里清零，内容本身不动。
  长文件名（中文名一定有）存在前面几条 LFN 记录里，删了以后字还在，只是序号被盖掉，
  用短名校验和反推回来，连短名被盖掉的第一个字母也能找回。
  Windows 删 FAT32 文件时还会把起始簇号的高 16 位清零，大于 65535 簇的位置要靠内容去试。
exFAT 删文件：只把“在用”那一位清掉，名字、起始簇、大小都还在；
  标着“连续存放”的文件基本能原样找回。
"""
from __future__ import annotations

from ..i18n import tr

import array
import struct
import time


class FatError(Exception):
    pass


def dos_time(d: int, t: int) -> int:
    if not d:
        return 0
    try:
        return int(time.mktime(((d >> 9) + 1980, (d >> 5) & 15 or 1, d & 31 or 1,
                                t >> 11, (t >> 5) & 63, (t & 31) * 2, 0, 0, -1)))
    except (OverflowError, ValueError):
        return 0


def lfn_checksum(short: bytes) -> int:
    s = 0
    for b in short:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _short_name(raw: bytes, lower: int) -> str:
    base = raw[:8].rstrip(b" ").decode("gbk", "replace")
    ext = raw[8:11].rstrip(b" ").decode("gbk", "replace")
    if lower & 0x08:
        base = base.lower()
    if lower & 0x10:
        ext = ext.lower()
    return base + ("." + ext if ext else "")


class FatVolume:
    def __init__(self, read):
        self.read = read
        bs = read(0, 512)
        if len(bs) < 512:
            raise FatError(tr("modules.fatfs.1"))
        u16 = lambda o: struct.unpack_from("<H", bs, o)[0]   # noqa: E731
        u32 = lambda o: struct.unpack_from("<I", bs, o)[0]   # noqa: E731
        self._fat = None
        self._bitmap = None
        if bs[3:11] == b"EXFAT   ":
            self.kind = "exFAT"
            bps = 1 << bs[0x6C]
            self.cs = bps << bs[0x6D]
            self.fat_off = u32(0x50) * bps
            self.fat_len = u32(0x54) * bps
            self.data_off = u32(0x58) * bps
            self.ncl = u32(0x5C)
            self.root = u32(0x60)
            self.size = struct.unpack_from("<Q", bs, 0x48)[0] * bps
            if not (9 <= bs[0x6C] <= 12 and self.cs <= 1 << 25 and self.ncl):
                raise FatError(tr("modules.fatfs.2"))
            self.eoc = 0xFFFFFFF8
        else:
            bps, spc, rsvd, nf = u16(0x0B), bs[0x0D], u16(0x0E), bs[0x10]
            rootn, tot, fsz = u16(0x11), u16(0x13) or u32(0x20), u16(0x16) or u32(0x24)
            if bps not in (512, 1024, 2048, 4096) or not spc or spc & (spc - 1) or not nf or not fsz or bs[510:512] != b"\x55\xAA":
                raise FatError(tr("modules.fatfs.3"))
            self.cs = bps * spc
            root_secs = (rootn * 32 + bps - 1) // bps
            self.fat_off = rsvd * bps
            self.fat_len = fsz * bps
            self.data_off = (rsvd + nf * fsz + root_secs) * bps
            self.ncl = (tot - rsvd - nf * fsz - root_secs) // spc
            self.size = tot * bps
            self.kind = "FAT12" if self.ncl < 4085 else "FAT16" if self.ncl < 65525 else "FAT32"
            self.root = u32(0x2C) if self.kind == "FAT32" else None
            self.root_off, self.root_len = (rsvd + nf * fsz) * bps, rootn * 32
            self.eoc = {"FAT12": 0xFF8, "FAT16": 0xFFF8, "FAT32": 0x0FFFFFF8}[self.kind]

    # ---------- 簇 ----------
    def off(self, c: int) -> int:
        return self.data_off + (c - 2) * self.cs

    def fat(self):
        if self._fat is None:
            n = self.ncl + 2
            if self.kind == "FAT12":
                raw = self.read(self.fat_off, (n * 3 + 1) // 2 + 1)
                f = array.array("I", [0]) * n
                for c in range(n):
                    o = c * 3 // 2
                    if o + 1 >= len(raw):
                        break
                    v = raw[o] | raw[o + 1] << 8
                    f[c] = v >> 4 if c & 1 else v & 0xFFF
            else:
                w = 2 if self.kind == "FAT16" else 4
                raw = self.read(self.fat_off, min(self.fat_len, n * w))
                f = array.array("H" if w == 2 else "I")
                f.frombytes(raw[:len(raw) // w * w])
                if self.kind == "FAT32":
                    f = array.array("I", (x & 0x0FFFFFFF for x in f))
            self._fat = f
        return self._fat

    def bitmap(self):
        """exFAT 的簇位图：第 2 簇对应第 0 位。"""
        if self._bitmap is None:
            data = self._dir_data([(self.root, 0)], live_chain=True)
            for i in range(0, len(data) - 31, 32):
                if data[i] == 0x81:
                    first, ln = struct.unpack_from("<IQ", data, i + 20)
                    self._bitmap = self.read(self.off(first), ln)
                    break
            else:
                raise FatError(tr("modules.fatfs.4"))
        return self._bitmap

    def used(self, c: int) -> bool:
        if not 2 <= c < self.ncl + 2:
            return True
        if self.kind == "exFAT":
            bm = self.bitmap()
            i = c - 2
            return i // 8 >= len(bm) or bool(bm[i // 8] >> (i % 8) & 1)
        f = self.fat()
        return c >= len(f) or f[c] != 0

    def used_frac(self, runs) -> float:
        n = u = 0
        for s, k in runs:
            for c in range(s, s + k):
                n += 1
                u += self.used(c)
        return u / n if n else 0.0

    def chain(self, c: int, limit: int = 1 << 24):
        out, seen = [], set()
        f = self.fat()
        while 2 <= c < self.ncl + 2 and c not in seen and len(out) < limit:
            seen.add(c)
            out.append(c)
            if c >= len(f):
                break
            n = f[c]
            if n >= self.eoc or n < 2:
                break
            c = n
        return _to_runs(out)

    def free_runs(self):
        """所有空闲簇，连成一段一段：[(起始簇, 个数)]"""
        out, s = [], None
        for c in range(2, self.ncl + 2):
            if not self.used(c):
                if s is None:
                    s = c
            elif s is not None:
                out.append((s, c - s))
                s = None
        if s is not None:
            out.append((s, self.ncl + 2 - s))
        return out

    def extents(self, runs, size: int):
        """簇 -> 盘上的字节位置 [(偏移, 长度)]，总长截到 size。"""
        out, left = [], size
        for s, k in runs:
            if left <= 0:
                break
            n = min(left, k * self.cs)
            out.append((self.off(s), n))
            left -= n
        return out

    def _dir_data(self, runs, live_chain=False, limit=1 << 22) -> bytes:
        if live_chain:
            runs = self.chain(runs[0][0])
        out = bytearray()
        for s, k in runs:
            out += self.read(self.off(s), k * self.cs)
            if len(out) >= limit:
                break
        return bytes(out)

    # ---------- 目录 ----------
    def _fat_entries(self, data):
        lfn = []
        for i in range(0, len(data) - 31, 32):
            e = data[i:i + 32]
            b0, attr = e[0], e[11]
            if b0 == 0:
                break
            if attr == 0x0F:
                if b0 & 0x40 and b0 != 0xE5:
                    lfn = []
                lfn.append((e[13], e[1:11] + e[14:26] + e[28:32], b0 == 0xE5))
                continue
            parts, lfn = lfn, []
            if attr & 0x08:
                continue
            deleted = b0 == 0xE5
            short = bytearray(e[:11])
            name, guess = None, False
            if parts and len({p[0] for p in parts}) == 1 and all(p[2] == deleted for p in parts):
                chk = parts[0][0]
                if deleted:
                    for ch in range(0x20, 0x100):
                        short[0] = ch
                        if lfn_checksum(short) == chk:
                            break
                    else:
                        short[0] = 0xE5
                ok = lfn_checksum(short) == chk
                if ok:
                    raw = b"".join(p[1] for p in reversed(parts))
                    name = raw.decode("utf-16-le", "replace").split("\0")[0].replace("\uffff", "")
            if not name:
                if deleted:
                    short[0] = ord("_")
                    guess = True
                name = _short_name(bytes(short), e[12])
            if name in (".", ".."):
                continue
            hi = struct.unpack_from("<H", e, 20)[0] if self.kind == "FAT32" else 0
            clus = hi << 16 | struct.unpack_from("<H", e, 26)[0]
            yield {"name": name, "dir": bool(attr & 0x10), "clus": clus, "size": struct.unpack_from("<I", e, 28)[0],
                   "mtime": dos_time(*struct.unpack_from("<H", e, 24), struct.unpack_from("<H", e, 22)[0]),
                   "deleted": deleted, "guess": guess, "hi0": self.kind == "FAT32" and deleted and hi == 0,
                   "contig": True}

    def _exfat_entries(self, data):
        i = 0
        while i + 32 <= len(data):
            t = data[i]
            if t == 0:
                break
            if t in (0x85, 0x05):
                sc = data[i + 1]
                st = data[i + 32:i + 64]
                if 2 <= sc <= 18 and len(st) == 32 and st[0] & 0x7F == 0x40:
                    deleted = t == 0x05
                    attr = struct.unpack_from("<H", data, i + 4)[0]
                    ts = struct.unpack_from("<I", data, i + 12)[0]
                    flags, nlen = st[1], st[3]
                    first, dlen = struct.unpack_from("<IQ", st, 20)
                    chars = b"".join(data[i + 32 * k + 2:i + 32 * k + 32] for k in range(2, sc + 1)
                                     if data[i + 32 * k] & 0x7F == 0x41)
                    name = chars.decode("utf-16-le", "replace")[:nlen]
                    if name:
                        yield {"name": name, "dir": bool(attr & 0x10), "clus": first, "size": dlen,
                               "mtime": dos_time(ts >> 16, ts & 0xFFFF), "deleted": deleted, "guess": False,
                               "hi0": False, "contig": bool(flags & 2)}
                    i += 32 * (sc + 1)
                    continue
            i += 32

    def _runs_for(self, e, live: bool):
        n = max(1, -(-e["size"] // self.cs))
        if live and not e["deleted"] and not e["contig"]:
            return self.chain(e["clus"])
        if self.kind == "exFAT" and not e["contig"]:
            ch = self.chain(e["clus"], n + 1)          # 删了以后 FAT 链通常还留着
            if sum(k for _, k in ch) == n:
                return ch
        return [(e["clus"], n)]

    def walk(self, drive: str, check=lambda: None):
        """把整个盘的目录走一遍，给出删掉的文件（删掉的文件夹里的文件也算）。"""
        if self.kind in ("FAT12", "FAT16"):
            root = self.read(self.root_off, self.root_len)
        else:
            root = self._dir_data([(self.root, 0)], live_chain=True)
        stack = [(root, drive, True, 0)]
        seen = set()
        ents = self._exfat_entries if self.kind == "exFAT" else self._fat_entries
        while stack:
            data, path, live, depth = stack.pop()
            check()
            for e in ents(data):
                alive = live and not e["deleted"]
                if e["dir"]:
                    if depth > 40 or e["clus"] < 2 or e["clus"] in seen or e["clus"] >= self.ncl + 2:
                        continue
                    seen.add(e["clus"])
                    sub = self._read_dir(e, alive)
                    if sub:
                        stack.append((sub, path + "\\" + e["name"], alive, depth + 1))
                    continue
                if alive or e["size"] == 0 or e["clus"] < 2:
                    continue
                e["folder"] = path
                e["runs"] = self._runs_for(e, False)
                yield e

    def _read_dir(self, e, alive: bool) -> bytes:
        if alive:
            if self.kind == "exFAT" and e["contig"]:
                n = max(1, -(-e["size"] // self.cs))
                return self._dir_data([(e["clus"], n)])
            return self._dir_data([(e["clus"], 0)], live_chain=True)
        # 删掉的文件夹：只能假设它是连续放的，读到看着不像目录为止。
        # 真机上 Windows 删文件夹时会把文件夹那一块清成 0，这时只能靠深度找回；相机、手机删的有时还留着
        if self.kind == "exFAT":
            n = max(1, -(-e["size"] // self.cs))
            runs = self._runs_for(e, False)
            if self.used_frac(runs) > 0:
                return b""
            return self._dir_data(runs, limit=n * self.cs)
        # 文件夹开头的“.”条目记着它自己的完整簇号：高 16 位被清零了的，挨个试高位，对得上的就是
        cands = [e["clus"]]
        if e["hi0"]:
            cands += [h << 16 | e["clus"] for h in range(1, ((self.ncl + 2) >> 16) + 1)]
        for c0 in cands:
            if c0 >= self.ncl + 2 or self.used(c0):
                continue
            first = self.read(self.off(c0), self.cs)
            if first[:11] == b".          " and first[32:43] == b"..         " and \
                    struct.unpack_from("<H", first, 20)[0] << 16 | struct.unpack_from("<H", first, 26)[0] == c0:
                break
        else:
            return b""                      # 这个文件夹原来的位置已经被别的东西用了
        out = bytearray(first)
        c = c0 + 1
        while not any(out[i] == 0 for i in range(0, len(out), 32)) and len(out) < 64 * self.cs and not self.used(c):
            out += self.read(self.off(c), self.cs)
            c += 1
        return bytes(out)


def _to_runs(cl):
    runs = []
    for c in cl:
        if runs and runs[-1][0] + runs[-1][1] == c:
            runs[-1] = (runs[-1][0], runs[-1][1] + 1)
        else:
            runs.append((c, 1))
    return runs


def read_extents(read, ext, chunk=1 << 22):
    for off, n in ext:
        pos = 0
        while pos < n:
            k = min(chunk, n - pos)
            b = read(off + pos, k)
            if not b:
                return
            yield b
            pos += len(b)
