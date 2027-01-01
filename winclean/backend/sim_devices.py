"""模拟环境里的“设备和设置”（电源、屏保、声音、摄像头、打印机、显示器），状态存在 net["dev"] 里。"""
from __future__ import annotations

import copy
import os

DEFAULT_DEV = {
    "services": {"Audiosrv": "running", "AudioEndpointBuilder": "running", "Spooler": "running",
                 "FrameServer": "running"},
    "power": {"video": [600, 300], "standby": [1800, 900], "hibernate": [0, 0], "disk": [1200, 600]},
    "battery": False,
    "audio": [
        {"id": "{0.0.0.00000000}.{spk}", "name": "扬声器 (Realtek(R) Audio)", "flow": "render", "state": "active",
         "default": True, "muted": False, "volume": 0.5},
        {"id": "{0.0.1.00000000}.{mic}", "name": "麦克风 (Realtek(R) Audio)", "flow": "capture", "state": "active",
         "default": True, "muted": False, "volume": 0.8},
    ],
    "pnp": [
        {"name": "Integrated Camera", "cls": "Camera", "status": "ok", "id": "USB\\VID_0001&PID_0001\\1", "code": 0},
        {"name": "Realtek(R) Audio", "cls": "MEDIA", "status": "ok", "id": "HDAUDIO\\FUNC_01\\1", "code": 0},
    ],
    "printers": [
        {"name": "HP LaserJet 1020", "default": True, "offline": False, "status": 3, "error": 0, "port": "USB001",
         "jobs": 0},
        {"name": "Microsoft Print to PDF", "default": False, "offline": False, "status": 3, "error": 0,
         "port": "PORTPROMPT:", "jobs": 0},
    ],
    "spool_files": 0,
    "displays": [{"device": "\\\\.\\DISPLAY1", "name": "内置显示器", "primary": True, "w": 1920, "h": 1080, "hz": 60,
                  "native_w": 1920, "native_h": 1080, "scale": 125}],
    "display_mode": "internal",
    "wifi": [
        {"name": "家里的WiFi", "auth": "WPA2PSK", "key": "home12345678", "mode": "auto"},
        {"name": "公司-5G", "auth": "WPA2PSK", "key": "Work@2026", "mode": "auto"},
        {"name": "Hotel-Free", "auth": "open", "key": "", "mode": "auto"},
        {"name": "ChinaNet-3003", "auth": "WPA2PSK", "key": "abc;def\\1", "mode": "manual"},
    ],
    "wifi_now": "家里的WiFi",
    "hotspot": {"ok": True, "on": False, "ssid": "DESKTOP-拂尘 1234", "password": "12345678", "clients": 0, "max": 8,
                "band": "Auto"},
    "log": [],
}


