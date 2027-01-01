"""Windows 上的“设备和设置”：电源、屏保、声音、摄像头/声卡等设备、打印机、显示器。

都只用系统自带的东西：powercfg、PowerShell（Get-PnpDevice / CIM）、Windows 音频接口（Core Audio，
用 PowerShell 现编译一小段 C#）、user32 / shcore。不装任何驱动或服务。
PowerShell 的输出一律转成 Base64 的 UTF-8 JSON，避开控制台代码页把中文名弄乱；
传给 PowerShell 的名字也用 Base64，免得名字里有引号出问题。
"""
from __future__ import annotations

from ..i18n import tr

import base64
import ctypes
import json
import os
import re
import subprocess

CREATE_NO_WINDOW = 0x08000000

POWER = {  # 我们的名字 -> (powercfg 子组, 设置)
    "video": ("SUB_VIDEO", "VIDEOIDLE"),        # 关闭显示器
    "standby": ("SUB_SLEEP", "STANDBYIDLE"),    # 睡眠
    "hibernate": ("SUB_SLEEP", "HIBERNATEIDLE"),  # 休眠
    "disk": ("SUB_DISK", "DISKIDLE"),           # 关闭硬盘
}

# 允许打开的系统设置页（只开这些，不接受任意命令）
SETTINGS = {
    "taskmgr": ["explorer", "C:\\Windows\\System32\\taskmgr.exe"],
    "power": ["explorer", "ms-settings:powersleep"],
    "power_old": ["control", "powercfg.cpl"],
    "screensaver": ["control", "desk.cpl,,@screensaver"],
    "sound": ["control", "mmsys.cpl"],
    "sound_new": ["explorer", "ms-settings:sound"],
    "mic_privacy": ["explorer", "ms-settings:privacy-microphone"],
    "cam_privacy": ["explorer", "ms-settings:privacy-webcam"],
    "camera_app": ["explorer", "microsoft.windows.camera:"],
    "printers": ["explorer", "ms-settings:printers"],
    "devmgmt": ["mmc", "devmgmt.msc"],
    "display": ["explorer", "ms-settings:display"],
    "project": ["explorer", "ms-settings:project"],
    "language": ["explorer", "ms-settings:regionlanguage"],
    "bluetooth": ["explorer", "ms-settings:bluetooth"],
    "clipboard": ["explorer", "ms-settings:clipboard"],
    "datetime": ["explorer", "ms-settings:dateandtime"],
    "advsharing": ["control", "/name", "Microsoft.NetworkAndSharingCenter", "/page", "Advanced"],
    "nightlight": ["explorer", "ms-settings:nightlight"],
    "defaultapps": ["explorer", "ms-settings:defaultapps"],
    "optupdates": ["explorer", "ms-settings:windowsupdate-optionalupdates"],
    "defender_history": ["explorer", "windowsdefender://threat/"],      # 病毒和威胁防护（里面有“保护历史记录”和“管理设置 → 排除项”）
    "snip_store": ["explorer", "ms-windows-store://pdp/?productid=9MZ95KL8MR0L"],
}

