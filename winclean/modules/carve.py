"""深度找回：不看目录，按文件内容自己的特征，把空闲的地方从头翻到尾。

格式化过的 U 盘、目录坏了打不开的盘、或者删掉的记录已经被盖掉，都可以这样找。
每种文件的开头有固定的“记号”（照片 FF D8 FF、PDF 是 %PDF-…），找到开头再按它自己的结构算出有多长。
原来的名字和文件夹找不回来；文件要是当初不是连续存放的，找回来的可能打不开。
全程只读。
"""
from __future__ import annotations

import re
import struct
import time

SIG = re.compile(rb"\xFF\xD8\xFF|\x89PNG\r\n\x1a\n|%PDF-|PK\x03\x04|\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1|ftyp|RIFF|GIF8[79]a|BM")
MB = 1 << 20
_DATE = re.compile(rb"(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)")


def _be16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def _find(read, start, pat: bytes, cap: int, step=MB):
    """从 start 往后找 pat，找到返回绝对位置，到 cap 还没有就返回 -1。"""
    pos, tail = start, b""
    while pos < start + cap:
        b = read(pos, step)
        if not b:
            return -1
        buf = tail + b
        i = buf.find(pat)
        if i >= 0:
            return pos - len(tail) + i
        tail = buf[-(len(pat) - 1):] if len(pat) > 1 else b""
        pos += len(b)
    return -1


def _jpeg(read, off, head):
    if head[3] < 0xC0:
        return None
    pos, sof, when = off + 2, False, 0
    while True:
        h = read(pos, 4)
        if len(h) < 4 or h[0] != 0xFF:
            return None
        mk = h[1]
        if mk == 0xFF:
            pos += 1
            continue
        if mk in (0x01, 0xD8) or 0xD0 <= mk <= 0xD7:
            pos += 2
            continue
        ln = _be16(h, 2)
        if ln < 2:
            return None
        if mk in (0xC0, 0xC1, 0xC2, 0xC3):
            sof = True
        if mk == 0xE1 and not when:
            m = _DATE.search(read(pos + 4, min(ln - 2, 65536)))
            if m:
                try:
                    when = int(time.mktime(tuple(int(x) for x in m.groups()) + (0, 0, -1)))
                except (OverflowError, ValueError):
                    when = 0
        pos += 2 + ln
        if mk == 0xDA:
            break
        if pos - off > 1 << 20:
            return None
    if not sof:
        return None
    end = _find(read, pos, b"\xFF\xD9", 64 * MB)
    return (end + 2 - off, "jpg", when) if end >= 0 else None


def _png(read, off, head):
    pos = off + 8
    while pos - off < 64 * MB:
        h = read(pos, 8)
        if len(h) < 8:
            return None
        n, t = struct.unpack_from(">I", h)[0], h[4:8]
        if not t.isalpha() or n > 64 * MB:
            return None
        pos += 12 + n
        if t == b"IEND":
            return pos - off, "png", 0
    return None


def _gif(read, off, head):
    flags = head[10]
    pos = off + 13 + ((3 << ((flags & 7) + 1)) if flags & 0x80 else 0)
    while pos - off < 64 * MB:
        b = read(pos, 1)
        if not b:
            return None
        if b[0] == 0x3B:
            return pos + 1 - off, "gif", 0
        if b[0] == 0x2C:
            d = read(pos, 10)
            pos += 10 + ((3 << ((d[9] & 7) + 1)) if d[9] & 0x80 else 0) + 1
        elif b[0] == 0x21:
            pos += 2
        else:
            return None
        while True:                     # 一串小块，长度 0 的块收尾
            n = read(pos, 1)
            if not n:
                return None
            pos += 1 + n[0]
            if not n[0]:
                break
    return None


def _pdf(read, off, head):
    m = re.search(rb"/Linearized\s+[\d.]+.{0,200}?/L\s+(\d+)", head, re.S)
    if m and 100 < int(m.group(1)) < 1 << 30:
        return int(m.group(1)), "pdf", 0
    last, pos = -1, off
    while pos - off < 256 * MB:
        e = _find(read, pos, b"%%EOF", 2 * MB if last < 0 else MB)
        if e < 0:
            break
        last, pos = e, e + 5
    if last < 0:
        return None
    tail = read(last + 5, 2)
    return last + 5 + (2 if tail == b"\r\n" else 1 if tail[:1] in (b"\r", b"\n") else 0) - off, "pdf", 0


def _zip(read, off, head):
    pos = off
    while pos - off < 1 << 30:
        e = _find(read, pos, b"PK\x05\x06", (1 << 30) - (pos - off), 4 * MB)
        if e < 0:
            return None
        d = read(e, 22)
        if len(d) == 22:
            cd_size, cd_off, clen = struct.unpack_from("<IIH", d, 12)
            if cd_off + cd_size == e - off:
                cd = read(off + cd_off, min(cd_size, 16 * MB))
                ext = "docx" if b"word/document" in cd else "xlsx" if b"xl/workbook" in cd else \
                    "pptx" if b"ppt/presentation" in cd else "zip"
                return e + 22 + clen - off, ext, 0
        pos = e + 4
    return None


