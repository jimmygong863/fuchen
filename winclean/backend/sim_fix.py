"""模拟环境里的“各类小毛病修复”接口（状态放在 net["dev"]["fix"]）。"""
from __future__ import annotations

import copy
import os
import shutil

DEFAULT_FIX = {
    "procs": [{"pid": 4, "name": "System", "exe": ""}, {"pid": 812, "name": "svchost.exe", "exe": "C:\\Windows\\System32\\svchost.exe"},
              {"pid": 2400, "name": "explorer.exe", "exe": "C:\\Windows\\explorer.exe"},
              {"pid": 3100, "name": "ctfmon.exe", "exe": "C:\\Windows\\System32\\ctfmon.exe"}],
    "locks": {},            # 小写路径 -> [pid]
    "reboot_delete": [],
    "hotkeys_taken": [[1, 0x41]],   # Alt+A 被占
    "clip_owner": None,
    "appx": {"Microsoft.ScreenSketch": True},
    "time_offset": 0.4,
    "resynced": False,
    "wake": {"last": "唤醒源: 电源按钮", "armed": ["HID 键盘设备", "HID-compliant mouse", "Realtek PCIe GbE Family Controller"],
             "timers": "系统中没有活动的唤醒计时器。"},
    "rtcwake": 1,
    "net": [{"name": "家里的WiFi", "alias": "WLAN", "cat": "Public"}],
    "fw": {},               # 组名 -> True/False
    "radios": [{"kind": "Bluetooth", "state": "Off", "name": "蓝牙"}, {"kind": "WiFi", "state": "On", "name": "WLAN"}],
    "usb": [{"drive": "F:", "label": "我的U盘", "fs": "FAT32", "size": 16 << 30, "free": 8 << 30, "removable": True}],
    "ejected": [],
    "chkdsk": [],
    "bitlocker": [{"drive": "C:", "prot": 1, "conv": 1, "pct": 100, "rec": 1}],
    "bl_keys": {"C:": [{"id": "{1111-2222}", "key": "111111-222222-333333-444444-555555-666666-777777-888888"}]},
    "shell_restarts": 0,
    "schemes": [{"guid": "381b4222-f694-41f0-9685-ff5bb260df2e", "name": "平衡", "active": True},
                {"guid": "a1841308-3541-4fab-bc81-f71556f20b4a", "name": "节能", "active": False}],
    "battery": [{"name": "DELL 7FHHV", "maker": "SMP", "design": 54000, "full": 39000, "cycles": 412}],
    "problem_devs": [{"name": "PCI 简易通讯控制器", "cls": "", "code": 28, "id": "PCI\\VEN_8086&DEV_A2BA", "status": "Error"},
                     {"name": "Intel(R) Wireless Bluetooth", "cls": "Bluetooth", "code": 22, "id": "USB\\BT9", "status": "Error"}],
    "usage": [{"pid": 2400, "name": "explorer.exe", "exe": "C:\\Windows\\explorer.exe", "cpu": 1.2, "mem": 150 << 20},
              {"pid": 5000, "name": "chrome.exe", "exe": "C:\\Program Files\\Google\\Chrome\\chrome.exe", "cpu": 35.0, "mem": 1800 << 20},
              {"pid": 812, "name": "svchost.exe", "exe": "C:\\Windows\\System32\\svchost.exe", "cpu": 20.0, "mem": 90 << 20}],
    "windows": [{"pid": 5100, "title": "无响应的记事本", "name": "notepad.exe", "exe": "C:\\Windows\\notepad.exe", "hung": True},
                {"pid": 6200, "title": "今日热点", "name": "minipopup.exe", "exe": "C:\\Program Files\\FlashCenter\\minipopup.exe", "hung": False}],
    "shutdown_at": None,
    "ctfmon_started": 0,
}