_AUDIO_CS = r"""
using System; using System.Text; using System.Runtime.InteropServices;
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class FcEnumCo {}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IFcEnum { int EnumAudioEndpoints(int flow, int mask, out IFcColl c); int GetDefaultAudioEndpoint(int flow, int role, out IFcDev d);
  int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IFcDev d); }
[Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IFcColl { int GetCount(out int n); int Item(int i, out IFcDev d); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IFcDev { int Activate(ref Guid iid, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o);
  int OpenPropertyStore(int access, out IFcProps s); int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id); int GetState(out int st); }
[Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IFcProps { int GetCount(out int c); int GetAt(int i, out FcKey k); int GetValue(ref FcKey k, out FcVar v); }
[StructLayout(LayoutKind.Sequential)] struct FcKey { public Guid fmtid; public int pid; }
[StructLayout(LayoutKind.Explicit, Size = 24)] struct FcVar { [FieldOffset(0)] public short vt; [FieldOffset(8)] public IntPtr p; }
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IFcVol { int RegisterControlChangeNotify(IntPtr p); int UnregisterControlChangeNotify(IntPtr p); int GetChannelCount(out int c);
  int SetMasterVolumeLevel(float db, ref Guid g); int SetMasterVolumeLevelScalar(float v, ref Guid g);
  int GetMasterVolumeLevel(out float db); int GetMasterVolumeLevelScalar(out float v);
  int SetChannelVolumeLevel(int ch, float db, ref Guid g); int SetChannelVolumeLevelScalar(int ch, float v, ref Guid g);
  int GetChannelVolumeLevel(int ch, out float db); int GetChannelVolumeLevelScalar(int ch, out float v);
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g); int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m); }
public static class FcAudio {
  static Guid VolIid = new Guid("5CDF2C82-841E-4546-9722-0CF74078229A");
  static string Esc(string s) { if (s == null) return ""; var b = new StringBuilder();
    foreach (char c in s) { if (c == '"' || c == '\\') { b.Append('\\'); b.Append(c); } else if (c < 32) b.Append(' '); else b.Append(c); } return b.ToString(); }
  static string Name(IFcDev d) { try { IFcProps ps; d.OpenPropertyStore(0, out ps); var k = new FcKey();
      k.fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"); k.pid = 14; FcVar v; ps.GetValue(ref k, out v);
      if (v.vt == 31) return Marshal.PtrToStringUni(v.p); } catch {} return ""; }
  static IFcVol Vol(IFcDev d) { object o; d.Activate(ref VolIid, 23, IntPtr.Zero, out o); return (IFcVol)o; }
  public static string List() {
    var en = (IFcEnum)new FcEnumCo(); var sb = new StringBuilder("["); bool first = true;
    for (int flow = 0; flow < 2; flow++) {
      string defId = ""; try { IFcDev dd; if (en.GetDefaultAudioEndpoint(flow, 0, out dd) == 0) dd.GetId(out defId); } catch {}
      IFcColl col; en.EnumAudioEndpoints(flow, 1 | 2 | 8, out col); int n; col.GetCount(out n);
      for (int i = 0; i < n; i++) { IFcDev d; col.Item(i, out d); string id; d.GetId(out id); int st; d.GetState(out st);
        bool mute = false; float lv = -1;
        if (st == 1) { try { var vol = Vol(d); vol.GetMute(out mute); vol.GetMasterVolumeLevelScalar(out lv); } catch {} }
        if (!first) sb.Append(","); first = false;
        sb.Append("{\"id\":\"" + Esc(id) + "\",\"name\":\"" + Esc(Name(d)) + "\",\"flow\":\"" + (flow == 0 ? "render" : "capture") +
          "\",\"state\":" + st + ",\"default\":" + (id == defId ? "true" : "false") + ",\"muted\":" + (mute ? "true" : "false") +
          ",\"volume\":" + lv.ToString(System.Globalization.CultureInfo.InvariantCulture) + "}"); } }
    return sb.Append("]").ToString(); }
  public static void Set(string id, int mute, float volume) {
    var en = (IFcEnum)new FcEnumCo(); IFcDev d; en.GetDevice(id, out d); var vol = Vol(d); var g = Guid.Empty;
    if (mute >= 0) vol.SetMute(mute == 1, ref g); if (volume >= 0) vol.SetMasterVolumeLevelScalar(volume, ref g); }
}
"""


def _b64(s: str) -> str:
    return base64.b64encode(str(s).encode("utf-8")).decode()


def _ps(script: str, timeout: int = 60, **args) -> object:
    """运行一段 PowerShell，返回它输出的 JSON。args 里的值在脚本里是 $名字（经 Base64 传进去，不怕引号）。"""
    pre = "".join(f"${k}=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{_b64(v)}'));"
                  for k, v in args.items())
    full = (pre + "$ErrorActionPreference='Stop';$r=& {" + script + "};"
            "$j=ConvertTo-Json -InputObject $r -Compress -Depth 4;if($null -eq $j){$j='null'};"
            "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$j))")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full],
                       capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout)
    if r.returncode != 0:
        try:
            err = r.stderr.decode("utf-8")
        except UnicodeDecodeError:
            err = r.stderr.decode("mbcs", errors="ignore")
        if "Access" in err and "denied" in err or "拒绝访问" in err or "0x80041003" in err or "PermissionDenied" in err:
            raise PermissionError(tr("backend.win_devices.1"))
        raise RuntimeError(err.strip().splitlines()[0] if err.strip() else tr("backend.win_devices.2"))
    out = r.stdout.decode("ascii", errors="ignore").strip()
    return json.loads(base64.b64decode(out).decode("utf-8") or "null") if out else None


