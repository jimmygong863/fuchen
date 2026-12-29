"""直接读 NTFS 盘的“文件目录表”（MFT），找出删掉了、但内容可能还在盘上的文件。

只读不写：盘是用只读方式打开的，这里没有任何往盘上写的代码。
恢复出来的文件只能写到别的盘上，写回同一个盘会把还没恢复的文件盖掉。

读法（和 Windows 自己的格式说明一致）：
  1. 第 0 扇区（引导扇区）里写着每扇区多少字节、每簇几个扇区、MFT 从第几簇开始、每条记录多大；
  2. MFT 的第 0 条记录就是 MFT 自己，它的数据属性告诉我们整个 MFT 分成哪几段放在盘上；
  3. 每条记录 1KB 左右，开头是 "FILE"，带“修正序列”（每个扇区最后两个字节被换掉了，要换回来）；
  4. 记录头的标志：第 0 位 = 在用，第 1 位 = 是文件夹。不在用、又有文件名的，就是删掉的文件；
  5. 文件名属性（0x30）里有名字和上级文件夹的记录号，数据属性（0x80）里有内容放在哪些簇；
  6. 第 6 条记录（$Bitmap）是整个盘每个簇用没用的位图：删掉的文件原来的簇如果已经被别的文件占了，就恢复不全了。
"""
from __future__ import annotations

from ..i18n import tr

import struct
from datetime import datetime, timedelta, timezone

FILE_IN_USE, FILE_DIR = 0x01, 0x02
ROOT = 5
_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


class NtfsError(Exception):
    pass


