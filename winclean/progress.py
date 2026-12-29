"""进度汇报：任何模块都能报“做到百分之几、正在做什么”，界面每 0.3 秒来取一次。

- set_text(t)        主说明：正在做哪一步（“检查网络代理”）
- note(t)            细节：正在看哪一项（注册表键、文件夹、服务名……），变化最快
- frac(f)            当前这一段做到几分之几（0~1）；百分比只会往前走，不会倒退
- span(lo, hi)       把当前这一段再切一块给子步骤（体检 → 每个模块 → 模块里每个检查）
- track(items, ...)  边循环边报进度
- phases([...])      依次跑几个检查，每个占同样一段
- Watched(be)        包住后端：读注册表、看文件夹、停服务时自动更新“细节”；
                     建还原点、清理系统组件这类慢操作按预计时间慢慢往前走，不会卡住不动

同一时间只有一个操作在跑（界面上有遮罩），所以用一份全局状态就够了。
"""
from __future__ import annotations

from .i18n import tr

import math
import threading
import time
from contextlib import contextmanager

_lock = threading.Lock()
_st = {"pct": 0.0, "text": "", "detail": "", "start": 0.0, "eta": None}
_spans: list[tuple[float, float]] = [(0.0, 1.0)]
_stop = {"allowed": False, "asked": False}


class Stopped(BaseException):
    """用户按了“停止”。继承 BaseException：模块里“出错就跳过”的 except Exception 拦不住它，能一路停到底。"""


def reset(text: str = "", stoppable: bool = False) -> None:
    """开始一个新操作。stoppable=True 只给“扫描”用：扫描半路停下没有任何影响；
    修复、删除半路停会留下做了一半的改动，所以不让停（界面上也不显示停止按钮）。"""
    with _lock:
        _st.update(pct=0.0, text=text, detail="", start=time.time(), eta=None)
        del _spans[1:]
        _stop.update(allowed=stoppable, asked=False)


def done() -> None:
    _stop.update(allowed=False, asked=False)


def request_stop() -> None:
    _stop["asked"] = True


def stopping() -> bool:
    return _stop["allowed"] and _stop["asked"]


def check() -> None:
    """扫描里随时可以调用：用户按了停止就立刻抛出 Stopped。报进度的函数都会顺便检查。"""
    if _stop["allowed"] and _stop["asked"]:
        raise Stopped()


def set_text(text: str) -> None:
    check()
    _st["text"] = text
    _st["detail"] = ""


def note(detail: str) -> None:
    check()
    _st["detail"] = detail


def frac(f: float) -> None:
    check()
    lo, hi = _spans[-1]
    p = lo + (hi - lo) * max(0.0, min(1.0, f))
    with _lock:
        _st["eta"] = None
        if p > _st["pct"]:
            _st["pct"] = p


@contextmanager
def span(lo: float, hi: float):
    plo, phi = _spans[-1]
    _spans.append((plo + (phi - plo) * lo, plo + (phi - plo) * hi))
    try:
        yield
    finally:
        _spans.pop()
        with _lock:
            _st["eta"] = None
            end = plo + (phi - plo) * hi
            if end > _st["pct"]:
                _st["pct"] = end


def track(items, text: str | None = None, detail=None):
    """for x in track(列表, "正在…", detail=lambda x: x.title)：每处理一项往前走一格。
    循环体里再用 track / phases，会自动在这一格里再细分。"""
    items = list(items)
    n = len(items) or 1
    if text:
        set_text(text)
    for i, it in enumerate(items):
        check()
        with span(i / n, (i + 1) / n):
            if detail:
                try:
                    note(str(detail(it)))
                except Exception:  # noqa: BLE001  显示用，出错不影响干活
                    pass
            yield it


def phases(steps) -> list:
    """steps: [(说明, 无参函数)]；依次执行，结果（列表）拼起来返回。"""
    out = []
    n = len(steps) or 1
    for i, (label, fn) in enumerate(steps):
        with span(i / n, (i + 1) / n):
            set_text(label)
            out += fn()
    return out


