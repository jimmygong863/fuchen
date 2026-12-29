"""去广告和打扰开关、常用设置开关。

每个开关对应几个当前用户（HKCU）下的注册表值。打开开关时先把原值记在
“拂尘数据/开关原值.json”里（同时写一份普通备份，可在“备份还原”里恢复），
关掉开关时按记下的原值改回；没有记录就删掉这个值，让 Windows 用自己的默认值。
只改当前用户的设置，不碰系统文件，不装服务。
"""
from __future__ import annotations

from ..i18n import tr

import json
import os

from ..backend.base import Backend, REG_DWORD, REG_SZ
from ..common import RegBackup

CU = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion"
CDM = CU + "\\ContentDeliveryManager"
ADV = CU + "\\Explorer\\Advanced"
CLASSIC_MENU = "HKCU\\Software\\Classes\\CLSID\\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}\\InprocServer32"


def _v(key, name, data, typ=REG_DWORD, default=None, opt=False):
    """一个注册表值：data 是打开开关后的值；default 是没有原值记录时改回的值（None=删掉）；
    opt=True 表示这个值改不了（比如要管理员权限）也不算失败，判断开关状态时也不看它。"""
    return {"key": key, "name": name, "data": data, "type": typ, "default": default, "opt": opt}


# id, 分组, 标题, 说明, 值列表, 是否只适用于 Win11
TWEAKS = [
    ("start_recs", tr("modules.tweaks.1"), tr("modules.tweaks.2"),
     tr("modules.tweaks.3"),
     [_v(CDM, "SubscribedContent-338388Enabled", 0), _v(CDM, "SystemPaneSuggestionsEnabled", 0),
      _v(ADV, "Start_IrisRecommendations", 0), _v(ADV, "Start_AccountNotifications", 0)], False),
    ("silent_apps", tr("modules.tweaks.1"), tr("modules.tweaks.4"),
     tr("modules.tweaks.5"),
     [_v(CDM, "SilentInstalledAppsEnabled", 0), _v(CDM, "OemPreInstalledAppsEnabled", 0),
      _v(CDM, "PreInstalledAppsEnabled", 0)], False),
    ("lockscreen", tr("modules.tweaks.1"), tr("modules.tweaks.6"),
     tr("modules.tweaks.7"),
     [_v(CDM, "RotatingLockScreenOverlayEnabled", 0), _v(CDM, "SubscribedContent-338387Enabled", 0)], False),
    ("settings_sugg", tr("modules.tweaks.1"), tr("modules.tweaks.8"),
     tr("modules.tweaks.9"),
     [_v(CDM, "SubscribedContent-338393Enabled", 0), _v(CDM, "SubscribedContent-353694Enabled", 0),
      _v(CDM, "SubscribedContent-353696Enabled", 0)], False),
    ("tips", tr("modules.tweaks.10"), tr("modules.tweaks.11"),
     tr("modules.tweaks.12"),
     [_v(CDM, "SubscribedContent-338389Enabled", 0), _v(CDM, "SoftLandingEnabled", 0),
      _v(CDM, "SubscribedContent-310093Enabled", 0),
      _v(CU + "\\UserProfileEngagement", "ScoobeSystemSettingEnabled", 0)], False),
    ("bing", tr("modules.tweaks.10"), tr("modules.tweaks.13"),
     tr("modules.tweaks.14"),
     [_v(CU + "\\Search", "BingSearchEnabled", 0),
      _v("HKCU\\Software\\Policies\\Microsoft\\Windows\\Explorer", "DisableSearchBoxSuggestions", 1, opt=True)],
     False),
    ("explorer_ads", tr("modules.tweaks.1"), tr("modules.tweaks.15"),
     tr("modules.tweaks.16"),
     [_v(ADV, "ShowSyncProviderNotifications", 0)], False),
    ("adid", tr("modules.tweaks.17"), tr("modules.tweaks.18"),
     tr("modules.tweaks.19"),
     [_v(CU + "\\AdvertisingInfo", "Enabled", 0)], False),
    ("tailored", tr("modules.tweaks.17"), tr("modules.tweaks.20"),
     tr("modules.tweaks.21"),
     [_v(CU + "\\Privacy", "TailoredExperiencesWithDiagnosticDataEnabled", 0)], False),
    ("taskbar_widgets", tr("modules.tweaks.22"), tr("modules.tweaks.23"),
     tr("modules.tweaks.24"),
     [_v(ADV, "TaskbarDa", 0)], True),
    ("taskbar_copilot", tr("modules.tweaks.22"), tr("modules.tweaks.25"),
     tr("modules.tweaks.26"),
     [_v(ADV, "ShowCopilotButton", 0)], True),
    ("taskbar_left", tr("modules.tweaks.22"), tr("modules.tweaks.27"),
     tr("modules.tweaks.28"),
     [_v(ADV, "TaskbarAl", 0)], True),
    ("copilot_off", tr("modules.tweaks.29"), tr("modules.tweaks.30"),
     tr("modules.tweaks.31"),
     [_v("HKCU\\Software\\Policies\\Microsoft\\Windows\\WindowsCopilot", "TurnOffWindowsCopilot", 1)], True),
    ("storage_sense", tr("modules.tweaks.32"), tr("modules.tweaks.33"),
     tr("modules.tweaks.34"),
     [_v(CU + "\\StorageSense\\Parameters\\StoragePolicy", "01", 1)], False),
    ("delivery_lan", tr("modules.tweaks.32"), tr("modules.tweaks.35"),
     tr("modules.tweaks.36"),
     [_v("HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\DeliveryOptimization", "DODownloadMode", 1)], False),
    ("classic_menu", tr("modules.tweaks.37"), tr("modules.tweaks.38"),
     tr("modules.tweaks.39"),
     [_v(CLASSIC_MENU, "", "", REG_SZ)], True),
    ("show_ext", tr("modules.tweaks.37"), tr("modules.tweaks.40"),
     tr("modules.tweaks.41"),
     [_v(ADV, "HideFileExt", 0, default=1)], False),
]
GROUPS = [tr("modules.tweaks.1"), tr("modules.tweaks.10"), tr("modules.tweaks.17"), tr("modules.tweaks.22"), tr("modules.tweaks.29"), tr("modules.tweaks.37")]
# “一键去广告”只动这几组；任务栏、AI、实用设置属于个人习惯，让用户自己点
AD_GROUPS = [tr("modules.tweaks.1"), tr("modules.tweaks.10"), tr("modules.tweaks.17")]
# 改不了时给的说明（新版 Win11 对部分任务栏设置有保护，不硬改）
HINTS = {"taskbar_widgets": tr("modules.tweaks.42")}
# Recall 只在 Copilot+ 电脑上有：有这个系统组件目录才提示
RECALL_DIR = "C:\\Windows\\SystemApps\\MicrosoftWindows.Client.AIX_cw5n1h2txyewy"