def filetime(v: int) -> float:
    """Windows 时间（1601 年起，100 纳秒）转成 Unix 时间戳。"""
    if not v:
        return 0.0
    try:
        return (_EPOCH + timedelta(microseconds=v // 10)).timestamp()
    except (OverflowError, ValueError):
        return 0.0


def decode_runs(b: bytes, pos: int) -> list[tuple[int | None, int]]:
    """数据放在哪几段：[(起始簇号, 簇数), ...]；起始簇号 None 表示这段是空洞（全 0）。"""
    out, lcn = [], 0
    while pos < len(b):
        hdr = b[pos]
        if hdr == 0:
            break
        ln, lo = hdr & 0x0F, hdr >> 4
        pos += 1
        if ln == 0 or pos + ln + lo > len(b):
            break
        count = int.from_bytes(b[pos:pos + ln], "little")
        pos += ln
        if lo:
            lcn += int.from_bytes(b[pos:pos + lo], "little", signed=True)
            out.append((lcn, count))
        else:
            out.append((None, count))
        pos += lo
    return out


def fixup(rec: bytearray, sector: int = 512) -> bool:
    """把每个扇区最后两个字节换回原来的值；对不上说明这条记录写坏了。"""
    usa_ofs, usa_cnt = struct.unpack_from("<HH", rec, 4)
    if usa_cnt < 2 or usa_ofs + usa_cnt * 2 > len(rec):
        return False
    usn = rec[usa_ofs:usa_ofs + 2]
    for i in range(1, usa_cnt):
        end = i * sector
        if end > len(rec):
            break
        if rec[end - 2:end] != usn:
            return False
        rec[end - 2:end] = rec[usa_ofs + i * 2:usa_ofs + i * 2 + 2]
    return True


def parse_record(rec: bytes, sector: int = 512) -> dict | None:
    """解析一条 MFT 记录。返回 {flags, base, names[(父记录号, 名字, 命名空间)], size, mtime, resident, runs, seq}。"""
    if rec[:4] != b"FILE":
        return None
    rec = bytearray(rec)
    if not fixup(rec, sector):
        return None
    seq, _, first, flags = struct.unpack_from("<HHHH", rec, 0x10)
    base = struct.unpack_from("<Q", rec, 0x20)[0] & 0xFFFFFFFFFFFF
    r = {"flags": flags, "base": base, "seq": seq, "names": [], "size": 0, "mtime": 0.0,
         "resident": None, "runs": None, "has_data": False}
    pos = first
    while pos + 16 <= len(rec):
        atype, alen = struct.unpack_from("<II", rec, pos)
        if atype == 0xFFFFFFFF or alen == 0 or pos + alen > len(rec):
            break
        nonres, nlen = rec[pos + 8], rec[pos + 9]
        if not nonres:
            vlen, voff = struct.unpack_from("<IH", rec, pos + 0x10)
            val = bytes(rec[pos + voff:pos + voff + vlen])
            if atype == 0x10 and len(val) >= 0x10:
                r["mtime"] = filetime(struct.unpack_from("<Q", val, 0x08)[0])
            elif atype == 0x30 and len(val) >= 0x42:
                parent = struct.unpack_from("<Q", val, 0)[0] & 0xFFFFFFFFFFFF
                ln, ns = val[0x40], val[0x41]
                name = val[0x42:0x42 + ln * 2].decode("utf-16-le", "replace")
                r["names"].append((parent, name, ns))
                if not r["size"]:
                    r["size"] = struct.unpack_from("<Q", val, 0x30)[0]
            elif atype == 0x80 and nlen == 0:
                r["resident"] = val
                r["size"] = len(val)
                r["has_data"] = True
        elif atype == 0x80 and nlen == 0:
            start_vcn = struct.unpack_from("<Q", rec, pos + 0x10)[0]
            roff = struct.unpack_from("<H", rec, pos + 0x20)[0]
            if start_vcn == 0:  # 只要第一段（大文件的后续段在扩展记录里，下面单独处理）
                r["runs"] = decode_runs(bytes(rec[pos:pos + alen]), roff)
                r["size"] = struct.unpack_from("<Q", rec, pos + 0x30)[0]
                r["has_data"] = True
            else:
                r.setdefault("more_runs", []).append((start_vcn, decode_runs(bytes(rec[pos:pos + alen]), roff)))
        pos += alen
    return r


def best_name(names):
    """一个文件可能有长名和 8.3 短名两个名字，取长名。"""
    if not names:
        return None
    for want in (1, 3, 0, 2):  # Win32、Win32+DOS、POSIX、DOS
        for p, n, ns in names:
            if ns == want:
                return p, n
    return names[0][0], names[0][1]


class Volume:
    """reader(偏移, 长度) -> bytes：读盘上任意位置。"""

    def __init__(self, read):
        self.read = read
        bs = read(0, 512)
        if bs[3:11] != b"NTFS    ":
            raise NtfsError(tr("modules.ntfs.1"))
        self.sector = struct.unpack_from("<H", bs, 0x0B)[0]
        spc = bs[0x0D]
        spc = 1 << (256 - spc) if spc > 0x80 else spc
        self.cluster = self.sector * spc
        self.total_clusters = struct.unpack_from("<Q", bs, 0x28)[0] // spc
        mft_lcn = struct.unpack_from("<Q", bs, 0x30)[0]
        cpr = struct.unpack_from("<b", bs, 0x40)[0]
        self.rec_size = 1 << -cpr if cpr < 0 else cpr * self.cluster
        if not (self.sector in (512, 1024, 2048, 4096) and self.cluster and 256 <= self.rec_size <= 65536):
            raise NtfsError(tr("modules.ntfs.2"))
        r0 = parse_record(read(mft_lcn * self.cluster, self.rec_size), self.sector)
        if not r0 or not r0["runs"]:
            raise NtfsError(tr("modules.ntfs.3"))
        self.mft_runs = r0["runs"]
        self.mft_bytes = r0["size"]
        self._bitmap = None

    def count(self) -> int:
        return self.mft_bytes // self.rec_size

    def records(self, chunk=1 << 20):
        """按顺序给出 (记录号, 原始字节)。一次读 1MB，比一条条读快得多。"""
        n = 0
        total = self.count()
        for lcn, cnt in self.mft_runs:
            if lcn is None:
                n += cnt * self.cluster // self.rec_size
                continue
            off, left = lcn * self.cluster, cnt * self.cluster
            while left > 0 and n < total:
                size = min(chunk, left)
                buf = self.read(off, size)
                for i in range(0, len(buf) - self.rec_size + 1, self.rec_size):
                    if n >= total:
                        break
                    yield n, buf[i:i + self.rec_size]
                    n += 1
                off += size
                left -= size

    def record(self, n: int) -> dict | None:
        """单独读第 n 条记录（先在 MFT 的哪一段里找到它）。"""
        byte = n * self.rec_size
        for lcn, cnt in self.mft_runs:
            ln = cnt * self.cluster
            if byte < ln:
                if lcn is None:
                    return None
                return parse_record(self.read(lcn * self.cluster + byte, self.rec_size), self.sector)
            byte -= ln
        return None

    def bitmap(self) -> bytes:
        """$Bitmap：盘上每个簇一位，1 = 有文件在用。"""
        if self._bitmap is None:
            r = self.record(6)
            self._bitmap = self.read_data(r) if r else b""
        return self._bitmap

    def cluster_used(self, lcn: int) -> bool:
        bm = self.bitmap()
        i = lcn >> 3
        return i < len(bm) and bool(bm[i] >> (lcn & 7) & 1)

    def read_data(self, r: dict, limit: int | None = None) -> bytes:
        if r.get("resident") is not None:
            return r["resident"][:limit] if limit else r["resident"]
        out = bytearray()
        want = r["size"] if limit is None else min(r["size"], limit)
        for lcn, cnt in r["runs"] or []:
            if len(out) >= want:
                break
            n = min(cnt * self.cluster, want - len(out) + self.cluster)
            out += b"\0" * n if lcn is None else self.read(lcn * self.cluster, n)
        return bytes(out[:want])

    def iter_data(self, r: dict, chunk=4 << 20):
        """一块一块读出文件内容（大文件不用一次全进内存）。"""
        if r.get("resident") is not None:
            yield r["resident"]
            return
        left = r["size"]
        for lcn, cnt in r["runs"] or []:
            off, rest = (lcn or 0) * self.cluster, cnt * self.cluster
            while rest > 0 and left > 0:
                n = min(chunk, rest)
                b = b"\0" * n if lcn is None else self.read(off, n)
                b = b[:left]
                left -= len(b)
                yield b
                off += n
                rest -= n
            if left <= 0:
                return

    def overwritten(self, r: dict) -> float:
        """原来的簇里有多少比例已经被别的文件占用了：0 = 都还在，1 = 全被占了。大文件抽样几十个点看。"""
        if r.get("resident") is not None:
            return 0.0
        need = (r["size"] + self.cluster - 1) // self.cluster
        if not need:
            return 0.0
        seen = used = got = 0
        for lcn, cnt in r["runs"] or []:
            k = min(cnt, need - got)
            if k <= 0:
                break
            got += k
            if lcn is None:
                continue
            step = max(1, k // 64)
            for c in range(lcn, lcn + k, step):
                seen += 1
                used += self.cluster_used(c)
        if got < need:          # 记录里的位置信息不全（大文件后半段在别的记录里），算一部分找不回
            return max(used / seen if seen else 1.0, 1 - got / need)
        return used / seen if seen else 0.0
