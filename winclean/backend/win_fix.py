"""各类小毛病修复用到的 Windows 接口：谁占着文件、进程、快捷键、对时、唤醒、共享、蓝牙、U 盘、BitLocker。"""
from __future__ import annotations

from ..i18n import tr

import ctypes
import os
import re
import socket
import struct
import subprocess
import time
from ctypes import wintypes as w

from .win_devices import _HOTSPOT_PRE, _list, _ps

CREATE_NO_WINDOW = 0x08000000
# 结束不得的系统进程：结束了会蓝屏或者马上注销
CRITICAL = {"system", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
            "svchost.exe", "fontdrvhost.exe", "dwm.exe", "lsaiso.exe", "memory compression", "registry",
            "secure system", "msmpeng.exe", "audiodg.exe", "sihost.exe", "ctfmon.exe", "conhost.exe"}
SHELL_HOSTS = ["StartMenuExperienceHost.exe", "ShellExperienceHost.exe", "SearchHost.exe", "SearchApp.exe",
               "TextInputHost.exe"]


def _run(args, timeout=60):
    r = subprocess.run(args, capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout)
    out = r.stdout.decode("mbcs", errors="ignore")
    return r.returncode, out


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [("dwProcessId", w.DWORD), ("ProcessStartTime", w.FILETIME)]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [("Process", _RM_UNIQUE_PROCESS), ("strAppName", w.WCHAR * 256),
                ("strServiceShortName", w.WCHAR * 64), ("ApplicationType", ctypes.c_int),
                ("AppStatus", w.ULONG), ("TSSessionId", w.DWORD), ("bRestartable", w.BOOL)]


