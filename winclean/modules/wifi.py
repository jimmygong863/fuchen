"""WiFi 密码与热点：看存过的 WiFi 密码、扫码连、忘掉不用的（可找回）、开关电脑热点。

存过的 WiFi 用 `netsh wlan export profile key=clear` 导出成 XML 来读（和语言无关），读完马上删掉临时文件。
“上次连”的时间来自注册表 NetworkList\\Profiles 的 DateLastConnected。
忘掉之前先把这个 WiFi 的配置（含密码）存进 数据/备份/WiFi，随时能加回去。
"""
from __future__ import annotations

from ..i18n import tr

import datetime as _dt
import html
import json
import os
import re
import struct
import time
import xml.etree.ElementTree as ET

from ..backend.base import Backend
from . import qr

NL = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\NetworkList\\Profiles"
OLD_DAYS = 180
AUTH = {"open": tr("modules.wifi.1"), "WPA2PSK": "WPA2", "WPAPSK": "WPA", "WPA3SAE": "WPA3", "WPA2": tr("modules.wifi.2"),
        "WPA3ENT192": tr("modules.wifi.2"), "WPA": tr("modules.wifi.2"), "shared": tr("modules.wifi.3")}


def make_profile_xml(name, auth, key, mode="auto"):
    """生成 Windows 的 WiFi 配置 XML（模拟环境和测试用；真机用导出的原文）。"""
    e = html.escape
    sec = (f"<sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>{e(key)}</keyMaterial>"
           f"</sharedKey>") if key else ""
    enc = "none" if auth == "open" else "AES"
    return (f'<?xml version="1.0"?><WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
            f"<name>{e(name)}</name><SSIDConfig><SSID><name>{e(name)}</name></SSID></SSIDConfig>"
            f"<connectionType>ESS</connectionType><connectionMode>{mode}</connectionMode><MSM><security>"
            f"<authEncryption><authentication>{auth}</authentication><encryption>{enc}</encryption>"
            f"<useOneX>false</useOneX></authEncryption>{sec}</security></MSM></WLANProfile>")


def _strip(tag):
    return tag.rsplit("}", 1)[-1]


def parse_profile(xml: str) -> dict:
    root = ET.fromstring(xml.encode("utf-8") if isinstance(xml, str) else xml)
    vals = {}
    for el in root.iter():
        t = _strip(el.tag)
        if t not in vals:
            vals[t] = el.text or ""
    ssid = ""
    for el in root.iter():
        if _strip(el.tag) == "SSID":
            for ch in el:
                if _strip(ch.tag) == "name":
                    ssid = ch.text or ""
            if not ssid:
                for ch in el:
                    if _strip(ch.tag) == "hex" and ch.text:
                        try:
                            ssid = bytes.fromhex(ch.text).decode("utf-8", errors="replace")
                        except ValueError:
                            pass
            break
    return {"name": vals.get("name", ""), "ssid": ssid or vals.get("name", ""),
            "auth": vals.get("authentication", ""), "key": vals.get("keyMaterial", ""),
            "protected": vals.get("protected", "false").lower() == "true",
            "mode": vals.get("connectionMode", "auto")}


def qr_text(ssid: str, password: str, auth: str) -> str:
    """手机相机扫码连 WiFi 的标准格式：WIFI:T:WPA;S:名字;P:密码;;"""
    def esc(s):
        return re.sub(r'([\\;,:"])', r"\\\1", s)
    if not password:
        return f"WIFI:T:nopass;S:{esc(ssid)};;"
    t = "WEP" if auth == "shared" else "WPA"
    return f"WIFI:T:{t};S:{esc(ssid)};P:{esc(password)};;"


def _systemtime(b) -> str:
    if not isinstance(b, (bytes, bytearray)) or len(b) < 16:
        return ""
    y, mo, _, d, h, mi, s, _ = struct.unpack("<8H", bytes(b[:16]))
    try:
        return _dt.datetime(y, mo, d, h, mi, s).strftime("%Y-%m-%d")
    except ValueError:
        return ""


