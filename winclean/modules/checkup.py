"""一键体检：调用各模块“只扫描”，汇总成 0~100 分和问题清单。不做任何改动。

扣分规则（总分 100，扣到 0 为止）——按对使用者的实际影响排：
  上不了网                  -30
  系统劫持（Winlogon/IFEO） 每项 -15
  可疑启动项                每项 -8（最多 -24）
  失效代理/hosts 劫持/可疑 DNS 每项 -6（最多 -18）
  垃圾文件                  每 500MB -3（最多 -15）
  失效注册表项              每 10 项 -2（最多 -10）
  失效启动项                每项 -2（最多 -6）
  启用的启动项过多(>12)     -5
  失效右键菜单项            每项 -1（最多 -4）
  浏览器主页/搜索被劫持      每项 -5（最多 -15）
  冒充系统的、藏起来的进程  每项 -10（最多 -20）；其余可疑进程只提醒不扣分
"""
from __future__ import annotations

from ..i18n import tr

import time
from dataclasses import dataclass, field

from ..backend.base import Backend
from ..common import Finding, human_size
from .. import progress as _P


@dataclass
class CheckItem:
    key: str        # 对应界面页面：network / startup / junk / registry
    level: str      # danger / warn / ok
    text: str
    deduct: int = 0


@dataclass
class CheckResult:
    score: int
    items: list[CheckItem] = field(default_factory=list)
    findings: dict[str, list[Finding]] = field(default_factory=dict)
    connectivity: dict = field(default_factory=dict)
    seconds: float = 0.0
    proc: object = None     # 进程体检的结果，点进去直接看，不用再查一遍

    @property
    def grade(self) -> str:
        if self.score >= 90:
            return tr("modules.checkup.1")
        if self.score >= 75:
            return tr("modules.checkup.2")
        if self.score >= 60:
            return tr("modules.checkup.3")
        return tr("modules.checkup.4")


