"""进程体检用到的 Windows 接口：进程明细、隐藏进程、内存里的程序、数字签名、Defender 单项扫描。只读，不改任何进程。"""
from __future__ import annotations

import ctypes as C
import glob
import os
import subprocess
import threading
import time
from ctypes import wintypes as w

P = C.c_void_p
CREATE_NO_WINDOW = 0x08000000


class _LUID(C.Structure):
    _fields_ = [("lo", w.DWORD), ("hi", w.LONG)]


class _TP(C.Structure):
    _fields_ = [("n", w.DWORD), ("luid", _LUID), ("attr", w.DWORD)]


class _PE32(C.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", C.c_size_t), ("mod", w.DWORD),
                ("threads", w.DWORD), ("ppid", w.DWORD), ("pri", w.LONG), ("flags", w.DWORD), ("exe", w.WCHAR * 260)]


class _MBI(C.Structure):
    _fields_ = [("base", P), ("abase", P), ("aprot", w.DWORD), ("part", w.WORD), ("size", C.c_size_t),
                ("state", w.DWORD), ("prot", w.DWORD), ("type", w.DWORD)]


class _GUID(C.Structure):
    _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", C.c_ubyte * 8)]


class _FILE(C.Structure):
    _fields_ = [("cb", w.DWORD), ("path", w.LPCWSTR), ("h", w.HANDLE), ("g", P)]


class _CAT(C.Structure):
    _fields_ = [("cb", w.DWORD), ("ver", w.DWORD), ("cat", w.LPCWSTR), ("tag", w.LPCWSTR), ("path", w.LPCWSTR),
                ("h", w.HANDLE), ("hash", P), ("nhash", w.DWORD), ("ctx", P), ("admin", P)]


class _WTD(C.Structure):
    _fields_ = [("cb", w.DWORD), ("p1", P), ("p2", P), ("ui", w.DWORD), ("revoke", w.DWORD), ("choice", w.DWORD),
                ("info", P), ("action", w.DWORD), ("state", w.HANDLE), ("url", w.LPCWSTR), ("flags", w.DWORD),
                ("uictx", w.DWORD), ("sig", P)]


class _CATINFO(C.Structure):
    _fields_ = [("cb", w.DWORD), ("path", w.WCHAR * 260)]


class _SGNR(C.Structure):
    _fields_ = [("cb", w.DWORD), ("asof", w.FILETIME), ("n", w.DWORD), ("chain", P)]


class _CERT(C.Structure):
    _fields_ = [("cb", w.DWORD), ("cert", P)]


def _dll(name, sigs):
    """单独加载一份，声明参数类型；不影响别处用的 ctypes.windll。"""
    d = C.WinDLL(name, use_last_error=True)
    for fn, (res, args) in sigs.items():
        f = getattr(d, fn)
        f.restype, f.argtypes = res, args
    return d


_api: dict = {}
_lock = threading.Lock()


def _libs():
    with _lock:
        if not _api:
            H, D, B = w.HANDLE, w.DWORD, w.BOOL
            _api["k"] = _dll("kernel32", {
                "OpenProcess": (H, [D, B, D]), "CloseHandle": (B, [H]), "GetCurrentProcess": (H, []),
                "CreateToolhelp32Snapshot": (H, [D, D]), "Process32FirstW": (B, [H, P]), "Process32NextW": (B, [H, P]),
                "GetProcessTimes": (B, [H, P, P, P, P]), "QueryFullProcessImageNameW": (B, [H, D, w.LPWSTR, P]),
                "VirtualQueryEx": (C.c_size_t, [H, P, P, C.c_size_t]),
                "ReadProcessMemory": (B, [H, P, P, C.c_size_t, P]),
                "CreateFileW": (H, [w.LPCWSTR, D, D, P, D, D, H])})
            _api["ps"] = _dll("psapi", {"EnumProcessModulesEx": (B, [H, P, D, P, D]),
                                        "GetModuleFileNameExW": (D, [H, P, w.LPWSTR, D])})
            _api["adv"] = _dll("advapi32", {"OpenProcessToken": (B, [H, D, P]), "LookupPrivilegeValueW": (B, [w.LPCWSTR, w.LPCWSTR, P]),
                                            "AdjustTokenPrivileges": (B, [H, B, P, D, P, P])})
            _api["wt"] = _dll("wintrust", {
                "WinVerifyTrust": (w.LONG, [H, P, P]), "CryptCATAdminAcquireContext2": (B, [P, P, w.LPCWSTR, P, D]),
                "CryptCATAdminCalcHashFromFileHandle2": (B, [P, H, P, P, D]),
                "CryptCATAdminEnumCatalogFromHash": (P, [P, P, D, D, P]),
                "CryptCATCatalogInfoFromContext": (B, [P, P, D]),
                "CryptCATAdminReleaseCatalogContext": (B, [P, P, D]), "CryptCATAdminReleaseContext": (B, [P, D]),
                "WTHelperProvDataFromStateData": (P, [H]), "WTHelperGetProvSignerFromChain": (P, [P, D, B, D])})
            _api["cr"] = _dll("crypt32", {"CertGetNameStringW": (D, [P, D, D, P, w.LPWSTR, D])})
    return _api