def _list(x):
    return [] if x is None else x if isinstance(x, list) else [x]


from ctypes import wintypes as _w

_HOTSPOT_PRE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$null=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
$null=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringAccessPointConfiguration,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
function AwaitOp($op, $t) {
  $m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  $task = $m.MakeGenericMethod($t).Invoke($null, @($op)); $null = $task.Wait(30000); $task.Result }
function AwaitAct($op) {
  $m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
  $task = $m.Invoke($null, @($op)); $null = $task.Wait(30000) }
$p = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
if (-not $p) { return @{err='nonet'} }
$tm = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
"""


class _DM(ctypes.Structure):
    """DEVMODEW（显示器那一版）。"""
    _fields_ = [("dmDeviceName", _w.WCHAR * 32), ("dmSpecVersion", _w.WORD), ("dmDriverVersion", _w.WORD),
                ("dmSize", _w.WORD), ("dmDriverExtra", _w.WORD), ("dmFields", _w.DWORD),
                ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", _w.DWORD), ("dmDisplayFixedOutput", _w.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", _w.WCHAR * 32),
                ("dmLogPixels", _w.WORD), ("dmBitsPerPel", _w.DWORD), ("dmPelsWidth", _w.DWORD),
                ("dmPelsHeight", _w.DWORD), ("dmDisplayFlags", _w.DWORD), ("dmDisplayFrequency", _w.DWORD),
                ("rest", _w.DWORD * 8)]


class WinDevicesMixin:
    """WindowsBackend 用：电源、屏保、声音、设备、打印机、显示器。"""

    # ---------- 服务状态 ----------
    def service_state(self, name):
        from .windows import _run
        try:
            out = _run(["sc", "query", name])
        except Exception:  # noqa: BLE001  1060 = 服务不存在
            return "missing"
        m = re.search(r"\b(\d)\s+(STOPPED|START_PENDING|STOP_PENDING|RUNNING|CONTINUE_PENDING|PAUSE_PENDING|PAUSED)\b", out)
        return "running" if m and m.group(2) == "RUNNING" else "stopped"

    # ---------- 电源 ----------
    def power_get(self):
        from .windows import _run
        out = {}
        for k, (sub, st) in POWER.items():
            try:
                vals = re.findall(r"0x([0-9a-fA-F]{8})", _run(["powercfg", "/q", "SCHEME_CURRENT", sub, st]))
                # 0xFFFFFFFF / 0x7FFFFFFF 这类特别大的值，系统里也表示“从不”
                fix = lambda x: 0 if x >= 0x7FFFFFFF else x  # noqa: E731
                out[k] = (fix(int(vals[-2], 16)), fix(int(vals[-1], 16))) if len(vals) >= 2 else None
            except Exception:  # noqa: BLE001  有的电脑没有这一项（比如关了休眠）
                out[k] = None
        return out

    def power_set(self, item, ac, dc):
        from .windows import _run
        sub, st = POWER[item]
        if ac is not None:
            _run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", sub, st, str(int(ac))])
        if dc is not None:
            _run(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", sub, st, str(int(dc))])
        _run(["powercfg", "/setactive", "SCHEME_CURRENT"])

    def has_battery(self):
        class SPS(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                        ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
        s = SPS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
            return False
        return s.BatteryFlag not in (128, 255)

    def apply_screensaver(self, active, timeout, secure):
        """屏保设置写进注册表后，再告诉系统立即生效（不用注销）。"""
        spi = ctypes.windll.user32.SystemParametersInfoW
        spi(0x0011, 1 if active else 0, None, 3)        # SPI_SETSCREENSAVEACTIVE
        spi(0x000F, int(timeout), None, 3)               # SPI_SETSCREENSAVETIMEOUT
        spi(0x0077, 1 if secure else 0, None, 3)        # SPI_SETSCREENSAVESECURE

    def preview_screensaver(self, scr):
        subprocess.Popen([scr, "/s"], creationflags=CREATE_NO_WINDOW)

    # ---------- 声音 ----------
    def audio_devices(self):
        data = json.loads(_ps("Add-Type -TypeDefinition $cs -Language CSharp; [string][FcAudio]::List()", cs=_AUDIO_CS) or "[]")
        return [{"id": d["id"], "name": d["name"] or tr("backend.win_devices.3"), "flow": d["flow"],
                 "state": {1: "active", 2: "disabled", 8: "unplugged"}.get(d["state"], "other"),
                 "default": bool(d["default"]), "muted": bool(d["muted"]),
                 "volume": None if d["volume"] < 0 else round(float(d["volume"]), 3)} for d in _list(data)]

    def audio_set(self, dev_id, mute=None, volume=None):
        _ps("Add-Type -TypeDefinition $cs -Language CSharp; [FcAudio]::Set($id, [int]$m, [single]$v); 1",
            cs=_AUDIO_CS, id=dev_id, m=-1 if mute is None else int(bool(mute)), v=-1 if volume is None else volume)

    # ---------- 设备（摄像头、声卡） ----------
    def pnp_devices(self, classes):
        data = _ps("@(Get-PnpDevice -Class ($cls -split ',') -ErrorAction SilentlyContinue | Where-Object Present | "
                   "ForEach-Object { [pscustomobject]@{name=$_.FriendlyName; cls=$_.Class; status=[string]$_.Status; "
                   "id=$_.InstanceId; code=[int]$_.ConfigManagerErrorCode} })", cls=",".join(classes))
        out = []
        for d in _list(data):
            code = int(d.get("code") or 0)
            st = "disabled" if code == 22 else "ok" if str(d.get("status")).upper() == "OK" else "error"
            out.append({"name": d.get("name") or "", "cls": d.get("cls") or "", "status": st, "id": d.get("id") or "",
                        "code": code})
        return out

    def pnp_enable(self, instance_id):
        _ps("Enable-PnpDevice -InstanceId $id -Confirm:$false; 1", id=instance_id)

    # ---------- 打印机 ----------
    def printers(self):
        data = _ps("$jobs=@(Get-CimInstance Win32_PrintJob -ErrorAction SilentlyContinue); "
                   "@(Get-CimInstance Win32_Printer | ForEach-Object { $n=$_.Name; [pscustomobject]@{name=$n; "
                   "default=[bool]$_.Default; offline=[bool]$_.WorkOffline; status=[int]$_.PrinterStatus; "
                   "error=[int]$_.DetectedErrorState; port=$_.PortName; "
                   "jobs=@($jobs | Where-Object { $_.Name -like ($n + ',*') }).Count} })")
        return [{"name": p.get("name") or "", "default": bool(p.get("default")), "offline": bool(p.get("offline")),
                 "status": int(p.get("status") or 0), "error": int(p.get("error") or 0), "port": p.get("port") or "",
                 "jobs": int(p.get("jobs") or 0)} for p in _list(data)]

    def printer_default(self, name):
        _ps("$p=Get-CimInstance Win32_Printer | Where-Object Name -eq $n; "
            "Invoke-CimMethod -InputObject $p -MethodName SetDefaultPrinter | Out-Null; 1", n=name)

    def printer_online(self, name):
        _ps("$p=Get-CimInstance Win32_Printer | Where-Object Name -eq $n; "
            "Set-CimInstance -InputObject $p -Property @{WorkOffline=$false}; 1", n=name)

    def printer_test(self, name):
        subprocess.Popen(["rundll32", "printui.dll,PrintUIEntry", "/k", "/n", name], creationflags=CREATE_NO_WINDOW)

    def spool_clear(self):
        """清空卡住的打印队列：停打印服务 → 删掉排队文件 → 再启动。"""
        self.stop_service("Spooler")
        folder = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "spool", "PRINTERS")
        n = 0
        try:
            for fn in os.listdir(folder):
                try:
                    os.remove(os.path.join(folder, fn))
                    n += 1
                except OSError:
                    pass
        finally:
            self.start_service("Spooler")
        return n

    # ---------- 显示器 ----------
    def displays(self):
        """按“显示器”列出（EnumDisplayMonitors），每个显示器的分辨率、刷新率、缩放和它支持的最大分辨率。"""
        from ctypes import wintypes as w

        class DD(ctypes.Structure):
            _fields_ = [("cb", w.DWORD), ("DeviceName", w.WCHAR * 32), ("DeviceString", w.WCHAR * 128),
                        ("StateFlags", w.DWORD), ("DeviceID", w.WCHAR * 128), ("DeviceKey", w.WCHAR * 128)]

        class MI(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD),
                        ("szDevice", w.WCHAR * 32)]
        u32 = ctypes.windll.user32
        mons = []
        proc = ctypes.WINFUNCTYPE(ctypes.c_int, w.HMONITOR, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)(
            lambda h, dc, rc, lp: mons.append(h) or 1)
        u32.EnumDisplayMonitors(None, None, proc, 0)
        out = []
        for i, h in enumerate(mons):
            mi = MI()
            mi.cbSize = ctypes.sizeof(MI)
            if not u32.GetMonitorInfoW(h, ctypes.byref(mi)):
                continue
            dev = mi.szDevice
            cur = _DM()
            cur.dmSize = ctypes.sizeof(_DM)
            if u32.EnumDisplaySettingsW(dev, -1, ctypes.byref(cur)):
                wdt, hgt, hz = cur.dmPelsWidth, cur.dmPelsHeight, cur.dmDisplayFrequency
            else:
                r = mi.rcMonitor
                wdt, hgt, hz = r.right - r.left, r.bottom - r.top, 0
            best, j = (0, 0), 0
            while j < 2000:
                m = _DM()
                m.dmSize = ctypes.sizeof(_DM)
                if not u32.EnumDisplaySettingsW(dev, j, ctypes.byref(m)):
                    break
                j += 1
                if m.dmPelsWidth * m.dmPelsHeight > best[0] * best[1]:
                    best = (m.dmPelsWidth, m.dmPelsHeight)
            dx, dy = w.UINT(96), w.UINT(96)
            try:
                ctypes.windll.shcore.GetDpiForMonitor(h, 0, ctypes.byref(dx), ctypes.byref(dy))
            except Exception:  # noqa: BLE001
                pass
            nm = DD()
            nm.cb = ctypes.sizeof(DD)
            name = nm.DeviceString if u32.EnumDisplayDevicesW(dev, 0, ctypes.byref(nm), 0) else ""
            if not dev.upper().startswith("\\\\.\\DISPLAY"):
                best = (0, 0)  # 远程/断开的会话里是虚拟屏幕，不给改分辨率
            out.append({"device": dev, "name": name or tr("backend.win_devices.4", i + 1), "primary": bool(mi.dwFlags & 1),
                        "w": wdt, "h": hgt, "hz": hz, "native_w": best[0], "native_h": best[1],
                        "scale": round(dx.value / 96 * 100)})
        out.sort(key=lambda d: not d["primary"])
        return out

    def display_set_res(self, device, width, height):
        """改分辨率（界面上 15 秒内不点“保留”就自动改回去，和 Windows 自己的做法一样）。"""
        dm = _DM()
        dm.dmSize = ctypes.sizeof(_DM)
        ctypes.windll.user32.EnumDisplaySettingsW(device, -1, ctypes.byref(dm))
        dm.dmPelsWidth, dm.dmPelsHeight = int(width), int(height)
        dm.dmFields = 0x80000 | 0x100000  # DM_PELSWIDTH | DM_PELSHEIGHT
        r = ctypes.windll.user32.ChangeDisplaySettingsExW(device, ctypes.byref(dm), None, 0x1, None)  # CDS_UPDATEREGISTRY
        if r != 0:
            raise OSError(tr("backend.win_devices.5", r))

    def display_switch(self, mode):
        """和按 Win+P 一样：internal=只用电脑屏幕 clone=复制 extend=扩展 external=只用第二屏幕。"""
        if mode not in ("internal", "clone", "extend", "external"):
            raise ValueError(mode)
        subprocess.Popen([os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "DisplaySwitch.exe"),
                          "/" + mode], creationflags=CREATE_NO_WINDOW)

    def cast_panel(self):
        """打开“投放”面板（和按 Win+K 一样），找电视、投影仪、无线显示器。"""
        kb = ctypes.windll.user32.keybd_event
        VK_LWIN, VK_K, UP = 0x5B, 0x4B, 0x2
        kb(VK_LWIN, 0, 0, 0)
        kb(VK_K, 0, 0, 0)
        kb(VK_K, 0, UP, 0)
        kb(VK_LWIN, 0, UP, 0)

    # ---------- 打开系统设置页 ----------
    # ---------- WiFi 和热点 ----------
    def wifi_profiles_xml(self):
        import glob
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="fuchen_wifi_")
        try:
            r = subprocess.run(["netsh", "wlan", "export", "profile", "key=clear", f"folder={d}"],
                               capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60)
            out = []
            for f in glob.glob(os.path.join(d, "*.xml")):
                with open(f, encoding="utf-8", errors="replace") as fh:
                    out.append(fh.read())
            if not out and r.returncode != 0:
                msg = r.stdout.decode("mbcs", errors="ignore")
                if "wlansvc" in msg.lower() or "无线" in msg or "wireless" in msg.lower():
                    return []
            return out
        finally:
            shutil.rmtree(d, ignore_errors=True)  # 里面是明文密码，用完马上删

    def wifi_current(self):
        r = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                           creationflags=CREATE_NO_WINDOW, timeout=30)
        text = r.stdout.decode("mbcs", errors="ignore")
        ssid = re.search(r"^\s*SSID\s*:\s*(.*?)\s*$", text, re.M)
        if not ssid or not ssid.group(1):
            return None
        sig = re.search(r":\s*(\d{1,3})%", text)
        # “配置文件 / Profile” 那一行在 SSID 之后的最后几行里，名字跟语言有关，取冒号后最后一个非百分比的值不可靠，
        # 所以按顺序：Profile 行是“承载网络”之前最后一个 “名字 : 值” 行
        prof = None
        lines = [ln for ln in text.splitlines() if ":" in ln]
        for ln in lines:
            k, v = ln.split(":", 1)
            if k.strip().lower() in ("profile", "配置文件"):
                prof = v.strip()
        return {"ssid": ssid.group(1), "profile": prof or ssid.group(1), "signal": int(sig.group(1)) if sig else None}

    def wifi_delete(self, name):
        r = subprocess.run(["netsh", "wlan", "delete", "profile", f"name={name}"], capture_output=True,
                           creationflags=CREATE_NO_WINDOW, timeout=30)
        if r.returncode != 0:
            raise RuntimeError(r.stdout.decode("mbcs", errors="ignore").strip() or tr("backend.win_devices.6"))

    def wifi_add(self, xml):
        import tempfile
        fd, p = tempfile.mkstemp(suffix=".xml", prefix="fuchen_wifi_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(xml)
            r = subprocess.run(["netsh", "wlan", "add", "profile", f"filename={p}", "user=all"], capture_output=True,
                               creationflags=CREATE_NO_WINDOW, timeout=30)
            if r.returncode != 0:
                raise RuntimeError(r.stdout.decode("mbcs", errors="ignore").strip() or tr("backend.win_devices.7"))
        finally:
            os.remove(p)

    def hotspot_get(self):
        try:
            r = _ps(_HOTSPOT_PRE + r"""