def run_checkup(be: Backend, progress=None, data_dir: str | None = None) -> CheckResult:
    from .junk import JunkCleaner
    from .network import NetworkRepair
    from .registry import RegistryCleaner
    from .startup import StartupManager
    from .contextmenu import ContextMenuCleaner
    from .browser import BrowserGuard
    from .sysrepair import SystemRepair
    from .proccheck import ProcCheck

    t0 = time.time()
    res = CheckResult(100)
    steps = [("network", tr("modules.checkup.5"), NetworkRepair), ("startup", tr("modules.checkup.6"), StartupManager),
             ("junk", tr("modules.checkup.7"), JunkCleaner), ("registry", tr("modules.checkup.8"), RegistryCleaner),
             ("contextmenu", tr("modules.checkup.9"), ContextMenuCleaner), ("browser", tr("modules.checkup.10"), BrowserGuard),
             ("sysrepair", tr("modules.checkup.11"), SystemRepair), ("proccheck", tr("modules.checkup.proc"), ProcCheck)]
    for i, (key, label, cls) in enumerate(_P.track(steps)):
        if progress:
            progress(i / len(steps), label)
        _P.set_text(label)
        try:
            if key == "proccheck":
                c = cls(be)
                c.scan()
                _P.set_text(tr("modules.checkup.procsign"))
                c.sign()
                res.proc = c
            else:
                res.findings[key] = cls(be).scan()
        except Exception as e:  # noqa: BLE001  某一项失败不影响整体体检
            if key != "proccheck":
                res.findings[key] = []
            res.items.append(CheckItem(key, "warn", tr("modules.checkup.12", label, e)))
    if progress:
        progress(1.0, tr("modules.checkup.13"))

    def add(key, level, text, deduct):
        res.items.append(CheckItem(key, level, text, deduct))

    # 网络
    conn = be.check_connectivity()
    res.connectivity = conn
    if not (conn.get("dns") and conn.get("http")):
        add("network", "danger", tr("modules.checkup.14", conn.get('detail', '')), 30)
    net_bad = [f for f in res.findings["network"] if f.selected]
    if net_bad:
        add("network", "warn", tr("modules.checkup.15", len(net_bad)),
            min(18, 6 * len(net_bad)))
    # 启动项
    st = res.findings["startup"]
    hij = [f for f in st if f.extra.get("kind") in ("winlogon", "ifeo")]
    for f in hij:
        add("startup", "danger", tr("modules.checkup.16", f.title), 15)
    sus = [f for f in st if f.extra.get("kind") not in ("winlogon", "ifeo")
           and f.extra.get("enabled") and any(w != tr("modules.checkup.17") for w in f.extra.get("warnings") or [])]
    if sus:
        add("startup", "danger", tr("modules.checkup.18", len(sus)) + tr("modules.checkup.19").join(f.title for f in sus[:3])
            + ("…" if len(sus) > 3 else ""), min(24, 8 * len(sus)))
    dead = [f for f in st if f.extra.get("enabled") and f.extra.get("warnings") == [tr("modules.checkup.17")]]
    if dead:
        add("startup", "warn", tr("modules.checkup.20", len(dead)), min(6, 2 * len(dead)))
    enabled = [f for f in st if f.extra.get("enabled") and f.extra.get("kind") in ("run", "folder", "task", "service")]
    if len(enabled) > 12:
        add("startup", "warn", tr("modules.checkup.21", len(enabled)), 5)
    # 垃圾
    junk = sum(f.size for f in res.findings["junk"] if f.selected)
    if junk:
        add("junk", "warn" if junk > 100 * 2**20 else "ok", tr("modules.checkup.22", human_size(junk)),
            min(15, 3 * int(junk // (500 * 2**20))))
    # 注册表
    reg = [f for f in res.findings["registry"] if f.selected]
    if reg:
        add("registry", "warn" if len(reg) >= 10 else "ok", tr("modules.checkup.23", len(reg)),
            min(10, 2 * (len(reg) // 10)))
    # 右键菜单
    cm = [f for f in res.findings.get("contextmenu", []) if f.selected]
    if cm:
        add("contextmenu", "warn" if len(cm) >= 3 else "ok", tr("modules.checkup.24", len(cm)), min(4, len(cm)))

    # 浏览器
    allbr = [f for f in res.findings.get("browser", []) if (f.extra.get("warnings") or [])]
    br = [f for f in allbr if f.extra.get("fixable")]
    manual = [f for f in allbr if not f.extra.get("fixable") and f.extra.get("kind") != "extension"]
    exts = [f for f in allbr if f.extra.get("kind") == "extension"]
    if manual:
        # 程序不直接改浏览器设置文件，不扣分，只提醒用户去浏览器里重置
        add("browser", "warn", tr("modules.checkup.25") + tr("modules.checkup.19").join(dict.fromkeys(f.extra.get("browser", "") for f in manual)), 0)
    if exts:
        add("browser", "warn", tr("modules.checkup.26", len(exts)), 0)
    if br:
        add("browser", "danger", tr("modules.checkup.27", len(br)) + tr("modules.checkup.19").join(f.title for f in br[:2])
            + ("…" if len(br) > 2 else ""), min(15, 5 * len(br)))

    # 系统修复：工具被禁用、文件关联被改，多半是中过毒
    sr = res.findings.get("sysrepair", [])
    sr_sel = [f for f in sr if f.selected]
    if sr_sel:
        add("sysrepair", "danger", tr("modules.checkup.28", len(sr_sel)) + tr("modules.checkup.19").join(f.title for f in sr_sel[:2])
            + ("…" if len(sr_sel) > 2 else ""), min(15, 5 * len(sr_sel)))
    elif sr:
        add("sysrepair", "warn", tr("modules.checkup.29", len(sr)), 0)

    # 进程：只报结论，不参与一键修复（结束进程可能丢没保存的内容）
    if res.proc:
        bad = res.proc.view()["check"]
        clear = [x for x in bad if x["clear"]]
        if bad:
            names = [x["name"] for x in clear + [x for x in bad if not x["clear"]]]
            add("proccheck", "danger" if clear else "warn", tr("modules.checkup.procbad", len(bad)) + tr("modules.checkup.19").join(names[:3])
                + ("…" if len(names) > 3 else ""), min(20, 10 * len(clear)))
        else:
            add("proccheck", "ok", tr("modules.checkup.procok"), 0)

    # 去广告开关被 Windows 大更新改回（只提示，不扣分）
    if data_dir:
        from .tweaks import Tweaks
        try:
            rv = Tweaks(be, data_dir).reverted()
        except Exception:  # noqa: BLE001
            rv = []
        if rv:
            add("tweaks", "warn", tr("modules.checkup.30", len(rv)) + tr("modules.checkup.19").join(rv[:2])
                + ("…" if len(rv) > 2 else ""), 0)

    res.score = max(0, 100 - sum(i.deduct for i in res.items))
    order = {"danger": 0, "warn": 1, "ok": 2}
    res.items.sort(key=lambda i: (order[i.level], -i.deduct))
    res.seconds = time.time() - t0
    return res