def parents() -> dict[int, tuple[int, str]]:
    """{进程编号: (父进程编号, 程序名)}"""
    k = _libs()["k"]
    s = k.CreateToolhelp32Snapshot(2, 0)
    e, out = _PE32(), {}
    e.size = C.sizeof(e)
    ok = k.Process32FirstW(s, C.byref(e))
    while ok:
        out[e.pid] = (e.ppid, e.exe)
        ok = k.Process32NextW(s, C.byref(e))
    k.CloseHandle(s)
    return out


def _debug(on: bool) -> None:
    """看别的用户、服务的进程要用到的权限；看完就关掉。"""
    a = _libs()
    h, tp = w.HANDLE(), _TP(n=1, attr=2 if on else 0)
    if a["adv"].OpenProcessToken(a["k"].GetCurrentProcess(), 0x28, C.byref(h)):
        a["adv"].LookupPrivilegeValueW(None, "SeDebugPrivilege", C.byref(tp.luid))
        a["adv"].AdjustTokenPrivileges(h, False, C.byref(tp), 0, None, None)
        a["k"].CloseHandle(h)


def _exe(k, h) -> str:
    b, n = C.create_unicode_buffer(1024), w.DWORD(1024)
    return b.value if k.QueryFullProcessImageNameW(h, 0, b, C.byref(n)) else ""


def _times(k, h) -> tuple[int, int]:
    """(启动时刻, 退出时刻)；还在运行的退出时刻是 0。"""
    c, e, a, b = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
    if not k.GetProcessTimes(h, C.byref(c), C.byref(e), C.byref(a), C.byref(b)):
        return 0, 0
    return c.dwHighDateTime << 32 | c.dwLowDateTime, e.dwHighDateTime << 32 | e.dwLowDateTime


def _has_pe(k, h, base: int, size: int) -> bool:
    """这块内存的开头是不是一个完整程序的文件头（MZ + PE）。"""
    buf = C.create_string_buffer(0x400)
    if size < 0x1000 or not k.ReadProcessMemory(h, base, buf, 2, None) or buf.raw[:2] != b"MZ":
        return False
    if not k.ReadProcessMemory(h, base, buf, 0x400, None):
        return False
    at = int.from_bytes(buf.raw[0x3C:0x40], "little")
    return at < 0x3FC and buf.raw[at:at + 4] == b"PE\0\0"


