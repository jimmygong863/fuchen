"""造小小的 FAT32 / exFAT 盘映像（U 盘、存储卡），给模拟环境和测试用。

照着 Windows 删文件的样子来：FAT32 删掉的条目第一个字节改成 0xE5、FAT 链清零、起始簇高 16 位清零；
exFAT 只清“在用”那一位和簇位图。还能在空闲的地方放几个“没有目录记录”的文件，当作格式化前留下的，给深度找回用。
"""
from __future__ import annotations

import random
import struct
import time

ROOT = 0


def dos_ts(ts: float) -> tuple[int, int]:
    t = time.localtime(ts)
    return ((t.tm_year - 1980) << 9 | t.tm_mon << 5 | t.tm_mday), (t.tm_hour << 11 | t.tm_min << 5 | t.tm_sec // 2)


def fake_jpeg(seed: int, n: int = 6000, date: str | None = None) -> bytes:
    """结构完整的 JPEG（SOI、EXIF、DQT、SOF0、DHT、SOS、数据、EOI），够解析器和“看开头”用。"""
    rnd = random.Random(seed)
    exif = b"Exif\0\0" + (date.encode() + b"\0" if date else b"") + b"\0" * 20
    out = b"\xFF\xD8" + b"\xFF\xE1" + struct.pack(">H", len(exif) + 2) + exif
    out += b"\xFF\xDB\x00\x43\x00" + bytes(rnd.randrange(1, 255) for _ in range(64))
    out += b"\xFF\xC0\x00\x11\x08\x00\x10\x00\x10\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    out += b"\xFF\xC4\x00\x1F\x00" + bytes(28)
    out += b"\xFF\xDA\x00\x0C\x03\x01\x00\x02\x11\x03\x11\x00\x3F\x00"
    out += bytes(rnd.randrange(0, 255) for _ in range(n))       # 不含 0xFF
    return out + b"\xFF\xD9"


def fake_pdf(text: str) -> bytes:
    body = f"1 0 obj << /Type /Catalog >> endobj\n% {text}\n".encode() * 40
    return b"%PDF-1.4\n" + body + b"xref\n0 1\ntrailer << /Root 1 0 R >>\nstartxref\n9\n%%EOF\n"


class FatImage:
    def __init__(self, kind: str = "FAT32", ncl: int | None = None, cs: int = 512):
        self.kind, self.cs = kind, cs
        self.ncl = ncl or (70000 if kind == "FAT32" else 6000)
        self.heap = bytearray(self.ncl * cs)
        self.fat = [0] * (self.ncl + 2)
        self.used: set[int] = set()
        self.next = 2
        self.ts = time.mktime((2026, 12, 20, 10, 30, 0, 0, 0, -1))
        if kind == "exFAT":
            nb = -(-(-(-self.ncl // 8)) // cs)
            self.bm_clus = self._alloc(nb)
            self._mark(self.bm_clus, nb, chain=True)
        self.dirs = {ROOT: {"clus": self._alloc(8), "kids": [], "parent": None}}
        self._mark(self.dirs[ROOT]["clus"], 8, chain=True)

    # ---------- 簇 ----------
    def _alloc(self, n: int, at: int | None = None) -> int:
        c = at if at is not None else self.next
        if at is None:
            self.next += n
        return c

    def _mark(self, c: int, n: int, chain: bool = True):
        for i in range(n):
            self.used.add(c + i)
            if chain:
                self.fat[c + i] = c + i + 1 if i < n - 1 else 0x0FFFFFFF
        if not chain and self.kind != "exFAT":
            raise ValueError("FAT32 必须有链")

    def _put(self, c: int, data: bytes):
        o = (c - 2) * self.cs
        self.heap[o:o + len(data)] = data

    # ---------- 加东西 ----------
    def add_dir(self, name: str, parent: int = ROOT, deleted: bool = False, at: int | None = None) -> int:
        c = self._alloc(8, at)
        if not deleted:
            self._mark(c, 8)
        did = len(self.dirs) + 1
        self.dirs[did] = {"clus": c, "kids": [], "parent": parent}
        self.dirs[parent]["kids"].append(("dir", name, c, 8 * self.cs, deleted, True, did))
        return did

    def add_file(self, name: str, data: bytes, parent: int = ROOT, deleted: bool = False, overwritten: bool = False,
                 at: int | None = None, fat_chain: bool = False, short_only: bool = False):
        n = max(1, -(-len(data) // self.cs))
        c = self._alloc(n, at)
        self._put(c, data)
        if not deleted:
            self._mark(c, n, chain=self.kind != "exFAT" or fat_chain)
        elif fat_chain and self.kind == "exFAT":
            for i in range(n):                     # exFAT 删了以后 FAT 链还留着，只清位图
                self.fat[c + i] = c + i + 1 if i < n - 1 else 0xFFFFFFFF
        if overwritten:
            self._put(c, b"NEW!" * (n * self.cs // 4))
            self.dirs[ROOT]["kids"].append(("file", f"新下载{c}.dat", c, n * self.cs, False, True, short_only))
            self._mark(c, n, chain=True)
        self.dirs[parent]["kids"].append(("file", name, c, len(data), deleted, not fat_chain, short_only))
        return c

    def put_raw(self, data: bytes, at: int | None = None) -> int:
        """空闲的地方放一段内容，没有目录记录（像是格式化以前留下的）。"""
        n = max(1, -(-len(data) // self.cs))
        c = self._alloc(n, at)
        self._put(c, data)
        return c

    # ---------- 目录条目 ----------
    def _fat_dir(self, did: int) -> bytes:
        d = self.dirs[did]
        out = bytearray()
        if did != ROOT:
            pc = self.dirs[d["parent"]]["clus"] if d["parent"] != ROOT else 0
            out += self._short(b".          ", 0x10, d["clus"], 0) + self._short(b"..         ", 0x10, pc, 0)
        for i, (typ, name, c, size, deleted, _contig, extra) in enumerate(d["kids"]):
            attr = 0x10 if typ == "dir" else 0x20
            base, _, ext = name.rpartition(".") if "." in name else (name, "", "")
            fits = name.isascii() and name.upper() == name and len(base) <= 8 and len(ext) <= 3 and " " not in name
            if fits or (typ == "file" and extra):
                short = (base.upper().encode()[:8].ljust(8) + ext.upper().encode()[:3].ljust(3))
                lfn = b""
            else:
                short = f"F{i:05d}~1".encode().ljust(8) + "".join(ch for ch in ext.upper() if ch.isascii()).encode()[:3].ljust(3)
                lfn = self._lfn(name, short)
            ent = self._short(short, attr, c, 0 if typ == "dir" else size)
            if deleted:
                lfn = b"".join(b"\xE5" + lfn[k + 1:k + 32] for k in range(0, len(lfn), 32))
                ent = bytearray(ent)
                ent[0] = 0xE5
                ent[20:22] = b"\0\0"                 # Windows 删 FAT32 文件会把起始簇高 16 位清零
                ent = bytes(ent)
            out += lfn + ent
        return bytes(out)

    def _short(self, short: bytes, attr: int, c: int, size: int) -> bytes:
        dd, tt = dos_ts(self.ts)
        return short + struct.pack("<BBBHHHHHHHI", attr, 0, 0, tt, dd, dd, c >> 16, tt, dd, c & 0xFFFF, size)

    @staticmethod
    def _lfn(name: str, short: bytes) -> bytes:
        from ..modules.fatfs import lfn_checksum
        u = name.encode("utf-16-le") + b"\0\0"
        u += b"\xFF" * (-len(u) % 26)
        parts = [u[i:i + 26] for i in range(0, len(u), 26)]
        chk = lfn_checksum(short)
        out = b""
        for seq in range(len(parts), 0, -1):
            p = parts[seq - 1]
            out += bytes([seq | (0x40 if seq == len(parts) else 0)]) + p[:10] + bytes([0x0F, 0, chk]) + p[10:22] + b"\0\0" + p[22:26]
        return out

    def _exfat_dir(self, did: int) -> bytes:
        d = self.dirs[did]
        out = bytearray()
        if did == ROOT:
            nb = -(-self.ncl // 8)
            out += bytes([0x81, 0]) + bytes(18) + struct.pack("<IQ", self.bm_clus, nb)
        dd, tt = dos_ts(self.ts)
        ts = dd << 16 | tt
        for typ, name, c, size, deleted, contig, _ in d["kids"]:
            u = name.encode("utf-16-le")
            nn = -(-len(name) // 15)
            f = bytearray(32)
            f[0], f[1] = 0x85, 1 + nn
            struct.pack_into("<H2xIII", f, 4, 0x10 if typ == "dir" else 0x20, ts, ts, ts)
            s = bytearray(32)
            s[0], s[1], s[3] = 0xC0, 1 | (2 if contig else 0), len(name)
            struct.pack_into("<Q", s, 8, size)
            struct.pack_into("<IQ", s, 20, c, size)
            names = b""
            for k in range(nn):
                names += bytes([0xC1, 0]) + u[k * 30:k * 30 + 30].ljust(30, b"\0")
            ent = bytearray(f + s + names)
            if deleted:
                for k in range(0, len(ent), 32):
                    ent[k] &= 0x7F
            out += ent
        return bytes(out)

    # ---------- 拼成整个盘 ----------
    def build(self) -> bytes:
        for did, d in self.dirs.items():
            data = self._exfat_dir(did) if self.kind == "exFAT" else self._fat_dir(did)
            assert len(data) <= 8 * self.cs, "目录放不下"
            self._put(d["clus"], data)
        if self.kind == "exFAT":
            return self._build_exfat()
        return self._build_fat32()

    def _build_fat32(self) -> bytes:
        spc, rsvd = self.cs // 512, 32
        fsz = -(-(self.ncl + 2) * 4 // 512)
        tot = rsvd + 2 * fsz + self.ncl * spc
        bs = bytearray(512)
        bs[0:3], bs[3:11] = b"\xEB\x58\x90", b"MSDOS5.0"
        struct.pack_into("<HBHBHHBHHHII", bs, 11, 512, spc, rsvd, 2, 0, 0, 0xF8, 0, 63, 255, 0, tot)
        struct.pack_into("<IHHIHH", bs, 0x24, fsz, 0, 0, 2, 1, 6)
        bs[0x40], bs[0x42] = 0x80, 0x29
        bs[0x47:0x52], bs[0x52:0x5A], bs[510:512] = b"NO NAME    ", b"FAT32   ", b"\x55\xAA"
        fat = list(self.fat)
        fat[0], fat[1] = 0x0FFFFFF8, 0x0FFFFFFF
        ft = struct.pack(f"<{len(fat)}I", *fat).ljust(fsz * 512, b"\0")
        return bytes(bs) + bytes((rsvd - 1) * 512) + ft + ft + bytes(self.heap)

    def _build_exfat(self) -> bytes:
        spc_shift = (self.cs // 512).bit_length() - 1
        fat_off = 32
        fat_len = -(-(self.ncl + 2) * 4 // 512)
        heap_off = fat_off + fat_len
        heap_off += -heap_off % (self.cs // 512)
        bm = bytearray(-(-self.ncl // 8))
        for c in self.used:
            bm[(c - 2) // 8] |= 1 << ((c - 2) % 8)
        self._put(self.bm_clus, bytes(bm))
        bs = bytearray(512)
        bs[0:3], bs[3:11] = b"\xEB\x76\x90", b"EXFAT   "
        vol_len = heap_off + self.ncl * (self.cs // 512)
        struct.pack_into("<QQIIIIIIHHBBBB", bs, 0x40, 0, vol_len, fat_off, fat_len, heap_off, self.ncl,
                         self.dirs[ROOT]["clus"], 0x1234ABCD, 0x0100, 0, 9, spc_shift, 1, 0x80)
        bs[510:512] = b"\x55\xAA"
        fat = list(self.fat)
        fat[0], fat[1] = 0xFFFFFFF8, 0xFFFFFFFF
        fat = [0xFFFFFFFF if v == 0x0FFFFFFF else v for v in fat]
        ft = struct.pack(f"<{len(fat)}I", *fat).ljust(fat_len * 512, b"\0")
        head = bytes(bs) + bytes((fat_off - 1) * 512) + ft
        return head.ljust(heap_off * 512, b"\0") + bytes(self.heap)


def demo_usb() -> bytes:
    """模拟的 U 盘（FAT32）：删掉的照片、文档、整个删掉的文件夹，还有格式化前留下的照片和 PDF。"""
    im = FatImage("FAT32")
    photos = im.add_dir("照片")
    docs = im.add_dir("文档")
    im.add_file("现在的照片.jpg", fake_jpeg(1), photos)
    im.add_file("宝宝满月.jpg", fake_jpeg(2, 9000), photos, deleted=True)
    im.add_file("毕业照.jpg", fake_jpeg(3, 7000), photos, deleted=True, at=66000)      # 簇号大于 65535：高位被清零了
    im.add_file("论文定稿.docx", b"PK\x03\x04" + b"thesis" * 3000, docs, deleted=True)
    im.add_file("README.TXT", b"hello usb\r\n" * 50, ROOT, deleted=True, short_only=True)
    im.add_file("演唱会.mp4", b"\0\0\0\x18ftypmp42" + b"m" * 20000, ROOT, deleted=True, overwritten=True)
    old = im.add_dir("旧手机备份", deleted=True)
    im.add_file("通讯录.csv", "姓名,电话\r\n张三,13800000000\r\n".encode("gbk") * 20, old, deleted=True)
    far = im.add_dir("旅行", deleted=True, at=67000)                                  # 文件夹也在 65535 簇以后
    im.add_file("海边日落.jpg", fake_jpeg(6, 5000), far, deleted=True, at=67100)
    im.put_raw(fake_jpeg(4, 8000, "2025:08:01 14:32:05"), at=50000)                   # 格式化前的照片
    im.put_raw(fake_pdf("合同"), at=52000)
    return im.build()