class WiFi:
    def __init__(self, be: Backend, data_dir: str):
        self.be = be
        self.bak = os.path.join(data_dir, "备份", "WiFi")

    def _last_used(self) -> dict:
        out = {}
        for g in self.be.reg_subkeys(NL):
            k = f"{NL}\\{g}"
            name = self.be.reg_get(k, "ProfileName", None)
            if name:
                d = _systemtime(self.be.reg_get(k, "DateLastConnected", None))
                if d and d > out.get(str(name), ""):
                    out[str(name)] = d
        return out

    def _profiles(self) -> dict:
        out = {}
        for x in self.be.wifi_profiles_xml():
            try:
                p = parse_profile(x)
            except ET.ParseError:
                continue
            p["xml"] = x
            out[p["name"]] = p
        return out

    def status(self) -> dict:
        be = self.be
        profs = self._profiles()
        now = be.wifi_current()
        last = self._last_used()
        today = time.strftime("%Y-%m-%d")
        old_line = (_dt.date.today() - _dt.timedelta(days=OLD_DAYS)).strftime("%Y-%m-%d")
        rows = []
        for name, p in profs.items():
            cur = bool(now and now.get("profile") == name)
            lu = today if cur else last.get(name, "")
            rows.append({"name": name, "ssid": p["ssid"], "auth": p["auth"], "auth_text": AUTH.get(p["auth"], p["auth"]),
                         "has_pw": bool(p["key"]) or p["auth"] not in ("open",),
                         "readable": bool(p["key"]) and not p["protected"],
                         "enterprise": AUTH.get(p["auth"]) == tr("modules.wifi.2"), "auto": p["mode"] == "auto",
                         "current": cur, "last": lu, "old": not cur and (not lu or lu < old_line),
                         "signal": now.get("signal") if cur else None})
        rows.sort(key=lambda r: r["name"].lower())
        rows.sort(key=lambda r: r["last"], reverse=True)  # 最近连过的在前，没记录的在后
        rows.sort(key=lambda r: not r["current"])  # 正连着的放最上面
        return {"wifi": rows, "has_wifi": bool(profs) or now is not None, "current": now,
                "need_admin": any(r["has_pw"] and not r["readable"] and not r["enterprise"] for r in rows),
                "old_days": OLD_DAYS, "forgotten": self.forgotten()}

    def password(self, name: str) -> dict:
        p = self._profiles().get(name)
        if p is None:
            return {"ok": False, "msg": tr("modules.wifi.5")}
        if p["key"] and not p["protected"]:
            return {"ok": True, "password": p["key"]}
        if not p["key"] and p["auth"] == "open":
            return {"ok": True, "password": ""}
        if AUTH.get(p["auth"]) == tr("modules.wifi.2"):
            return {"ok": False, "msg": tr("modules.wifi.6")}
        return {"ok": False, "msg": tr("modules.wifi.7")}

    def qr(self, name: str) -> dict:
        p = self._profiles().get(name)
        if p is None:
            return {"ok": False, "msg": tr("modules.wifi.5")}
        if p["auth"] != "open" and (not p["key"] or p["protected"]):
            return {"ok": False, "msg": tr("modules.wifi.8")}
        return {"ok": True, "svg": qr.svg(qr_text(p["ssid"], p["key"], p["auth"]), scale=6)}

    # ---------- 忘掉 / 找回 ----------
    def forget(self, names: list[str]) -> dict:
        profs = self._profiles()
        now = self.be.wifi_current()
        os.makedirs(self.bak, exist_ok=True)
        done, errs = [], []
        for n in names:
            p = profs.get(n)
            if p is None:
                continue
            if now and now.get("profile") == n:
                errs.append(tr("modules.wifi.9", n))
                continue
            fn = os.path.join(self.bak, re.sub(r'[\\/:*?"<>|]', "_", n) + ".xml")
            with open(fn, "w", encoding="utf-8") as f:
                f.write(p["xml"])
            meta = self._meta()
            meta[n] = {"file": os.path.basename(fn), "time": time.strftime("%Y-%m-%d %H:%M")}
            self._save_meta(meta)
            try:
                self.be.wifi_delete(n)
                done.append(n)
            except Exception as e:  # noqa: BLE001
                errs.append(tr("modules.wifi.10", n, e))
        return {"done": done, "errors": errs}

    def _meta(self) -> dict:
        try:
            with open(os.path.join(self.bak, "忘掉的WiFi.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_meta(self, m):
        os.makedirs(self.bak, exist_ok=True)
        with open(os.path.join(self.bak, "忘掉的WiFi.json"), "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=1)

    def forgotten(self) -> list[dict]:
        return [{"name": k, "time": v["time"]} for k, v in sorted(self._meta().items(), key=lambda x: x[1]["time"],
                                                                  reverse=True)]

    def restore(self, name: str) -> dict:
        meta = self._meta()
        m = meta.get(name)
        if not m:
            return {"ok": False, "msg": tr("modules.wifi.12")}
        with open(os.path.join(self.bak, m["file"]), encoding="utf-8") as f:
            xml = f.read()
        self.be.wifi_add(xml)
        os.remove(os.path.join(self.bak, m["file"]))
        del meta[name]
        self._save_meta(meta)
        return {"ok": True, "msg": tr("modules.wifi.13", name)}

    # ---------- 热点 ----------
    def hotspot(self) -> dict:
        h = self.be.hotspot_get()
        if h.get("ok") and h.get("ssid"):
            try:
                h["svg"] = qr.svg(qr_text(h["ssid"], h.get("password") or "", "WPA2PSK"), scale=6)
            except ValueError:
                pass
        return h

    def hotspot_set(self, on: bool) -> dict:
        self.be.hotspot_set(on)
        return {"ok": True, "msg": tr("modules.wifi.14") if on else tr("modules.wifi.15")}

    def hotspot_config(self, ssid: str, password: str) -> dict:
        ssid, password = ssid.strip(), password.strip()
        if not ssid or len(ssid.encode("utf-8")) > 32:
            return {"ok": False, "msg": tr("modules.wifi.16")}
        if not 8 <= len(password) <= 63 or not password.isascii():
            return {"ok": False, "msg": tr("modules.wifi.17")}
        self.be.hotspot_config(ssid, password)
        return {"ok": True, "msg": tr("modules.wifi.18")}
