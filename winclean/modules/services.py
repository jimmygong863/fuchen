"""系统服务优化建议：只针对一份精挑的 Windows 自带服务清单，给出“改成手动/禁用”的建议。

原则：
- 只建议，用户勾选才改；默认只勾选对日常使用没有影响的几项（遥测、零售演示、远程注册表）；
- 优先改成“手动”（需要时系统仍可自动拉起），只有安全风险项才建议“禁用”；
- 改之前备份原来的启动方式，界面上可以单项“恢复”，也可在“备份还原”里整体还原；
- 不在清单里的服务一律不碰。
"""
from __future__ import annotations

from ..i18n import tr

from dataclasses import dataclass

from ..backend.base import Backend
from ..common import Finding, RegBackup
from .. import progress

SERVICES = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
START_NAME = {0: tr("modules.services.1"), 1: tr("modules.services.2"), 2: tr("modules.services.3"), 3: tr("modules.services.4"), 4: tr("modules.services.5")}


@dataclass
class Rule:
    name: str
    title: str
    to: int            # 建议的启动方式 3=手动 4=禁用
    why: str
    selected: bool = False
    risk: str = "medium"


RULES = [
    Rule("DiagTrack", tr("modules.services.6"), 3, tr("modules.services.7"), True, "low"),
    Rule("dmwappushservice", tr("modules.services.8"), 3, tr("modules.services.9"), True, "low"),
    Rule("RetailDemo", tr("modules.services.10"), 4, tr("modules.services.11"), True, "low"),
    Rule("RemoteRegistry", tr("modules.services.12"), 4, tr("modules.services.13"), True, "low"),
    Rule("MapsBroker", tr("modules.services.14"), 3, tr("modules.services.15")),
    Rule("Fax", tr("modules.services.16"), 3, tr("modules.services.17")),
    Rule("XblAuthManager", tr("modules.services.18"), 3, tr("modules.services.19")),
    Rule("XblGameSave", tr("modules.services.20"), 3, tr("modules.services.19")),
    Rule("XboxNetApiSvc", tr("modules.services.21"), 3, tr("modules.services.19")),
    Rule("XboxGipSvc", tr("modules.services.22"), 3, tr("modules.services.23")),
    Rule("WMPNetworkSvc", tr("modules.services.24"), 3, tr("modules.services.25")),
    Rule("lfsvc", tr("modules.services.26"), 3, tr("modules.services.27")),
    Rule("WerSvc", tr("modules.services.28"), 3, tr("modules.services.29")),
    Rule("Spooler", tr("modules.services.30"), 3, tr("modules.services.31"), False, "high"),
    Rule("WSearch", tr("modules.services.32"), 3, tr("modules.services.33"), False, "high"),
    Rule("TermService", tr("modules.services.34"), 3, tr("modules.services.35"), False, "medium"),
    Rule("SSDPSRV", tr("modules.services.36"), 3, tr("modules.services.37")),
]


class ServiceAdvisor:
    name = "services"

    def __init__(self, be: Backend):
        self.be = be

    def scan(self) -> list[Finding]:
        out = []
        for r in progress.track(RULES, tr("modules.services.38"), lambda r: r.title):
            key = f"{SERVICES}\\{r.name}"
            if not self.be.reg_key_exists(key):
                continue
            cur = self.be.reg_get(key, "Start")
            if not isinstance(cur, int) or cur >= r.to:
                continue  # 已经是手动/禁用了
            delayed = bool(self.be.reg_get(key, "DelayedAutostart", 0))
            now = START_NAME.get(cur, str(cur)) + (tr("modules.services.39") if cur == 2 and delayed else "")
            out.append(Finding(
                "services", tr("modules.services.40"), tr("modules.services.41", r.title, r.name),
                tr("modules.services.42", now, START_NAME[r.to], r.why), key, value="Start",
                risk=r.risk, selected=r.selected,
                extra={"service": r.name, "from": cur, "to": r.to, "warnings": []}))
        return out

    def set_start(self, name: str, start: int) -> None:
        self.be.set_service_start(name, start)

    def fix(self, findings, backup_dir=None) -> dict:
        sel = [f for f in findings if f.selected]
        bk = RegBackup(self.be, backup_dir) if backup_dir and sel else None
        done, errors = 0, []
        for f in progress.track(sel, tr("modules.services.43"), lambda f: f.title):
            if bk:
                bk.add_value(f.target, "Start")
            try:
                self.set_start(f.extra["service"], f.extra["to"])
                done += 1
            except PermissionError:
                errors.append(tr("modules.services.44", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.services.45", f.title, e))
        return {"done": done, "errors": errors, "backup": bk.write() if bk else None,
                "note": tr("modules.services.46") if done else ""}
