"""真实 Windows 后端（只在 Windows 上导入）。

需要管理员权限的操作（HKLM 写、winsock 重置、服务修改）在没有权限时会抛 PermissionError，
上层模块捕获后显示“需要以管理员身份运行”。
"""
from __future__ import annotations

from ..i18n import tr

import base64
import concurrent.futures
import json
import ctypes
import os
import re
import socket
import subprocess
import urllib.request

from .win_devices import WinDevicesMixin  # noqa: E402
from .win_files import WinFilesMixin, WinMoveMixin  # noqa: E402
from .win_fix import WinFixMixin, WinInfoMixin  # noqa: E402
from .win_proc import WinProcMixin  # noqa: E402
import winreg  # type: ignore  # noqa: E402  (仅 Windows)

from .base import Backend, norm_key

_ROOTS = {
    "HKLM": winreg.HKEY_LOCAL_MACHINE,
    "HKCU": winreg.HKEY_CURRENT_USER,
    "HKCR": winreg.HKEY_CLASSES_ROOT,
    "HKU": winreg.HKEY_USERS,
}
# 读写 64 位视图；需要 32 位视图时路径里直接写 WOW6432Node
_VIEW = winreg.KEY_WOW64_64KEY
CREATE_NO_WINDOW = 0x08000000


def _split(key: str):
    key = norm_key(key)
    root, _, sub = key.partition("\\")
    return _ROOTS[root], sub


