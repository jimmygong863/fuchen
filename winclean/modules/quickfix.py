"""各类小毛病修复：按问题分页，每一项先“查”（只读，告诉你哪里不对），再“修”（你勾了什么就改什么）。

改注册表之前先把原来的值存进 数据/备份/修复前的设置.json，每项都能“改回”。
只用 Windows 自带的办法（注册表、powercfg、w32tm、netsh/PowerShell 自带命令），不装驱动，不常驻。
"""
from __future__ import annotations

from ..i18n import tr

import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

from ..backend.base import Backend, REG_DWORD, REG_EXPAND_SZ, REG_SZ
from ..common import human_size
from .cmove import KNOWN, SF, USF, _walk

ACC = "HKCU\\Control Panel\\Accessibility"
STICKY = ACC + "\\StickyKeys"
FILTER = ACC + "\\Keyboard Response"
KBD = "HKCU\\Control Panel\\Keyboard"
NOWIN_U = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\Explorer"
NOWIN_M = "HKLM\\Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\Explorer"
SCANCODE = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Keyboard Layout"
PRELOAD = "HKCU\\Keyboard Layout\\Preload"
CLIP_U = "HKCU\\Software\\Microsoft\\Clipboard"
CLIP_POL = "HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\System"
SNIP_POL = "HKLM\\SOFTWARE\\Policies\\Microsoft\\TabletPC"
W32 = "HKLM\\SYSTEM\\CurrentControlSet\\Services\\W32Time"
TZ = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\TimeZoneInformation"
CTRL = "HKLM\\SYSTEM\\CurrentControlSet\\Control"
MEMMGMT = CTRL + "\\Session Manager\\Memory Management"
DESKTOP = "HKCU\\Control Panel\\Desktop"
MAINT = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Schedule\\Maintenance"
SVC = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
LMW = SVC + "\\LanmanWorkstation\\Parameters"
LMW_POL = "HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\LanmanWorkstation"
PRN_RPC = "HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows NT\\Printers\\RPC"
PRN_SRV = CTRL + "\\Print"
FW_SHARE = "@FirewallAPI.dll,-28502"   # 文件和打印机共享（这种写法和系统语言无关）
FW_DISC = "@FirewallAPI.dll,-32752"    # 网络发现
NTP_PEERS = "ntp.aliyun.com,0x9 ntp.tencent.com,0x9 time.windows.com,0x9"
NTP_ASK = ["ntp.aliyun.com", "ntp.tencent.com", "time.windows.com"]

PAGES = {
    "kbfix": ["kbd", "hotkeys", "ime", "clip"],
    "pcfix": ["taskbar", "filelock", "time", "wake", "shutdown"],
    "lanfix": ["lan", "printshare"],
    "btfix": ["bt"],
    "usbfix": ["eject", "usbrepair"],
    "datasafe": ["onedrive", "bitlocker"],
    "sysset": ["winupd", "perf", "eyecare", "fontblur", "openwith", "edgelinks"],
    "pcinfo": ["pcinfo", "battery", "drivers"],
    "slowpc": ["slowdown"],
    "imclean": ["imclean"],
    "desktop": ["desktop"],
    "speedtest": ["speedtest"],
    "shuttimer": ["shuttimer"],
    "popup": ["popup"],
}
FIXES = {
    "kbd": (tr("modules.quickfix.1"), tr("modules.quickfix.2")),
    "hotkeys": (tr("modules.quickfix.3"), tr("modules.quickfix.4")),
    "ime": (tr("modules.quickfix.5"), tr("modules.quickfix.6")),
    "clip": (tr("modules.quickfix.7"), tr("modules.quickfix.8")),
    "taskbar": (tr("modules.quickfix.9"), tr("modules.quickfix.10")),
    "filelock": (tr("modules.quickfix.11"), tr("modules.quickfix.12")),
    "time": (tr("modules.quickfix.13"), tr("modules.quickfix.14")),
    "wake": (tr("modules.quickfix.15"), tr("modules.quickfix.16")),
    "shutdown": (tr("modules.quickfix.17"), tr("modules.quickfix.18")),
    "lan": (tr("modules.quickfix.19"), tr("modules.quickfix.20")),
    "printshare": (tr("modules.quickfix.21"), tr("modules.quickfix.22")),
    "bt": (tr("modules.quickfix.23"), tr("modules.quickfix.24")),
    "eject": (tr("modules.quickfix.25"), tr("modules.quickfix.26")),
    "usbrepair": (tr("modules.quickfix.27"), tr("modules.quickfix.28")),
    "onedrive": (tr("modules.quickfix.29"), tr("modules.quickfix.30")),
    "bitlocker": (tr("modules.quickfix.31"), tr("modules.quickfix.32")),
    "winupd": (tr("modules.quickfix.33"), tr("modules.quickfix.34")),
    "perf": (tr("modules.quickfix.35"), tr("modules.quickfix.36")),
    "eyecare": (tr("modules.quickfix.37"), tr("modules.quickfix.38")),
    "fontblur": (tr("modules.quickfix.39"), tr("modules.quickfix.40")),
    "openwith": (tr("modules.quickfix.41"), tr("modules.quickfix.42")),
    "edgelinks": (tr("modules.quickfix.43"), tr("modules.quickfix.44")),
    "pcinfo": (tr("modules.quickfix.45"), tr("modules.quickfix.46")),
    "battery": (tr("modules.quickfix.47"), tr("modules.quickfix.48")),
    "drivers": (tr("modules.quickfix.49"), tr("modules.quickfix.50")),
    "slowdown": (tr("modules.quickfix.51"), tr("modules.quickfix.52")),
    "imclean": (tr("modules.quickfix.53"), tr("modules.quickfix.54")),
    "desktop": (tr("modules.quickfix.55"), tr("modules.quickfix.56")),
    "speedtest": (tr("modules.quickfix.57"), tr("modules.quickfix.58")),
    "shuttimer": (tr("modules.quickfix.59"), tr("modules.quickfix.60")),
    "popup": (tr("modules.quickfix.61"), tr("modules.quickfix.62")),
}
ADMIN = {"shutdown", "time", "lan", "printshare", "bitlocker", "wake", "winupd", "popup"}
UX = "HKLM\\SOFTWARE\\Microsoft\\WindowsUpdate\\UX\\Settings"
WU_POL = "HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate"
AU_POL = WU_POL + "\\AU"
PAUSE_VALS = ["PauseUpdatesStartTime", "PauseUpdatesExpiryTime", "PauseFeatureUpdatesStartTime", "PauseFeatureUpdatesEndTime",
              "PauseQualityUpdatesStartTime", "PauseQualityUpdatesEndTime"]
PERS = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"
NIGHT = ("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\CloudStore\\Store\\DefaultAccount\\Current\\"
         "default$windows.data.bluelightreduction.bluelightreductionstate\\windows.data.bluelightreduction.bluelightreductionstate")
FEXT = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts"
URLA = "HKCU\\Software\\Microsoft\\Windows\\Shell\\Associations\\UrlAssociations"
IFEO = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options"
BLOCK_MARK = "拂尘已禁止运行.exe"
SCHEME = {"381b4222-f694-41f0-9685-ff5bb260df2e": tr("modules.quickfix.64"), "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": tr("modules.quickfix.65"),
          "a1841308-3541-4fab-bc81-f71556f20b4a": tr("modules.quickfix.66"), "e9a42b02-d5df-448d-aa00-03f14749eb61": tr("modules.quickfix.67")}
HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
OPEN_TYPES = [(".pdf", tr("modules.quickfix.68")), (".jpg", tr("modules.quickfix.69")), (".png", tr("modules.quickfix.70")), (".mp4", tr("modules.quickfix.71")), (".mp3", tr("modules.quickfix.72")),
              (".txt", tr("modules.quickfix.73")), (".docx", tr("modules.quickfix.74")), (".xlsx", tr("modules.quickfix.75")), (".zip", tr("modules.quickfix.76")), (".html", tr("modules.quickfix.77"))]
DEV_CODES = {28: tr("modules.quickfix.78"), 22: tr("modules.quickfix.79"), 10: tr("modules.quickfix.80"), 43: tr("modules.quickfix.81"), 31: tr("modules.quickfix.82"),
             1: tr("modules.quickfix.83"), 3: tr("modules.quickfix.84"), 39: tr("modules.quickfix.85"), 45: tr("modules.quickfix.86"), 52: tr("modules.quickfix.87"), 24: tr("modules.quickfix.88")}
SYS_PROCS = {"system", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
             "fontdrvhost.exe", "dwm.exe", "memory compression", "registry", "msmpeng.exe", "audiodg.exe", "sihost.exe",
             "ctfmon.exe", "conhost.exe", "explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe",
             "shellexperiencehost.exe", "textinputhost.exe", "applicationframehost.exe", "systemsettings.exe",
             "runtimebroker.exe", "taskmgr.exe", "lockapp.exe", "searchapp.exe", "widgets.exe", "secure system", "idle"}
NO_BLOCK = SYS_PROCS | {"setup.exe", "update.exe", "install.exe", "uninstall.exe", "rundll32.exe", "dllhost.exe", "msiexec.exe",
                        "cmd.exe", "powershell.exe", "chrome.exe", "msedge.exe", "firefox.exe", "wechat.exe", "weixin.exe",
                        "qq.exe", "拂尘.exe", "python.exe", "pythonw.exe", "notepad.exe", "winword.exe", "excel.exe",
                        "powerpnt.exe", "wps.exe", "et.exe", "wpp.exe"}