$c = $tm.GetCurrentAccessPointConfiguration()
@{on=([string]$tm.TetheringOperationalState -eq 'On'); state=[string]$tm.TetheringOperationalState; clients=$tm.ClientCount;
  max=$tm.MaxClientCount; ssid=$c.Ssid; password=$c.Passphrase; band=[string]$c.Band; via=$p.ProfileName}""")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": tr("backend.win_devices.8", e)}
        if r.get("err") == "nonet":
            return {"ok": False, "why": tr("backend.win_devices.9")}
        if r.get("state") == "Unknown":
            return {"ok": False, "why": tr("backend.win_devices.10")}
        r["ok"] = True
        return r

    def hotspot_set(self, on):
        r = _ps(_HOTSPOT_PRE + r"""
$t=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult]
if ($want -eq '1') { $x = AwaitOp ($tm.StartTetheringAsync()) $t } else { $x = AwaitOp ($tm.StopTetheringAsync()) $t }
@{status=[string]$x.Status; msg=$x.AdditionalErrorMessage}""", want="1" if on else "0")
        if r.get("err") == "nonet":
            raise RuntimeError(tr("backend.win_devices.11"))
        if r.get("status") != "Success":
            raise RuntimeError(r.get("msg") or r.get("status") or tr("backend.win_devices.12"))

    def hotspot_config(self, ssid, password):
        _ps(_HOTSPOT_PRE + r"""
$c = $tm.GetCurrentAccessPointConfiguration(); $c.Ssid = $ssid; $c.Passphrase = $pw
AwaitAct ($tm.ConfigureAccessPointAsync($c)); @{ok=$true}""", ssid=ssid, pw=password)

    def open_settings(self, name):
        cmd = SETTINGS.get(name)
        if not cmd:
            raise ValueError(tr("backend.win_devices.13", name))
        subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW)
