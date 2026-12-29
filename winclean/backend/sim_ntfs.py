"""造一个小小的 NTFS 盘映像，给模拟环境和测试用：里面有在用的文件、删掉的文件、删掉后被别的文件占了位置的文件。

格式按 NTFS 的规矩来（引导扇区、MFT 记录带修正序列、文件名/数据属性、簇位图），
解析器在真机上读真盘之前，先在这里把各种情况跑一遍。
"""
from __future__ import annotations

import struct

SECTOR, CLUSTER, REC = 512, 4096, 1024
MFT_LCN, MFT_RECS = 4, 64
BITMAP_LCN = MFT_LCN + MFT_RECS * REC // CLUSTER
DATA_LCN = BITMAP_LCN + 1
FILE_IN_USE, FILE_DIR = 1, 2


def _ft(ts: float) -> int:
    return int((ts + 11644473600) * 10_000_000)


def _runs(runs):
    out, prev = bytearray(), 0
    for lcn, cnt in runs:
        lb = cnt.to_bytes((cnt.bit_length() + 7) // 8 or 1, "little")
        if lcn is None:
            out += bytes([len(lb)]) + lb
            continue
        d = lcn - prev
        n = 1
        while not -(1 << (8 * n - 1)) <= d < (1 << (8 * n - 1)):
            n += 1
        out += bytes([len(lb) | n << 4]) + lb + d.to_bytes(n, "little", signed=True)
        prev = lcn
    return bytes(out + b"\0")


def _res(atype, val, name=""):
    nm = name.encode("utf-16-le")
    voff = 0x18 + len(nm)
    voff = (voff + 7) & ~7
    ln = (voff + len(val) + 7) & ~7
    a = bytearray(ln)
    struct.pack_into("<IIBBHHH", a, 0, atype, ln, 0, len(name), 0x18, 0, 0)
    struct.pack_into("<IH", a, 0x10, len(val), voff)
    a[0x18:0x18 + len(nm)] = nm
    a[voff:voff + len(val)] = val
    return bytes(a)


def _nonres(runs, size):
    rl = _runs(runs)
    ln = (0x40 + len(rl) + 7) & ~7
    a = bytearray(ln)
    clusters = sum(c for _, c in runs)
    struct.pack_into("<IIBBHHH", a, 0, 0x80, ln, 1, 0, 0x40, 0, 0)
    struct.pack_into("<QQH", a, 0x10, 0, max(0, clusters - 1), 0x40)
    struct.pack_into("<QQQ", a, 0x28, clusters * CLUSTER, size, size)
    a[0x40:0x40 + len(rl)] = rl
    return bytes(a)


def _fn(parent, name, size, ts, ns=1, is_dir=False):
    nm = name.encode("utf-16-le")
    v = bytearray(0x42 + len(nm))
    struct.pack_into("<Q", v, 0, parent | (1 << 48))
    for i in range(4):
        struct.pack_into("<Q", v, 8 + i * 8, _ft(ts))
    struct.pack_into("<QQI", v, 0x28, size, size, 0x10000000 if is_dir else 0x20)
    v[0x40], v[0x41] = len(name), ns
    v[0x42:] = nm
    return _res(0x30, bytes(v))


def _si(ts):
    v = bytearray(0x30)
    for i in range(4):
        struct.pack_into("<Q", v, i * 8, _ft(ts))
    return _res(0x10, bytes(v))


def _record(flags, attrs, seq=1):
    r = bytearray(REC)
    r[:4] = b"FILE"
    struct.pack_into("<HH", r, 4, 0x30, REC // SECTOR + 1)
    struct.pack_into("<HHHH", r, 0x10, seq, 1, 0x38, flags)
    pos = 0x38
    for a in attrs:
        r[pos:pos + len(a)] = a
        pos += len(a)
    struct.pack_into("<I", r, pos, 0xFFFFFFFF)
    struct.pack_into("<II", r, 0x18, pos + 8, REC)
    usn = b"\x07\x00"
    r[0x30:0x32] = usn
    for i in range(1, REC // SECTOR + 1):
        end = i * SECTOR
        r[0x30 + i * 2:0x32 + i * 2] = r[end - 2:end]
        r[end - 2:end] = usn
    return bytes(r)


class NtfsImage:
    def __init__(self, clusters=512):
        self.clusters = clusters
        self.recs = {}
        self.data = {}          # 簇号 -> 内容
        self.used = set(range(DATA_LCN))
        self.next_lcn = DATA_LCN
        self.next_rec = 16
        self.ts = 1_760_000_000.0
        self.recs[5] = ("dir", 5, ".", True, None)

    def _alloc(self, data):
        n = (len(data) + CLUSTER - 1) // CLUSTER
        lcn = self.next_lcn
        self.next_lcn += n
        for i in range(n):
            self.data[lcn + i] = data[i * CLUSTER:(i + 1) * CLUSTER]
        return lcn, n

    def add_dir(self, name, parent=5, deleted=False):
        r = self.next_rec
        self.next_rec += 1
        self.recs[r] = ("dir", parent, name, not deleted, None)
        return r

    def add_file(self, name, data: bytes, parent=5, deleted=False, overwritten=False, fragmented=False, trimmed=False):
        """overwritten=True：删掉以后原来的簇被别的文件占了（位图里标成在用，内容也换掉了）。"""
        r = self.next_rec
        self.next_rec += 1
        if len(data) <= 600:
            self.recs[r] = ("file", parent, name, not deleted, ("res", data))
            return r
        if fragmented:
            half = (len(data) // 2 // CLUSTER + 1) * CLUSTER
            l1, n1 = self._alloc(data[:half])
            self.next_lcn += 3                  # 中间夹着别的文件
            l2, n2 = self._alloc(data[half:])
            runs = [(l1, n1), (l2, n2)]
        else:
            runs = [self._alloc(data)]
        for lcn, n in runs:
            for i in range(n):
                if not deleted or overwritten:
                    self.used.add(lcn + i)
                if overwritten:
                    self.data[lcn + i] = b"\xEE" * CLUSTER
                if trimmed:          # 固态硬盘清掉了、BitLocker 解出来是乱码；位图里还是空着的
                    self.data[lcn + i] = bytes((lcn * 7 + i * 13 + k * 31) % 251 for k in range(CLUSTER))
        self.recs[r] = ("file", parent, name, not deleted, ("runs", runs, len(data)))
        return r

    def build(self) -> bytes:
        img = bytearray(self.clusters * CLUSTER)
        bs = bytearray(512)
        bs[3:11] = b"NTFS    "
        struct.pack_into("<HB", bs, 0x0B, SECTOR, CLUSTER // SECTOR)
        struct.pack_into("<Q", bs, 0x28, self.clusters * CLUSTER // SECTOR)
        struct.pack_into("<QQ", bs, 0x30, MFT_LCN, MFT_LCN + 1)
        struct.pack_into("<b", bs, 0x40, -10)
        bs[510:512] = b"\x55\xAA"
        img[:512] = bs
        for lcn, d in self.data.items():
            img[lcn * CLUSTER:lcn * CLUSTER + len(d)] = d
        used = set(self.used)
        bm = bytearray((self.clusters + 7) // 8)
        for c in used:
            bm[c >> 3] |= 1 << (c & 7)
        img[BITMAP_LCN * CLUSTER:BITMAP_LCN * CLUSTER + len(bm)] = bm
        mft = {0: _record(1, [_si(self.ts), _fn(5, "$MFT", MFT_RECS * REC, self.ts, 3),
                              _nonres([(MFT_LCN, MFT_RECS * REC // CLUSTER)], MFT_RECS * REC)]),
               6: _record(1, [_si(self.ts), _fn(5, "$Bitmap", len(bm), self.ts, 3), _nonres([(BITMAP_LCN, 1)], len(bm))])}
        for n, (kind, parent, name, inuse, d) in self.recs.items():
            flags = (FILE_IN_USE if inuse else 0) | (FILE_DIR if kind == "dir" else 0)
            attrs = [_si(self.ts)]
            if kind == "dir":
                attrs.append(_fn(parent, name, 0, self.ts, 1, True))
            else:
                size = len(d[1]) if d[0] == "res" else d[2]
                if len(name) > 8:  # 再加一个 8.3 短名，看解析时是不是取长名
                    attrs.append(_fn(parent, name[:6].upper() + "~1" + name[name.rfind("."):][:4].upper(), size, self.ts, 2))
                attrs.append(_fn(parent, name, size, self.ts, 1))
                attrs.append(_res(0x80, d[1]) if d[0] == "res" else _nonres(d[1], d[2]))
            mft[n] = _record(flags, attrs)
        for n, rec in mft.items():
            off = MFT_LCN * CLUSTER + n * REC
            img[off:off + REC] = rec
        return bytes(img)



def demo_image() -> bytes:
    """模拟环境用的 D 盘：照片、文档，有的能恢复、有的已经被覆盖。"""
    im = NtfsImage(clusters=1024)
    photos = im.add_dir("照片")
    work = im.add_dir("工作资料")
    old = im.add_dir("旧项目", work, deleted=True)
    im.add_file("全家福.jpg", b"\xFF\xD8\xFF\xE0" + bytes(range(256)) * 60, photos, deleted=True)
    im.add_file("海边.jpg", b"\xFF\xD8\xFF\xE1" + b"sea" * 9000, photos, deleted=True, overwritten=True)
    im.add_file("年终总结.docx", b"PK\x03\x04" + b"docx" * 5000, work, deleted=True, fragmented=True)
    im.add_file("报价单.xlsx", b"PK\x03\x04" + b"xlsx" * 3000, old, deleted=True)
    im.add_file("备忘.txt", "明天上午十点开会".encode("utf-8"), work, deleted=True)
    im.add_file("还在的文件.txt", b"x" * 5000, work)
    im.add_file("录音.mp3", b"ID3" + b"\x11" * 20000, 5, deleted=True)
    im.add_file("旅行视频.mp4", b"\0\0\0\x20ftypisom" + b"v" * 30000, photos, deleted=True, trimmed=True)
    return im.build()