def soft(n: int, half: int) -> float:
    """总数事先不知道时的估计：做了 n 个，大约做到 half 个时算一半。永远到不了 1。"""
    return n / (n + half) if n > 0 else 0.0


@contextmanager
def expect(seconds: float, text: str | None = None):
    """接下来是一个不知道进度的慢操作：按预计时间平滑地往前走（最多走完剩下的一半）。"""
    if text:
        note(text)
    with _lock:
        lo = _st["pct"]
        hi = lo + (_spans[-1][1] - lo) * 0.5
        _st["eta"] = (time.time(), max(0.5, seconds), lo, hi)
    try:
        yield
    finally:
        with _lock:
            e = _st["eta"]
            if e:
                _st["pct"] = max(_st["pct"], e[3])
            _st["eta"] = None


def snapshot() -> dict:
    with _lock:
        p = _st["pct"]
        e = _st["eta"]
        if e:
            t0, dur, lo, hi = e
            p = max(p, lo + (hi - lo) * (1 - math.exp(-2.5 * (time.time() - t0) / dur)))
        return {"pct": min(99, int(p * 100)), "text": _st["text"], "detail": _st["detail"],
                "stoppable": _stop["allowed"], "stopping": _stop["allowed"] and _stop["asked"],
                "elapsed": int(time.time() - _st["start"]) if _st["start"] else 0}


# ---------- 包住后端，自动报“正在做什么” ----------
# 慢操作：(预计秒数, 说明)；说明里的 {0} 换成第一个参数
SLOW = {
    "create_restore_point": (60, tr("progress.1")),
    "component_store": (60, tr("progress.2")),
    "component_cleanup": (600, tr("progress.3")),
    "run_wsreset": (20, tr("progress.4")),
    "set_hibernate": (5, tr("progress.5")),
    "hibernate_info": (2, tr("progress.6")),
    "reserved_storage": (3, tr("progress.7")),
    "stop_service": (8, tr("progress.8")),
    "start_service": (5, tr("progress.9")),
    "stop_explorer": (3, tr("progress.10")),
    "start_explorer": (3, tr("progress.11")),
    "check_connectivity": (5, tr("progress.12")),
    "winsock_reset": (5, tr("progress.13")),
    "ip_reset": (5, tr("progress.14")),
    "flush_dns": (3, tr("progress.15")),
    "dhcp_renew": (15, tr("progress.16")),
    "reset_winhttp_proxy": (3, tr("progress.17")),
    "set_dns_auto": (5, tr("progress.18")),
    "enable_adapter": (8, tr("progress.19")),
    "boot_events": (8, tr("progress.20")),
    "disk_usage": (2, tr("progress.21")),
}
QUICK = {
    "rename_path": tr("progress.22"),
    "recycle": tr("progress.23"),
    "reg_delete_key": tr("progress.24"),
    "reg_delete_value": tr("progress.24"),
    "reg_set": tr("progress.25"),
    "set_service_start": tr("progress.26"),
    "set_task_enabled": tr("progress.27"),
    "reg_export": tr("progress.28"),
}


class Watched:
    """把后端包一层：原样转发所有调用，顺便更新进度里的“细节”。"""

    def __init__(self, be):
        object.__setattr__(self, "_b", be)

    def __getattr__(self, name):
        v = getattr(self._b, name)
        if not callable(v) or name.startswith("_"):
            return v

        def call(*a, **k):
            first = str(a[0]) if a else ""
            if name in SLOW:
                sec, txt = SLOW[name]
                with expect(sec, txt.format(first)):
                    return v(*a, **k)
            if name in QUICK:
                note(QUICK[name].format(first))
            elif first and ("\\" in first or "/" in first):
                note(first)
            return v(*a, **k)
        return call

    def __setattr__(self, name, value):
        setattr(self._b, name, value)