def _run(args: list[str], timeout: int = 60) -> str:
    try:
        r = subprocess.run(args, capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(tr("backend.windows.1", ' '.join(args), timeout))
    # netsh/ipconfig/sc 等控制台程序按 OEM 代码页输出（中文系统是 936）
    out = r.stdout.decode("oem", errors="ignore")
    if r.returncode != 0:
        err = (r.stderr.decode("oem", errors="ignore") or out).strip()
        if "拒绝访问" in err or "Access is denied" in err or "elevation" in err.lower():
            raise PermissionError(err)
        raise RuntimeError(tr("backend.windows.2", ' '.join(args), err))
    return out


class WindowsBackend(WinProcMixin, WinInfoMixin, WinFixMixin, WinMoveMixin, WinFilesMixin, WinDevicesMixin, Backend):
    name = "windows"

    # ---------- 注册表 ----------
    def _open(self, key, access=winreg.KEY_READ):
        root, sub = _split(key)
        return winreg.OpenKey(root, sub, 0, access | _VIEW)

    def reg_key_exists(self, key):
        try:
            self._open(key).Close()
            return True
        except OSError:
            return False

    def reg_subkeys(self, key):
        try:
            h = self._open(key)
        except OSError:
            return []
        out, i = [], 0
        with h:
            while True:
                try:
                    out.append(winreg.EnumKey(h, i))
                except OSError:
                    break
                i += 1
        return out

    def reg_values(self, key):
        try:
            h = self._open(key)
        except OSError:
            return {}
        out, i = {}, 0
        with h:
            while True:
                try:
                    name, data, typ = winreg.EnumValue(h, i)
                except OSError:
                    break
                out[name] = (typ, data)
                i += 1
        return out

    def reg_create_key(self, key):
        root, sub = _split(key)
        winreg.CreateKeyEx(root, sub, 0, winreg.KEY_WRITE | _VIEW).Close()

    def reg_set(self, key, name, typ, data):
        root, sub = _split(key)
        with winreg.CreateKeyEx(root, sub, 0, winreg.KEY_WRITE | _VIEW) as h:
            winreg.SetValueEx(h, name, 0, typ, data)

    def reg_delete_value(self, key, name):
        try:
            with self._open(key, winreg.KEY_SET_VALUE) as h:
                winreg.DeleteValue(h, name)
        except FileNotFoundError:
            pass

    def reg_delete_key(self, key):
        root, sub = _split(key)
        if not sub:
            raise ValueError(tr("backend.windows.3"))
        for child in self.reg_subkeys(key):
            self.reg_delete_key(key + "\\" + child)
        try:
            winreg.DeleteKeyEx(root, sub, _VIEW, 0)
        except FileNotFoundError:
            pass

    # ---------- 文件系统 ----------
    def host_path(self, winpath):
        # 超过 MAX_PATH 的路径加 \\?\ 前缀，否则老系统上 os 函数会失败
        if len(winpath) >= 240 and re.match(r"^[A-Za-z]:\\", winpath):
            return "\\\\?\\" + os.path.normpath(winpath)
        return winpath

    def env(self):
        return {k.upper(): v for k, v in os.environ.items()}

    def expand(self, s):
        return os.path.expandvars(s)

    def is_file_locked(self, winpath):
        """用“不共享”方式打开：别的程序正占用时返回 ERROR_SHARING_VIOLATION(32)。

        原来用 os.rename(自己, 自己) 判断，同名重命名在 Windows 上常常直接成功，判断不准。
        """
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = ctypes.c_void_p
        GENERIC_READ, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS = 0x80000000, 3, 0x02000000
        h = k32.CreateFileW(self.host_path(winpath), GENERIC_READ, 0, None, OPEN_EXISTING,
                            FILE_FLAG_BACKUP_SEMANTICS, None)
        if h in (None, ctypes.c_void_p(-1).value):
            return k32.GetLastError() in (32, 33)  # 共享冲突 / 锁定冲突
        k32.CloseHandle(ctypes.c_void_p(h))
        return False

    # ---------- 网络 ----------
    def winhttp_proxy(self):
        out = _run(["netsh", "winhttp", "show", "proxy"])
        m = re.search(r"(?:Proxy Server\(s\)|代理服务器)\s*:\s*(\S+)", out)
        return m.group(1) if m else None

    def reset_winhttp_proxy(self):
        _run(["netsh", "winhttp", "reset", "proxy"])

    def flush_dns(self):
        _run(["ipconfig", "/flushdns"])

    def winsock_reset(self):
        _run(["netsh", "winsock", "reset"])

    def adapters_dns(self):
        out = {}
        base = "HKLM\\SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters\\Interfaces"
        names = self._adapter_names()
        for guid in self.reg_subkeys(base):
            ns = self.reg_get(base + "\\" + guid, "NameServer", "") or ""
            name = names.get(guid.lower())
            if name:
                out[name] = [s for s in re.split(r"[ ,]", ns) if s]
        return out

    def _adapter_names(self):
        net = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Network\\{4D36E972-E325-11CE-BFC1-08002BE10318}"
        out = {}
        for guid in self.reg_subkeys(net):
            n = self.reg_get(f"{net}\\{guid}\\Connection", "Name")
            if n:
                out[guid.lower()] = n
        return out

    def set_dns_auto(self, adapter):
        _run(["netsh", "interface", "ip", "set", "dns", f"name={adapter}", "source=dhcp"])

    def adapters(self):
        # PowerShell 输出 Base64 的 UTF-8 JSON，避开控制台代码页把中文网卡名弄乱
        ps = ("$r=@(Get-NetAdapter | ForEach-Object { $ip=@((Get-NetIPAddress -InterfaceIndex $_.ifIndex "
              "-AddressFamily IPv4 -ErrorAction SilentlyContinue).IPAddress); [pscustomobject]@{name=$_.Name;"
              "status=[string]$_.Status;hw=[bool]$_.HardwareInterface;desc=$_.InterfaceDescription;ip=$ip} });"
              "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $r -Compress)))")
        try:
            raw = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]).strip()
            data = json.loads(base64.b64decode(raw).decode("utf-8") or "[]")
        except Exception:  # noqa: BLE001  取不到就跳过网卡检查
            return []
        if isinstance(data, dict):
            data = [data]
        st = {"up": "up", "disabled": "disabled"}
        return [{"name": a.get("name") or "", "status": st.get(str(a.get("status", "")).lower(), "disconnected"),
                 "hw": bool(a.get("hw")), "desc": a.get("desc") or "",
                 "ip": [i for i in (a.get("ip") or []) if i]} for a in data]

    def boot_events(self):
        """读“诊断-性能”日志：100 开机用时，101 拖慢开机的程序，103 拖慢开机的服务（要管理员权限）。"""
        import xml.etree.ElementTree as ET
        try:
            raw = _run(["wevtutil", "qe", "Microsoft-Windows-Diagnostics-Performance/Operational",
                        "/q:*[System[(EventID=100 or EventID=101 or EventID=103)]]", "/c:80", "/rd:true",
                        "/f:xml"])
            root = ET.fromstring("<r>" + raw + "</r>")
        except Exception:  # noqa: BLE001
            return {}
        ns = "{http://schemas.microsoft.com/win/2004/08/events/event}"
        boots, slow = [], []
        for e in root:
            eid = e.findtext(f"{ns}System/{ns}EventID", "")
            t = (e.find(f"{ns}System/{ns}TimeCreated").get("SystemTime", "")
                 if e.find(f"{ns}System/{ns}TimeCreated") is not None else "")
            d = {x.get("Name"): (x.text or "") for x in e.iter(f"{ns}Data")}
            num = lambda k: int(d.get(k) or 0) if str(d.get(k) or "0").isdigit() else 0  # noqa: E731
            if eid == "100":
                boots.append({"time": t[:19].replace("T", " "), "ms": num("BootTime"),
                              "main_ms": num("MainPathBootTime")})
            elif eid in ("101", "103"):
                slow.append({"name": d.get("FriendlyName") or d.get("Name") or "", "path": d.get("FileName") or "",
                             "ms": num("DegradationTime") or num("TotalTime"),
                             "kind": tr("backend.windows.4") if eid == "101" else tr("backend.windows.5")})
        return {"boots": boots, "slow": slow}

    def enable_adapter(self, name):
        _run(["netsh", "interface", "set", "interface", f"name={name}", "admin=enabled"])

    def ip_reset(self):
        _run(["netsh", "int", "ip", "reset"])

    def dhcp_renew(self):
        # 有拔了网线的网卡时 ipconfig 会返回错误码，但其他网卡已经续上了，所以不当成失败
        for arg in ("/release", "/renew"):
            try:
                _run(["ipconfig", arg])
            except RuntimeError:
                pass

    def tcp_port_open(self, host, port):
        try:
            with socket.create_connection((host, int(port)), timeout=2):
                return True
        except OSError:
            return False

    def check_connectivity(self):
        detail = []
        try:
            # gethostbyname 不受超时控制，DNS 坏掉时可能卡很久，放到线程里限时 6 秒
            # 不用 with：退出 with 会等线程结束，限时就没用了
            ex = concurrent.futures.ThreadPoolExecutor(1)
            try:
                ip = ex.submit(socket.gethostbyname, "dns.msftncsi.com").result(timeout=6)
            finally:
                ex.shutdown(wait=False)
            dns_ok = ip == "131.107.255.255"
            if not dns_ok:
                detail.append(tr("backend.windows.6", ip))
        except (OSError, concurrent.futures.TimeoutError) as e:
            dns_ok = False
            detail.append(tr("backend.windows.8", str(e) or tr("backend.windows.7")))
        try:
            # 走系统代理设置，和浏览器一致
            with urllib.request.urlopen("http://www.msftconnecttest.com/connecttest.txt", timeout=5) as r:
                http_ok = b"Microsoft Connect Test" in r.read(200)
            if not http_ok:
                detail.append(tr("backend.windows.9"))
        except Exception as e:  # noqa: BLE001
            http_ok = False
            detail.append(tr("backend.windows.10", e))
        return {"dns": dns_ok, "http": http_ok, "detail": tr("backend.windows.11").join(detail) or tr("backend.windows.12")}

    def notify_settings_changed(self):
        wininet = ctypes.windll.Wininet
        wininet.InternetSetOptionW(0, 39, 0, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
        wininet.InternetSetOptionW(0, 37, 0, 0)  # INTERNET_OPTION_REFRESH

    # ---------- 计划任务 ----------
    def set_task_enabled(self, task_path, enabled):
        _run(["schtasks", "/Change", "/TN", task_path, "/ENABLE" if enabled else "/DISABLE"])


    def delete_task(self, task_path):
        _run(["schtasks", "/Delete", "/TN", task_path, "/F"])

    def delete_service(self, name):
        try:
            _run(["sc.exe", "delete", name])
        except RuntimeError:
            self.reg_delete_key(f"HKLM\\SYSTEM\\CurrentControlSet\\Services\\{name}")

    def recycle(self, winpath):
        """SHFileOperationW + FOF_ALLOWUNDO：和资源管理器里按 Delete 一样进回收站。"""
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
        FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
        # 太大放不进回收站时，Windows 会直接永久删除且不提示；FOF_WANTNUKEWARNING 让它先问用户
        FOF_WANTNUKEWARNING = 0x4000
        op = SHFILEOPSTRUCTW(None, FO_DELETE, winpath + "\0", None,
                             FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING,
                             False, None, None)
        r = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if r != 0 or op.fAnyOperationsAborted:
            raise OSError(tr("backend.windows.13", r))

    def clear_clipboard(self):
        u32 = ctypes.windll.user32
        if u32.OpenClipboard(None):
            try:
                u32.EmptyClipboard()
            finally:
                u32.CloseClipboard()

    # ---------- 服务 ----------
    def set_service_start(self, name, start):
        """2=自动 3=手动 4=禁用。用 sc config，服务管理器立即生效（只改注册表要重启才生效）。"""
        mode = {2: "auto", 3: "demand", 4: "disabled"}[start]
        _run(["sc", "config", name, "start=", mode])

    def stop_service(self, name):
        try:
            _run(["net", "stop", name, "/y"])
        except RuntimeError as e:
            if not any(t in str(e) for t in (tr("backend.windows.14"), "not started", "3521")):
                raise

    def start_service(self, name):
        try:
            _run(["net", "start", name])
        except RuntimeError as e:
            if not any(t in str(e) for t in (tr("backend.windows.15"), "already been started", "2182")):
                raise

    # ---------- 资源管理器 / 商店 / 还原点 ----------
    def reveal(self, path, inside=False):
        if inside and os.path.isdir(path):
            os.startfile(path)
        else:
            # explorer 的 /select 参数必须写成 /select,"路径"（逗号后面紧跟路径），所以用整串命令
            subprocess.Popen(f'explorer /select,"{path}"')

    def explorer_blocked(self, folder):
        """资源管理器是普通权限运行的：临时换成普通权限的身份试着打开一下。出任何意外都当成能打开。"""
        from ctypes import wintypes as w
        k, a = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
        k.GetCurrentProcess.restype = w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        a.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        a.CreateRestrictedToken.argtypes = [w.HANDLE, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p,
                                            w.DWORD, ctypes.c_void_p, ctypes.POINTER(w.HANDLE)]
        a.ImpersonateLoggedOnUser.argtypes = [w.HANDLE]
        full, low, switched = w.HANDLE(), w.HANDLE(), False
        try:
            if not a.OpenProcessToken(k.GetCurrentProcess(), 0xF01FF, ctypes.byref(full)):
                return False
            kind, n = w.DWORD(), w.DWORD()
            a.GetTokenInformation(full, 18, ctypes.byref(kind), 4, ctypes.byref(n))   # TokenElevationType
            if kind.value == 2:      # 2 = UAC 提升过的管理员。没开 UAC 的电脑上资源管理器和拂尘权限一样，不用换
                # DISABLE_MAX_PRIVILEGE | LUA_TOKEN
                if not a.CreateRestrictedToken(full, 0x1 | 0x4, 0, None, 0, None, 0, None, ctypes.byref(low)):
                    return False
                switched = bool(a.ImpersonateLoggedOnUser(low))
                if not switched:
                    return False
            try:
                os.scandir(folder).close()
                return False
            except PermissionError:
                return True
            except OSError:
                return False
        finally:
            if switched:
                a.RevertToSelf()
            for h in (full, low):
                if h:
                    k.CloseHandle(h)

    def file_info(self, path):
        from ctypes import wintypes as w
        v = ctypes.WinDLL("version")
        v.GetFileVersionInfoSizeW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.DWORD)]
        v.GetFileVersionInfoW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p]
        v.VerQueryValueW.argtypes = [ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.UINT)]
        n = v.GetFileVersionInfoSizeW(path, None)
        if not n:
            return {}
        buf = ctypes.create_string_buffer(n)
        if not v.GetFileVersionInfoW(path, 0, n, buf):
            return {}
        p, size = ctypes.c_void_p(), w.UINT()
        langs = []
        if v.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(size)) and size.value >= 4:
            a = ctypes.cast(p, ctypes.POINTER(w.WORD))
            langs = [f"{a[i]:04x}{a[i + 1]:04x}" for i in range(0, size.value // 2 - 1, 2)]
        out = {}
        for key, name in (("product", "ProductName"), ("company", "CompanyName")):
            for lang in langs + ["080404b0", "040904b0", "040904e4"]:
                if v.VerQueryValueW(buf, f"\\StringFileInfo\\{lang}\\{name}", ctypes.byref(p), ctypes.byref(size)) and size.value:
                    out[key] = ctypes.wstring_at(p).strip()
                    if out[key]:
                        break
        return out

    def open_file(self, path):
        os.startfile(path)

    def launch(self, cmd):
        from ctypes import wintypes as w
        from ..modules.uninstaller import split_cmd

        class SEI(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("fMask", w.ULONG), ("hwnd", w.HWND), ("lpVerb", w.LPCWSTR),
                        ("lpFile", w.LPCWSTR), ("lpParameters", w.LPCWSTR), ("lpDirectory", w.LPCWSTR),
                        ("nShow", ctypes.c_int), ("hInstApp", w.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                        ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY), ("dwHotKey", w.DWORD),
                        ("hIconOrMonitor", w.HANDLE), ("hProcess", w.HANDLE)]
        exe, args = split_cmd(cmd)
        sei = SEI()
        sei.cbSize = ctypes.sizeof(SEI)
        sei.fMask = 0x40  # SEE_MASK_NOCLOSEPROCESS：拿到进程句柄，好等它结束
        sei.lpVerb, sei.lpFile, sei.lpParameters, sei.nShow = "open", exe, args or None, 1
        fn = ctypes.windll.shell32.ShellExecuteExW
        fn.argtypes = [ctypes.POINTER(SEI)]
        fn.restype = w.BOOL
        if not fn(ctypes.byref(sei)):
            err = ctypes.GetLastError()
            if err == 1223:  # ERROR_CANCELLED：UAC 里点了“否”
                raise PermissionError(tr("backend.windows.16"))
            raise OSError(tr("backend.windows.17", err, exe))
        return int(sei.hProcess or 0)

    def proc_running(self, handle):
        if not handle:
            return False
        k = ctypes.windll.kernel32
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        if k.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102:  # WAIT_TIMEOUT：还在运行
            return True
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle(ctypes.c_void_p(handle))
        return False

    def stop_explorer(self):
        _run(["taskkill", "/f", "/im", "explorer.exe"])

    def start_explorer(self):
        windir = os.environ.get("SystemRoot", "C:\\Windows")
        subprocess.Popen([os.path.join(windir, "explorer.exe")], creationflags=CREATE_NO_WINDOW)

    def run_wsreset(self):
        subprocess.Popen(["wsreset.exe"], creationflags=CREATE_NO_WINDOW)  # 清完会自己打开商店

    def create_restore_point(self, desc):
        # 系统默认 24 小时内只允许建一个还原点，Checkpoint-Computer 会给出警告而不报错，所以先查再建
        ps = (tr("backend.windows.18", desc.replace(chr(39), '')))
        _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps])

    # ---------- C 盘瘦身 ----------
    def hibernate_info(self):
        p = os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "hiberfil.sys")
        try:
            size = os.stat(p).st_size
        except OSError:
            size = 0
        k = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Power"
        en = self.reg_get(k, "HibernateEnabled", None)
        typ = self.reg_get(k, "HiberFileType", None)  # 1=精简 2=完整
        enabled = bool(en) if en is not None else size > 0
        return {"enabled": enabled, "type": {1: "reduced", 2: "full"}.get(typ, "full" if enabled else ""),
                "size": size if enabled else 0}

    def set_hibernate(self, mode):
        args = {"off": ["/h", "off"], "on": ["/h", "on"], "reduced": ["/h", "/type", "reduced"],
                "full": ["/h", "/type", "full"]}[mode]
        if mode in ("reduced", "full") and not self.hibernate_info()["enabled"]:
            _run(["powercfg", "/h", "on"])
        _run(["powercfg", *args])

    def component_store(self):
        try:
            out = _run(["dism", "/Online", "/Cleanup-Image", "/AnalyzeComponentStore", "/English"], timeout=600)
        except Exception:  # noqa: BLE001  （没有管理员权限、DISM 忙）
            return {}
        return parse_component_store(out)

    def component_cleanup(self):
        _run(["dism", "/Online", "/Cleanup-Image", "/StartComponentCleanup"], timeout=3600)

    def reserved_storage(self):
        try:
            out = _run(["dism", "/Online", "/Get-ReservedStorageState", "/English"], timeout=120)
        except Exception:  # noqa: BLE001
            return ""
        return parse_reserved_storage(out)