class SimDevicesMixin:
    @property
    def dev(self):
        if "dev" not in self.net:
            self.net["dev"] = copy.deepcopy(DEFAULT_DEV)
        return self.net["dev"]

    def _dlog(self, msg):
        self.dev["log"].append(msg)

    def service_state(self, name):
        if name.lower() in self.net.get("stopped_services", []):
            return "stopped"
        return self.dev["services"].get(name, "missing")

    def power_get(self):
        return {k: tuple(v) if v else None for k, v in self.dev["power"].items()}

    def power_set(self, item, ac, dc):
        cur = list(self.dev["power"][item] or [0, 0])
        self.dev["power"][item] = [cur[0] if ac is None else int(ac), cur[1] if dc is None else int(dc)]
        self._dlog(f"power {item} {ac} {dc}")

    def has_battery(self):
        return self.dev["battery"]

    def apply_screensaver(self, active, timeout, secure):
        self._dlog(f"screensaver {active} {timeout} {secure}")

    def preview_screensaver(self, scr):
        self._dlog(f"preview {scr}")

    def audio_devices(self):
        return copy.deepcopy(self.dev["audio"])

    def audio_set(self, dev_id, mute=None, volume=None):
        for d in self.dev["audio"]:
            if d["id"] == dev_id:
                if mute is not None:
                    d["muted"] = bool(mute)
                if volume is not None:
                    d["volume"] = float(volume)
                return
        raise ValueError("没有这个设备")

    def pnp_devices(self, classes):
        cl = {c.lower() for c in classes}
        return [copy.deepcopy(d) for d in self.dev["pnp"] if d["cls"].lower() in cl]

    def pnp_enable(self, instance_id):
        for d in self.dev["pnp"]:
            if d["id"] == instance_id:
                d.update(status="ok", code=0)

    def printers(self):
        return copy.deepcopy(self.dev["printers"])

    def printer_default(self, name):
        for p in self.dev["printers"]:
            p["default"] = p["name"] == name

    def printer_online(self, name):
        for p in self.dev["printers"]:
            if p["name"] == name:
                p["offline"] = False

    def printer_test(self, name):
        self._dlog(f"test page {name}")

    def spool_clear(self):
        n = self.dev["spool_files"]
        self.dev["spool_files"] = 0
        for p in self.dev["printers"]:
            p["jobs"] = 0
            p["error"] = 0
        self._dlog("spool clear")
        return n

    def displays(self):
        return copy.deepcopy(self.dev["displays"])

    def display_set_res(self, device, width, height):
        for d in self.dev["displays"]:
            if d["device"] == device:
                d["w"], d["h"] = int(width), int(height)

    def display_switch(self, mode):
        self.dev["display_mode"] = mode
        self._dlog(f"displayswitch /{mode}")

    def cast_panel(self):
        self._dlog("cast panel")

    def fixed_drives(self):
        return sorted(f"{d}:" for d in os.listdir(self.root) if len(d) == 1 and d.isalpha()
                      and os.path.isdir(os.path.join(self.root, d)))

    def volume_fs(self, drive):
        img = os.path.join(self.root, ".ntfs", drive[0].upper() + ".img")
        if not os.path.exists(img):
            return "exFAT" if drive[0].upper() not in "CDE" else "NTFS"
        with open(img, "rb") as f:
            bs = f.read(512)
        if bs[3:11] == b"NTFS    ":
            return "NTFS"
        if bs[3:11] == b"EXFAT   ":
            return "exFAT"
        if bs[510:512] == b"\x55\xAA" and bs[0x52:0x57] == b"FAT32":
            return "FAT32"
        if bs[510:512] == b"\x55\xAA" and bs[0x36:0x39] == b"FAT":
            return "FAT"
        return ""          # 格式坏了

    def drive_usb(self, drive):
        return drive[0].upper() not in "CDE"

    def volume_size(self, drive):
        img = os.path.join(self.root, ".ntfs", drive[0].upper() + ".img")
        if not os.path.exists(img):
            raise RuntimeError(f"{drive} 盘读不了")
        return os.path.getsize(img)

    def volume_reader(self, drive):
        import contextlib
        img = os.path.join(self.root, ".ntfs", drive[0].upper() + ".img")
        if not os.path.exists(img):
            raise RuntimeError(f"{drive} 盘读不了（模拟环境里只有带映像的盘能扫）")

        @contextlib.contextmanager
        def cm():
            with open(img, "rb") as f:
                def read(off, n):
                    f.seek(off)
                    return f.read(n)
                yield read
        return cm()

    def target_drives(self):
        out = []
        for d in self.fixed_drives():
            if d != "C:":
                u = self.disk_usage(d)
                out.append({"drive": d, "free": u["free"], "total": u["total"]})
        return out

    def make_junction(self, link, target):
        os.symlink(self.host_path(target), self.host_path(link), target_is_directory=True)
        self._log(f"mklink /J {link} {target}")

    def is_junction(self, path):
        return os.path.islink(self.host_path(path))

    def remove_junction(self, path):
        os.unlink(self.host_path(path))

    def known_folder_apply(self, guid, path):
        self._log(f"SHSetKnownFolderPath {guid} {path}")

    def running_exes(self):
        return [p.lower() for p in self.net.get("running", [])]

    # ---------- WiFi 和热点 ----------
    def wifi_profiles_xml(self):
        from ..modules.wifi import make_profile_xml
        return [make_profile_xml(w["name"], w["auth"], w["key"], w["mode"]) for w in self.dev.setdefault("wifi", [])]

    def wifi_current(self):
        now = self.dev.get("wifi_now")
        return {"ssid": now, "profile": now, "signal": 88} if now else None

    def wifi_delete(self, name):
        self.dev["wifi"] = [w for w in self.dev["wifi"] if w["name"] != name]
        self._dlog(f"wlan delete {name}")

    def wifi_add(self, xml):
        from ..modules.wifi import parse_profile
        p = parse_profile(xml)
        self.dev["wifi"] = [w for w in self.dev["wifi"] if w["name"] != p["name"]]
        self.dev["wifi"].append({"name": p["name"], "auth": p["auth"], "key": p["key"], "mode": p["mode"]})
        self._dlog(f"wlan add {p['name']}")

    def hotspot_get(self):
        return dict(self.dev.setdefault("hotspot", dict(DEFAULT_DEV["hotspot"])))

    def hotspot_set(self, on):
        self.dev["hotspot"]["on"] = bool(on)
        self._dlog(f"hotspot {'on' if on else 'off'}")

    def hotspot_config(self, ssid, password):
        self.dev["hotspot"].update(ssid=ssid, password=password)

    def open_settings(self, name):
        from .win_devices import SETTINGS
        if name not in SETTINGS:
            raise ValueError(name)
        self._dlog(f"open settings {name}")