class Tweaks:
    def __init__(self, be: Backend, data_dir: str | None = None):
        self.be = be
        self.data_dir = data_dir
        self.state_path = os.path.join(data_dir, "开关原值.json") if data_dir else None

    # ---------- 状态 ----------
    def _load(self) -> dict:
        if self.state_path and os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                return {}
        return {}

    def _save(self, st: dict):
        if self.state_path:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)

    def build(self) -> int:
        try:
            return int(self.be.reg_get("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion",
                                       "CurrentBuildNumber", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _get(self, key, name):
        if not self.be.reg_key_exists(key):
            return None
        for n, (typ, data) in self.be.reg_values(key).items():
            if n.lower() == name.lower():
                return [typ, data]
        return None

    def _is_on(self, vals) -> bool:
        need = [v for v in vals if not v["opt"]] or vals
        for v in need:
            cur = self._get(v["key"], v["name"])
            if cur is None or cur[1] != v["data"]:
                return False
        return True

    def list(self) -> list[dict]:
        b = self.build()
        st = self._load()
        out = []
        for tid, group, title, desc, vals, win11 in TWEAKS:
            if win11 and b and b < 22000:
                continue
            on = self._is_on(vals)
            out.append({"id": tid, "group": group, "title": title, "desc": desc,
                        "on": on, "remembered": tid in st, "reverted": tid in st and not on,
                        "note": tr("modules.tweaks.44") if win11 and not b else ""})
        return out

    def reverted(self) -> list[str]:
        """打开过、但现在又不是打开状态的开关（多半是 Windows 大更新后被系统改回了）。"""
        return [x["title"] for x in self.list() if x["reverted"]]

    def has_recall(self) -> bool:
        try:
            return bool(self.be.exists(RECALL_DIR))
        except Exception:  # noqa: BLE001
            return False

    # ---------- 修改 ----------
    def set(self, tid: str, on: bool, backup_dir: str | None = None, _bk=None) -> dict:
        t = next((t for t in TWEAKS if t[0] == tid), None)
        if not t:
            return {"ok": False, "msg": tr("modules.tweaks.45")}
        vals = t[4]
        st = self._load()
        be = self.be
        skipped = []
        try:
            if on:
                if tid not in st:  # 只在第一次打开时记原值，反复开关不会把原值冲掉
                    created = []
                    for v in vals:
                        top = self._top_missing(v["key"])
                        if top and top not in created:
                            created.append(top)
                    st[tid] = {"values": [[v["key"], v["name"], self._get(v["key"], v["name"])] for v in vals],
                               "created": created}
                bk = _bk or (RegBackup(be, backup_dir) if backup_dir else None)
                for v in vals:
                    if bk:
                        bk.add_value(v["key"], v["name"])
                    try:
                        be.reg_set(v["key"], v["name"], v["type"], v["data"])
                    except PermissionError:
                        if not v["opt"]:
                            raise
                        skipped.append(v["name"])
                if bk and not _bk:
                    bk.write()
                self._save(st)
            else:
                rec = st.get(tid)
                orig = {(k.lower(), n.lower()): o for k, n, o in rec["values"]} if rec else {}
                for v in vals:
                    k = (v["key"].lower(), v["name"].lower())
                    o = orig[k] if k in orig else ([v["type"], v["default"]] if v["default"] is not None else None)
                    try:
                        if o is None:
                            if self._get(v["key"], v["name"]) is not None:
                                be.reg_delete_value(v["key"], v["name"])
                        else:
                            be.reg_set(v["key"], v["name"], o[0], o[1])
                    except PermissionError:
                        if not v["opt"]:
                            raise
                for top in (rec or {}).get("created", []):
                    for v in vals:
                        self._prune(v["key"], top)
                st.pop(tid, None)
                self._save(st)
        except PermissionError:
            return {"ok": False, "msg": HINTS.get(tid, tr("modules.tweaks.46")), "on": self._is_on(vals)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": str(e), "on": self._is_on(vals)}
        msg = tr("modules.tweaks.47") if not on else tr("modules.tweaks.48")
        if skipped:
            msg += tr("modules.tweaks.49")
        return {"ok": True, "on": self._is_on(vals), "msg": msg}

    def set_many(self, ids, on: bool, backup_dir=None) -> dict:
        bk = RegBackup(self.be, backup_dir) if (on and backup_dir and ids) else None
        res = [self.set(i, on, backup_dir, _bk=bk) for i in ids]
        if bk and any(r["ok"] for r in res):
            bk.write()
        return {"done": sum(1 for r in res if r["ok"]),
                "errors": [tr("modules.tweaks.50", i, r['msg']) for i, r in zip(ids, res) if not r["ok"]]}

    def _top_missing(self, key):
        """key 往上第一个不存在的祖先（也就是这次会新建的最上层键）；都存在返回 None。"""
        parts = key.split("\\")
        for i in range(2, len(parts) + 1):
            k = "\\".join(parts[:i])
            if not self.be.reg_key_exists(k):
                return k
        return None

    def _prune(self, key, top):
        """从 key 往上删到 top：只删我们新建、而且现在是空的键。"""
        if not key.lower().startswith(top.lower()):
            return
        be = self.be
        k = key
        while len(k) >= len(top):
            if be.reg_key_exists(k):
                if be.reg_subkeys(k) or be.reg_values(k):
                    return
                be.reg_delete_key(k)
            if k.lower() == top.lower():
                return
            k = k.rsplit("\\", 1)[0]
