"""屏幕与电源：多久关屏幕、多久睡眠、多久关硬盘、多久休眠，以及屏幕保护。

改的就是 Windows 自己的设置（powercfg 和“屏幕保护程序设置”用的同一处），不另做一套；
第一次改之前把原来的值存一份，随时能“恢复原来的设置”。
"""
from __future__ import annotations

from ..i18n import tr

import json
import os
import time

from ..backend.base import Backend, REG_SZ

DESK = "HKCU\\Control Panel\\Desktop"
ITEMS = [("video", tr("modules.power.1")), ("standby", tr("modules.power.2")), ("disk", tr("modules.power.3")), ("hibernate", tr("modules.power.4"))]
# 界面上可选的时间（分钟）；0 = 从不
CHOICES = [1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 120, 180, 300, 0]
# 一键方案（分钟）：(关屏幕, 睡眠, 关硬盘)
PRESETS = {
    "save": (tr("modules.power.5"), {"video": (5, 3), "standby": (15, 10), "disk": (10, 5)}),
    "normal": (tr("modules.power.6"), {"video": (10, 5), "standby": (30, 15), "disk": (20, 10)}),
    "never": (tr("modules.power.7"), {"video": (0, 0), "standby": (0, 0), "disk": (0, 0)}),
}
SAVERS = [("scrnsave.scr", tr("modules.power.8")), ("Bubbles.scr", tr("modules.power.9")), ("Mystify.scr", tr("modules.power.10")), ("Ribbons.scr", tr("modules.power.11")),
          ("ssText3d.scr", tr("modules.power.12"))]


class PowerSettings:
    def __init__(self, be: Backend, data_dir: str):
        self.be = be
        self.file = os.path.join(data_dir, "备份", "屏幕与电源_原来的设置.json")

    # ---------- 读 ----------
    def get(self) -> dict:
        p = self.be.power_get()
        v = {k.lower(): d for k, (_, d) in self.be.reg_values(DESK).items()}
        exe = str(v.get("scrnsave.exe") or "")
        savers = [{"file": f, "name": n} for f, n in SAVERS
                  if self.be.exists(f"%WINDIR%\\System32\\{f}")]
        return {
            "battery": self.be.has_battery(),
            "items": [{"id": k, "name": n, "ac": None if p.get(k) is None else p[k][0] // 60,
                       "dc": None if p.get(k) is None else p[k][1] // 60} for k, n in ITEMS],
            "choices": CHOICES,
            "presets": [{"id": k, "name": n} for k, (n, _) in PRESETS.items()],
            "screensaver": {"active": str(v.get("screensaveactive", "0")) == "1" and bool(exe),
                            "minutes": max(1, int(str(v.get("screensavetimeout") or "600")) // 60),
                            "secure": str(v.get("screensaverissecure", "0")) == "1",
                            "file": os.path.basename(exe) if exe else "", "savers": savers},
            "has_backup": os.path.exists(self.file),
        }

    # ---------- 改 ----------
    def _snapshot(self):
        """第一次改之前，把原来的值存下来（以后再改不覆盖，保证能回到最初的样子）。"""
        if os.path.exists(self.file):
            return
        v = {k: d for k, (_, d) in self.be.reg_values(DESK).items()}
        snap = {"time": time.strftime("%Y-%m-%d %H:%M"), "power": {k: list(x) if x else None
                                                                   for k, x in self.be.power_get().items()},
                "desk": {k: v.get(k) for k in ("ScreenSaveActive", "ScreenSaveTimeOut", "ScreenSaverIsSecure",
                                               "SCRNSAVE.EXE")}}
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=1)

    def set(self, item: str, ac_min, dc_min) -> None:
        if item not in dict(ITEMS):
            raise ValueError(item)
        self._snapshot()
        self.be.power_set(item, None if ac_min is None else int(ac_min) * 60,
                          None if dc_min is None else int(dc_min) * 60)

    def preset(self, pid: str) -> None:
        self._snapshot()
        for item, (ac, dc) in PRESETS[pid][1].items():
            self.be.power_set(item, ac * 60, dc * 60)

    def set_screensaver(self, active: bool, minutes: int, secure: bool, file: str = "") -> None:
        self._snapshot()
        names = {f for f, _ in SAVERS}
        cur = str(self.be.reg_get(DESK, "SCRNSAVE.EXE", "") or "")
        if file and file not in names:
            raise ValueError(tr("modules.power.15"))
        if active:
            exe = self.be.expand(f"%WINDIR%\\System32\\{file}") if file else (cur or self.be.expand(
                "%WINDIR%\\System32\\scrnsave.scr"))
            self.be.reg_set(DESK, "SCRNSAVE.EXE", REG_SZ, exe)
        minutes = max(1, min(int(minutes), 999))
        self.be.reg_set(DESK, "ScreenSaveActive", REG_SZ, "1" if active else "0")
        self.be.reg_set(DESK, "ScreenSaveTimeOut", REG_SZ, str(minutes * 60))
        self.be.reg_set(DESK, "ScreenSaverIsSecure", REG_SZ, "1" if secure else "0")
        self.be.apply_screensaver(bool(active), minutes * 60, bool(secure))

    def preview(self, file: str) -> None:
        if file not in {f for f, _ in SAVERS}:
            raise ValueError(tr("modules.power.16"))
        self.be.preview_screensaver(self.be.expand(f"%WINDIR%\\System32\\{file}"))

    def restore(self) -> bool:
        if not os.path.exists(self.file):
            return False
        with open(self.file, encoding="utf-8") as f:
            snap = json.load(f)
        for k, x in snap["power"].items():
            if x:
                self.be.power_set(k, x[0], x[1])
        for k, d in snap["desk"].items():
            if d is None:
                try:
                    self.be.reg_delete_value(DESK, k)
                except Exception:  # noqa: BLE001
                    pass
            else:
                self.be.reg_set(DESK, k, REG_SZ, str(d))
        d = snap["desk"]
        self.be.apply_screensaver(str(d.get("ScreenSaveActive")) == "1", int(str(d.get("ScreenSaveTimeOut") or 600)),
                                  str(d.get("ScreenSaverIsSecure")) == "1")
        os.remove(self.file)
        return True