class WinFixMixin:
    # ---------- 进程 ----------
    def processes(self):
        psapi, k32 = ctypes.windll.psapi, ctypes.windll.kernel32
        k32.OpenProcess.restype = w.HANDLE
        arr = (w.DWORD * 8192)()
        got = w.DWORD()
        psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(got))
        buf = ctypes.create_unicode_buffer(1024)
        out = []
        from .win_proc import parents
        up = parents()
        for pid in arr[:got.value // 4]:
            h = k32.OpenProcess(0x1000, False, pid)
            if not h:
                continue
            n = w.DWORD(1024)
            if k32.QueryFullProcessImageNameW(w.HANDLE(h), 0, buf, ctypes.byref(n)):
                out.append({"pid": int(pid), "name": os.path.basename(buf.value), "exe": buf.value,
                            "ppid": up.get(int(pid), (0, ""))[0]})
            k32.CloseHandle(w.HANDLE(h))
        return out

    def end_process(self, pid):
        info = next((p for p in self.processes() if p["pid"] == pid), None)
        if info is None:
            return
        # 只认 Windows 文件夹里的：别处的“svchost.exe”是冒充的，可以结束
        real = info["exe"].lower().startswith(os.environ.get("SystemRoot", "C:\\Windows").lower() + "\\")
        if (real and info["name"].lower() in CRITICAL) or pid in (0, 4, os.getpid()):
            raise RuntimeError(tr("backend.win_fix.1", info['name']))
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = w.HANDLE
        h = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if not h:
            raise PermissionError(tr("backend.win_fix.2"))
        try:
            if not k32.TerminateProcess(w.HANDLE(h), 1):
                raise PermissionError(tr("backend.win_fix.3"))
        finally:
            k32.CloseHandle(w.HANDLE(h))

    def who_locks(self, paths):
        """Restart Manager：哪些程序正打开着这些文件。"""
        rm = ctypes.windll.rstrtmgr
        sess = w.DWORD()
        key = ctypes.create_unicode_buffer(64)
        if rm.RmStartSession(ctypes.byref(sess), 0, key):
            return []
        try:
            out, seen = [], set()
            for i in range(0, len(paths), 500):
                part = paths[i:i + 500]
                arr = (w.LPCWSTR * len(part))(*part)
                if rm.RmRegisterResources(sess, len(part), arr, 0, None, 0, None):
                    continue
                need, n, reason = w.UINT(0), w.UINT(0), w.DWORD()
                rc = rm.RmGetList(sess, ctypes.byref(need), ctypes.byref(n), None, ctypes.byref(reason))
                if rc == 234 and need.value:  # ERROR_MORE_DATA
                    infos = (_RM_PROCESS_INFO * need.value)()
                    n = w.UINT(need.value)
                    if rm.RmGetList(sess, ctypes.byref(need), ctypes.byref(n), infos, ctypes.byref(reason)) == 0:
                        procs = {p["pid"]: p for p in self.processes()}
                        for x in infos[:n.value]:
                            pid = x.Process.dwProcessId
                            if pid in seen:
                                continue
                            seen.add(pid)
                            p = procs.get(pid, {"pid": pid, "name": x.strAppName, "exe": ""})
                            out.append({"pid": pid, "name": p["name"], "exe": p["exe"], "app": x.strAppName,
                                        "service": x.strServiceShortName, "critical": x.ApplicationType == 1000
                                        or p["name"].lower() in CRITICAL})
            return out
        finally:
            rm.RmEndSession(sess)

    def delete_on_reboot(self, path):
        if not ctypes.windll.kernel32.MoveFileExW("\\\\?\\" + path, None, 4):  # MOVEFILE_DELAY_UNTIL_REBOOT
            raise PermissionError(tr("backend.win_fix.4"))

    def delete_now(self, path):
        import shutil
        p = "\\\\?\\" + os.path.abspath(path)
        self.clear_attrs(path, 0x1 | 0x2 | 0x4)
        if os.path.isdir(p):
            shutil.rmtree(p)
        else:
            os.remove(p)

    def get_attrs(self, path):
        a = ctypes.windll.kernel32.GetFileAttributesW("\\\\?\\" + path)
        return None if a == 0xFFFFFFFF else a

    def clear_attrs(self, path, mask):
        k32 = ctypes.windll.kernel32
        a = k32.GetFileAttributesW("\\\\?\\" + path)
        if a != 0xFFFFFFFF and a & mask:
            k32.SetFileAttributesW("\\\\?\\" + path, (a & ~mask) or 0x80)

    # ---------- 快捷键、剪贴板、输入法、任务栏 ----------
    def hotkey_taken(self, mod, vk):
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        if u32.RegisterHotKey(None, 0xB00F, mod | 0x4000, vk):  # MOD_NOREPEAT
            u32.UnregisterHotKey(None, 0xB00F)
            return False
        return True if ctypes.get_last_error() == 1409 else None  # 1409 = 已被别的程序占了；别的错误 = 不知道

    def clipboard_owner(self):
        u32 = ctypes.windll.user32
        u32.GetOpenClipboardWindow.restype = w.HWND
        hwnd = u32.GetOpenClipboardWindow()
        if not hwnd:
            return None
        pid = w.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        p = next((x for x in self.processes() if x["pid"] == pid.value), None)
        return p or {"pid": pid.value, "name": "", "exe": ""}

    def ctfmon_start(self):
        exe = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "System32", "ctfmon.exe")
        subprocess.Popen([exe], creationflags=CREATE_NO_WINDOW)

    def restart_shell(self):
        for n in SHELL_HOSTS:
            subprocess.run(["taskkill", "/f", "/im", n], capture_output=True, creationflags=CREATE_NO_WINDOW)
        self.stop_explorer()
        time.sleep(1.0)
        self.start_explorer()

    def appx_installed(self, name):
        try:
            r = _ps("$x = Get-AppxPackage -Name $n; @{n = @($x).Count}", n=name)
            return bool(r and r.get("n"))
        except Exception:  # noqa: BLE001
            return None

    # ---------- 时间 ----------
    def time_offset(self, servers):
        """问一下网上的标准时间：返回 (服务器, 电脑比它快多少秒)；都问不到返回 (None, None)。"""
        for s in servers:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
                    so.settimeout(2.5)
                    t0 = time.time()
                    so.sendto(b"\x1b" + 47 * b"\0", (s, 123))
                    data, _ = so.recvfrom(64)
                    t3 = time.time()
                secs, frac = struct.unpack("!II", data[40:48])
                server = secs - 2208988800 + frac / 2 ** 32
                return s, round((t0 + t3) / 2 - server, 1)
            except OSError:
                continue
        return None, None

    def time_resync(self, peers):
        _run(["sc", "config", "w32time", "start=", "demand"])
        _run(["net", "start", "w32time"])
        rc, out = _run(["w32tm", "/config", f"/manualpeerlist:{peers}", "/syncfromflags:manual", "/update"])
        if rc != 0:
            if "拒绝" in out or "denied" in out.lower():
                raise PermissionError(tr("backend.win_fix.5"))
            raise RuntimeError(out.strip() or tr("backend.win_fix.6"))
        rc, out = _run(["w32tm", "/resync", "/force"], timeout=60)
        if rc != 0:
            rc, out = _run(["w32tm", "/resync", "/rediscover"], timeout=60)
        return rc == 0

    # ---------- 睡眠唤醒 ----------
    def wake_info(self):
        _, last = _run(["powercfg", "/lastwake"])
        _, armed = _run(["powercfg", "/devicequery", "wake_armed"])
        _, timers = _run(["powercfg", "/waketimers"])
        names = [x.strip() for x in armed.splitlines() if x.strip() and x.strip().upper() not in ("NONE", "无")]
        return {"last": last.strip(), "armed": names, "timers": timers.strip()}

    def wake_set(self, name, on):
        rc, out = _run(["powercfg", "/deviceenablewake" if on else "/devicedisablewake", name])
        if rc != 0:
            raise PermissionError(out.strip() or tr("backend.win_fix.5"))

    def wake_timers_set(self, on):
        for k in ("/setacvalueindex", "/setdcvalueindex"):
            _run(["powercfg", k, "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE", "1" if on else "0"])
        _run(["powercfg", "/setactive", "SCHEME_CURRENT"])

    def wake_timers_get(self):
        rc, out = _run(["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE"])
        v = re.findall(r"0x([0-9a-fA-F]{8})\s*$", out, re.M)
        return int(v[-2], 16) if len(v) >= 2 else None  # 倒数第二个是插电时的值

    # ---------- 局域网 ----------
    def net_profiles(self):
        r = _ps("@(Get-NetConnectionProfile | % { @{name=[string]$_.Name; alias=[string]$_.InterfaceAlias; "
                "cat=[string]$_.NetworkCategory} })")
        return _list(r)

    def set_net_category(self, alias, private):
        _ps("Set-NetConnectionProfile -InterfaceAlias $a -NetworkCategory $c; @{ok=1}", a=alias,
            c="Private" if private else "Public")

    def fw_group(self, group):
        r = _ps("$r = @(Get-NetFirewallRule -Group $g -ErrorAction SilentlyContinue); "
                "@{total=$r.Count; on=@($r | ? { $_.Enabled -eq 'True' -and ([string]$_.Profile -match 'Private|Any') }).Count}",
                g=group)
        return r or {"total": 0, "on": 0}

    def fw_group_set(self, group, on):
        _ps("Get-NetFirewallRule -Group $g | ? { [string]$_.Profile -match 'Private|Any' } | "
            "Set-NetFirewallRule -Enabled $(if ($v -eq '1') {'True'} else {'False'}); @{ok=1}", g=group,
            v="1" if on else "0")

    # ---------- 蓝牙 ----------
    def radios(self):
        try:
            r = _ps(_HOTSPOT_PRE.split("$p = [Windows")[0] + r"""
$null=[Windows.Devices.Radios.Radio,Windows.Devices.Radios,ContentType=WindowsRuntime]
$t=[System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]
$rs = AwaitOp ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) $t
@($rs | % { @{kind=[string]$_.Kind; state=[string]$_.State; name=$_.Name} })""")
            return _list(r)
        except Exception:  # noqa: BLE001
            return []

    def radio_on(self, kind):
        r = _ps(_HOTSPOT_PRE.split("$p = [Windows")[0] + r"""
$null=[Windows.Devices.Radios.Radio,Windows.Devices.Radios,ContentType=WindowsRuntime]
$null = AwaitOp ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$rs = AwaitOp ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$x = @($rs | ? { [string]$_.Kind -eq $k })[0]
if (-not $x) { return @{s='none'} }
$s = AwaitOp ($x.SetStateAsync([Windows.Devices.Radios.RadioState]::On)) ([Windows.Devices.Radios.RadioAccessStatus])
@{s=[string]$s}""", k=kind)
        if (r or {}).get("s") != "Allowed":
            raise RuntimeError(tr("backend.win_fix.7"))

    # ---------- U 盘 ----------
    def removable_drives(self):
        import shutil
        k32 = ctypes.windll.kernel32
        out = []
        mask = k32.GetLogicalDrives()
        for i in range(26):
            if not mask >> i & 1:
                continue
            d = f"{chr(65 + i)}:"
            t = k32.GetDriveTypeW(d + "\\")
            usb = t == 2 or (t == 3 and self._is_usb(d))
            if not usb:
                continue
            label = ctypes.create_unicode_buffer(261)
            fs = ctypes.create_unicode_buffer(261)
            ok = k32.GetVolumeInformationW(d + "\\", label, 261, None, None, None, fs, 261)
            try:
                u = shutil.disk_usage(d + "\\")
                size, free = u.total, u.free
            except OSError:
                size = free = 0
            out.append({"drive": d, "label": label.value if ok else "", "fs": fs.value if ok else "RAW",
                        "size": size, "free": free, "removable": t == 2})
        return out

    def _is_usb(self, d):
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = w.HANDLE
        h = k32.CreateFileW(f"\\\\.\\{d}", 0, 3, None, 3, 0, None)
        if h in (None, w.HANDLE(-1).value):
            return False
        try:
            q = struct.pack("<II4x", 0, 0)  # StorageDeviceProperty, PropertyStandardQuery
            buf = ctypes.create_string_buffer(1024)
            got = w.DWORD()
            if not k32.DeviceIoControl(w.HANDLE(h), 0x2D1400, q, len(q), buf, 1024, ctypes.byref(got), None):
                return False
            return struct.unpack_from("<I", buf.raw, 28)[0] == 7  # BusTypeUsb
        finally:
            k32.CloseHandle(w.HANDLE(h))

    def close_explorer_windows(self, drive):
        r = _ps(r"""$n=0; foreach ($x in @((New-Object -ComObject Shell.Application).Windows())) {
  try { $p = $x.Document.Folder.Self.Path } catch { $p = '' }
  if ($p -and $p.ToUpper().StartsWith($d.ToUpper())) { $x.Quit(); $n++ } }; @{n=$n}""", d=drive)
        return (r or {}).get("n", 0)

    def eject(self, drive):
        _ps(r"""$i = (New-Object -ComObject Shell.Application).Namespace(17).ParseName($d)
if ($i) { $i.InvokeVerb('Eject') }; @{ok=1}""", d=drive)
        for _ in range(16):
            time.sleep(0.5)
            if not os.path.exists(drive + "\\"):
                return True
        return False

    def chkdsk(self, drive):
        rc, _ = _run(["chkdsk", drive, "/f", "/x"], timeout=3600)
        return rc

    # ---------- BitLocker ----------
    def bitlocker(self):
        r = _ps(r"""@(Get-CimInstance -Namespace root/CIMV2/Security/MicrosoftVolumeEncryption -ClassName Win32_EncryptableVolume | % {
  $c = Invoke-CimMethod -InputObject $_ -MethodName GetConversionStatus
  $k = Invoke-CimMethod -InputObject $_ -MethodName GetKeyProtectors -Arguments @{KeyProtectorType=[uint32]3}
  @{drive=[string]$_.DriveLetter; prot=[int]$_.ProtectionStatus; conv=[int]$c.ConversionStatus; pct=[int]$c.EncryptionPercentage;
    rec=@($k.VolumeKeyProtectorID).Count} })""")
        return _list(r)

    def bitlocker_keys(self, drive):
        r = _ps(r"""$v = Get-CimInstance -Namespace root/CIMV2/Security/MicrosoftVolumeEncryption -ClassName Win32_EncryptableVolume | ? { $_.DriveLetter -eq $d }
$k = Invoke-CimMethod -InputObject $v -MethodName GetKeyProtectors -Arguments @{KeyProtectorType=[uint32]3}
@($k.VolumeKeyProtectorID | % { $p = Invoke-CimMethod -InputObject $v -MethodName GetKeyProtectorNumericalPassword -Arguments @{VolumeKeyProtectorID=$_}
  @{id=$_; key=$p.NumericalPassword} })""", d=drive)
        return _list(r)


