"""Windows：列出所有盘，以及直接读 NTFS 的文件目录表（MFT）。

读目录表用的是系统自带的 FSCTL_ENUM_USN_DATA，只读，不改硬盘上任何东西；
几十万、上百万个文件几秒就能列完，比一个个翻文件夹快得多。要管理员权限，
没有权限或者不是 NTFS（比如 exFAT 的 U 盘）就抛出 PermissionError / OSError，由调用方改用一个个翻文件夹。
"""
from __future__ import annotations

from ..i18n import tr

import ctypes
import os
import re
import struct
from ctypes import wintypes as w

GENERIC_READ = 0x80000000
FILE_SHARE_RW = 0x1 | 0x2
OPEN_EXISTING = 3
FSCTL_QUERY_USN_JOURNAL = 0x000900F4
FSCTL_ENUM_USN_DATA = 0x000900B3
ERROR_HANDLE_EOF = 38
FRN_MASK = (1 << 48) - 1  # 只要记录号，不要序号
_HEAD = struct.Struct("<IHxxQQ")          # 记录长度、版本、记录号、父目录记录号
_TAIL = struct.Struct("<IHH").unpack_from  # 属性、名字长度、名字位置


class WinFilesMixin:
    def fixed_drives(self):
        """本机硬盘和 U 盘（不含光驱、网络盘）：["C:", "D:", ...]"""
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        out = []
        for i in range(26):
            if mask & (1 << i):
                d = f"{chr(65 + i)}:"
                if k32.GetDriveTypeW(d + "\\") in (2, 3):  # 2=可移动 3=硬盘
                    out.append(d)
        return out

    def volume_fs(self, drive):
        buf = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(drive + "\\", None, 0, None, None, None, buf, 64)
        return buf.value if ok else ""

    def volume_entries(self, drive, on_count=None):
        """读 NTFS 文件目录表，一批一批给出 [(记录号, 父目录记录号, 名字, 是不是文件夹), ...]。根目录记录号是 5。"""
        if self.volume_fs(drive).upper() != "NTFS":
            raise OSError(tr("backend.win_files.1"))
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = w.HANDLE
        h = k32.CreateFileW("\\\\.\\" + drive, GENERIC_READ, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if h in (None, w.HANDLE(-1).value):
            err = ctypes.get_last_error()
            raise PermissionError(tr("backend.win_files.2")) if err == 5 else OSError(err, tr("backend.win_files.3"))
        try:
            high = 0x7FFFFFFFFFFFFFFF
            jd = ctypes.create_string_buffer(80)
            got = w.DWORD()
            if k32.DeviceIoControl(h, FSCTL_QUERY_USN_JOURNAL, None, 0, jd, 80, ctypes.byref(got), None):
                high = struct.unpack_from("<q", jd.raw, 16)[0]  # NextUsn
            inp = ctypes.create_string_buffer(24)
            out = ctypes.create_string_buffer(1 << 20)
            start, n = 0, 0
            while True:
                struct.pack_into("<Qqq", inp, 0, start, 0, high)
                if not k32.DeviceIoControl(h, FSCTL_ENUM_USN_DATA, inp, 24, out, len(out), ctypes.byref(got), None):
                    err = ctypes.get_last_error()
                    if err == ERROR_HANDLE_EOF:
                        break
                    raise OSError(err, tr("backend.win_files.4"))
                size = got.value
                if size <= 8:
                    break
                raw = out.raw[:size]
                start = struct.unpack_from("<Q", raw, 0)[0]
                batch = []
                add = batch.append
                pos = 8
                head = _HEAD.unpack_from
                while pos < size:
                    rec_len, major, frn, pfrn = head(raw, pos)
                    if rec_len == 0:
                        break
                    if major == 2:
                        attrs, nlen, noff = _TAIL(raw, pos + 52)
                        add((frn & FRN_MASK, pfrn & FRN_MASK,
                             raw[pos + noff:pos + noff + nlen].decode("utf-16-le", "replace"), attrs & 0x10))
                    pos += rec_len
                n += len(batch)
                yield batch
                if on_count:
                    on_count(n)
        finally:
            k32.CloseHandle(h)


    def drive_trims(self, drive):
        """IOCTL_STORAGE_QUERY_PROPERTY 问“寻道有没有代价”：没有 = 固态硬盘；再看系统有没有关掉 TRIM。"""
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = w.HANDLE
        h = k32.CreateFileW("\\\\.\\" + drive[:2], 0, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if h in (None, w.HANDLE(-1).value):
            return False
        try:
            q = struct.pack("<II4x", 7, 0)            # StorageDeviceSeekPenaltyProperty, PropertyStandardQuery
            out = ctypes.create_string_buffer(12)
            got = w.DWORD()
            if not k32.DeviceIoControl(h, 0x2D1400, q, len(q), out, 12, ctypes.byref(got), None):
                return False
            ssd = not out.raw[8]
        finally:
            k32.CloseHandle(h)
        if not ssd:
            return False
        try:
            import subprocess
            o = subprocess.run(["fsutil", "behavior", "query", "DisableDeleteNotify"], capture_output=True,
                               creationflags=0x08000000, timeout=10).stdout.decode("mbcs", "ignore")
            return not re.search(r"NTFS DisableDeleteNotify\s*=\s*1", o)
        except Exception:  # noqa: BLE001
            return True

    def drive_usb(self, drive):
        """可移动盘，或者接在 USB 上的硬盘（移动硬盘系统也当“本地硬盘”）。"""
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if k32.GetDriveTypeW(drive[:2] + "\\") == 2:
            return True
        k32.CreateFileW.restype = w.HANDLE
        h = k32.CreateFileW("\\\\.\\" + drive[:2], 0, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if h in (None, w.HANDLE(-1).value):
            return False
        try:
            q = struct.pack("<II4x", 0, 0)            # StorageDeviceProperty
            out = ctypes.create_string_buffer(1024)
            got = w.DWORD()
            if not k32.DeviceIoControl(h, 0x2D1400, q, len(q), out, 1024, ctypes.byref(got), None) or got.value < 32:
                return False
            return struct.unpack_from("<I", out.raw, 28)[0] == 7      # BusTypeUsb
        finally:
            k32.CloseHandle(h)

    def volume_size(self, drive):
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = w.HANDLE
        h = k32.CreateFileW("\\\\.\\" + drive[:2], GENERIC_READ, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if h in (None, w.HANDLE(-1).value):
            raise PermissionError(tr("backend.win_files.5")) if ctypes.get_last_error() == 5 else OSError(tr("backend.win_files.3"))
        try:
            out = ctypes.c_longlong()
            got = w.DWORD()
            if not k32.DeviceIoControl(h, 0x7405C, None, 0, ctypes.byref(out), 8, ctypes.byref(got), None):
                raise OSError(tr("backend.win_files.6"))
            return out.value
        finally:
            k32.CloseHandle(h)

    def volume_reader(self, drive):
        """只读打开整个盘（\\\\.\\X:）。读的位置和长度必须按扇区对齐，这里统一按 4KB 对齐后再切出要的部分。"""
        import contextlib
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = w.HANDLE
        h = k32.CreateFileW("\\\\.\\" + drive[:2], GENERIC_READ, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if h in (None, w.HANDLE(-1).value):
            err = ctypes.get_last_error()
            raise PermissionError(tr("backend.win_files.5")) if err == 5 else OSError(err, tr("backend.win_files.3"))
        A = 4096
        buf = ctypes.create_string_buffer(1 << 22)

        def read(off, n):
            start = off - off % A
            end = -(-(off + n) // A) * A
            out = bytearray()
            pos = start
            while pos < end:
                want = min(len(buf), end - pos)
                newpos = ctypes.c_longlong()
                k32.SetFilePointerEx(w.HANDLE(h), ctypes.c_longlong(pos), ctypes.byref(newpos), 0)
                got = w.DWORD()
                if not k32.ReadFile(w.HANDLE(h), buf, want, ctypes.byref(got), None) or not got.value:
                    break
                out += buf.raw[:got.value]
                pos += got.value
            return bytes(out[off - start:off - start + n])

        @contextlib.contextmanager
        def cm():
            try:
                yield read
            finally:
                k32.CloseHandle(w.HANDLE(h))
        return cm()


class WinMoveMixin:
    """C盘搬家用：目录联接（指路牌）、改“桌面/文档…”的位置、看哪些程序在运行。"""

    def target_drives(self):
        import shutil
        out = []
        sysd = os.environ.get("SYSTEMDRIVE", "C:").upper()
        k32 = ctypes.windll.kernel32
        for d in self.fixed_drives():
            if d.upper() == sysd or k32.GetDriveTypeW(d + "\\") != 3 or self.volume_fs(d).upper() != "NTFS":
                continue
            try:
                u = shutil.disk_usage(d + "\\")
            except OSError:
                continue
            out.append({"drive": d, "free": u.free, "total": u.total})
        return out

    def make_junction(self, link, target):
        import _winapi
        _winapi.CreateJunction(target, link)

    def is_junction(self, path):
        try:
            return bool(os.lstat(path).st_file_attributes & 0x400)
        except OSError:
            return False

    def remove_junction(self, path):
        os.rmdir(path)  # 删的只是指路牌，不碰它指向的文件夹

    def known_folder_apply(self, guid, path):
        import uuid
        g = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
        ctypes.windll.shell32.SHSetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.c_wchar_p(path))
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED：刷新资源管理器

    def running_exes(self):
        psapi, k32 = ctypes.windll.psapi, ctypes.windll.kernel32
        k32.OpenProcess.restype = w.HANDLE
        arr = (w.DWORD * 4096)()
        got = w.DWORD()
        psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(got))
        out = []
        buf = ctypes.create_unicode_buffer(1024)
        for pid in arr[:got.value // 4]:
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            n = w.DWORD(1024)
            if k32.QueryFullProcessImageNameW(w.HANDLE(h), 0, buf, ctypes.byref(n)):
                out.append(buf.value.lower())
            k32.CloseHandle(w.HANDLE(h))
        return out
