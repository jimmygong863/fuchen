"""开机速度分析：开机用了多久、谁拖慢了开机、哪些启动项可以关。

数据来源：
- Windows 自带的“诊断-性能”日志（事件 100 = 每次开机用时，101 = 拖慢开机的程序，
  103 = 拖慢开机的服务）——这是系统实测的，最准；需要管理员权限才能读，读不到就只做估计；
- 启动管理扫描到的已启用启动项，按“实测拖慢时间”排序；没有实测的按程序大小估计影响（标“估计”）；
- 快速启动（混合关机）是否打开。

本模块只出报告，不改系统；禁用启动项走“启动管理”同一套逻辑（可恢复）。
"""
from __future__ import annotations

from ..i18n import tr

import os
import re

from ..backend.base import Backend
from ..common import extract_path
from .startup import StartupManager

POWER = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Power"
# 驱动配套程序、安全软件：建议保留
KEEP = re.compile(r"(securityhealth|windows defender|msmpeng|realtek|rtkaud|synaptics|syntp|igfx|nvidia|"
                  r"nvcontainer|radeon|ctfmon|onedrive|输入法|bluetooth|wacom|touchpad|(?<![a-z])(amd|elan)(?![a-z]))",
                  re.I)
# 常见“可以晚点再开”的：更新程序、下载器、网盘、聊天、游戏平台
LATER = re.compile(r"(update|updater|upgrade|helper|launcher|steam|epic|wegame|thunder|迅雷|baidunetdisk|"
                   r"百度网盘|qq|wechat|微信|dingtalk|钉钉|feishu|飞书|spotify|cloudmusic|adobe|itunes|teams|skype|"
                   r"discord|zoom|tray|assistant|助手)", re.I)
SLOW_BOOT_S = 60
OK_BOOT_S = 30


def _rate(sec: float) -> tuple[str, str]:
    if sec <= OK_BOOT_S:
        return tr("modules.bootspeed.1"), "good"
    if sec <= SLOW_BOOT_S:
        return tr("modules.bootspeed.2"), "warn"
    return tr("modules.bootspeed.3"), "danger"


class BootAnalyzer:
    name = "bootspeed"

    def __init__(self, be: Backend):
        self.be = be

    def _size(self, cmd: str) -> int | None:
        exe = extract_path(self.be.expand(cmd or ""))
        if not exe or not re.match(r"^[A-Za-z]:\\", exe):
            return None
        try:
            return os.path.getsize(self.be.host_path(exe))
        except OSError:
            return None

    def report(self, startup_findings=None) -> dict:
        be = self.be
        ev = be.boot_events() or {}
        boots = sorted(ev.get("boots") or [], key=lambda b: b.get("time", ""))[-10:]
        slow = ev.get("slow") or []
        fs = startup_findings if startup_findings is not None else StartupManager(be).scan()

        # 实测数据：按文件名（不分大小写）对上启动项
        measured = {}
        for s in slow:
            key = re.split(r"[\\/]", str(s.get("path") or s.get("name") or ""))[-1].lower()
            if key:
                measured[key] = max(measured.get(key, 0), int(s.get("ms") or 0))

        items = []
        for i, f in enumerate(fs):
            if not f.extra.get("enabled") or f.extra.get("kind") not in ("run", "folder", "task", "service"):
                continue
            exe = extract_path(be.expand(f.detail or "")) or ""
            base = exe.replace("/", "\\").rsplit("\\", 1)[-1].lower()
            ms = measured.get(base)
            size = self._size(f.detail)
            if ms:
                impact = tr("modules.bootspeed.4") if ms >= 3000 else tr("modules.bootspeed.5") if ms >= 1000 else tr("modules.bootspeed.6")
                how = tr("modules.bootspeed.7", ms / 1000)
            elif size is None:
                impact, how = tr("modules.bootspeed.8"), tr("modules.bootspeed.9")
            else:
                impact = tr("modules.bootspeed.4") if size >= 50 * 2**20 else tr("modules.bootspeed.5") if size >= 10 * 2**20 else tr("modules.bootspeed.6")
                how = tr("modules.bootspeed.10", size / 2**20)
            text = f"{f.title} {exe}"
            if KEEP.search(text):
                advice = tr("modules.bootspeed.11")
            elif f.extra.get("warnings") == [tr("modules.bootspeed.12")]:
                advice = tr("modules.bootspeed.13")
            elif f.extra.get("warnings"):
                advice = tr("modules.bootspeed.14")
            elif LATER.search(text):
                advice = tr("modules.bootspeed.15")
            else:
                advice = tr("modules.bootspeed.16")
            items.append({"id": i, "title": f.title, "category": f.category, "cmd": f.detail, "impact": impact,
                          "how": how, "ms": ms or 0, "advice": advice, "kind": f.extra.get("kind")})
        order = {tr("modules.bootspeed.4"): 0, tr("modules.bootspeed.5"): 1, tr("modules.bootspeed.8"): 2, tr("modules.bootspeed.6"): 3}
        items.sort(key=lambda x: (order[x["impact"]], -x["ms"], x["title"].lower()))

        last = boots[-1]["ms"] / 1000 if boots else None
        avg = sum(b["ms"] for b in boots) / len(boots) / 1000 if boots else None
        fast = be.reg_get(POWER, "HiberbootEnabled")
        counts = {k: sum(1 for x in items if x["kind"] == k) for k in ("run", "folder", "task", "service")}
        tips = []
        if last is not None:
            word, _ = _rate(last)
            tips.append(tr("modules.bootspeed.17", last, word))
        else:
            tips.append(tr("modules.bootspeed.18"))
        disable_n = sum(1 for x in items if x["advice"].startswith((tr("modules.bootspeed.19"), tr("modules.bootspeed.20"), tr("modules.bootspeed.21"))))
        if disable_n:
            tips.append(tr("modules.bootspeed.22", disable_n))
        if fast == 0:
            tips.append(tr("modules.bootspeed.23"))
        if len(items) > 15:
            tips.append(tr("modules.bootspeed.24", len(items)))
        return {
            "last_s": round(last, 1) if last is not None else None,
            "avg_s": round(avg, 1) if avg is not None else None,
            "rating": _rate(last) if last is not None else None,
            "boots": [{"time": b.get("time", ""), "s": round(b["ms"] / 1000, 1),
                       "main_s": round(b.get("main_ms", 0) / 1000, 1)} for b in boots],
            "slow": sorted([{"name": s.get("name", ""), "path": s.get("path", ""), "kind": s.get("kind", tr("modules.bootspeed.25")),
                             "s": round(int(s.get("ms") or 0) / 1000, 1)} for s in slow],
                           key=lambda s: -s["s"])[:10],
            "items": items, "counts": counts,
            "fast_startup": None if fast is None else bool(fast),
            "measured": bool(boots), "tips": tips,
        }