def _ole(read, off, head):
    ss = 1 << struct.unpack_from("<H", head, 0x1E)[0]
    if ss not in (512, 4096):
        return None
    nfat, first_dir = struct.unpack_from("<II", head, 0x2C)
    if not 0 < nfat < 1 << 16:
        return None
    difat = list(struct.unpack_from("<109I", head, 0x4C))
    nd, dsec = struct.unpack_from("<II", head, 0x44)[::-1]
    while dsec < 0xFFFFFFFA and nd > 0 and len(difat) < nfat + 109:
        b = read(off + (dsec + 1) * ss, ss)
        vals = struct.unpack(f"<{ss // 4}I", b)
        difat += vals[:-1]
        dsec, nd = vals[-1], nd - 1
    fat = []
    for s in difat[:nfat]:
        if s >= 0xFFFFFFFA:
            break
        b = read(off + (s + 1) * ss, ss)
        if len(b) < ss:
            return None
        fat += struct.unpack(f"<{ss // 4}I", b)
    last = max((i for i, v in enumerate(fat) if v != 0xFFFFFFFF), default=-1)
    if last < 0:
        return None
    size = (last + 2) * ss
    names, s, seen = b"", first_dir, set()
    while s < len(fat) and s not in seen and len(names) < 1 << 20:
        seen.add(s)
        names += read(off + (s + 1) * ss, ss)
        s = fat[s]
    for key, ext in (("WordDocument", "doc"), ("Workbook", "xls"), ("Book", "xls"), ("PowerPoint Document", "ppt")):
        if key.encode("utf-16-le") in names:
            return size, ext, 0
    return None                         # 缩略图库、安装包之类，不要


_BOX = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta", b"pnot", b"udta", b"pdin",
        b"moof", b"mfra", b"sidx", b"styp", b"emsg", b"prft", b"junk", b"iinf", b"iloc", b"idat"}


def _mp4(read, off, head):
    brand = head[8:12]
    ext = "mov" if brand == b"qt  " else "heic" if brand in (b"heic", b"heix", b"mif1", b"msf1") else \
        "3gp" if brand.startswith(b"3g") else "m4a" if brand == b"M4A " else "mp4"
    pos, seen = off, set()
    while pos - off < 1 << 33:
        h = read(pos, 16)
        if len(h) < 8:
            break
        n, t = struct.unpack_from(">I", h)[0], h[4:8]
        if t not in _BOX:
            break
        if n == 1:
            n = struct.unpack_from(">Q", h, 8)[0]
        if n < 8:
            break
        seen.add(t)
        pos += n
    if b"mdat" in seen and (b"moov" in seen or b"meta" in seen or b"moof" in seen):
        return pos - off, ext, 0
    return None


def _riff(read, off, head):
    t = head[8:12]
    ext = {b"AVI ": "avi", b"WAVE": "wav", b"WEBP": "webp"}.get(t)
    if not ext:
        return None
    pos = off + 8 + struct.unpack_from("<I", head, 4)[0]
    while ext == "avi":                     # 大 AVI 后面跟着一段段 AVIX
        h = read(pos, 12)
        if len(h) < 12 or h[:4] != b"RIFF" or h[8:12] != b"AVIX":
            break
        pos += 8 + struct.unpack_from("<I", h, 4)[0]
    return pos - off, ext, 0


def _bmp(read, off, head):
    size, res, data, dib = struct.unpack_from("<IIII", head, 2)
    if res or not 26 <= size <= 256 * MB or not 26 <= data < size or dib not in (12, 40, 52, 56, 108, 124):
        return None
    return size, "bmp", 0


def identify(read, off):
    head = read(off, 4096)
    if len(head) < 64:
        return None
    try:
        if head[:3] == b"\xFF\xD8\xFF":
            return _jpeg(read, off, head)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return _png(read, off, head)
        if head[:4] == b"GIF8":
            return _gif(read, off, head)
        if head[:5] == b"%PDF-":
            return _pdf(read, off, head)
        if head[:4] == b"PK\x03\x04":
            return _zip(read, off, head)
        if head[:8] == b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1":
            return _ole(read, off, head)
        if head[4:8] == b"ftyp":
            return _mp4(read, off, head)
        if head[:4] == b"RIFF":
            return _riff(read, off, head)
        if head[:2] == b"BM":
            return _bmp(read, off, head)
    except (struct.error, IndexError, ValueError):
        return None
    return None


def carve(read, regions, align, check=lambda: None, on_prog=None, max_files=50000, hits=None):
    """regions：[(起始字节, 长度)]，只在这些地方找；文件开头必须在 align 的整数倍上（一个簇或一个扇区）。
    返回 [{off, size, ext, mtime}]；传进 hits 的话边找边往里放（中途停了，找到的也还在）。"""
    total = sum(n for _, n in regions) or 1
    done = 0
    hits = [] if hits is None else hits
    chunk = max(4 * MB // align, 1) * align
    for base, n in regions:
        pos, end, skip = base, base + n, base
        while pos < end:
            check()
            k = min(chunk, end - pos)
            buf = read(pos, k)
            if not buf:
                break
            for m in SIG.finditer(buf):
                a = pos + m.start() - (4 if m.group() == b"ftyp" else 0)
                if a < skip or (a - base) % align:
                    continue
                r = identify(read, a)
                if r and r[0] > 0:
                    hits.append({"off": a, "size": r[0], "ext": r[1], "mtime": r[2]})
                    skip = a + -(-r[0] // align) * align
                    if len(hits) >= max_files:
                        return hits
            step = max(len(buf), skip - pos) if skip > pos + len(buf) else len(buf)
            step = min(step, end - pos)
            pos += step
            done += step
            if on_prog:
                on_prog(done, total, len(hits))
    return hits
