"""常见问题一键修：遇到具体毛病时手动点的修复动作。

- 重建图标缓存：图标变白、显示错乱时用（要先结束资源管理器，桌面会闪一下）；
- 重建缩略图缓存：图片、视频的预览图不对或不显示时用；
- 重置 Windows 更新组件：更新一直失败、卡在百分之几时用。停掉更新相关服务，
  把 SoftwareDistribution 和 catroot2 改名（不删除），再启动服务，系统会重新下载。可以改回；
- 重置应用商店缓存：商店打不开、下载卡住时用，调用系统自带的 wsreset.exe；
- 创建系统还原点：大改动前留一条后路（要管理员权限并打开系统保护）。

改名记录保存在“拂尘数据/修复记录.json”，用于“改回”。
"""
from __future__ import annotations

from ..i18n import tr

import fnmatch
import json
import os
import time

from ..backend.base import Backend
from ..common import human_size
from .. import progress

WU_SERVICES = ["wuauserv", "bits", "cryptsvc", "appidsvc"]
EXPLORER_DIR = "%LOCALAPPDATA%\\Microsoft\\Windows\\Explorer"

ACTIONS = [
    {"id": "icon_cache", "title": tr("modules.fixtools.1"), "when": tr("modules.fixtools.2"),
     "note": tr("modules.fixtools.3"), "admin": False, "undo": False},
    {"id": "thumb_cache", "title": tr("modules.fixtools.4"), "when": tr("modules.fixtools.5"),
     "note": tr("modules.fixtools.6"), "admin": False, "undo": False},
    {"id": "wu_reset", "title": tr("modules.fixtools.7"), "when": tr("modules.fixtools.8"),
     "note": tr("modules.fixtools.9"), "admin": True, "undo": True},
    {"id": "store_reset", "title": tr("modules.fixtools.10"), "when": tr("modules.fixtools.11"),
     "note": tr("modules.fixtools.12"), "admin": False, "undo": False},
    {"id": "restore_point", "title": tr("modules.fixtools.13"), "when": tr("modules.fixtools.14"),
     "note": tr("modules.fixtools.15"), "admin": True,
     "undo": False},
]