def _size_bytes(s: str) -> int:
    m = re.search(r"([\d.,]+)\s*(KB|MB|GB|TB|bytes)", s, re.I)
    if not m:
        return 0
    n = float(m.group(1).replace(",", ""))
    return int(n * {"kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, "tb": 1024 ** 4, "bytes": 1}[m.group(2).lower()])


def parse_component_store(out: str) -> dict:
    """解析 DISM /AnalyzeComponentStore 的输出（加了 /English，同时兼容中文输出）。"""
    r = {}
    for line in out.splitlines():
        if ":" not in line and "：" not in line:
            continue
        k, _, v = line.replace("：", ":").partition(":")
        k, v = k.strip().lower(), v.strip()
        if ("actual size of component store" in k or "组件存储的实际大小" in k) and "size" not in r:
            r["size"] = _size_bytes(v)
        elif "reclaimable packages" in k or "可回收的程序包" in k:
            try:
                r["reclaimable"] = int(re.sub(r"\D", "", v) or 0)
            except ValueError:
                r["reclaimable"] = 0
        elif "cleanup recommended" in k or "建议使用组件存储清理" in k or "建议清理组件存储" in k:
            r["recommended"] = v.lower().startswith(("yes", "是"))
    return r if "size" in r else {}


def parse_reserved_storage(out: str) -> str:
    t = out.lower()
    if "disabled" in t or "已禁用" in out:
        return "disabled"
    if "enabled" in t or "已启用" in out:
        return "enabled"
    return ""


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False
