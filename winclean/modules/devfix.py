"""声音、摄像头、打印机的常见故障：扫描 → 列出问题 → 勾选修复（和断网急救一样的用法）。

声音：音频服务停了/被禁用、默认扬声器或麦克风被静音/音量是 0、声卡被禁用、
      隐私设置里不让程序用麦克风、没有可用的扬声器/麦克风（只提示）。
摄像头：隐私设置里不让程序用摄像头、摄像头在设备管理器里被禁用、找不到摄像头（只提示），
      另外列出最近用过摄像头/麦克风的程序，正在用的标出来。
打印机：打印服务停了/被禁用、打印机“脱机使用”、队列里有卡住的任务、没有默认打印机（只提示）、
      Windows 自动切换默认打印机（默认不勾选）。
改注册表前先备份；设备、服务、音量这类改动都是“改回正常值”，不会弄坏什么。
"""
from __future__ import annotations

from ..i18n import tr

import re
import time

from ..backend.base import Backend, REG_DWORD, REG_SZ
from ..common import Finding, RegBackup
from .. import progress

SVC_KEY = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
CONSENT = "Software\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore"
POLICY_APP = "HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\AppPrivacy"
WIN_NT = "HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Windows"


def _svc_findings(be, module, svcs, on_demand=False):
    """on_demand：这个服务平时本来就是停着的、用到时才自动启动，所以只在“被禁用”时才算问题。"""
    out = []
    for name, title in svcs:
        start = be.reg_get(f"{SVC_KEY}\\{name}", "Start", None)
        state = be.service_state(name)
        if state == "missing":
            continue
        if start == 4:
            out.append(Finding(module, tr("modules.devfix.1"), tr("modules.devfix.2", title, name),
                               tr("modules.devfix.3"), name, risk="low", extra={"kind": "svc", "svc": name}))
        elif state != "running" and not on_demand:
            out.append(Finding(module, tr("modules.devfix.4"), tr("modules.devfix.5", title, name), tr("modules.devfix.6"), name,
                               risk="low", extra={"kind": "svc", "svc": name}))
    return out


def _consent_findings(be, module, cap, label):
    """隐私设置里“允许程序使用麦克风/摄像头”被关了。"""
    out = []
    for root, who, risk in (("HKLM", tr("modules.devfix.7"), "low"), ("HKCU", tr("modules.devfix.8"), "low")):
        key = f"{root}\\{CONSENT}\\{cap}"
        if str(be.reg_get(key, "Value", "") or "").lower() == "deny":
            out.append(Finding(module, tr("modules.devfix.9"), tr("modules.devfix.10", who, label),
                               tr("modules.devfix.11", label) +
                               (tr("modules.devfix.12") if root == "HKLM" else ""), key, value="Value", risk=risk,
                               extra={"kind": "consent"}))
    key = f"HKCU\\{CONSENT}\\{cap}\\NonPackaged"
    if str(be.reg_get(key, "Value", "") or "").lower() == "deny":
        out.append(Finding(module, tr("modules.devfix.9"), tr("modules.devfix.13", label),
                           tr("modules.devfix.14", label), key, value="Value",
                           risk="low", extra={"kind": "consent"}))
    pol = {"microphone": "LetAppsAccessMicrophone", "webcam": "LetAppsAccessCamera"}[cap]
    if be.reg_get(POLICY_APP, pol, None) == 2:
        out.append(Finding(module, tr("modules.devfix.15"), tr("modules.devfix.16", label),
                           tr("modules.devfix.17"), POLICY_APP, value=pol, risk="high", selected=False,
                           extra={"kind": "info", "fixable": False}))
    return out


def _pnp_findings(be, module, classes, what):
    out = []
    for d in be.pnp_devices(classes):
        if d["status"] == "disabled":
            out.append(Finding(module, tr("modules.devfix.18"), tr("modules.devfix.19", what, d['name']),
                               tr("modules.devfix.20"), d["id"], risk="low", extra={"kind": "pnp", "id": d["id"]}))
        elif d["status"] == "error":
            out.append(Finding(module, tr("modules.devfix.21"), tr("modules.devfix.22", what, d['name'], d['code']),
                               tr("modules.devfix.23"), d["id"],
                               risk="medium", selected=False, extra={"kind": "info", "fixable": False}))
    return out