class WinInfoMixin:
    """电脑配置、电池、驱动、电源计划、谁在拖慢电脑、定时关机、窗口列表。"""

    # ---------- 电源计划 ----------
    def power_schemes(self):
        rc, out = _run(["powercfg", "/list"])
        res = []
        for m in re.finditer(r"([0-9a-fA-F]{8}-[0-9a-fA-F-]{27})\s+\((.+?)\)\s*(\*)?\s*$", out, re.M):
            res.append({"guid": m.group(1).lower(), "name": m.group(2).strip(), "active": bool(m.group(3))})
        return res

    def power_scheme_set(self, guid):
        rc, out = _run(["powercfg", "/setactive", guid])
        if rc != 0:
            raise RuntimeError(out.strip() or tr("backend.win_fix.8"))

    def power_scheme_add(self, base_guid):
        rc, out = _run(["powercfg", "-duplicatescheme", base_guid])
        m = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F-]{27})", out)
        if rc != 0 or not m:
            raise RuntimeError(out.strip() or tr("backend.win_fix.9"))
        return m.group(1).lower()

    # ---------- 配置 ----------
    def pc_info(self):
        return _ps(r"""
$cs = Get-CimInstance Win32_ComputerSystem; $os = Get-CimInstance Win32_OperatingSystem
$bb = Get-CimInstance Win32_BaseBoard | Select -First 1; $bios = Get-CimInstance Win32_BIOS | Select -First 1
$cpu = @(Get-CimInstance Win32_Processor | % { @{name=$_.Name.Trim(); cores=$_.NumberOfCores; threads=$_.NumberOfLogicalProcessors; mhz=$_.MaxClockSpeed} })
$ram = @(Get-CimInstance Win32_PhysicalMemory | % { @{size=[int64]$_.Capacity; speed=$_.ConfiguredClockSpeed; maker=[string]$_.Manufacturer} })
$gpu = @(Get-CimInstance Win32_VideoController | % { @{name=$_.Name; ram=[int64]$_.AdapterRAM; driver=$_.DriverVersion} })
$disk = @(Get-PhysicalDisk -ErrorAction SilentlyContinue | % { @{name=$_.FriendlyName; type=[string]$_.MediaType; bus=[string]$_.BusType; size=[int64]$_.Size; health=[string]$_.HealthStatus} })
$mon = @(Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorID -ErrorAction SilentlyContinue | % { @{name=(($_.UserFriendlyName | ? {$_ -ne 0} | % {[char]$_}) -join '')} })
@{maker=$cs.Manufacturer; model=$cs.Model; ram_total=[int64]$cs.TotalPhysicalMemory; os=$os.Caption; ver=$os.Version; build=$os.BuildNumber;
  arch=$os.OSArchitecture; installed=$os.InstallDate.ToString('yyyy-MM-dd'); board=("$($bb.Manufacturer) $($bb.Product)").Trim();
  bios=("$($bios.Manufacturer) $($bios.SMBIOSBIOSVersion)").Trim(); cpu=$cpu; ram=$ram; gpu=$gpu; disk=$disk; mon=$mon}""", timeout=90)

    def battery_report(self):
        import tempfile
        d = tempfile.mkdtemp(prefix="fuchen_bat_")
        p = os.path.join(d, "b.xml")
        try:
            _run(["powercfg", "/batteryreport", "/xml", "/output", p], timeout=60)
            if not os.path.exists(p):
                return None
            with open(p, encoding="utf-8", errors="ignore") as f:
                t = f.read()
            bats = []
            for b in re.findall(r"<Battery>(.*?)</Battery>", t, re.S):
                g = lambda k: (re.search(rf"<{k}>(.*?)</{k}>", b) or [None, ""])[1]  # noqa: E731
                bats.append({"name": g("Id"), "maker": g("Manufacturer"), "design": int(g("DesignCapacity") or 0),
                             "full": int(g("FullChargeCapacity") or 0), "cycles": int(g("CycleCount") or 0)})
            return bats
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def problem_devices(self):
        r = _ps("@(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | ? { $_.Status -ne 'OK' -and $_.Status -ne 'Unknown' } | "
                "% { @{name=[string]$_.FriendlyName; cls=[string]$_.Class; code=[int]$_.ConfigManagerErrorCode; id=$_.InstanceId; status=[string]$_.Status} })")
        return _list(r)

    # ---------- 谁在拖慢电脑 ----------
    def proc_usage(self, secs=1.0):
        k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        k32.OpenProcess.restype = w.HANDLE

        class PMC(ctypes.Structure):
            _fields_ = [("cb", w.DWORD), ("PageFaultCount", w.DWORD)] + [(n, ctypes.c_size_t) for n in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                "PrivateUsage")]

        def times():
            out = {}
            for p in self.processes():
                h = k32.OpenProcess(0x1000, False, p["pid"])
                if not h:
                    continue
                c, e, kt, ut = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
                m = PMC()
                m.cb = ctypes.sizeof(m)
                if k32.GetProcessTimes(w.HANDLE(h), ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                    t = ((kt.dwHighDateTime << 32 | kt.dwLowDateTime) + (ut.dwHighDateTime << 32 | ut.dwLowDateTime))
                    psapi.GetProcessMemoryInfo(w.HANDLE(h), ctypes.byref(m), m.cb)
                    out[p["pid"]] = (t, m.WorkingSetSize, p)
                k32.CloseHandle(w.HANDLE(h))
            return out
        a = times()
        t0 = time.time()
        time.sleep(secs)
        b = times()
        dt = (time.time() - t0) * 1e7 * (os.cpu_count() or 1)
        res = []
        for pid, (t, mem, p) in b.items():
            if pid in a:
                res.append({"pid": pid, "name": p["name"], "exe": p["exe"], "cpu": round(max(0, t - a[pid][0]) / dt * 100, 1),
                            "mem": mem})
        return res

    def top_windows(self):
        u32 = ctypes.windll.user32
        out = []
        buf = ctypes.create_unicode_buffer(512)
        procs = {p["pid"]: p for p in self.processes()}

        @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def cb(h, _):
            if u32.IsWindowVisible(h) and not u32.GetWindow(h, 4):  # 没有 owner 的顶层窗口
                u32.GetWindowTextW(h, buf, 512)
                pid = w.DWORD()
                u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                p = procs.get(pid.value)
                if buf.value and p:
                    out.append({"pid": pid.value, "title": buf.value, "name": p["name"], "exe": p["exe"],
                                "hung": bool(u32.IsHungAppWindow(h))})
            return True
        u32.EnumWindows(cb, 0)
        return out

    # ---------- 定时关机 ----------
    def shutdown_in(self, secs):
        rc, out = _run(["shutdown", "/s", "/t", str(int(secs))])
        if rc != 0:
            raise RuntimeError(out.strip() or tr("backend.win_fix.10"))

    def shutdown_cancel(self):
        _run(["shutdown", "/a"])