DESK_TYPES = [(tr("modules.quickfix.90"), {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".wps", ".et", ".dps", ".md", ".csv", ".rtf", ".odt"}),
              (tr("modules.quickfix.91"), {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff"}),
              (tr("modules.quickfix.92"), {".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".m4v"}),
              (tr("modules.quickfix.93"), {".mp3", ".wav", ".flac", ".m4a", ".aac", ".wma"}),
              (tr("modules.quickfix.94"), {".zip", ".rar", ".7z", ".gz", ".tar"}),
              (tr("modules.quickfix.95"), {".exe", ".msi"})]
DESK_KEEP = {".lnk", ".url", ".ini", ".website"}
IM_RUN = {"wechat.exe", "weixin.exe", "qq.exe", "wxwork.exe"}
HOTKEYS = [(1, "A", "Alt+A", tr("modules.quickfix.96")), (3, "A", "Ctrl+Alt+A", tr("modules.quickfix.97")), (3, "Z", "Ctrl+Alt+Z", tr("modules.quickfix.98")),
           (3, "W", "Ctrl+Alt+W", tr("modules.quickfix.99")), (3, "O", "Ctrl+Alt+O", tr("modules.quickfix.100")), (3, "S", "Ctrl+Alt+S", ""),
           (3, "D", "Ctrl+Alt+D", ""), (3, "X", "Ctrl+Alt+X", ""), (3, "Q", "Ctrl+Alt+Q", ""), (3, "M", "Ctrl+Alt+M", ""),
           (3, "P", "Ctrl+Alt+P", ""), (3, "C", "Ctrl+Alt+C", ""), (6, "A", "Ctrl+Shift+A", ""),
           (6, "X", "Ctrl+Shift+X", ""), (6, "S", "Ctrl+Shift+S", ""), (6, "F", "Ctrl+Shift+F", tr("modules.quickfix.101")),
           (6, "Z", "Ctrl+Shift+Z", ""), (3, "F", "Ctrl+Alt+F", "")]
NET_WORDS = re.compile(r"ethernet|gbe|network|wi-?fi|wireless|wlan|lan|网|以太|无线", re.I)
CLOUD_ONLY = 0x400000 | 0x40000 | 0x1000  # 只在云上的文件（打开时才下载）


def _exe(p):
    """程序路径 → 小写文件名（Windows 路径用反斜杠，在哪台机器上跑都能拆）。"""
    return p.replace("/", "\\").rsplit("\\", 1)[-1].lower()


def _ok(t):
    return {"t": t, "s": "ok"}


def _bad(t):
    return {"t": t, "s": "bad"}


def _info(t):
    return {"t": t, "s": "info"}


def _int(v, d=0):
    try:
        return int(str(v).strip(), 0) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        return d


class QuickFix:
    def __init__(self, be: Backend, data_dir: str):
        self.be = be
        self.data_dir = data_dir
        self.snap_file = os.path.join(data_dir, "备份", "修复前的设置.json")

    # ---------- 改回用的快照 ----------
    def _snaps(self) -> dict:
        try:
            with open(self.snap_file, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_snaps(self, d):
        os.makedirs(os.path.dirname(self.snap_file), exist_ok=True)
        with open(self.snap_file, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)

    def _remember(self, fid, regs=(), **extra):
        """改之前记下原来的值。同一项改了多次，只记最早那次（改回就回到最开始的样子）。"""
        d = self._snaps()
        s = d.setdefault(fid, {"time": time.strftime("%Y-%m-%d %H:%M"), "reg": [], "extra": {}})
        have = {(k.lower(), n.lower()) for k, n, *_ in s["reg"]}
        for key, name in regs:
            if (key.lower(), name.lower()) in have:
                continue
            v = self.be.reg_values(key)
            hit = next(((t, x) for k, (t, x) in v.items() if k.lower() == name.lower()), None)
            if hit is None:
                s["reg"].append([key, name, False, 0, None])
            else:
                t, x = hit
                if isinstance(x, (bytes, bytearray)):
                    x = {"hex": bytes(x).hex()}
                s["reg"].append([key, name, True, t, x])
        for k, v in extra.items():
            s["extra"].setdefault(k, v)
        self._save_snaps(d)

    def undo(self, fid) -> dict:
        d = self._snaps()
        s = d.get(fid)
        if not s:
            return {"ok": False, "msg": tr("modules.quickfix.104")}
        for key, name, existed, t, x in reversed(s["reg"]):
            if existed:
                if isinstance(x, dict) and "hex" in x:
                    x = bytes.fromhex(x["hex"])
                self.be.reg_set(key, name, t, x)
            else:
                try:
                    self.be.reg_delete_value(key, name)
                except OSError:
                    pass
        ex = s.get("extra", {})
        notes = []
        for name in ex.get("wake_off", []):
            try:
                self.be.wake_set(name, True)
            except Exception:  # noqa: BLE001
                notes.append(name)
        if "rtcwake" in ex and ex["rtcwake"] is not None:
            self.be.wake_timers_set(bool(ex["rtcwake"]))
        for alias in ex.get("net_public", []):
            try:
                self.be.set_net_category(alias, False)
            except Exception:  # noqa: BLE001
                pass
        for g, on in ex.get("fw", {}).items():
            if not on:
                try:
                    self.be.fw_group_set(g, False)
                except Exception:  # noqa: BLE001
                    pass
        if ex.get("scheme"):
            try:
                self.be.power_scheme_set(ex["scheme"])
            except Exception:  # noqa: BLE001
                pass
        for src, dst in reversed(ex.get("moves", [])):
            hs, hd = self.be.host_path(src), self.be.host_path(dst)
            if os.path.exists(hd) and not os.path.exists(hs):
                os.replace(hd, hs)
        for guid, path in ex.get("known", {}).items():
            try:
                self.be.known_folder_apply(guid, path)
            except Exception:  # noqa: BLE001
                pass
        del d[fid]
        self._save_snaps(d)
        msg = tr("modules.quickfix.105")
        if fid in ("kbd",) and any(k.endswith("Keyboard Layout") for k, *_ in s["reg"]):
            msg += tr("modules.quickfix.106")
        if notes:
            msg += tr("modules.quickfix.107") + tr("modules.quickfix.108").join(notes)
        return {"ok": True, "msg": msg}

    # ---------- 对外 ----------
    def page(self, pid) -> list[dict]:
        ids = PAGES.get(pid, [])
        with ThreadPoolExecutor(max_workers=len(ids) or 1) as ex:
            res = list(ex.map(lambda f: self.check(f), ids))
        return res

    def check(self, fid, arg=None) -> dict:
        title, when = FIXES[fid]
        out = {"id": fid, "title": title, "when": when, "admin": fid in ADMIN, "lines": [], "opts": [],
               "problem": False, "can_fix": True, "fix_label": tr("modules.quickfix.109"), "undo": fid in self._snaps(),
               "input": "file" if fid == "filelock" else "usb" if fid in ("eject", "usbrepair") else None,
               "arg": arg, "links": []}
        try:
            getattr(self, "_c_" + fid)(out, arg)
        except PermissionError:
            out["can_fix"] = False
            out["blocked"] = tr("modules.quickfix.110")
            out["blocked_admin"] = True
        except Exception as e:  # noqa: BLE001
            out["lines"].append(_info(tr("modules.quickfix.111", e)))
        out["problem"] = out["problem"] or any(x["s"] == "bad" for x in out["lines"])
        return out

    def fix(self, fid, opts, arg=None) -> dict:
        if fid not in FIXES:
            return {"ok": False, "msg": tr("modules.quickfix.112")}
        try:
            msg = getattr(self, "_f_" + fid)(set(opts or []), arg)
            return {"ok": True, "msg": msg}
        except PermissionError as e:
            return {"ok": False, "msg": str(e) if str(e) and tr("modules.quickfix.113") in str(e) else
                    tr("modules.quickfix.114")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": str(e)}

    def _opt(self, out, oid, label, on=True, note="", disabled=False, radio=False):
        out["opts"].append({"id": oid, "label": label, "on": on and not disabled, "note": note, "disabled": disabled,
                            "radio": radio})

    def _svc(self, name):
        st = self.be.service_state(name)
        start = _int(self.be.reg_get(f"{SVC}\\{name}", "Start", 3), 3)
        return st, start

    # ================= 键盘 =================
    def _c_kbd(self, out, _):
        be = self.be
        sk = _int(be.reg_get(STICKY, "Flags", "510"), 510)
        fk = _int(be.reg_get(FILTER, "Flags", "126"), 126)
        if sk & 1:
            out["lines"].append(_bad(tr("modules.quickfix.115")))
            self._opt(out, "sticky", tr("modules.quickfix.116"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.117")))
        if fk & 1:
            out["lines"].append(_bad(tr("modules.quickfix.118")))
            self._opt(out, "filter", tr("modules.quickfix.119"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.120")))
        if sk & 4 or fk & 4:
            out["lines"].append(_info(tr("modules.quickfix.121")))
            self._opt(out, "hotkey", tr("modules.quickfix.122"), on=bool(sk & 1 or fk & 1))
        nowin = _int(be.reg_get(NOWIN_U, "NoWinKeys", 0)) or _int(be.reg_get(NOWIN_M, "NoWinKeys", 0))
        if nowin:
            out["lines"].append(_bad(tr("modules.quickfix.123")))
            self._opt(out, "nowin", tr("modules.quickfix.124"))
        smap = be.reg_get(SCANCODE, "Scancode Map", None)
        if smap:
            out["lines"].append(_bad(tr("modules.quickfix.125")))
            self._opt(out, "scancode", tr("modules.quickfix.126"))
        if not nowin and not smap:
            out["lines"].append(_ok(tr("modules.quickfix.127")))
        num = str(be.reg_get(KBD, "InitialKeyboardIndicators", "0")).strip()
        on = num in ("2", "2147483650", "80000002")
        out["lines"].append(_info(tr("modules.quickfix.128") + (tr("modules.quickfix.129") if on else tr("modules.quickfix.130"))))
        if not on:
            self._opt(out, "numlock", tr("modules.quickfix.131"), on=False)
        out["lines"].append(_info(tr("modules.quickfix.132")))
        if not out["opts"]:
            out["can_fix"] = False

    def _f_kbd(self, o, _):
        be = self.be
        self._remember("kbd", [(STICKY, "Flags"), (FILTER, "Flags"), (NOWIN_U, "NoWinKeys"), (NOWIN_M, "NoWinKeys"),
                               (SCANCODE, "Scancode Map"), (KBD, "InitialKeyboardIndicators")])
        done = []
        sk = _int(be.reg_get(STICKY, "Flags", "510"), 510)
        fk = _int(be.reg_get(FILTER, "Flags", "126"), 126)
        if "sticky" in o:
            sk &= ~1
            done.append(tr("modules.quickfix.133"))
        if "filter" in o:
            fk &= ~1
            done.append(tr("modules.quickfix.134"))
        if "hotkey" in o:
            sk &= ~4
            fk &= ~4
            done.append(tr("modules.quickfix.135"))
        if o & {"sticky", "filter", "hotkey"}:
            be.reg_set(STICKY, "Flags", REG_SZ, str(sk))
            be.reg_set(FILTER, "Flags", REG_SZ, str(fk))
            be.notify_settings_changed()
        if "nowin" in o:
            for k in (NOWIN_U, NOWIN_M):
                if be.reg_get(k, "NoWinKeys", None) is not None:
                    be.reg_delete_value(k, "NoWinKeys")
            done.append(tr("modules.quickfix.136"))
        if "scancode" in o:
            be.reg_delete_value(SCANCODE, "Scancode Map")
            done.append(tr("modules.quickfix.137"))
        if "numlock" in o:
            be.reg_set(KBD, "InitialKeyboardIndicators", REG_SZ, "2")
            done.append(tr("modules.quickfix.138"))
        return tr("modules.quickfix.139").join(done) or tr("modules.quickfix.140")

    # ================= 快捷键 =================
    def _c_hotkeys(self, out, _):
        taken, unknown = [], 0
        for mod, key, label, who in HOTKEYS:
            r = self.be.hotkey_taken(mod, ord(key))
            if r is None:
                unknown += 1
            elif r:
                taken.append((label, who))
        out["can_fix"] = False
        if unknown == len(HOTKEYS):
            out["lines"].append(_info(tr("modules.quickfix.141")))
            return
        if taken:
            for label, who in taken:
                out["lines"].append(_info(tr("modules.quickfix.142", label) + (tr("modules.quickfix.143", who) if who else "")))
            out["lines"].append(_info(tr("modules.quickfix.144")))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.145", len(HOTKEYS))))

    # ================= 输入法 =================
    def _c_ime(self, out, _):
        be = self.be
        names = [_exe(p) for p in be.running_exes()]
        run = "ctfmon.exe" in names
        out["lines"].append(_ok(tr("modules.quickfix.146")) if run else _bad(tr("modules.quickfix.147")))
        pre = [str(v).lower() for _, (_, v) in be.reg_values(PRELOAD).items()]
        zh = any(v.endswith("0804") or v.endswith("0404") or v.endswith("0c04") for v in pre)
        if pre and not zh:
            out["lines"].append(_bad(tr("modules.quickfix.148")))
            out["links"].append(["language", tr("modules.quickfix.149")])
        elif zh:
            out["lines"].append(_ok(tr("modules.quickfix.150")))
        self._opt(out, "ctfmon", tr("modules.quickfix.151"), on=not run)
        out["lines"].append(_info(tr("modules.quickfix.152")))
        out["links"].append(["language", tr("modules.quickfix.153")])

    def _f_ime(self, o, _):
        if "ctfmon" not in o:
            return tr("modules.quickfix.140")
        try:
            self.be.set_task_enabled("\\Microsoft\\Windows\\TextServicesFramework\\MsCtfMonitor", True)
        except Exception:  # noqa: BLE001
            pass
        self.be.ctfmon_start()
        return tr("modules.quickfix.154")

    # ================= 复制粘贴、截图 =================
    def _c_clip(self, out, _):
        be = self.be
        own = be.clipboard_owner()
        if own:
            time.sleep(0.3)
            own = be.clipboard_owner()
        if own:
            n = own.get("name") or tr("modules.quickfix.155", own.get('pid'))
            out["lines"].append(_bad(tr("modules.quickfix.156", n)))
            self._opt(out, f"kill:{own['pid']}", tr("modules.quickfix.157", n), note=tr("modules.quickfix.158"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.159")))
        self._opt(out, "clear", tr("modules.quickfix.160"))
        if _int(be.reg_get(CLIP_POL, "AllowClipboardHistory", 1), 1) == 0:
            out["lines"].append(_bad(tr("modules.quickfix.161")))
            self._opt(out, "clip_pol", tr("modules.quickfix.162"))
        hist = _int(be.reg_get(CLIP_U, "EnableClipboardHistory", 0))
        out["lines"].append(_info(tr("modules.quickfix.163") + (tr("modules.quickfix.164") if hist else tr("modules.quickfix.165"))))
        if not hist:
            self._opt(out, "history", tr("modules.quickfix.166"), on=False)
        if _int(be.reg_get(SNIP_POL, "DisableSnippingTool", 0)):
            out["lines"].append(_bad(tr("modules.quickfix.167")))
            self._opt(out, "snip_pol", tr("modules.quickfix.168"))
        snip = be.appx_installed("Microsoft.ScreenSketch")
        if snip is False:
            out["lines"].append(_bad(tr("modules.quickfix.169")))
            out["links"].append(["snip_store", tr("modules.quickfix.170")])
        elif snip:
            out["lines"].append(_ok(tr("modules.quickfix.171")))
        pk = _int(be.reg_get(KBD, "PrintScreenKeyForSnippingEnabled", 0))
        if not pk:
            self._opt(out, "prtsc", tr("modules.quickfix.172"), on=False)

    def _f_clip(self, o, _):
        be = self.be
        self._remember("clip", [(CLIP_POL, "AllowClipboardHistory"), (CLIP_U, "EnableClipboardHistory"),
                                (SNIP_POL, "DisableSnippingTool"), (KBD, "PrintScreenKeyForSnippingEnabled")])
        done = []
        for x in o:
            if x.startswith("kill:"):
                be.end_process(int(x[5:]))
                done.append(tr("modules.quickfix.173"))
        if "clip_pol" in o:
            be.reg_delete_value(CLIP_POL, "AllowClipboardHistory")
            done.append(tr("modules.quickfix.174"))
        if "history" in o:
            be.reg_set(CLIP_U, "EnableClipboardHistory", REG_DWORD, 1)
            done.append(tr("modules.quickfix.175"))
        if "snip_pol" in o:
            be.reg_delete_value(SNIP_POL, "DisableSnippingTool")
            done.append(tr("modules.quickfix.176"))
        if "prtsc" in o:
            be.reg_set(KBD, "PrintScreenKeyForSnippingEnabled", REG_DWORD, 1)
            done.append(tr("modules.quickfix.177"))
        if "clear" in o:
            be.clear_clipboard()
            be.stop_explorer()
            time.sleep(0.5)
            be.start_explorer()
            done.append(tr("modules.quickfix.178"))
        return tr("modules.quickfix.139").join(done) + tr("modules.quickfix.179") if done else tr("modules.quickfix.140")

    # ================= 任务栏 =================
    def _c_taskbar(self, out, _):
        names = [_exe(p) for p in self.be.running_exes()]
        if "explorer.exe" not in names:
            out["lines"].append(_bad(tr("modules.quickfix.180")))
        else:
            out["lines"].append(_info(tr("modules.quickfix.181")))
        out["fix_label"] = tr("modules.quickfix.182")

    def _f_taskbar(self, o, _):
        self.be.restart_shell()
        return tr("modules.quickfix.183")

    # ================= 文件删不掉 =================
    def _targets(self, path):
        hp = self.be.host_path(path)
        if os.path.isfile(hp):
            return [path]
        out = [path]
        for root, _, files, _ in _walk(hp):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), hp)
                out.append(path + "\\" + rel.replace("/", "\\"))
                if len(out) >= 3000:
                    return out
        return out

    def _c_filelock(self, out, path):
        out["fix_label"] = tr("modules.quickfix.184")
        if not path:
            out["lines"].append(_info(tr("modules.quickfix.185")))
            out["can_fix"] = False
            return
        be = self.be
        hp = be.host_path(path)
        if not os.path.lexists(hp):
            out["lines"].append(_bad(tr("modules.quickfix.186")))
            out["can_fix"] = False
            return
        kind = tr("modules.quickfix.187") if os.path.isdir(hp) else tr("modules.quickfix.188")
        locks = be.who_locks(self._targets(path))
        if locks:
            for p in locks:
                n = p["name"] or p["app"]
                if p["critical"]:
                    out["lines"].append(_bad(tr("modules.quickfix.189", n)))
                elif n.lower() == "explorer.exe":
                    out["lines"].append(_bad(tr("modules.quickfix.190")))
                    self._opt(out, f"kill:{p['pid']}", tr("modules.quickfix.191"))
                else:
                    out["lines"].append(_bad(tr("modules.quickfix.192", p['app'] or n)))
                    self._opt(out, f"kill:{p['pid']}", tr("modules.quickfix.157", p['app'] or n), note=tr("modules.quickfix.193"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.194", kind)))
        a = be.get_attrs(path) or 0
        if a & 1:
            out["lines"].append(_info(tr("modules.quickfix.195")))
        base = os.path.basename(hp)
        if base != base.rstrip(" .") or len(path) > 255:
            out["lines"].append(_info(tr("modules.quickfix.196")))
        self._opt(out, "reboot", tr("modules.quickfix.197"))

    def _f_filelock(self, o, path):
        be = self.be
        if not path:
            return tr("modules.quickfix.198")
        for x in sorted(o):
            if x.startswith("kill:"):
                pid = int(x[5:])
                p = next((q for q in be.processes() if q["pid"] == pid), None)
                if p and p["name"].lower() == "explorer.exe":
                    be.stop_explorer()
                    time.sleep(0.5)
                    be.start_explorer()
                else:
                    be.end_process(pid)
        time.sleep(0.3)
        be.clear_attrs(path, 0x1)
        try:
            be.recycle(path)
            return tr("modules.quickfix.199")
        except Exception:  # noqa: BLE001
            pass
        hp = be.host_path(path)
        if not be.who_locks(self._targets(path)):
            try:
                be.delete_now(path)
                return tr("modules.quickfix.200")
            except Exception:  # noqa: BLE001
                pass
        if "reboot" in o:
            items = self._targets(path)
            for p in reversed(items):
                be.delete_on_reboot(p)
            return tr("modules.quickfix.201")
        if os.path.lexists(hp):
            raise RuntimeError(tr("modules.quickfix.202"))
        return tr("modules.quickfix.203")

    # ================= 时间 =================
    def _c_time(self, out, _):
        be = self.be
        tz = be.reg_get(TZ, "TimeZoneKeyName", "")
        if tz:
            ok = str(tz).startswith("China") or "Beijing" in str(tz)
            out["lines"].append(_ok(tr("modules.quickfix.204")) if ok else _info(tr("modules.quickfix.205", tz)))
            if not ok:
                out["links"].append(["datetime", tr("modules.quickfix.206")])
        st, start = self._svc("W32Time")
        if start == 4:
            out["lines"].append(_bad(tr("modules.quickfix.207")))
        typ = str(be.reg_get(W32 + "\\Parameters", "Type", "NTP"))
        if typ.upper() == "NOSYNC":
            out["lines"].append(_bad(tr("modules.quickfix.208")))
        srv, off = be.time_offset(NTP_ASK)
        if off is None:
            out["lines"].append(_info(tr("modules.quickfix.209")))
        else:
            a = abs(off)
            txt = tr("modules.quickfix.212", tr("modules.quickfix.210") if off > 0 else tr("modules.quickfix.211"), a) if a >= 1 else tr("modules.quickfix.213")
            if a >= 60:
                txt = tr("modules.quickfix.214", tr("modules.quickfix.210") if off > 0 else tr("modules.quickfix.211"), a / 60) if a < 3600 else \
                    tr("modules.quickfix.215", tr("modules.quickfix.210") if off > 0 else tr("modules.quickfix.211"), a / 3600)
            out["lines"].append(_bad(tr("modules.quickfix.216") + txt) if a >= 30 else _ok(tr("modules.quickfix.216") + txt))
        out["lines"].append(_info(tr("modules.quickfix.217")))
        self._opt(out, "sync", tr("modules.quickfix.218"))

    def _f_time(self, o, _):
        if "sync" not in o:
            return tr("modules.quickfix.140")
        self._remember("time", [(W32 + "\\Parameters", "NtpServer"), (W32 + "\\Parameters", "Type"), (W32, "Start")])
        ok = self.be.time_resync(NTP_PEERS)
        _, off = self.be.time_offset(NTP_ASK)
        if off is not None and abs(off) < 5:
            return tr("modules.quickfix.219")
        return tr("modules.quickfix.220") + (tr("modules.quickfix.221") if ok else tr("modules.quickfix.222"))

    # ================= 睡眠自己醒 =================
    def _c_wake(self, out, _):
        be = self.be
        w = be.wake_info()
        last = re.sub(r"\s+", " ", w.get("last", "")).strip()
        if last:
            out["lines"].append(_info(tr("modules.quickfix.223") + last[:160]))
        timers = re.sub(r"\s+", " ", w.get("timers", "")).strip()
        if timers:
            out["lines"].append(_info(tr("modules.quickfix.224") + timers[:160]))
        for name in w.get("armed", []):
            net = bool(NET_WORDS.search(name))
            if net:
                out["lines"].append(_bad(tr("modules.quickfix.225", name)))
                self._opt(out, f"dev:{name}", tr("modules.quickfix.226", name))
            else:
                out["lines"].append(_info(tr("modules.quickfix.227", name)))
                self._opt(out, f"dev:{name}", tr("modules.quickfix.228", name), on=False,
                          note=tr("modules.quickfix.229"))
        rtc = be.wake_timers_get()
        if rtc:
            out["lines"].append(_bad(tr("modules.quickfix.230")))
            self._opt(out, "timers", tr("modules.quickfix.231"))
        if _int(be.reg_get(MAINT, "WakeUp", 0)) == 1:
            out["lines"].append(_bad(tr("modules.quickfix.232")))
            self._opt(out, "maint", tr("modules.quickfix.233"))
        if not out["opts"]:
            out["lines"].append(_ok(tr("modules.quickfix.234")))
            out["can_fix"] = False

    def _f_wake(self, o, _):
        be = self.be
        devs = [x[4:] for x in o if x.startswith("dev:")]
        self._remember("wake", [(MAINT, "WakeUp")], wake_off=devs, rtcwake=be.wake_timers_get())
        d = self._snaps()
        d["wake"]["extra"]["wake_off"] = sorted(set(d["wake"]["extra"].get("wake_off", [])) | set(devs))
        self._save_snaps(d)
        for n in devs:
            be.wake_set(n, False)
        if "timers" in o:
            be.wake_timers_set(False)
        if "maint" in o:
            be.reg_set(MAINT, "WakeUp", REG_DWORD, 0)
        return tr("modules.quickfix.235")

    # ================= 关机慢 =================
    def _c_shutdown(self, out, _):
        be = self.be
        svc = _int(be.reg_get(CTRL, "WaitToKillServiceTimeout", "5000"), 5000)
        if svc > 10000:
            out["lines"].append(_bad(tr("modules.quickfix.236", svc // 1000)))
            self._opt(out, "svc", tr("modules.quickfix.237"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.238")))
        if _int(be.reg_get(MEMMGMT, "ClearPageFileAtShutdown", 0)) == 1:
            out["lines"].append(_bad(tr("modules.quickfix.239")))
            self._opt(out, "pagefile", tr("modules.quickfix.240"))
        app = _int(be.reg_get(DESKTOP, "WaitToKillAppTimeout", "20000"), 20000)
        if app > 20000:
            out["lines"].append(_bad(tr("modules.quickfix.241", app // 1000)))
            self._opt(out, "app", tr("modules.quickfix.242"))
        out["lines"].append(_info(tr("modules.quickfix.243")))
        if not out["opts"]:
            out["can_fix"] = False

    def _f_shutdown(self, o, _):
        be = self.be
        self._remember("shutdown", [(CTRL, "WaitToKillServiceTimeout"), (MEMMGMT, "ClearPageFileAtShutdown"),
                                    (DESKTOP, "WaitToKillAppTimeout")])
        if "svc" in o:
            be.reg_set(CTRL, "WaitToKillServiceTimeout", REG_SZ, "5000")
        if "pagefile" in o:
            be.reg_set(MEMMGMT, "ClearPageFileAtShutdown", REG_DWORD, 0)
        if "app" in o:
            be.reg_set(DESKTOP, "WaitToKillAppTimeout", REG_SZ, "20000")
        return tr("modules.quickfix.244")

    # ================= 局域网共享 =================
    LAN_SVCS = [("LanmanServer", tr("modules.quickfix.245")), ("LanmanWorkstation", tr("modules.quickfix.246")),
                ("FDResPub", tr("modules.quickfix.247")), ("fdPHost", tr("modules.quickfix.248")), ("SSDPSRV", tr("modules.quickfix.249")),
                ("upnphost", tr("modules.quickfix.250"))]

    def _c_lan(self, out, _):
        be = self.be
        bad_svc = []
        for name, cn in self.LAN_SVCS:
            st, start = self._svc(name)
            if st == "missing":
                continue
            if start == 4 or st != "running":
                bad_svc.append(cn)
        if bad_svc:
            out["lines"].append(_bad(tr("modules.quickfix.251") + tr("modules.quickfix.108").join(bad_svc)))
            self._opt(out, "svcs", tr("modules.quickfix.252"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.253")))
        for n in be.net_profiles():
            if n.get("cat") == "Public":
                out["lines"].append(_bad(tr("modules.quickfix.254", n['name'])))
                self._opt(out, f"private:{n['alias']}", tr("modules.quickfix.255", n['name']),
                          note=tr("modules.quickfix.256"))
            elif n.get("cat"):
                out["lines"].append(_ok(tr("modules.quickfix.257", n['name'])))
        for g, cn in ((FW_SHARE, tr("modules.quickfix.258")), (FW_DISC, tr("modules.quickfix.259"))):
            r = be.fw_group(g)
            if r.get("total") and r.get("on", 0) < r["total"]:
                out["lines"].append(_bad(tr("modules.quickfix.260", cn)))
                self._opt(out, f"fw:{g}", tr("modules.quickfix.261", cn))
        guest = _int(be.reg_get(LMW_POL, "AllowInsecureGuestAuth", be.reg_get(LMW, "AllowInsecureGuestAuth", 1)), 1)
        if not guest:
            out["lines"].append(_info(tr("modules.quickfix.262")))
            self._opt(out, "guest", tr("modules.quickfix.263"), on=False, note=tr("modules.quickfix.264"))
        if _int(be.reg_get(LMW, "RequireSecuritySignature", 0)) == 1:
            out["lines"].append(_info(tr("modules.quickfix.265")))
            self._opt(out, "sign", tr("modules.quickfix.266"), on=False, note=tr("modules.quickfix.267"))
        out["links"].append(["advsharing", tr("modules.quickfix.268")])
        if not out["opts"]:
            out["can_fix"] = False

    def _f_lan(self, o, _):
        be = self.be
        regs = [(f"{SVC}\\{n}", "Start") for n, _ in self.LAN_SVCS]
        fw_before = {g: bool(be.fw_group(g).get("on")) for g in (FW_SHARE, FW_DISC) if f"fw:{g}" in o}
        self._remember("lan", regs + [(LMW_POL, "AllowInsecureGuestAuth"), (LMW, "AllowInsecureGuestAuth"),
                                      (LMW, "RequireSecuritySignature")],
                       fw=fw_before, net_public=[x[8:] for x in o if x.startswith("private:")])
        done = []
        if "svcs" in o:
            for n, _ in self.LAN_SVCS:
                st, start = self._svc(n)
                if st == "missing":
                    continue
                if start in (3, 4) and n in ("LanmanServer", "LanmanWorkstation", "FDResPub"):
                    be.set_service_start(n, 2)
                elif start == 4:
                    be.set_service_start(n, 3)
                if st != "running":
                    try:
                        be.start_service(n)
                    except Exception:  # noqa: BLE001
                        pass
            done.append(tr("modules.quickfix.269"))
        for x in o:
            if x.startswith("private:"):
                be.set_net_category(x[8:], True)
                done.append(tr("modules.quickfix.270"))
            if x.startswith("fw:"):
                be.fw_group_set(x[3:], True)
        if any(x.startswith("fw:") for x in o):
            done.append(tr("modules.quickfix.271"))
        if "guest" in o:
            be.reg_set(LMW_POL, "AllowInsecureGuestAuth", REG_DWORD, 1)
            be.reg_set(LMW, "AllowInsecureGuestAuth", REG_DWORD, 1)
            done.append(tr("modules.quickfix.272"))
        if "sign" in o:
            be.reg_set(LMW, "RequireSecuritySignature", REG_DWORD, 0)
            done.append(tr("modules.quickfix.273"))
        return tr("modules.quickfix.139").join(done) + tr("modules.quickfix.274") if done else tr("modules.quickfix.140")

    # ================= 共享打印机 =================
    def _c_printshare(self, out, _):
        be = self.be
        st, _s = self._svc("Spooler")
        out["lines"].append(_ok(tr("modules.quickfix.275")) if st == "running" else _bad(tr("modules.quickfix.276")))
        pipe = _int(be.reg_get(PRN_RPC, "RpcUseNamedPipeProtocol", 0))
        priv = _int(be.reg_get(PRN_SRV, "RpcAuthnLevelPrivacyEnabled", 1), 1)
        out["lines"].append(_ok(tr("modules.quickfix.277")) if pipe else
                            _info(tr("modules.quickfix.278")))
        self._opt(out, "client", tr("modules.quickfix.279"), on=not pipe)
        out["lines"].append(_ok(tr("modules.quickfix.280")) if not priv else
                            _info(tr("modules.quickfix.281")))
        self._opt(out, "server", tr("modules.quickfix.282"), on=False,
                  note=tr("modules.quickfix.283"))
        out["lines"].append(_info(tr("modules.quickfix.284")))
        out["lines"].append(_info(tr("modules.quickfix.285")))

    def _f_printshare(self, o, _):
        be = self.be
        self._remember("printshare", [(PRN_RPC, "RpcUseNamedPipeProtocol"), (PRN_RPC, "RpcAuthentication"),
                                      (PRN_RPC, "RpcProtocols"), (PRN_SRV, "RpcAuthnLevelPrivacyEnabled")])
        done = []
        if "client" in o:
            be.reg_set(PRN_RPC, "RpcUseNamedPipeProtocol", REG_DWORD, 1)
            be.reg_set(PRN_RPC, "RpcAuthentication", REG_DWORD, 0)
            be.reg_set(PRN_RPC, "RpcProtocols", REG_DWORD, 7)
            done.append(tr("modules.quickfix.286"))
        if "server" in o:
            be.reg_set(PRN_SRV, "RpcAuthnLevelPrivacyEnabled", REG_DWORD, 0)
            done.append(tr("modules.quickfix.287"))
        if not done:
            return tr("modules.quickfix.140")
        be.stop_service("Spooler")
        be.start_service("Spooler")
        return tr("modules.quickfix.139").join(done) + tr("modules.quickfix.288")

    # ================= 蓝牙 =================
    def _c_bt(self, out, _):
        be = self.be
        devs = [d for d in be.pnp_devices(["Bluetooth"])]
        st, start = self._svc("bthserv")
        if not devs:
            out["lines"].append(_bad(tr("modules.quickfix.289")))
            out["lines"].append(_info(tr("modules.quickfix.290")))
        bad = [d for d in devs if d["status"] != "ok"]
        for d in bad:
            out["lines"].append(_bad(tr("modules.quickfix.bt_off", d['name']) if d["status"] == "disabled" else tr("modules.quickfix.bt_bad", d['name'], d['code'])))
            if d["status"] == "disabled":
                self._opt(out, f"enable:{d['id']}", tr("modules.quickfix.292", d['name']))
        if devs and not bad:
            out["lines"].append(_ok(tr("modules.quickfix.293", len(devs))))
        if st == "missing":
            if devs:
                out["lines"].append(_bad(tr("modules.quickfix.294")))
        elif start == 4 or st != "running":
            out["lines"].append(_bad(tr("modules.quickfix.295") + (tr("modules.quickfix.296") if start == 4 else "")))
            self._opt(out, "svc", tr("modules.quickfix.297"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.298")))
        for r in be.radios():
            if r.get("kind") == "Bluetooth":
                if r.get("state") != "On":
                    out["lines"].append(_bad(tr("modules.quickfix.299")))
                    self._opt(out, "radio", tr("modules.quickfix.300"))
                else:
                    out["lines"].append(_ok(tr("modules.quickfix.301")))
        out["lines"].append(_info(tr("modules.quickfix.302")))
        out["links"].append(["bluetooth", tr("modules.quickfix.303")])
        if not out["opts"]:
            out["can_fix"] = False

    def _f_bt(self, o, _):
        be = self.be
        self._remember("bt", [(f"{SVC}\\bthserv", "Start")])
        done = []
        for x in o:
            if x.startswith("enable:"):
                be.pnp_enable(x[7:])
                done.append(tr("modules.quickfix.304"))
        if "svc" in o:
            st, start = self._svc("bthserv")
            if start == 4:
                be.set_service_start("bthserv", 3)
            be.start_service("bthserv")
            done.append(tr("modules.quickfix.305"))
        if "radio" in o:
            be.radio_on("Bluetooth")
            done.append(tr("modules.quickfix.306"))
        return tr("modules.quickfix.139").join(done) or tr("modules.quickfix.140")

    # ================= U 盘 =================
    def _usb_pick(self, out, drive):
        drives = self.be.removable_drives()
        out["choices"] = [{"drive": d["drive"], "label": tr("modules.quickfix.309", d['drive'], d['label'] or (tr("modules.quickfix.307") if d['removable'] else tr("modules.quickfix.308")), human_size(d['size']))} for d in drives]
        if not drives:
            out["lines"].append(_info(tr("modules.quickfix.310")))
            out["can_fix"] = False
            return None
        d = next((x for x in drives if x["drive"] == drive), drives[0])
        out["arg"] = d["drive"]
        return d

    def _c_eject(self, out, drive):
        out["fix_label"] = tr("modules.quickfix.311")
        d = self._usb_pick(out, drive)
        if not d:
            return
        be = self.be
        dr = d["drive"].upper()
        users = [p for p in be.processes() if p["exe"].upper().startswith(dr + "\\")]
        files = []
        hp = be.host_path(dr + "\\")
        t0 = time.time()
        for root, _, fs, _ in _walk(hp):
            for f in fs:
                files.append(dr + "\\" + os.path.relpath(os.path.join(root, f), hp).replace("/", "\\"))
            if len(files) > 150 or time.time() - t0 > 1.5:  # 查“谁占着”每 500 个文件要好几秒，只抽前面一些
                break
        users += [p for p in be.who_locks(files) if p["pid"] not in {u["pid"] for u in users}]
        for p in users:
            n = p.get("app") or p["name"]
            if p.get("critical") or p["name"].lower() in ("system", "svchost.exe"):
                out["lines"].append(_info(tr("modules.quickfix.312", n)))
                continue
            if p["name"].lower() == "explorer.exe":
                continue
            out["lines"].append(_bad(tr("modules.quickfix.313", n, dr)))
            self._opt(out, f"kill:{p['pid']}", tr("modules.quickfix.157", n), note=tr("modules.quickfix.314"))
        if not users:
            out["lines"].append(_ok(tr("modules.quickfix.315")))
        self._opt(out, "windows", tr("modules.quickfix.316", dr))
        out["lines"].append(_info(tr("modules.quickfix.317")))

    def _f_eject(self, o, drive):
        be = self.be
        if not drive:
            return tr("modules.quickfix.318")
        if "windows" in o:
            be.close_explorer_windows(drive)
        for x in o:
            if x.startswith("kill:"):
                be.end_process(int(x[5:]))
        time.sleep(0.5)
        if be.eject(drive):
            return tr("modules.quickfix.319", drive)
        raise RuntimeError(tr("modules.quickfix.320", drive))

    def _c_usbrepair(self, out, drive):
        d = self._usb_pick(out, drive)
        if not d:
            return
        be = self.be
        dr = d["drive"].upper()
        if d["fs"].upper() in ("RAW", ""):
            out["lines"].append(_bad(tr("modules.quickfix.321", dr)))
            self._opt(out, "chkdsk", tr("modules.quickfix.322"))
            return
        hp = be.host_path(dr + "\\")
        hidden, lnks, auto = [], [], False
        try:
            names = os.listdir(hp)
        except OSError:
            out["lines"].append(_bad(tr("modules.quickfix.323", dr)))
            self._opt(out, "chkdsk", tr("modules.quickfix.322"))
            return
        for n in names:
            if n.upper() in ("SYSTEM VOLUME INFORMATION", "$RECYCLE.BIN", "RECYCLER") or n.startswith("."):
                continue  # 点开头的是苹果电脑、Linux 自己放的隐藏文件夹，不是病毒
            a = be.get_attrs(dr + "\\" + n) or 0
            if a & 0x2:
                hidden.append(n)
            if n.lower().endswith(".lnk"):
                lnks.append(n)
            if n.lower() == "autorun.inf":
                auto = True
        if hidden:
            out["lines"].append(_bad(tr("modules.quickfix.324", len(hidden), tr("modules.quickfix.108").join(hidden[:4]), '…' if len(hidden) > 4 else '')))
            self._opt(out, "unhide", tr("modules.quickfix.325"))
        virus_lnk = [n for n in lnks if n[:-4] in hidden or n[:-4] == (d["label"] or "")]
        if virus_lnk or auto:
            out["lines"].append(_bad(tr("modules.quickfix.326")))
            self._opt(out, "virus", tr("modules.quickfix.327"))
            out["extra_virus"] = virus_lnk + (["autorun.inf"] if auto else [])
        if not hidden and not virus_lnk and not auto:
            out["lines"].append(_ok(tr("modules.quickfix.328", dr)))
        self._opt(out, "chkdsk", tr("modules.quickfix.329"), on=False)
        out["lines"].append(_info(tr("modules.quickfix.330")))

    def _f_usbrepair(self, o, drive):
        be = self.be
        if not drive:
            return tr("modules.quickfix.331")
        dr = drive.upper()
        done = []
        hp = be.host_path(dr + "\\")
        bad = (self.check("usbrepair", dr).get("extra_virus") or []) if "virus" in o else []  # 先认出病毒文件，再显示隐藏的
        if "unhide" in o:
            n = 0
            for name in os.listdir(hp):
                if name.upper() in ("SYSTEM VOLUME INFORMATION", "$RECYCLE.BIN", "RECYCLER") or name.startswith("."):
                    continue
                p = dr + "\\" + name
                if (be.get_attrs(p) or 0) & 0x2:
                    be.clear_attrs(p, 0x2 | 0x4)
                    n += 1
            done.append(tr("modules.quickfix.332", n))
        if "virus" in o:
            q = os.path.join(hp, "拂尘隔离")
            os.makedirs(q, exist_ok=True)
            for n in bad:
                src = os.path.join(hp, n)
                if os.path.lexists(src):
                    be.clear_attrs(dr + "\\" + n, 0x1 | 0x2 | 0x4)
                    os.replace(src, os.path.join(q, n + ".已隔离"))
            done.append(tr("modules.quickfix.335", len(bad)))
        if "chkdsk" in o:
            rc = be.chkdsk(dr)
            done.append({0: tr("modules.quickfix.336"), 1: tr("modules.quickfix.337"), 2: tr("modules.quickfix.338")}.get(
                rc, tr("modules.quickfix.339")))
        return tr("modules.quickfix.139").join(done) or tr("modules.quickfix.140")

    # ================= OneDrive =================
    def _c_onedrive(self, out, _):
        be = self.be
        out["fix_label"] = tr("modules.quickfix.340")
        found = False
        for key, cn, default, guid in KNOWN:
            raw = str(be.reg_get(USF, key, "") or "")
            path = be.expand(raw)
            if "onedrive" not in path.lower():
                continue
            found = True
            hp = be.host_path(path)
            n = cloud = 0
            if os.path.isdir(hp):
                for root, _, files, _ in _walk(hp):
                    for f in files:
                        n += 1
                        try:
                            if getattr(os.lstat(os.path.join(root, f)), "st_file_attributes", 0) & CLOUD_ONLY:
                                cloud += 1
                        except OSError:
                            pass
            out["lines"].append(_bad(tr("modules.quickfix.341", cn, path, n) + (tr("modules.quickfix.342", cloud) if cloud else "") + tr("modules.quickfix.343")))
            if cloud:
                self._opt(out, f"kf:{key}", tr("modules.quickfix.344", cn), disabled=True,
                          note=tr("modules.quickfix.345", cloud))
            else:
                self._opt(out, f"kf:{key}", tr("modules.quickfix.346", cn, os.path.join(be.expand('%USERPROFILE%'), default)),
                          note=tr("modules.quickfix.347"))
        if not found:
            out["lines"].append(_ok(tr("modules.quickfix.348")))
            out["can_fix"] = False
            return
        if any(_exe(p) == "onedrive.exe" for p in be.running_exes()):
            out["lines"].append(_info(tr("modules.quickfix.349")))

    def _f_onedrive(self, o, _):
        be = self.be
        keys = [x[3:] for x in o if x.startswith("kf:")]
        if not keys:
            return tr("modules.quickfix.350")
        done = []
        for key in keys:
            k = next(x for x in KNOWN if x[0] == key)
            _, cn, default, guid = k
            src = be.expand(str(be.reg_get(USF, key, "")))
            dst = be.expand("%USERPROFILE%") + "\\" + default
            hs, hd = be.host_path(src), be.host_path(dst)
            self._remember("onedrive", [(USF, key), (SF, key)], known={guid: src})
            d = self._snaps()
            d["onedrive"]["extra"].setdefault("known", {}).setdefault(guid, src)
            self._save_snaps(d)
            n = 0
            for root, dirs, files, links in _walk(hs):
                rel = os.path.relpath(root, hs)
                out = hd if rel == "." else os.path.join(hd, rel)
                os.makedirs(out, exist_ok=True)
                for f in files:
                    s = os.path.join(root, f)
                    t = os.path.join(out, f)
                    if os.path.exists(t):
                        if os.path.getsize(t) == os.path.getsize(s):
                            continue
                        b, e = os.path.splitext(f)
                        t = os.path.join(out, f"{b} (OneDrive){e}")
                    shutil.copy2(s, t)
                    n += 1
            be.reg_set(USF, key, REG_EXPAND_SZ, "%USERPROFILE%\\" + default)
            be.reg_set(SF, key, REG_SZ, dst)
            try:
                be.known_folder_apply(guid, dst)
            except Exception:  # noqa: BLE001
                pass
            done.append(tr("modules.quickfix.351", cn, n))
        return tr("modules.quickfix.352") + tr("modules.quickfix.108").join(done) + tr("modules.quickfix.353")

    # ================= BitLocker =================
    def _c_bitlocker(self, out, _):
        be = self.be
        vols = be.bitlocker()
        out["fix_label"] = tr("modules.quickfix.354")
        saved = os.path.join(self.data_dir, "备份", "BitLocker恢复密钥")
        have = set(os.listdir(saved)) if os.path.isdir(saved) else set()
        any_on = waiting = False
        for v in vols:
            d = v.get("drive") or "?"
            enc = v.get("conv") in (1, 2, 4, 5) or v.get("prot") == 1
            if not enc:
                out["lines"].append(_ok(tr("modules.quickfix.356", d)))
                continue
            if v.get("prot") != 1 and not v.get("rec"):
                out["lines"].append(_ok(tr("modules.quickfix.357", d)))
                waiting = True
                continue
            any_on = True
            got = any(x.startswith("恢复密钥_{0}盘".format(d[0])) for x in have)
            if v.get("rec"):
                out["lines"].append((_ok if got else _bad)(tr("modules.quickfix.359", d) + (tr("modules.quickfix.360") if got else tr("modules.quickfix.361"))))
                self._opt(out, f"save:{d}", tr("modules.quickfix.362", d), on=not got)
            else:
                out["lines"].append(_info(tr("modules.quickfix.363", d)))
        if not vols:
            out["lines"].append(_ok(tr("modules.quickfix.364")))
        if waiting:
            out["lines"].append(_info(tr("modules.quickfix.365")))
        if any_on:
            out["lines"].append(_info(tr("modules.quickfix.366")))
        if not out["opts"]:
            out["can_fix"] = False

    def _f_bitlocker(self, o, _):
        be = self.be
        drives = [x[5:] for x in o if x.startswith("save:")]
        if not drives:
            return tr("modules.quickfix.367")
        d = os.path.join(self.data_dir, "备份", "BitLocker恢复密钥")
        os.makedirs(d, exist_ok=True)
        lines, files = [], []
        for dr in drives:
            keys = be.bitlocker_keys(dr)
            if not keys:
                continue
            fn = os.path.join(d, "恢复密钥_{0}盘_{1}.txt".format(dr[0], time.strftime('%Y%m%d')))
            with open(fn, "w", encoding="utf-8") as f:
                f.write(tr("modules.quickfix.369", dr, time.strftime('%Y-%m-%d %H:%M')))
                for k in keys:
                    f.write(tr("modules.quickfix.370", k['id'], k['key']))
                f.write(tr("modules.quickfix.371"))
            files.append(fn)
            lines += [tr("modules.quickfix.372", dr, k['key']) for k in keys]
        if not files:
            raise RuntimeError(tr("modules.quickfix.373"))
        return (tr("modules.quickfix.374") + tr("modules.quickfix.108").join(files) + tr("modules.quickfix.375")
                + "\n".join(lines))

    # ================= Windows 更新管理 =================
    def _c_winupd(self, out, _):
        be = self.be
        exp = str(be.reg_get(UX, "PauseUpdatesExpiryTime", "") or "")
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        paused = bool(exp) and exp > now
        if paused:
            out["lines"].append(_info(tr("modules.quickfix.376", exp[:10])))
            self._opt(out, "resume", tr("modules.quickfix.377"), on=False, radio=True)
            self._opt(out, "keep", tr("modules.quickfix.378"), radio=True)
        else:
            out["lines"].append(_info(tr("modules.quickfix.379")))
            self._opt(out, "pause", tr("modules.quickfix.380"), on=False)
        nr = _int(be.reg_get(AU_POL, "NoAutoRebootWithLoggedOnUsers", 0))
        out["lines"].append(_ok(tr("modules.quickfix.381")) if nr else _bad(tr("modules.quickfix.382")))
        if not nr:
            self._opt(out, "noreboot", tr("modules.quickfix.383"))
        st, en = _int(be.reg_get(UX, "ActiveHoursStart", 8), 8), _int(be.reg_get(UX, "ActiveHoursEnd", 17), 17)
        out["lines"].append(_info(tr("modules.quickfix.384", st, en)))
        if (st, en) != (8, 23):
            self._opt(out, "hours", tr("modules.quickfix.385"))
        nd = _int(be.reg_get(WU_POL, "ExcludeWUDriversInQualityUpdate", 0))
        out["lines"].append(_info((tr("modules.quickfix.387") if nd else tr("modules.quickfix.388")) + tr("modules.quickfix.389")))
        if not nd:
            self._opt(out, "nodriver", tr("modules.quickfix.390"), on=False)
        out["lines"].append(_info(tr("modules.quickfix.391")))

    def _f_winupd(self, o, _):
        be = self.be
        self._remember("winupd", [(UX, n) for n in PAUSE_VALS] + [(AU_POL, "NoAutoRebootWithLoggedOnUsers"),
                       (UX, "ActiveHoursStart"), (UX, "ActiveHoursEnd"), (WU_POL, "ExcludeWUDriversInQualityUpdate")])
        done = []
        if "pause" in o:
            st = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            en = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 35 * 86400))
            for n in PAUSE_VALS:
                be.reg_set(UX, n, REG_SZ, st if "Start" in n else en)
            done.append(tr("modules.quickfix.392", en[:10]))
        if "resume" in o:
            for n in PAUSE_VALS:
                if be.reg_get(UX, n, None) is not None:
                    be.reg_delete_value(UX, n)
            done.append(tr("modules.quickfix.393"))
        if "noreboot" in o:
            be.reg_set(AU_POL, "NoAutoRebootWithLoggedOnUsers", REG_DWORD, 1)
            done.append(tr("modules.quickfix.394"))
        if "hours" in o:
            be.reg_set(UX, "ActiveHoursStart", REG_DWORD, 8)
            be.reg_set(UX, "ActiveHoursEnd", REG_DWORD, 23)
            done.append(tr("modules.quickfix.395"))
        if "nodriver" in o:
            be.reg_set(WU_POL, "ExcludeWUDriversInQualityUpdate", REG_DWORD, 1)
            done.append(tr("modules.quickfix.396"))
        return tr("modules.quickfix.139").join(done) or tr("modules.quickfix.397")

    # ================= 性能模式 =================
    def _c_perf(self, out, _):
        be = self.be
        sch = be.power_schemes()
        act = next((x for x in sch if x["active"]), None)
        if act:
            out["lines"].append(_info(tr("modules.quickfix.398", SCHEME.get(act['guid'], act['name']))))
        for x in sch:
            nm = SCHEME.get(x["guid"], x["name"])
            tip = {tr("modules.quickfix.65"): tr("modules.quickfix.399"), tr("modules.quickfix.64"): tr("modules.quickfix.400"),
                   tr("modules.quickfix.66"): tr("modules.quickfix.401"), tr("modules.quickfix.67"): tr("modules.quickfix.402")}.get(nm, "")
            self._opt(out, f"s:{x['guid']}", nm, on=x["active"], note=tip, radio=True)
        if not any(x["guid"] == HIGH or SCHEME.get(x["guid"]) == tr("modules.quickfix.65") for x in sch):
            self._opt(out, "add_high", tr("modules.quickfix.403"), on=False,
                      note=tr("modules.quickfix.404"), radio=True)
        if be.has_battery():
            out["lines"].append(_info(tr("modules.quickfix.405")))
        out["fix_label"] = tr("modules.quickfix.406")
        if not sch:
            out["can_fix"] = False

    def _f_perf(self, o, _):
        be = self.be
        act = next((x for x in be.power_schemes() if x["active"]), None)
        self._remember("perf", scheme=act["guid"] if act else None)
        if "add_high" in o:
            g = be.power_scheme_add(HIGH)
            be.power_scheme_set(g)
            return tr("modules.quickfix.407")
        g = next((x[2:] for x in o if x.startswith("s:")), None)
        if not g:
            return tr("modules.quickfix.408")
        be.power_scheme_set(g)
        return tr("modules.quickfix.409", SCHEME.get(g, next((x['name'] for x in be.power_schemes() if x['guid'] == g), g)))

    # ================= 护眼 =================
    def _c_eyecare(self, out, _):
        be = self.be
        light = _int(be.reg_get(PERS, "AppsUseLightTheme", 1), 1)
        out["lines"].append(_info(tr("modules.quickfix.410") + (tr("modules.quickfix.411") if light else tr("modules.quickfix.412")) + tr("modules.quickfix.413")))
        self._opt(out, "dark" if light else "light", tr("modules.quickfix.414") if light else tr("modules.quickfix.415"), on=False)
        data = be.reg_get(NIGHT, "Data", None)
        if isinstance(data, (bytes, bytearray)) and len(data) > 18:
            out["lines"].append(_info(tr("modules.quickfix.416") + (tr("modules.quickfix.164") if data[18] == 0x15 else tr("modules.quickfix.417"))))
        out["links"].append(["nightlight", tr("modules.quickfix.418")])
        out["lines"].append(_info(tr("modules.quickfix.419")))
        out["fix_label"] = tr("modules.quickfix.420")

    def _f_eyecare(self, o, _):
        be = self.be
        self._remember("eyecare", [(PERS, "AppsUseLightTheme"), (PERS, "SystemUsesLightTheme")])
        v = 0 if "dark" in o else 1 if "light" in o else None
        if v is None:
            return tr("modules.quickfix.408")
        be.reg_set(PERS, "AppsUseLightTheme", REG_DWORD, v)
        be.reg_set(PERS, "SystemUsesLightTheme", REG_DWORD, v)
        be.notify_settings_changed()
        return tr("modules.quickfix.421") if v == 0 else tr("modules.quickfix.422")

    # ================= 字体发虚 =================
    def _c_fontblur(self, out, _):
        be = self.be
        sm = str(be.reg_get(DESKTOP, "FontSmoothing", "2")).strip()
        ty = _int(be.reg_get(DESKTOP, "FontSmoothingType", 2), 2)
        if sm != "2" or ty != 2:
            out["lines"].append(_bad(tr("modules.quickfix.423")))
            self._opt(out, "cleartype", tr("modules.quickfix.424"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.425")))
        dpi = _int(be.reg_get(DESKTOP, "EnablePerProcessSystemDPI", 0))
        if not dpi:
            out["lines"].append(_info(tr("modules.quickfix.426")))
            self._opt(out, "dpifix", tr("modules.quickfix.427"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.428")))
        out["lines"].append(_info(tr("modules.quickfix.429")))
        out["lines"].append(_info(tr("modules.quickfix.430")))
        out["links"].append(["display", tr("modules.quickfix.431")])
        if not out["opts"]:
            out["can_fix"] = False

    def _f_fontblur(self, o, _):
        be = self.be
        self._remember("fontblur", [(DESKTOP, "FontSmoothing"), (DESKTOP, "FontSmoothingType"),
                                    (DESKTOP, "EnablePerProcessSystemDPI")])
        if "cleartype" in o:
            be.reg_set(DESKTOP, "FontSmoothing", REG_SZ, "2")
            be.reg_set(DESKTOP, "FontSmoothingType", REG_DWORD, 2)
        if "dpifix" in o:
            be.reg_set(DESKTOP, "EnablePerProcessSystemDPI", REG_DWORD, 1)
        be.notify_settings_changed()
        return tr("modules.quickfix.432")

    # ================= 打开方式 =================
    def _app_name(self, progid):
        be = self.be
        if not progid:
            return ""
        nm = be.reg_get(f"HKCR\\{progid}\\Application", "ApplicationName", None)
        if not nm or str(nm).startswith("@"):
            nm = be.reg_get(f"HKCR\\{progid}", "", None)
        if not nm or str(nm).startswith("@"):
            known = {"AppX": tr("modules.quickfix.433"), "MSEdge": "Microsoft Edge", "Chrome": tr("modules.quickfix.434"), "WPS": "WPS",
                     "Acrobat": "Adobe Acrobat", "AcroExch": "Adobe Acrobat", "Firefox": tr("modules.quickfix.435"), "PotPlayer": "PotPlayer",
                     "WinRAR": "WinRAR", "7-Zip": "7-Zip", "Word": "Word", "Excel": "Excel", "KWPS": "WPS", "KET": tr("modules.quickfix.436")}
            nm = next((v for k, v in known.items() if progid.startswith(k)), progid)
        return str(nm)

    def _c_openwith(self, out, _):
        be = self.be
        for ext, cn in OPEN_TYPES:
            pid = be.reg_get(f"{FEXT}\\{ext}\\UserChoice", "ProgId", None)
            if pid:
                out["lines"].append(_info(tr("modules.quickfix.437", cn, ext, self._app_name(str(pid)))))
                self._opt(out, f"reset:{ext}", tr("modules.quickfix.438", cn), on=False)
            else:
                out["lines"].append(_ok(tr("modules.quickfix.439", cn, ext)))
        out["lines"].append(_info(tr("modules.quickfix.440")))
        out["links"].append(["defaultapps", tr("modules.quickfix.441")])
        out["fix_label"] = tr("modules.quickfix.442")
        if not out["opts"]:
            out["can_fix"] = False

    def _f_openwith(self, o, _):
        be = self.be
        n = 0
        for x in o:
            if x.startswith("reset:"):
                for k in ("UserChoice", "UserChoiceLatest"):
                    if be.reg_key_exists(f"{FEXT}\\{x[6:]}\\{k}"):
                        be.reg_delete_key(f"{FEXT}\\{x[6:]}\\{k}")
                n += 1
        be.notify_settings_changed()
        return tr("modules.quickfix.443", n)

    # ================= Edge 链接 =================
    def _c_edgelinks(self, out, _):
        be = self.be
        pid = str(be.reg_get(f"{URLA}\\https\\UserChoice", "ProgId", "") or "")
        name = self._app_name(pid) if pid else "Microsoft Edge"
        if not pid or pid.startswith("MSEdge"):
            out["lines"].append(_info(tr("modules.quickfix.444")))
        else:
            out["lines"].append(_info(tr("modules.quickfix.445", name)))
            out["lines"].append(_info(tr("modules.quickfix.446")))
            out["lines"].append(_info(tr("modules.quickfix.447")))
            out["links"].append(["go:tweaks", tr("modules.quickfix.448")])
        out["links"].append(["defaultapps", tr("modules.quickfix.449")])
        out["can_fix"] = False

    # ================= 电脑配置 =================
    def _c_pcinfo(self, out, _):
        be = self.be
        i = be.pc_info() or {}
        if not i:
            out["lines"].append(_info(tr("modules.quickfix.450")))
            out["can_fix"] = False
            return
        L = out["lines"]
        L.append(_info(tr("modules.quickfix.451", i.get('maker', ''), i.get('model', '')).strip()))
        L.append(_info(tr("modules.quickfix.452", i.get('os', ''), i.get('build', ''), i.get('arch', ''), i.get('installed', ''))))
        for c in i.get("cpu", []):
            L.append(_info(tr("modules.quickfix.453", c['name'], c['cores'], c['threads'])))
        ram = i.get("ram") or []
        tot = sum(r["size"] for r in ram) or i.get("ram_total", 0)
        sticks = tr("modules.quickfix.139").join(f"{human_size(r['size'])}" for r in ram)
        spd = max((r.get("speed") or 0 for r in ram), default=0)
        L.append(_info(tr("modules.quickfix.454", human_size(tot)) + (tr("modules.quickfix.455", len(ram), sticks) + (tr("modules.quickfix.456", spd) if spd else "") + tr("modules.quickfix.343") if ram else "")))
        if tot and tot < 7.5 * 2 ** 30:
            L.append(_bad(tr("modules.quickfix.457", human_size(tot))))
        for g in i.get("gpu", []):
            L.append(_info(tr("modules.quickfix.458", g['name'])))
        for d in i.get("disk", []):
            kind = {"SSD": tr("modules.quickfix.459"), "HDD": tr("modules.quickfix.460")}.get(d.get("type"), tr("modules.quickfix.461"))
            h = d.get("health")
            L.append(_info(tr("modules.quickfix.462", kind, d['name'], human_size(d['size'])) + (tr("modules.quickfix.463", d['bus']) if d.get("bus") and d["bus"] not in ("Unknown",) else "")
                           + (tr("modules.quickfix.464") if h == "Healthy" else "")))
            if h and h not in ("Healthy", "Unknown", ""):
                L.append(_bad(tr("modules.quickfix.467", d['name'], {'Warning': tr("modules.quickfix.465"), 'Unhealthy': tr("modules.quickfix.466")}.get(h, h))))
        if any(d.get("type") == "HDD" for d in i.get("disk", [])) and not any(d.get("type") == "SSD" for d in i.get("disk", [])):
            L.append(_info(tr("modules.quickfix.468")))
        for m in i.get("mon", []):
            if (m.get("name") or "").strip():
                L.append(_info(tr("modules.quickfix.469", m['name'])))
        if i.get("board"):
            L.append(_info(tr("modules.quickfix.470", i['board'])))
        if i.get("bios"):
            L.append(_info(tr("modules.quickfix.471", i['bios'])))
        out["copy"] = "\n".join(x["t"] for x in L if x["s"] == "info")
        out["can_fix"] = False

    def _c_battery(self, out, _):
        bats = self.be.battery_report()
        out["can_fix"] = False
        if not bats:
            out["lines"].append(_info(tr("modules.quickfix.472")))
            return
        for b in bats:
            if not b["design"]:
                out["lines"].append(_info(tr("modules.quickfix.473")))
                continue
            h = round(b["full"] / b["design"] * 100)
            txt = (tr("modules.quickfix.474", h, b['design'] / 1000, b['full'] / 1000)
                   + (tr("modules.quickfix.475", b['cycles']) if b["cycles"] else ""))
            out["lines"].append(_ok(txt) if h >= 80 else _info(txt) if h >= 60 else _bad(txt))
            if h < 60:
                out["lines"].append(_info(tr("modules.quickfix.476")))
        out["lines"].append(_info(tr("modules.quickfix.477")))

    def _c_drivers(self, out, _):
        be = self.be
        devs = be.problem_devices()
        if not devs:
            out["lines"].append(_ok(tr("modules.quickfix.478")))
        for d in devs:
            nm = d.get("name") or tr("modules.quickfix.479")
            why = DEV_CODES.get(d.get("code"), tr("modules.quickfix.480", d.get('code')))
            out["lines"].append(_bad(tr("modules.quickfix.dev_bad", nm, why)))
            if d.get("code") == 22:
                self._opt(out, f"enable:{d['id']}", tr("modules.quickfix.292", nm))
        if devs:
            out["lines"].append(_info(tr("modules.quickfix.481")))
            out["links"].append(["optupdates", tr("modules.quickfix.482")])
            out["links"].append(["devmgmt", tr("modules.quickfix.483")])
        if not out["opts"]:
            out["can_fix"] = False

    def _f_drivers(self, o, _):
        n = 0
        for x in o:
            if x.startswith("enable:"):
                self.be.pnp_enable(x[7:])
                n += 1
        return tr("modules.quickfix.484", n)

    # ================= 谁在拖慢电脑 =================
    def _c_slowdown(self, out, _):
        be = self.be
        use = be.proc_usage(1.0)
        wins = be.top_windows()
        for w in wins:
            if w["hung"]:
                out["lines"].append(_bad(tr("modules.quickfix.485", w['title'][:40], w['name'])))
                self._opt(out, f"kill:{w['pid']}", tr("modules.quickfix.486", w['title'][:30]), note=tr("modules.quickfix.487"))
        top = sorted(use, key=lambda x: -x["cpu"])[:5]
        busy = [x for x in top if x["cpu"] >= 5]
        if busy:
            for x in busy:
                sysp = x["name"].lower() in SYS_PROCS
                t = tr("modules.quickfix.488", x['name'], x['cpu'], human_size(x['mem'])) + (tr("modules.quickfix.489") if sysp else "")
                out["lines"].append(_bad(t) if x["cpu"] >= 30 and not sysp else _info(t))
                if not sysp and not any(o["id"] == f"kill:{x['pid']}" for o in out["opts"]):
                    self._opt(out, f"kill:{x['pid']}", tr("modules.quickfix.157", x['name']), on=False, note=tr("modules.quickfix.487"))
        else:
            out["lines"].append(_ok(tr("modules.quickfix.490")))
        mem = sorted(use, key=lambda x: -x["mem"])[:3]
        if mem:
            out["lines"].append(_info(tr("modules.quickfix.491") + tr("modules.quickfix.108").join(tr("modules.quickfix.492", x['name'], human_size(x['mem'])) for x in mem)))
        out["lines"].append(_info(tr("modules.quickfix.493")))
        out["fix_label"] = tr("modules.quickfix.494")
        if not out["opts"]:
            out["can_fix"] = False

    def _f_slowdown(self, o, _):
        n, errs = 0, []
        for x in o:
            if x.startswith("kill:"):
                try:
                    self.be.end_process(int(x[5:]))
                    n += 1
                except Exception as e:  # noqa: BLE001
                    errs.append(str(e))
        return tr("modules.quickfix.495", n) + (tr("modules.quickfix.496") + tr("modules.quickfix.496").join(errs) if errs else "")

    # ================= 微信 QQ =================
    def _im_scan(self):
        be = self.be
        docs = be.expand(str(be.reg_get(USF, "Personal", "%USERPROFILE%\\Documents")))
        roots = []
        fsp = str(be.reg_get("HKCU\\Software\\Tencent\\WeChat", "FileSavePath", "") or "")
        if fsp and fsp != "MyDocument:":
            roots.append((tr("modules.quickfix.497"), fsp + "\\WeChat Files"))
        # 微信 4.x 把“文件保存位置”记在 %APPDATA%\Tencent\xwechat\config\*.ini 里，内容就是一个文件夹路径
        cfg = be.expand("%APPDATA%") + "\\Tencent\\xwechat\\config"
        try:
            for f in os.listdir(be.host_path(cfg)):
                if f.lower().endswith(".ini"):
                    raw = open(be.host_path(cfg + "\\" + f), "rb").read(1024)
                    for enc in ("utf-8", "gbk"):
                        try:
                            t = raw.decode(enc).strip().strip("\0")
                            break
                        except UnicodeDecodeError:
                            t = ""
                    if re.match(r"^[A-Za-z]:\\", t):
                        roots.append((tr("modules.quickfix.497"), t.rstrip("\\") + "\\xwechat_files"))
        except OSError:
            pass
        roots += [(tr("modules.quickfix.497"), docs + "\\WeChat Files"), (tr("modules.quickfix.497"), docs + "\\xwechat_files"), ("QQ", docs + "\\Tencent Files"),
                  (tr("modules.quickfix.498"), docs + "\\WXWork")]
        line = time.strftime("%Y-%m", time.localtime(time.time() - 183 * 86400))
        res = {}
        seen = set()
        for app, root in roots:
            hr = be.host_path(root)
            if not os.path.isdir(hr) or hr in seen:
                continue
            seen.add(hr)
            r = res.setdefault(app, {"cache": [], "old": [], "cache_size": 0, "old_size": 0, "total": 0, "root": root})
            stack = [(hr, 0, "")]
            while stack:
                d, depth, media = stack.pop()
                try:
                    ents = list(os.scandir(d))
                except OSError:
                    continue
                for e in ents:
                    if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                        try:
                            r["total"] += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
                        continue
                    nm = e.name
                    low = nm.lower()
                    if low in ("cache", "temp", "applet", "crashreport", "log", "logs"):
                        sz = self._dsize(e.path)
                        r["cache"].append(e.path)
                        r["cache_size"] += sz
                        r["total"] += sz
                    elif re.fullmatch(r"\d{4}-\d{2}", nm) and media and nm < line:
                        sz = self._dsize(e.path)
                        r["old"].append(e.path)
                        r["old_size"] += sz
                        r["total"] += sz
                    elif depth < 6:
                        m = media or (low if low in ("image", "img", "pic", "thumb", "video", "videos", "msgattach", "attach") else "")
                        stack.append((e.path, depth + 1, m))
        return res

    @staticmethod
    def _dsize(p):
        tot = 0
        for root, _, files, _ in _walk(p):
            for f in files:
                try:
                    tot += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        return tot

    def _c_imclean(self, out, _):
        be = self.be
        res = self._im_scan()
        if not res:
            out["lines"].append(_ok(tr("modules.quickfix.499")))
            out["can_fix"] = False
            return
        running = {_exe(p) for p in be.running_exes()} & IM_RUN
        names = tr("modules.quickfix.108").join(dict.fromkeys({"wechat.exe": tr("modules.quickfix.497"), "weixin.exe": tr("modules.quickfix.497"), "qq.exe": "QQ", "wxwork.exe": tr("modules.quickfix.498")}[x]
                                         for x in sorted(running)))
        for app, r in res.items():
            out["lines"].append(_info(tr("modules.quickfix.500", app, human_size(r['total']), r['root'])))
            out["lines"].append(_info(tr("modules.quickfix.501", human_size(r['cache_size']))))
            out["lines"].append(_info(tr("modules.quickfix.502", human_size(r['old_size']))))
        cs = sum(r["cache_size"] for r in res.values())
        os_ = sum(r["old_size"] for r in res.values())
        if running:
            out["can_fix"] = False
            out["blocked"] = (tr("modules.quickfix.503", names, names, names))
        self._opt(out, "cache", tr("modules.quickfix.504", human_size(cs)), on=cs > 0, disabled=not cs)
        self._opt(out, "old", tr("modules.quickfix.505", human_size(os_)), on=False, disabled=not os_,
                  note=tr("modules.quickfix.506"))
        out["fix_label"] = tr("modules.quickfix.507")

    def _f_imclean(self, o, _):
        be = self.be
        if {_exe(p) for p in be.running_exes()} & IM_RUN:
            raise RuntimeError(tr("modules.quickfix.508"))
        res = self._im_scan()
        freed = 0
        if "cache" in o:
            for r in res.values():
                for d in r["cache"]:
                    sz = self._dsize(d)
                    for e in os.scandir(d):
                        try:
                            if e.is_dir(follow_symlinks=False) and not e.is_symlink():
                                shutil.rmtree(e.path, ignore_errors=True)
                            else:
                                os.remove(e.path)
                        except OSError:
                            pass
                    freed += sz - self._dsize(d)
        if "old" in o:
            for r in res.values():
                for d in r["old"]:
                    sz = self._dsize(d)
                    try:
                        be.recycle(be.win_path(d))
                        freed += sz
                    except Exception:  # noqa: BLE001
                        pass
        return tr("modules.quickfix.509", human_size(freed))

    # ================= 桌面整理 =================
    def _desk(self):
        be = self.be
        d = be.expand(str(be.reg_get(USF, "Desktop", "%USERPROFILE%\\Desktop")))
        groups = {k: [] for k, _ in DESK_TYPES}
        groups[tr("modules.quickfix.510")] = []
        hd = be.host_path(d)
        try:
            ents = list(os.scandir(hd))
        except OSError:
            return d, groups
        for e in ents:
            if not e.is_file(follow_symlinks=False):
                continue
            ext = os.path.splitext(e.name)[1].lower()
            if ext in DESK_KEEP or e.name.startswith("~$") or e.name.lower() == "desktop.ini":
                continue
            cat = next((k for k, exts in DESK_TYPES if ext in exts), tr("modules.quickfix.510"))
            groups[cat].append(e.name)
        return d, groups

    def _c_desktop(self, out, _):
        d, groups = self._desk()
        n = sum(len(v) for v in groups.values())
        if not n:
            out["lines"].append(_ok(tr("modules.quickfix.511")))
            out["can_fix"] = False
            return
        out["lines"].append(_info(tr("modules.quickfix.512", n) + tr("modules.quickfix.108").join(tr("modules.quickfix.513", k, len(v)) for k, v in groups.items() if v)))
        out["lines"].append(_info(tr("modules.quickfix.514")))
        for k, v in groups.items():
            if v:
                self._opt(out, f"cat:{k}", tr("modules.quickfix.515", k, len(v)), on=k not in (tr("modules.quickfix.95"),),
                          note=tr("modules.quickfix.516") if k == tr("modules.quickfix.95") else "")
        out["fix_label"] = tr("modules.quickfix.517")

    def _f_desktop(self, o, _):
        be = self.be
        d, groups = self._desk()
        moves = []
        for k, names in groups.items():
            if f"cat:{k}" not in o:
                continue
            dst_dir = tr("modules.quickfix.518", d, k)
            os.makedirs(be.host_path(dst_dir), exist_ok=True)
            for nm in names:
                b, e = os.path.splitext(nm)
                tgt, i = f"{dst_dir}\\{nm}", 2
                while os.path.exists(be.host_path(tgt)):
                    tgt, i = f"{dst_dir}\\{b} ({i}){e}", i + 1
                try:
                    os.replace(be.host_path(f"{d}\\{nm}"), be.host_path(tgt))
                    moves.append([f"{d}\\{nm}", tgt])
                except OSError:
                    pass
        self._remember("desktop")
        snaps = self._snaps()
        snaps["desktop"]["extra"].setdefault("moves", []).extend(moves)
        self._save_snaps(snaps)
        return tr("modules.quickfix.519", len(moves))

    # ================= 网速测试 =================
    def _c_speedtest(self, out, _):
        out["lines"].append(_info(tr("modules.quickfix.520")))
        out["fix_label"] = tr("modules.quickfix.521")

    def _f_speedtest(self, o, _):
        r = self.be.net_speed(8.0)
        lat = tr("modules.quickfix.108").join(tr("modules.quickfix.522", k, v) if v is not None else tr("modules.quickfix.523", k) for k, v in r["latency"].items())
        if not r.get("mbps"):
            raise RuntimeError(tr("modules.quickfix.524") + lat)
        m = r["mbps"]
        level = (tr("modules.quickfix.525") if m >= 300 else tr("modules.quickfix.526") if m >= 50 else
                 tr("modules.quickfix.527") if m >= 10 else tr("modules.quickfix.528"))
        return (tr("modules.quickfix.529", m, m / 8, level, int(round(m / 50) * 50) or int(m), lat, r['src'], r['secs'], human_size(r['bytes'])))

    # ================= 定时关机 =================
    def _tfile(self):
        return os.path.join(self.data_dir, "定时关机.json")

    def _c_shuttimer(self, out, _):
        at = None
        try:
            with open(self._tfile(), encoding="utf-8") as f:
                at = json.load(f).get("at")
        except (OSError, ValueError):
            pass
        if at and at > time.time():
            out["lines"].append(_info(tr("modules.quickfix.531") + time.strftime("%H:%M", time.localtime(at)) + tr("modules.quickfix.532")))
            self._opt(out, "cancel", tr("modules.quickfix.533"), radio=True)
        else:
            out["lines"].append(_info(tr("modules.quickfix.534")))
        for m, t in ((30, tr("modules.quickfix.535")), (60, tr("modules.quickfix.536")), (120, tr("modules.quickfix.537")), (180, tr("modules.quickfix.538"))):
            self._opt(out, f"m:{m}", tr("modules.quickfix.539", t), on=False, radio=True)
        now = time.localtime()
        for hh in (22, 23, 0):
            tgt = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hh, 0, 0, 0, 0, -1))
            if tgt <= time.time():
                tgt += 86400
            if hh:
                day = tr("modules.quickfix.540") if time.localtime(tgt).tm_mday == now.tm_mday else tr("modules.quickfix.541")
                label = tr("modules.quickfix.542", day, hh)
            else:
                label = tr("modules.quickfix.543")
            self._opt(out, f"at:{int(tgt)}", label, on=False, radio=True)
        out["lines"].append(_info(tr("modules.quickfix.544")))
        out["fix_label"] = tr("modules.quickfix.545")

    def _f_shuttimer(self, o, _):
        be = self.be
        x = next(iter(o), None)
        if not x:
            return tr("modules.quickfix.408")
        try:
            be.shutdown_cancel()
        except Exception:  # noqa: BLE001
            pass
        if x == "cancel":
            try:
                os.remove(self._tfile())
            except OSError:
                pass
            return tr("modules.quickfix.546")
        at = time.time() + int(x[2:]) * 60 if x.startswith("m:") else int(x[3:])
        be.shutdown_in(max(60, int(at - time.time())))
        os.makedirs(self.data_dir, exist_ok=True)
        with open(self._tfile(), "w", encoding="utf-8") as f:
            json.dump({"at": at}, f)
        return tr("modules.quickfix.547") + time.strftime("%H:%M", time.localtime(at)) + tr("modules.quickfix.548")

    # ================= 弹窗是谁弹的 =================
    def _blocked(self):
        be = self.be
        out = []
        for k in be.reg_subkeys(IFEO):
            if str(be.reg_get(f"{IFEO}\\{k}", "Debugger", "")) == BLOCK_MARK:
                out.append(k)
        return out

    def _c_popup(self, out, _):
        be = self.be
        wins = be.top_windows()
        seen = set()
        for w in wins:
            n = w["name"].lower()
            if n in SYS_PROCS or n in seen or "windows\\system32" in w["exe"].lower() or "windowsapps" in w["exe"].lower():
                continue
            seen.add(n)
            out["lines"].append(_info(tr("modules.quickfix.549", w['title'][:40], w['name'], w['exe'])))
            if n in NO_BLOCK:
                continue
            self._opt(out, f"block:{w['name']}", tr("modules.quickfix.550", w['name']), on=False,
                      note=tr("modules.quickfix.551"))
        if not seen:
            out["lines"].append(_info(tr("modules.quickfix.552")))
        for b in self._blocked():
            out["lines"].append(_ok(tr("modules.quickfix.553", b)))
            self._opt(out, f"unblock:{b}", tr("modules.quickfix.554", b), on=False)
        out["lines"].append(_info(tr("modules.quickfix.555")))
        out["lines"].append(_info(tr("modules.quickfix.556")))
        out["fix_label"] = tr("modules.quickfix.557")
        if not out["opts"]:
            out["can_fix"] = False

    def _f_popup(self, o, _):
        be = self.be
        names = [x[6:] for x in o if x.startswith("block:")]
        bad = [n for n in names if n.lower() in NO_BLOCK]
        if bad:
            raise RuntimeError(tr("modules.quickfix.558") + tr("modules.quickfix.108").join(bad))
        self._remember("popup", [(f"{IFEO}\\{n}", "Debugger") for n in names])
        for n in names:
            be.reg_set(f"{IFEO}\\{n}", "Debugger", REG_SZ, BLOCK_MARK)
        for x in o:
            if x.startswith("unblock:"):
                be.reg_delete_value(f"{IFEO}\\{x[8:]}", "Debugger")
        for n in names:
            for w in be.top_windows():
                if w["name"].lower() == n.lower():
                    try:
                        be.end_process(w["pid"])
                    except Exception:  # noqa: BLE001
                        pass
        return tr("modules.quickfix.559") + (tr("modules.quickfix.560", tr("modules.quickfix.108").join(names)) if names else "")