class SimFixMixin:
    @property
    def fx(self):
        d = self.dev
        if "fix" not in d:
            d["fix"] = copy.deepcopy(DEFAULT_FIX)
            for n in ("bthserv", "W32Time", "LanmanServer", "LanmanWorkstation", "FDResPub", "fdPHost", "SSDPSRV",
                      "upnphost"):
                d["services"].setdefault(n, "running")
            for u in d["fix"]["usb"]:
                os.makedirs(self.host_path(u["drive"] + "\\"), exist_ok=True)
        return d["fix"]

    def file_info(self, path):
        return dict(self.fx.get("file_info", {}).get(path.lower(), {}))

    def processes(self):
        return [dict(p) for p in self.fx["procs"]]

    def proc_scan(self, tick=None):
        base = {"ppid": 0, "start": 0, "denied": False, "modules": [], "inmem": 0}
        return {"procs": [{**base, **p} for p in self.fx["procs"]], "hidden": [dict(h) for h in self.fx.get("hidden", [])]}

    def signature(self, path):
        return dict(self.fx.get("sigs", {}).get(path.lower(), {"state": "ok", "signer": ""}))

    def defender_scan(self, path):
        self._dlog(f"defender scan {path}")
        return self.fx.get("defender", "clean")

    def who_locks(self, paths):
        procs = {p["pid"]: p for p in self.fx["procs"]}
        out, seen = [], set()
        for path in paths:
            for pid in self.fx["locks"].get(path.lower(), []):
                if pid in seen or pid not in procs:
                    continue
                seen.add(pid)
                p = procs[pid]
                out.append({"pid": pid, "name": p["name"], "exe": p["exe"], "app": p["name"], "service": "",
                            "critical": p["name"].lower() in ("system", "svchost.exe")})
        return out

    def delete_on_reboot(self, path):
        self.fx["reboot_delete"].append(path)

    def delete_now(self, path):
        h = self.host_path(path)
        shutil.rmtree(h) if os.path.isdir(h) else os.remove(h)

    def get_attrs(self, path):
        return self.fx.setdefault("attrs", {}).get(path.lower(), 0x80 if os.path.exists(self.host_path(path)) else None)

    def clear_attrs(self, path, mask):
        a = self.fx.setdefault("attrs", {})
        if path.lower() in a:
            a[path.lower()] &= ~mask

    def hotkey_taken(self, mod, vk):
        return [mod, vk] in self.fx["hotkeys_taken"]

    def clipboard_owner(self):
        return self.fx["clip_owner"]

    def ctfmon_start(self):
        self.fx["ctfmon_started"] += 1
        if not any(p["name"] == "ctfmon.exe" for p in self.fx["procs"]):
            self.fx["procs"].append({"pid": 3101, "name": "ctfmon.exe", "exe": "C:\\Windows\\System32\\ctfmon.exe"})

    def running_exes(self):
        return [p["exe"].lower() for p in self.fx["procs"] if p["exe"]] + [x.lower() for x in self.net.get("running", [])]

    def restart_shell(self):
        self.fx["shell_restarts"] += 1

    def appx_installed(self, name):
        return self.fx["appx"].get(name, False)

    def time_offset(self, servers):
        return servers[0], self.fx["time_offset"]

    def time_resync(self, peers):
        self.fx["time_offset"] = 0.0
        self.fx["resynced"] = peers
        return True

    def wake_info(self):
        return copy.deepcopy(self.fx["wake"])

    def wake_set(self, name, on):
        armed = self.fx["wake"]["armed"]
        if on and name not in armed:
            armed.append(name)
        if not on and name in armed:
            armed.remove(name)

    def wake_timers_get(self):
        return self.fx["rtcwake"]

    def wake_timers_set(self, on):
        self.fx["rtcwake"] = 1 if on else 0

    def net_profiles(self):
        return copy.deepcopy(self.fx["net"])

    def set_net_category(self, alias, private):
        for n in self.fx["net"]:
            if n["alias"] == alias:
                n["cat"] = "Private" if private else "Public"

    def fw_group(self, group):
        on = self.fx["fw"].get(group, False)
        return {"total": 4, "on": 4 if on else 0}

    def fw_group_set(self, group, on):
        self.fx["fw"][group] = bool(on)

    def radios(self):
        return copy.deepcopy(self.fx["radios"])

    def radio_on(self, kind):
        for r in self.fx["radios"]:
            if r["kind"] == kind:
                r["state"] = "On"

    def removable_drives(self):
        return [dict(d) for d in self.fx["usb"] if d["drive"] not in self.fx["ejected"]]

    def close_explorer_windows(self, drive):
        return 1

    def eject(self, drive):
        if any(p["exe"].upper().startswith(drive.upper()) for p in self.fx["procs"]):
            return False
        self.fx["ejected"].append(drive)
        return True

    def chkdsk(self, drive):
        self.fx["chkdsk"].append(drive)
        return 1

    def bitlocker(self):
        return copy.deepcopy(self.fx["bitlocker"])

    def bitlocker_keys(self, drive):
        return copy.deepcopy(self.fx["bl_keys"].get(drive, []))

    def power_schemes(self):
        return copy.deepcopy(self.fx["schemes"])

    def power_scheme_set(self, guid):
        for x in self.fx["schemes"]:
            x["active"] = x["guid"] == guid

    def power_scheme_add(self, base_guid):
        g = "99999999-0000-0000-0000-" + base_guid[-12:]
        self.fx["schemes"].append({"guid": g, "name": "高性能", "active": False})
        return g

    def pc_info(self):
        return {"maker": "Dell Inc.", "model": "OptiPlex 7090", "ram_total": 16 << 30, "os": "Microsoft Windows 11 家庭中文版",
                "ver": "10.0.26100", "build": "26100", "arch": "64 位", "installed": "2024-03-01", "board": "Dell Inc. 0K240Y",
                "bios": "Dell Inc. 1.20.0", "cpu": [{"name": "Intel(R) Core(TM) i5-10500 CPU @ 3.10GHz", "cores": 6, "threads": 12, "mhz": 3101}],
                "ram": [{"size": 8 << 30, "speed": 2666, "maker": "Samsung"}, {"size": 8 << 30, "speed": 2666, "maker": "Samsung"}],
                "gpu": [{"name": "Intel(R) UHD Graphics 630", "ram": 1 << 30, "driver": "31.0.101.2111"}],
                "disk": [{"name": "SAMSUNG MZVLB512HBJQ", "type": "SSD", "bus": "NVMe", "size": 512 << 30, "health": "Healthy"},
                         {"name": "ST1000DM010", "type": "HDD", "bus": "SATA", "size": 1000 << 30, "health": "Warning"}],
                "mon": [{"name": "DELL P2419H"}]}

    def battery_report(self):
        return copy.deepcopy(self.fx["battery"])

    def problem_devices(self):
        return copy.deepcopy(self.fx["problem_devs"])

    def pnp_enable(self, instance_id):
        self.fx["problem_devs"] = [d for d in self.fx["problem_devs"] if d["id"] != instance_id]
        return super().pnp_enable(instance_id)

    def proc_usage(self, secs=1.0):
        live = {p["pid"] for p in self.fx["procs"]} | {u["pid"] for u in self.fx["usage"]}
        return [dict(u) for u in self.fx["usage"] if u["pid"] in live and u["pid"] not in self.fx.get("killed", [])]

    def top_windows(self):
        return [dict(x) for x in self.fx["windows"] if x["pid"] not in self.fx.get("killed", [])]

    def end_process(self, pid):
        if pid in {u["pid"] for u in self.fx["usage"]} | {x["pid"] for x in self.fx["windows"]} and \
                not any(p["pid"] == pid for p in self.fx["procs"]):
            u = next((x for x in self.fx["usage"] + self.fx["windows"] if x["pid"] == pid), None)
            if u and u["name"].lower() in ("svchost.exe",):
                raise RuntimeError(f"{u['name']} 是系统必需的程序，不能结束")
            self.fx.setdefault("killed", []).append(pid)
            return
        p = next((x for x in self.fx["procs"] if x["pid"] == pid), None)
        if p and p["name"].lower() in ("system", "svchost.exe", "csrss.exe") and not (":" in p["exe"] and not p["exe"].lower().startswith("c:\\windows\\")):
            raise RuntimeError(f"{p['name']} 是系统必需的程序，不能结束")
        self.fx["procs"] = [x for x in self.fx["procs"] if x["pid"] != pid]
        for k in list(self.fx["locks"]):
            self.fx["locks"][k] = [x for x in self.fx["locks"][k] if x != pid]
        self._dlog(f"kill {pid}")

    def shutdown_in(self, secs):
        self.fx["shutdown_at"] = secs

    def shutdown_cancel(self):
        self.fx["shutdown_at"] = None

    def net_speed(self, seconds=8.0):
        return {"latency": {"百度": 12, "腾讯": 15, "阿里": None}, "bytes": 120 << 20, "secs": 8.0, "src": "腾讯下载服务器",
                "mbps": 125.8}