def _inside(a, h) -> tuple[list[str], int]:
    """(加载了哪些模块, 普通内存里藏着几个能运行的完整程序)"""
    k, ps = a["k"], a["ps"]
    arr, need, mods = (P * 4096)(), w.DWORD(), []
    b = C.create_unicode_buffer(1024)
    if ps.EnumProcessModulesEx(h, arr, C.sizeof(arr), C.byref(need), 3):
        for i in range(min(4096, need.value // C.sizeof(P))):
            if ps.GetModuleFileNameExW(h, arr[i], b, 1024):
                v = b.value
                mods.append(v[4:] if v.startswith("\\\\?\\") else v)
    m, at, n = _MBI(), 0, 0
    while k.VirtualQueryEx(h, at, C.byref(m), C.sizeof(m)):
        base = m.base or 0
        if m.state == 0x1000 and m.type == 0x20000 and m.prot & 0xF0 and not m.prot & 0x100 and _has_pe(k, h, base, m.size):
            n += 1
        at = base + m.size
        if at >= 0x7FFFFFFF0000:
            break
    return mods, n


def _verify(a, choice, info) -> tuple[int, str]:
    wt, d = a["wt"], _WTD()
    d.cb, d.ui, d.choice, d.info = C.sizeof(d), 2, choice, C.cast(C.pointer(info), P)
    d.action, d.flags = 1, 0x1000 | 0x10          # 只用本机已有的证书资料，不联网
    g = _GUID(0xAAC56B, 0xCD44, 0x11D0, (C.c_ubyte * 8)(0x8C, 0xC2, 0, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
    r, who = wt.WinVerifyTrust(None, C.byref(g), C.byref(d)) & 0xFFFFFFFF, ""
    pd = wt.WTHelperProvDataFromStateData(d.state) if d.state else None
    sg = wt.WTHelperGetProvSignerFromChain(pd, 0, False, 0) if pd else None
    if sg:
        s = C.cast(sg, C.POINTER(_SGNR)).contents
        if s.n and s.chain:
            b = C.create_unicode_buffer(256)
            a["cr"].CertGetNameStringW(C.cast(s.chain, C.POINTER(_CERT)).contents.cert, 4, 0, None, b, 256)
            who = b.value
    d.action = 2
    wt.WinVerifyTrust(None, C.byref(g), C.byref(d))
    return r, who


def _catalog(a, path) -> tuple[int, str] | None:
    """Windows 自带的程序多半不在文件里签名，而是登记在系统的签名目录里。"""
    wt, k = a["wt"], a["k"]
    f = k.CreateFileW(path, 0x80000000, 7, None, 3, 0, None)
    if f in (None, 0, C.c_void_p(-1).value):
        return None
    try:
        for alg in ("SHA256", "SHA1"):
            adm = P()
            if not wt.CryptCATAdminAcquireContext2(C.byref(adm), None, alg, None, 0):
                continue
            try:
                n = w.DWORD(64)
                buf = (C.c_ubyte * 64)()
                if not wt.CryptCATAdminCalcHashFromFileHandle2(adm, f, C.byref(n), buf, 0):
                    continue
                cat = wt.CryptCATAdminEnumCatalogFromHash(adm, buf, n, 0, None)
                if not cat:
                    continue
                ci = _CATINFO()
                ci.cb = C.sizeof(ci)
                ok = wt.CryptCATCatalogInfoFromContext(cat, C.byref(ci), 0)
                wt.CryptCATAdminReleaseCatalogContext(adm, cat, 0)
                if ok:
                    tag = bytes(buf[:n.value]).hex().upper()
                    return _verify(a, 2, _CAT(C.sizeof(_CAT), 0, ci.path, tag, path, f, C.cast(buf, P), n.value, None, adm))
            finally:
                wt.CryptCATAdminReleaseContext(adm, 0)
    finally:
        k.CloseHandle(f)
    return None


class WinProcMixin:
    def proc_scan(self, tick=None):
        a = _libs()
        k = a["k"]
        _debug(True)
        try:
            first = parents()
            held = self._alive(k, max(first, default=0))
            time.sleep(0.2)
            listed = parents()
            hidden = [p for p in held if p not in first and p not in listed]
            if hidden:                                     # 刚好在这一瞬间启动或退出的不算：再核对一遍
                time.sleep(0.5)
                again, still = parents(), self._alive(k, max(hidden))
                hidden = [p for p in hidden if p in still and p not in again]
            out = []
            for i, (pid, (ppid, name)) in enumerate(listed.items()):
                if tick:
                    tick(i / len(listed), name)
                if pid in (0, 4, os.getpid()):
                    continue
                x = {"pid": pid, "ppid": ppid, "name": name, "exe": "", "start": 0, "denied": False, "modules": [], "inmem": 0}
                h = k.OpenProcess(0x1000, False, pid)
                if h:
                    x["exe"], x["start"] = _exe(k, h), _times(k, h)[0]
                    k.CloseHandle(h)
                h = k.OpenProcess(0x410, False, pid)
                if h:
                    x["modules"], x["inmem"] = _inside(a, h)
                    k.CloseHandle(h)
                else:
                    x["denied"] = True
                out.append(x)
            hid = []
            for pid in hidden:
                h = k.OpenProcess(0x1000, False, pid)
                hid.append({"pid": pid, "exe": _exe(k, h) if h else ""})
                if h:
                    k.CloseHandle(h)
            return {"procs": out, "hidden": hid}
        finally:
            _debug(False)

    @staticmethod
    def _alive(k, top: int) -> set[int]:
        """不看系统给的列表，逐个编号去试：编号有人用、又没退出，就是活着的。"""
        out = set()
        for pid in range(8, max(top + 20000, 131072), 4):
            h = k.OpenProcess(0x1000, False, pid)
            if h:
                if not _times(k, h)[1]:
                    out.add(pid)
                k.CloseHandle(h)
            elif C.get_last_error() == 5:                  # 拒绝访问：有这个进程，只是不让看
                out.add(pid)
        return out

    def signature(self, path):
        a = _libs()
        if not os.path.isfile(path):
            return {"state": "missing", "signer": ""}
        r, who = _verify(a, 1, _FILE(C.sizeof(_FILE), path, None, None))
        if r:
            c = _catalog(a, path)
            if c and c[0] == 0:
                r, who = c
        if r == 0:
            return {"state": "ok", "signer": who}
        return {"state": "changed" if r == 0x80096010 else "none" if r == 0x800B0100 else "bad", "signer": who}

    def defender_scan(self, path):
        top = os.environ.get("ProgramData", "C:\\ProgramData") + "\\Microsoft\\Windows Defender\\Platform\\*\\MpCmdRun.exe"
        found = sorted(glob.glob(top), key=os.path.getmtime)
        exe = found[-1] if found else os.environ.get("ProgramFiles", "C:\\Program Files") + "\\Windows Defender\\MpCmdRun.exe"
        if not os.path.exists(exe):
            return "unavailable"
        # 只查不动：发现问题也不自动删，由用户决定
        r = subprocess.run([exe, "-Scan", "-ScanType", "3", "-File", path, "-DisableRemediation"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=600)
        text = r.stdout.decode("oem", errors="ignore").lower()
        if r.returncode == 0:
            return "clean"
        return "threat" if r.returncode == 2 and "threat" in text and "failed" not in text and "0x8" not in text else "failed"
