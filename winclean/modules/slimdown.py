"""C 盘瘦身：只用 Windows 自带的办法腾空间，每一项都说清楚代价。

- 休眠文件 hiberfil.sys：大小约为内存的 40%～75%。可“压缩”（只保留快速启动需要的部分，
  不能再用“休眠”）或“关闭休眠”（同时关掉快速启动）。都能改回；
- 存储感知：系统自己定期清临时文件和回收站（当前用户设置，可改回）；
- 传递优化：更新只和局域网里的电脑互传，不上传给互联网上的陌生电脑（需管理员，可改回）；
- 系统组件清理：先用 DISM 分析，再清理被新版本替换掉的旧组件（不加 /ResetBase）。
  清完后不能卸载已经装好的旧更新——这一项不能改回，必须用户确认；
- 保留的存储：只显示状态。关掉后空间不够时更新会失败，所以不提供关闭按钮。
"""
from __future__ import annotations

from ..i18n import tr

import json
import os
import time

from ..backend.base import Backend
from ..common import human_size


class SlimDown:
    def __init__(self, be: Backend, data_dir: str | None = None):
        self.be = be
        self.data_dir = data_dir
        self.rec_path = os.path.join(data_dir, "瘦身记录.json") if data_dir else None

    def _rec(self, upd: dict | None = None) -> dict:
        d = {}
        if self.rec_path and os.path.exists(self.rec_path):
            try:
                with open(self.rec_path, encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                d = {}
        if upd is not None and self.rec_path:
            d.update(upd)
            os.makedirs(os.path.dirname(self.rec_path), exist_ok=True)
            with open(self.rec_path, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
        return d

    def report(self, analyze_components: bool = False) -> dict:
        be = self.be
        try:
            du = be.disk_usage("C:")
        except Exception:  # noqa: BLE001
            du = {}
        h = be.hibernate_info()
        rec = self._rec()
        cs = be.component_store() if analyze_components else (rec.get("components") or {})
        if analyze_components and cs:
            cs = {**cs, "time": time.strftime("%Y-%m-%d %H:%M")}
            self._rec({"components": cs})
        rs = be.reserved_storage()
        items = []
        # 休眠文件
        if h["enabled"]:
            if h["type"] == "reduced":
                items.append({"id": "hib", "title": tr("modules.slimdown.2"), "size": h["size"],
                              "state": tr("modules.slimdown.3"),
                              "actions": [["hib_off", tr("modules.slimdown.4")], ["hib_full", tr("modules.slimdown.5")]],
                              "advice": tr("modules.slimdown.6")})
            else:
                items.append({"id": "hib", "title": tr("modules.slimdown.7"), "size": h["size"],
                              "state": tr("modules.slimdown.8"),
                              "actions": [["hib_reduced", tr("modules.slimdown.9")], ["hib_off", tr("modules.slimdown.4")]],
                              "advice": tr("modules.slimdown.10")})
        else:
            items.append({"id": "hib", "title": tr("modules.slimdown.7"), "size": 0,
                          "state": tr("modules.slimdown.11") + (tr("modules.slimdown.12") if rec.get("hib_was") else ""),
                          "actions": [["hib_on", tr("modules.slimdown.13")]] if rec.get("hib_was") else [],
                          "advice": tr("modules.slimdown.14")})
        # 系统组件
        if cs:
            items.append({"id": "comp", "title": tr("modules.slimdown.15"), "size": cs.get("size", 0),
                          "state": tr("modules.slimdown.16", cs.get('reclaimable', 0))
                                   + (tr("modules.slimdown.17", cs['time']) if cs.get("time") else ""),
                          "actions": [["comp_clean", tr("modules.slimdown.18")]] if cs.get("reclaimable") or cs.get("recommended") else [],
                          "advice": tr("modules.slimdown.19") if cs.get("recommended") else tr("modules.slimdown.20"),
                          "irreversible": True})
        else:
            items.append({"id": "comp", "title": tr("modules.slimdown.15"), "size": 0, "state": tr("modules.slimdown.21"),
                          "actions": [["comp_analyze", tr("modules.slimdown.22")]],
                          "advice": tr("modules.slimdown.23"),
                          "irreversible": False})
        # 保留的存储
        items.append({"id": "reserved", "title": tr("modules.slimdown.24"), "size": 0,
                      "state": {"enabled": tr("modules.slimdown.25"), "disabled": tr("modules.slimdown.26")}.get(rs, tr("modules.slimdown.27")),
                      "actions": [], "advice": tr("modules.slimdown.28")})
        return {"total": du.get("total", 0), "free": du.get("free", 0),
                "total_text": human_size(du.get("total", 0)), "free_text": human_size(du.get("free", 0)),
                "items": [{**i, "size_text": human_size(i["size"]) if i["size"] else ""} for i in items]}

    def act(self, action: str) -> dict:
        be = self.be
        try:
            if action == "comp_analyze":
                cs = be.component_store()
                if not cs:
                    return {"ok": False, "msg": tr("modules.slimdown.29")}
                self._rec({"components": {**cs, "time": time.strftime("%Y-%m-%d %H:%M")}})
                return {"ok": True, "msg": tr("modules.slimdown.30", human_size(cs['size']), cs.get('reclaimable', 0))}
            if action == "comp_clean":
                before = (be.component_store() or {}).get("size", 0)
                be.component_cleanup()
                after = be.component_store() or {}
                self._rec({"components": {**after, "time": time.strftime("%Y-%m-%d %H:%M")}} if after else {"components": {}})
                freed = max(0, before - after.get("size", before))
                return {"ok": True, "msg": tr("modules.slimdown.31") + (tr("modules.slimdown.32", human_size(freed)) if freed else ""), "freed": freed}
            if action.startswith("hib_"):
                mode = action[4:]
                before = be.hibernate_info()
                if mode == "off" and before["enabled"]:
                    self._rec({"hib_was": before["type"] or "full"})
                if mode == "on":
                    mode = self._rec().get("hib_was") or "full"
                    be.set_hibernate("on")
                    if mode == "reduced":
                        be.set_hibernate("reduced")
                    self._rec({"hib_was": ""})
                else:
                    be.set_hibernate(mode)
                after = be.hibernate_info()
                freed = max(0, before["size"] - after["size"])
                msg = {"off": tr("modules.slimdown.33"), "reduced": tr("modules.slimdown.34"),
                       "full": tr("modules.slimdown.35"), "on": tr("modules.slimdown.36")}[action[4:]]
                if freed:
                    msg += tr("modules.slimdown.37", human_size(freed))
                return {"ok": True, "msg": msg, "freed": freed}
        except PermissionError:
            return {"ok": False, "msg": tr("modules.slimdown.38")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": str(e)}
        return {"ok": False, "msg": tr("modules.slimdown.39")}
