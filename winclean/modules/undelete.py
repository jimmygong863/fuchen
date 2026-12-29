"""误删恢复：清空了回收站、Shift+Delete 删掉的文件，只要它占的地方还没被新文件写上，就还能捞回来。

扫描：NTFS 盘直接读文件目录表，找出“不在用”的文件记录；
      U 盘、存储卡常用的 FAT32 / exFAT 盘，把目录从头走一遍，找出打了“删除”记号的那些条目（见 fatfs.py）。
      再看它的内容所在的簇现在有没有被别的文件占用，判断能不能完整恢复。
深度找回：格式化过、或者目录坏了的盘，按文件内容的特征把空闲的地方翻一遍（见 carve.py）。
恢复：把内容读出来，写到“别的盘”上。不许写回原来那个盘——写进去的新文件可能正好盖住别的还没恢复的文件。
全程只读原来那个盘。
"""
from __future__ import annotations

from ..i18n import tr

import os
import re
import struct
import time

from ..backend.base import Backend
from .. import progress
from . import carve as _carve
from .fatfs import FatError, FatVolume, read_extents
from .ntfs import FILE_DIR, FILE_IN_USE, ROOT, NtfsError, Volume, best_name, parse_record

KINDS = {
    tr("modules.undelete.1"): {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff", ".raw", ".cr2", ".nef", ".arw", ".dng"},
    tr("modules.undelete.2"): {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".wps", ".et", ".dps", ".md", ".csv", ".rtf"},
    tr("modules.undelete.3"): {".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".m4v", ".3gp"},
    tr("modules.undelete.4"): {".mp3", ".wav", ".flac", ".m4a", ".aac", ".wma", ".amr"},
    tr("modules.undelete.5"): {".zip", ".rar", ".7z", ".gz"},
}
# 这些地方删掉的多半是程序自己的临时文件，默认不显示
NOISE = re.compile(r"\\(windows|programdata|\$extend|system volume information|appdata\\local\\(temp|microsoft|packages|"
                   r"google|mozilla|.*\\cache)|appdata\\roaming\\microsoft|appdata\\locallow|\$winreagent|"
                   r"program files|program files \(x86\)|config\.msi)(\\|$)", re.I)


_SIG = {}
for _exts, _sigs in (
        ("jpg jpeg", [b"\xFF\xD8\xFF"]), ("png", [b"\x89PNG"]), ("gif", [b"GIF8"]), ("bmp", [b"BM"]),
        ("tif tiff", [b"II*\0", b"MM\0*"]), ("pdf", [b"%PDF"]), ("rar", [b"Rar!"]), ("7z", [b"7z\xBC\xAF"]), ("gz", [b"\x1F\x8B"]),
        ("zip docx xlsx pptx jar apk odt", [b"PK\x03\x04", b"PK\x05\x06"]),
        ("doc xls ppt wps et dps msi", [b"\xD0\xCF\x11\xE0"]), ("mp3", [b"ID3", b"\xFF\xFB", b"\xFF\xF3", b"\xFF\xF2", b"\xFF\xFA"]),
        ("avi wav webp", [b"RIFF"]), ("mkv webm", [b"\x1A\x45\xDF\xA3"]), ("flac", [b"fLaC"]), ("exe dll", [b"MZ"]),
        ("wmv wma asf", [b"\x30\x26\xB2\x75"]), ("flv", [b"FLV"]), ("amr", [b"#!AMR"])):
    for _e in _exts.split():
        _SIG["." + _e] = _sigs
_FTYP = {".mp4", ".mov", ".m4a", ".m4v", ".3gp", ".heic", ".heif"}
_TEXT = {".txt", ".csv", ".md", ".log", ".ini", ".json", ".xml", ".html", ".htm", ".rtf"}


def content_ok(name: str, head: bytes):
    """看文件开头像不像这种文件：True = 像，False = 不像（内容已经没了），None = 这种文件看不出来。

    固态硬盘删了文件以后，系统会通知硬盘把那块地方清掉（TRIM），读出来是全 0；
    开了 BitLocker 的盘，清掉的地方解密出来是一堆乱码。这两种情况开头都对不上。"""
    if not head or not head.strip(b"\0"):
        return False
    ext = os.path.splitext(name)[1].lower()
    if ext in _SIG:
        return any(head.startswith(sg) for sg in _SIG[ext])
    if ext in _FTYP:
        return head[4:8] == b"ftyp"
    if ext in _TEXT:
        if head.startswith((b"\xFF\xFE", b"\xFE\xFF")):
            return True
        for enc in ("utf-8", "gbk"):
            try:
                t = head[:2048].decode(enc)
            except UnicodeDecodeError as e:
                if e.start < 2040:
                    continue
                t = head[:e.start].decode(enc)
            bad = sum(1 for c in t if ord(c) < 32 and c not in "\r\n\t")
            return bad <= len(t) * 0.02
        return False
    return None


def kind_of(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    return next((k for k, v in KINDS.items() if ext in v), tr("modules.undelete.6"))


def _recycle_info(data: bytes):
    """回收站里的 $I 文件记着原来的完整路径和删除时间。"""
    if len(data) < 24:
        return None
    ver, _, when = struct.unpack_from("<qqq", data, 0)
    if ver == 2 and len(data) >= 28:
        n = struct.unpack_from("<I", data, 24)[0]
        path = data[28:28 + n * 2].decode("utf-16-le", "ignore")
    elif ver == 1:
        path = data[24:24 + 520].decode("utf-16-le", "ignore")
    else:
        return None
    return path.split("\0")[0], when


FAT_FS = {"FAT", "FAT12", "FAT16", "FAT32", "EXFAT"}
CARVE_LABEL = {tr("modules.undelete.1"): tr("modules.undelete.7"), tr("modules.undelete.2"): tr("modules.undelete.2"), tr("modules.undelete.3"): tr("modules.undelete.3"), tr("modules.undelete.4"): tr("modules.undelete.8"), tr("modules.undelete.5"): tr("modules.undelete.5")}


class Undelete:
    def __init__(self, be: Backend, data_dir: str):
        self.be = be
        self.data_dir = data_dir
        self.found: list[dict] = []
        self.drive = None
        self.mode = None            # ntfs / fat / raw
        self._ext: dict[int, dict] = {}   # FAT 和深度找回的文件：在盘上的位置

    def _mode(self, drive: str):
        fs = (self.be.volume_fs(drive) or "").upper()
        if fs == "NTFS":
            return "ntfs", "NTFS"
        if fs in FAT_FS:
            return "fat", "exFAT" if fs == "EXFAT" else fs
        if fs in ("", "RAW"):
            try:            # 系统认不出格式，但盘能读：多半是格式坏了（Windows 会提示“要格式化”）
                with self.be.volume_reader(drive) as read:
                    if read(0, 512):
                        return "raw", "RAW"
            except Exception:  # noqa: BLE001
                pass
        return None, fs

    def drives(self) -> list[dict]:
        out = []
        sysd = (self.be.env().get("SYSTEMDRIVE") or "C:").upper()
        for d in self.be.fixed_drives():
            mode, fs = self._mode(d)
            out.append({"drive": d, "fs": fs, "mode": mode, "ok": mode is not None, "system": d.upper() == sysd,
                        "usb": self.be.drive_usb(d), "ssd": mode in ("ntfs", "fat") and self.be.drive_trims(d)})
        return out

    # ---------------- 扫描 ----------------
    def scan(self, drive: str) -> dict:
        t0 = time.time()
        mode, fs = self._mode(drive)
        if mode == "raw":
            raise RuntimeError(tr("modules.undelete.9", drive))
        if mode is None:
            raise RuntimeError(tr("modules.undelete.11", drive, fs or tr("modules.undelete.10")))
        progress.set_text(tr("modules.undelete.12", drive))
        self._ext = {}
        r = self._scan_ntfs(drive, t0) if mode == "ntfs" else self._scan_fat(drive, t0)
        self.drive, self.mode = drive, mode
        progress.frac(1.0)
        return r | {"fs": fs, "mode": mode}

    # ---------------- 扫描 ----------------
    def _scan_ntfs(self, drive: str, t0: float) -> dict:
        progress.set_text(tr("modules.undelete.13", drive))
        with self.be.volume_reader(drive) as read:
            try:
                vol = Volume(read)
            except NtfsError as e:
                raise RuntimeError(str(e)) from e
            total = vol.count()
            dirs: dict[int, tuple[int, str]] = {}
            cands: list[tuple[int, dict]] = []
            infos: dict[str, tuple[str, int]] = {}   # 回收站 $I 文件：后缀 -> (原路径, 删除时间)
            for n, raw in vol.records():
                if n % 4096 == 0:
                    progress.check()
                    progress.frac(n / max(total, 1) * 0.85)
                    progress.set_text(tr("modules.undelete.14", drive, n, total))
                if raw[:4] != b"FILE":
                    continue
                flags = struct.unpack_from("<H", raw, 0x16)[0]
                if flags & FILE_IN_USE and not flags & FILE_DIR:
                    continue                     # 在用的文件不用管
                r = parse_record(raw, vol.sector)
                if not r or r["base"]:
                    continue
                bn = best_name(r["names"])
                if not bn:
                    continue
                if flags & FILE_DIR:
                    dirs[n] = bn
                    continue
                if not r["has_data"] or r["size"] == 0:
                    continue
                if bn[1].upper().startswith("$I") and r.get("resident"):
                    inf = _recycle_info(r["resident"])
                    if inf:
                        infos[bn[1][2:].upper()] = inf
                    continue
                cands.append((n, {"r": r, "parent": bn[0], "name": bn[1]}))
            progress.set_text(tr("modules.undelete.15"))
            progress.frac(0.88)
            vol.bitmap()
            out = []
            cache: dict[int, str] = {ROOT: drive}
            for i, (n, c) in enumerate(cands):
                if i % 2000 == 0:
                    progress.check()
                r = c["r"]
                folder = self._path(c["parent"], dirs, cache, drive)
                name = c["name"]
                from_bin = False
                if name.upper().startswith("$R"):
                    inf = infos.get(name[2:].upper())
                    if inf:
                        p = inf[0]
                        folder, name = p.rsplit("\\", 1) if "\\" in p else (folder, p)
                        from_bin = True
                ow = vol.overwritten(r)
                out.append({"id": n, "name": name, "folder": folder, "size": r["size"], "mtime": r["mtime"],
                            "kind": kind_of(name), "state": "good" if ow == 0 else "lost" if ow >= 0.999 else "part",
                            "ow": round(ow, 3), "bin": from_bin, "noise": bool(NOISE.search(folder + "\\"))})
        self.found = out
        return {"drive": drive, "count": len(out), "secs": round(time.time() - t0, 1), "records": total}

    def _scan_fat(self, drive: str, t0: float) -> dict:
        out, infos, bins = [], {}, []
        with self.be.volume_reader(drive) as read:
            try:
                vol = FatVolume(read)
            except FatError as e:
                raise RuntimeError(tr("modules.undelete.16", e)) from e
            for e in vol.walk(drive, check=progress.check):
                if len(out) % 50 == 0:
                    progress.set_text(tr("modules.undelete.17", drive, len(out)))
                    progress.frac(0.9 - 0.9 / (1 + len(out) / 300))
                name = e["name"]
                if name.upper().startswith("$I") and e["size"] < 4096:
                    inf = _recycle_info(b"".join(read_extents(read, vol.extents(e["runs"], e["size"]))))
                    if inf:
                        infos[name[2:].upper()] = inf
                        continue
                n = len(out)
                ow = vol.used_frac(e["runs"])
                self._ext[n] = {"runs": e["runs"], "hi0": e["hi0"]}
                x = {"id": n, "name": name, "folder": e["folder"], "size": e["size"], "mtime": e["mtime"], "kind": kind_of(name),
                     "state": "good" if ow == 0 else "lost" if ow >= 0.999 else "part", "ow": round(ow, 3), "bin": False,
                     "noise": bool(NOISE.search(e["folder"] + "\\")), "guess": e["guess"], "hi0": e["hi0"]}
                if name.upper().startswith("$R"):
                    bins.append(x)
                out.append(x)
        for x in bins:
            inf = infos.get(x["name"][2:].upper())
            if inf:
                p = inf[0]
                x["folder"], x["name"] = p.rsplit("\\", 1) if "\\" in p else (x["folder"], p)
                x["bin"], x["kind"] = True, kind_of(x["name"])
                x["noise"] = bool(NOISE.search(x["folder"] + "\\"))
        self.found = out
        return {"drive": drive, "count": len(out), "secs": round(time.time() - t0, 1), "records": len(out)}

    # ---------------- 深度找回 ----------------
    def carve(self, drive: str) -> dict:
        t0 = time.time()
        mode, fs = self._mode(drive)
        if mode not in ("fat", "raw"):
            raise RuntimeError(tr("modules.undelete.18"))
        if self.drive != drive or self.mode != mode:
            self.found, self._ext = [], {}
        self.drive, self.mode = drive, mode
        progress.set_text(tr("modules.undelete.19", drive))
        with self.be.volume_reader(drive) as read:
            vol = None
            if mode == "fat":
                try:
                    vol = FatVolume(read)
                except FatError:
                    vol = None
            if vol:
                regions = [(vol.off(s), k * vol.cs) for s, k in vol.free_runs()]
                align = vol.cs
            else:
                regions, align = [(0, self.be.volume_size(drive))], 512
            total = sum(n for _, n in regions)

            def prog(done, tot, found):
                el = time.time() - t0
                left = (tot - done) / (done / el) if done and el > 2 else 0
                eta = tr("modules.undelete.20", max(1, round(left / 60))) if left > 60 else tr("modules.undelete.21") if done and el > 2 else ""
                progress.frac(done / tot)
                progress.set_text(tr("modules.undelete.22", _gb(done), _gb(tot), found, eta))

            hits, stopped = [], False
            try:
                _carve.carve(read, regions, align, check=progress.check, on_prog=prog, hits=hits)
            except progress.Stopped:
                stopped = True
        self._verify([x for x in self.found if x.get("hi0")])
        have = set()
        if vol:
            for v in self._ext.values():
                if v.get("runs"):
                    have.add(vol.off(v["runs"][0][0]))
        seq: dict[str, int] = {}
        added = 0
        for h in hits:
            if h["off"] in have:
                continue
            kind = kind_of("a." + h["ext"])
            label = CARVE_LABEL.get(kind, tr("modules.undelete.23"))
            if h["mtime"]:
                name = f"{label}_{time.strftime('%Y%m%d_%H%M%S', time.localtime(h['mtime']))}.{h['ext']}"
            else:
                seq[label] = seq.get(label, 0) + 1
                name = f"{label}_{seq[label]:04d}.{h['ext']}"
            n = len(self.found)
            if vol:
                c = 2 + (h["off"] - vol.data_off) // vol.cs
                runs = [(c, max(1, -(-h["size"] // vol.cs)))]
                ow = vol.used_frac(runs)
                self._ext[n] = {"runs": runs, "hi0": False}
            else:
                ow = 0.0
                self._ext[n] = {"bytes": [(h["off"], h["size"])]}
            self.found.append({"id": n, "name": name, "folder": tr("modules.undelete.24", drive),
                               "size": h["size"], "mtime": h["mtime"], "kind": kind, "carved": True, "check": True,
                               "state": "good" if ow == 0 else "part", "ow": round(ow, 3), "bin": False, "noise": False})
            added += 1
        progress.frac(1.0)
        return {"drive": drive, "count": added, "total": len(self.found), "secs": round(time.time() - t0, 1),
                "scanned": total, "fs": fs, "mode": mode, "stopped_early": stopped}

    @staticmethod
    def _path(p: int, dirs, cache, drive) -> str:
        chain, seen = [], set()
        cur = p
        while cur not in cache:
            if cur in seen or cur not in dirs or len(chain) > 64:
                cache[cur] = drive + tr("modules.undelete.25")
                break
            seen.add(cur)
            chain.append(cur)
            cur = dirs[cur][0]
        base = cache[cur]
        for d in reversed(chain):
            base = base + "\\" + dirs[d][1]
            cache[d] = base
        return cache[p]

    def items(self, q: str = "", kind: str = "", only_good: bool = False, show_noise: bool = False, limit: int = 500) -> dict:
        words = [w.lower() for w in q.split() if w]
        res = []
        for x in self.found:
            if not show_noise and x["noise"]:
                continue
            if kind and x["kind"] != kind:
                continue
            if only_good and x["state"] != "good":
                continue
            hay = (x["folder"] + "\\" + x["name"]).lower()
            if words and not all(w in hay for w in words):
                continue
            res.append(x)
        order = {"good": 0, "part": 1, "lost": 2}
        res.sort(key=lambda x: (order[x["state"]], x["kind"] == tr("modules.undelete.6"), -x["mtime"]))
        page = res[:limit]
        self._verify(page[:300])
        if only_good:
            page = [x for x in page if x["state"] == "good"]
        sure = {True: 0, None: 1, False: 2}
        page.sort(key=lambda x: (order[x["state"]], sure.get(x.get("check"), 1), x["kind"] == tr("modules.undelete.6"), -x["mtime"]))
        hidden = sum(1 for x in self.found if x["noise"]) if not show_noise else 0
        return {"items": page, "total": len(res), "hidden_noise": hidden, "drive": self.drive}

    def _verify(self, xs):
        """读一下要显示的这些文件的开头，看内容还在不在（只读，每个读 4KB）。"""
        todo = [x for x in xs if "check" not in x and (x["state"] != "lost" or x.get("hi0"))]
        if not todo:
            return
        if self.mode == "ntfs":
            return self._verify_ntfs(todo)
        try:
            with self.be.volume_reader(self.drive) as read:
                vol = FatVolume(read)
                for x in todo:
                    info = self._ext[x["id"]]
                    runs = info["runs"]
                    ow = vol.used_frac(runs)
                    ok = None if ow >= 0.999 else content_ok(x["name"], read(vol.off(runs[0][0]), min(4096, x["size"])))
                    if ok is not True and info.get("hi0"):
                        fixed = self._try_high(vol, read, x, runs)
                        if fixed:
                            runs, ow, ok = fixed, 0.0, True
                            info["runs"], info["hi0"] = fixed, False
                    x["ow"] = round(ow, 3)
                    x["state"] = "good" if ow == 0 else "lost" if ow >= 0.999 else "part"
                    x["check"] = ok
                    if ok is False and x["state"] != "lost":
                        x["state"], x["wiped"] = "lost", True
        except Exception:  # noqa: BLE001  读不了就不核对，按原来的判断显示
            for x in todo:
                x.setdefault("check", None)

    @staticmethod
    def _try_high(vol, read, x, runs):
        """Windows 删 FAT32 文件时把起始簇号的高 16 位清成了 0：挨个试高位，哪个位置是空的、开头又对得上，就是它。"""
        lo, n = runs[0][0] & 0xFFFF, sum(k for _, k in runs)
        hi = 1
        while (hi << 16 | lo) + n <= vol.ncl + 2:
            c = hi << 16 | lo
            if not vol.used(c) and content_ok(x["name"], read(vol.off(c), min(4096, x["size"]))) is True and vol.used_frac([(c, n)]) == 0:
                return [(c, n)]
            hi += 1
        return None

    def _verify_ntfs(self, xs):
        """读一下要显示的这些文件的开头，看内容还在不在（只读，每个读 4KB）。"""
        todo = xs
        try:
            with self.be.volume_reader(self.drive) as read:
                vol = Volume(read)
                for x in todo:
                    r = vol.record(x["id"])
                    if not r or r["flags"] & FILE_IN_USE:
                        x["check"], x["state"] = False, "lost"
                        continue
                    ok = content_ok(x["name"], vol.read_data(r, 4096))
                    x["check"] = ok
                    if ok is False:
                        x["state"], x["wiped"] = "lost", True
        except Exception:  # noqa: BLE001  读不了就不核对，按原来的判断显示
            for x in todo:
                x.setdefault("check", None)

    # ---------------- 恢复 ----------------
    def recover(self, ids: list[int], dest: str) -> dict:
        if not self.drive:
            raise RuntimeError(tr("modules.undelete.26"))
        dest = dest.rstrip("\\/")
        if dest[:2].upper() == self.drive.upper():
            raise RuntimeError(tr("modules.undelete.27", self.drive))
        by_id = {x["id"]: x for x in self.found}
        done, fail, size = [], [], 0
        with self.be.volume_reader(self.drive) as read:
            if self.mode == "ntfs":
                vol = Volume(read)
            else:
                try:
                    vol = FatVolume(read)
                except FatError:
                    vol = None
            for i, n in enumerate(ids):
                progress.check()
                progress.frac(i / max(len(ids), 1))
                x = by_id.get(n)
                if not x:
                    continue
                progress.set_text(tr("modules.undelete.28", x['name'], i + 1, len(ids)))
                src = self._source(vol, read, n, x)
                if isinstance(src, str):
                    fail.append(tr("modules.undelete.29", x['name'], src))
                    continue
                safe = re.sub(r'[<>:"/\\|?*]', "_", x["name"]) or tr("modules.undelete.30", n)
                b, e = os.path.splitext(safe)
                tgt, k = f"{dest}\\{safe}", 2
                while os.path.exists(self.be.host_path(tgt)):
                    tgt, k = f"{dest}\\{b} ({k}){e}", k + 1
                try:
                    os.makedirs(self.be.host_path(dest), exist_ok=True)
                    got = 0
                    with open(self.be.host_path(tgt), "wb") as f:
                        for chunk in src:
                            progress.check()
                            f.write(chunk)
                            got += len(chunk)
                    if x["mtime"]:
                        os.utime(self.be.host_path(tgt), (x["mtime"], x["mtime"]))
                    done.append(tgt)
                    size += got
                except OSError as ex:
                    fail.append(tr("modules.undelete.29", x['name'], ex.strerror or ex))
        return {"done": done, "fail": fail, "size": size, "dest": dest}

    def _source(self, vol, read, n, x):
        """要恢复的内容（一块块给出）；恢复不了就返回原因。"""
        if self.mode == "ntfs":
            r = vol.record(n)
            if not r or r["flags"] & FILE_IN_USE or not best_name(r["names"]):
                return tr("modules.undelete.31")
            return vol.iter_data(r)
        info = self._ext.get(n) or {}
        if info.get("bytes"):
            return read_extents(read, info["bytes"])
        if not vol:
            return tr("modules.undelete.32")
        if vol.used_frac(info["runs"]) >= 0.999:
            return tr("modules.undelete.31")
        return read_extents(read, vol.extents(info["runs"], x["size"]))


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"