class _Base:
    name = ""

    def __init__(self, be: Backend):
        self.be = be

    def _fix_common(self, f, backup):
        be, k = self.be, f.extra.get("kind")
        if k == "svc":
            if be.reg_get(f"{SVC_KEY}\\{f.extra['svc']}", "Start", None) == 4:
                be.set_service_start(f.extra["svc"], 2)
            be.start_service(f.extra["svc"])
            return tr("modules.devfix.24", f.extra['svc'])
        if k == "consent":
            backup.add_value(f.target, f.value)
            be.reg_set(f.target, "Value", REG_SZ, "Allow")
            return tr("modules.devfix.26", f.title.replace(tr("modules.devfix.25"), '').strip())
        if k == "pnp":
            be.pnp_enable(f.extra["id"])
            return tr("modules.devfix.27", f.title)
        return None

    def fix(self, findings, backup_dir) -> dict:
        sel = [f for f in findings if f.selected and f.module == self.name and f.extra.get("fixable") is not False]
        bk = RegBackup(self.be, backup_dir)
        done, errors, steps = 0, [], []
        for f in progress.track(sel, tr("modules.devfix.28"), lambda f: f.title):
            try:
                msg = self._fix_common(f, bk) or self._fix(f, bk)
                if msg:
                    steps.append(msg)
                done += 1
            except PermissionError:
                errors.append(tr("modules.devfix.29", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.devfix.30", f.title, e))
        return {"done": done, "errors": errors, "steps": steps, "backup": bk.write()}

    def _fix(self, f, backup):
        raise NotImplementedError


# ---------- 声音 ----------
class SoundFix(_Base):
    name = "sound"

    def status(self):
        return {"devices": self.be.audio_devices()}

    def scan(self) -> list[Finding]:
        be = self.be
        progress.set_text(tr("modules.devfix.31"))
        out = _svc_findings(be, "sound", [("Audiosrv", tr("modules.devfix.32")), ("AudioEndpointBuilder", tr("modules.devfix.33"))])
        progress.set_text(tr("modules.devfix.34"))
        out += _pnp_findings(be, "sound", ["MEDIA", "AudioEndpoint"], tr("modules.devfix.35"))
        progress.set_text(tr("modules.devfix.36"))
        try:
            devs = be.audio_devices()
        except Exception:  # noqa: BLE001  音频服务停了时读不到，先修服务
            devs = []
        for flow, what, want in (("render", tr("modules.devfix.37"), 0.5), ("capture", tr("modules.devfix.38"), 0.8)):
            act = [d for d in devs if d["flow"] == flow and d["state"] == "active"]
            dis = [d for d in devs if d["flow"] == flow and d["state"] == "disabled"]
            if not act and not any(f.extra.get("kind") == "svc" for f in out):
                tip = (tr("modules.devfix.39", len(dis), what) if dis else
                       tr("modules.devfix.40"))
                out.append(Finding("sound", tr("modules.devfix.41"), tr("modules.devfix.42", what), tip, flow, risk="high",
                                   selected=False, extra={"kind": "info", "fixable": False, "open": "sound"}))
            for d in act:
                if not d["default"]:
                    continue
                if d["muted"]:
                    out.append(Finding("sound", tr("modules.devfix.43"), tr("modules.devfix.44", what, d['name']), tr("modules.devfix.45"), d["id"],
                                       risk="low", extra={"kind": "unmute", "id": d["id"]}))
                if d["volume"] is not None and d["volume"] < 0.05:
                    out.append(Finding("sound", tr("modules.devfix.46"), tr("modules.devfix.47", what, d['name'], round(d['volume'] * 100)),
                                       tr("modules.devfix.48", int(want * 100)), d["id"], risk="low",
                                       extra={"kind": "volume", "id": d["id"], "to": want}))
        progress.set_text(tr("modules.devfix.49"))
        out += _consent_findings(be, "sound", "microphone", tr("modules.devfix.50"))
        return out

    def _fix(self, f, backup):
        k = f.extra.get("kind")
        if k == "unmute":
            self.be.audio_set(f.extra["id"], mute=False)
            return tr("modules.devfix.51")
        if k == "volume":
            self.be.audio_set(f.extra["id"], volume=f.extra["to"])
            return tr("modules.devfix.52", int(f.extra['to'] * 100))
        raise ValueError(tr("modules.devfix.53"))


# ---------- 摄像头 ----------
def _filetime(v) -> float:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return 0.0
    return v / 1e7 - 11644473600 if v > 0 else 0.0


class CameraFix(_Base):
    name = "camera"

    def scan(self) -> list[Finding]:
        be = self.be
        progress.set_text(tr("modules.devfix.54"))
        cams = be.pnp_devices(["Camera", "Image"])
        out = _pnp_findings(be, "camera", ["Camera", "Image"], tr("modules.devfix.55"))
        if not cams:
            out.append(Finding("camera", tr("modules.devfix.56"), tr("modules.devfix.57"),
                               tr("modules.devfix.58"), "",
                               risk="high", selected=False, extra={"kind": "info", "fixable": False}))
        out += _svc_findings(be, "camera", [("FrameServer", tr("modules.devfix.59"))], on_demand=True) if cams else []
        progress.set_text(tr("modules.devfix.60"))
        out += _consent_findings(be, "camera", "webcam", tr("modules.devfix.55"))
        return out

    def _fix(self, f, backup):
        raise ValueError(tr("modules.devfix.53"))

    def usage(self) -> dict:
        """最近用过摄像头、麦克风的程序（Windows 自己记的），正在用的标出来。只看不改。"""
        be, res = self.be, {}
        for cap in ("webcam", "microphone"):
            rows = []
            base = f"HKCU\\{CONSENT}\\{cap}"
            subs = [(sk, f"{base}\\{sk}") for sk in be.reg_subkeys(base) if sk != "NonPackaged"]
            subs += [(sk, f"{base}\\NonPackaged\\{sk}") for sk in be.reg_subkeys(f"{base}\\NonPackaged")]
            for sk, key in subs:
                v = {k.lower(): d for k, (_, d) in be.reg_values(key).items()}
                start, stop = _filetime(v.get("lastusedtimestart")), _filetime(v.get("lastusedtimestop"))
                if not start:
                    continue
                name = sk.replace("#", "\\").rsplit("\\", 1)[-1]
                if "_" in name and "\\" not in sk.replace("#", "\\"):
                    name = name.split("_")[0].split(".")[-1]  # 应用商店的应用：Microsoft.WindowsCamera_8wekyb… → WindowsCamera
                rows.append({"name": name, "path": sk.replace("#", "\\") if "#" in sk else "",
                             "in_use": start > 0 and not stop,
                             "last": time.strftime("%Y-%m-%d %H:%M", time.localtime(max(start, stop)))})
            rows.sort(key=lambda r: (r["in_use"], r["last"]), reverse=True)  # 正在用的在前，其余最近的在前
            res[cap] = rows
            allow = {}
            for who, key in (("all", f"HKLM\\{CONSENT}\\{cap}"), ("me", base), ("desktop", f"{base}\\NonPackaged")):
                allow[who] = str(be.reg_get(key, "Value", "Allow") or "Allow").lower() != "deny"
            res[cap + "_allow"] = allow
        res["devices"] = be.pnp_devices(["Camera", "Image"])
        return res

    def set_access(self, cap: str, who: str, allow: bool, backup_dir: str) -> str:
        """摄像头/麦克风总开关：me=你的账户里所有程序、desktop=桌面程序。改前备份。"""
        if cap not in ("webcam", "microphone") or who not in ("me", "desktop"):
            raise ValueError(tr("modules.devfix.61"))
        key = f"HKCU\\{CONSENT}\\{cap}" + ("\\NonPackaged" if who == "desktop" else "")
        bk = RegBackup(self.be, backup_dir)
        bk.add_value(key, "Value")
        path = bk.write()
        self.be.reg_set(key, "Value", REG_SZ, "Allow" if allow else "Deny")
        return path


# ---------- 打印机 ----------
class PrinterFix(_Base):
    name = "printer"

    def status(self):
        return {"printers": self.be.printers(),
                "auto_default": self.be.reg_get(WIN_NT, "LegacyDefaultPrinterMode", 0) != 1}

    def scan(self) -> list[Finding]:
        be = self.be
        progress.set_text(tr("modules.devfix.62"))
        out = _svc_findings(be, "printer", [("Spooler", tr("modules.devfix.63"))])
        if out:
            return out  # 打印服务没开时读不到打印机，先修服务
        progress.set_text(tr("modules.devfix.64"))
        ps = be.printers()
        real = [p for p in ps if not p["port"].upper().startswith(("PORTPROMPT", "NUL", "XPS", "ONENOTE", "SHRFAX"))
                and "VIRTUAL" not in p["port"].upper() and not re.search(r"PDF|XPS|OneNote|Fax", p["name"], re.I)]
        for p in ps:
            if p["offline"]:
                out.append(Finding("printer", tr("modules.devfix.65"), tr("modules.devfix.66", p['name']),
                                   tr("modules.devfix.67"), p["name"], risk="low",
                                   extra={"kind": "online", "printer": p["name"]}))
        stuck = [p for p in ps if p["jobs"]]
        if stuck:
            n = sum(p["jobs"] for p in stuck)
            out.append(Finding("printer", tr("modules.devfix.68"), tr("modules.devfix.70", n, tr("modules.devfix.69").join(p['name'] for p in stuck)),
                               tr("modules.devfix.71"),
                               "spool", risk="medium", selected=False, extra={"kind": "spool"}))
        if real and not any(p["default"] for p in ps):
            out.append(Finding("printer", tr("modules.devfix.72"), tr("modules.devfix.73"),
                               tr("modules.devfix.74"), "", risk="low", selected=False,
                               extra={"kind": "info", "fixable": False}))
        if be.reg_get(WIN_NT, "LegacyDefaultPrinterMode", 0) != 1 and len(real) > 1:
            out.append(Finding("printer", tr("modules.devfix.75"), tr("modules.devfix.76"),
                               tr("modules.devfix.77"), WIN_NT,
                               value="LegacyDefaultPrinterMode", risk="low", selected=False,
                               extra={"kind": "legacy"}))
        return out

    def _fix(self, f, backup):
        k = f.extra.get("kind")
        if k == "online":
            self.be.printer_online(f.extra["printer"])
            return tr("modules.devfix.78", f.extra['printer'])
        if k == "spool":
            n = self.be.spool_clear()
            return tr("modules.devfix.79", n)
        if k == "legacy":
            backup.add_value(WIN_NT, "LegacyDefaultPrinterMode")
            self.be.reg_set(WIN_NT, "LegacyDefaultPrinterMode", REG_DWORD, 1)
            return tr("modules.devfix.80")
        raise ValueError(tr("modules.devfix.53"))