class FixTools:
    def __init__(self, be: Backend, data_dir: str | None = None):
        self.be = be
        self.log_path = os.path.join(data_dir, "修复记录.json") if data_dir else None

    def _load(self) -> dict:
        if self.log_path and os.path.exists(self.log_path):
            try:
                with open(self.log_path, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass
        return {}

    def _save(self, d):
        if self.log_path:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)

    def list(self) -> list[dict]:
        rec = self._load()
        out = []
        for a in ACTIONS:
            a = dict(a)
            a["can_undo"] = bool(a["undo"] and rec.get(a["id"]))
            a["last"] = (rec.get(a["id"]) or {}).get("time", "") if a["undo"] else ""
            out.append(a)
        return out

    def run(self, aid: str) -> dict:
        fn = getattr(self, "_" + aid, None)
        if not fn or aid not in {a["id"] for a in ACTIONS}:
            return {"ok": False, "msg": tr("modules.fixtools.17")}
        try:
            return fn()
        except PermissionError:
            return {"ok": False, "msg": tr("modules.fixtools.18")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": str(e)}

    # ---------- 图标 / 缩略图缓存 ----------
    def _cache_files(self, patterns, extra=()):
        be = self.be
        d = be.expand(EXPLORER_DIR)
        out = [be.expand(p) for p in extra if be.exists(be.expand(p))]
        hd = be.host_path(d)
        if os.path.isdir(hd):
            for n in sorted(os.listdir(hd)):
                if any(fnmatch.fnmatch(n.lower(), p) for p in patterns):
                    out.append(d + "\\" + n)
        return out

    def _rebuild(self, files, what):
        be = self.be
        if not files:
            return {"ok": True, "msg": tr("modules.fixtools.19", what), "freed": 0}
        freed, left = 0, 0
        be.stop_explorer()
        try:
            for w in progress.track(files, tr("modules.fixtools.20", what), lambda w: w):
                hp = be.host_path(w)
                try:
                    size = os.path.getsize(hp)
                    os.remove(hp)
                    freed += size
                except OSError:
                    left += 1
        finally:
            be.start_explorer()
        msg = tr("modules.fixtools.21", what, len(files) - left, human_size(freed))
        if left:
            msg += tr("modules.fixtools.22", left)
        return {"ok": True, "msg": msg, "freed": freed}

    def _icon_cache(self):
        return self._rebuild(self._cache_files(["iconcache_*.db"], ["%LOCALAPPDATA%\\IconCache.db"]), tr("modules.fixtools.23"))

    def _thumb_cache(self):
        return self._rebuild(self._cache_files(["thumbcache_*.db"]), tr("modules.fixtools.24"))

    # ---------- Windows 更新 ----------
    def _wu_dirs(self):
        root = self.be.expand("%SystemRoot%")
        return [root + "\\SoftwareDistribution", root + "\\System32\\catroot2"]

    def _wu_reset(self):
        be = self.be
        stamp = time.strftime("%Y%m%d-%H%M%S")
        moved = []
        for s in WU_SERVICES:
            be.stop_service(s)
        try:
            for d in self._wu_dirs():
                if be.exists(d):
                    new = d.rsplit("\\", 1)[1] + f".bak-{stamp}"
                    moved.append([d, be.rename_path(d, new)])
        except Exception:
            for orig, bak in reversed(moved):  # 改了一半失败：把已改的改回去
                be.rename_path(bak, orig.rsplit("\\", 1)[1])
            raise
        finally:
            for s in reversed(WU_SERVICES):
                try:
                    be.start_service(s)
                except Exception:  # noqa: BLE001  (服务启动失败不影响结果，系统需要时会再启动)
                    pass
        if not moved:
            return {"ok": True, "msg": tr("modules.fixtools.25")}
        rec = self._load()
        rec["wu_reset"] = {"time": time.strftime("%Y-%m-%d %H:%M"), "moved": moved}
        self._save(rec)
        return {"ok": True, "msg": tr("modules.fixtools.26")}

    def undo(self, aid: str) -> dict:
        if aid != "wu_reset":
            return {"ok": False, "msg": tr("modules.fixtools.27")}
        rec = self._load()
        r = rec.get("wu_reset")
        if not r:
            return {"ok": False, "msg": tr("modules.fixtools.28")}
        be = self.be
        recycled = False
        try:
            for s in WU_SERVICES:
                be.stop_service(s)
            try:
                for orig, bak in reversed(r["moved"]):
                    if not be.exists(bak):
                        continue
                    if be.exists(orig):
                        be.recycle(orig)  # 系统新建的那份移到回收站
                        recycled = True
                    be.rename_path(bak, orig.rsplit("\\", 1)[1])
            finally:
                for s in reversed(WU_SERVICES):
                    try:
                        be.start_service(s)
                    except Exception:  # noqa: BLE001
                        pass
        except PermissionError:
            return {"ok": False, "msg": tr("modules.fixtools.29")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": str(e)}
        rec.pop("wu_reset")
        self._save(rec)
        return {"ok": True, "msg": tr("modules.fixtools.30") + (tr("modules.fixtools.31") if recycled else "")}

    # ---------- 商店 / 还原点 ----------
    def _store_reset(self):
        self.be.run_wsreset()
        return {"ok": True, "msg": tr("modules.fixtools.32")}

    def _restore_point(self, desc=tr("modules.fixtools.33")):
        self.be.create_restore_point(desc)
        return {"ok": True, "msg": tr("modules.fixtools.34")}

    def restore_point(self, desc: str) -> dict:
        try:
            return self._restore_point(desc)
        except PermissionError:
            return {"ok": False, "msg": tr("modules.fixtools.35")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": tr("modules.fixtools.36", e)}
