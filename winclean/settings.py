"""拂尘的设置：存在数据文件夹（exe 旁边的“拂尘数据”）里的 设置.json，下次打开照样有效。

以后加设置项：在 DEFAULTS 里加一行（名字: 默认值），界面“设置”页加一个选项就行。
这个文件不能引用界面文字（i18n 启动时要先读这里的语言设置）。
"""
from __future__ import annotations

import json
import os
import sys

FILE = "设置.json"
DATA_NAMES = ("拂尘数据", "净盾数据")
DEFAULTS = {
    "language": "auto",      # auto = 跟随 Windows 显示语言；或 zh / en / 以后加的语种
}


def find_data_dir() -> str | None:
    """只读地找数据文件夹（和 gui.api.app_dir 放的位置一致），找不到返回 None。
    FUCHEN_DATA_DIR 可以指定（预览、测试用）。"""
    env = os.environ.get("FUCHEN_DATA_DIR")
    if env:
        return env
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()
    homes = [base, os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")]
    for h in homes:
        for n in DATA_NAMES:
            d = os.path.join(h, n)
            if os.path.isfile(os.path.join(d, FILE)):
                return d
    return None


def load(data_dir: str | None) -> dict:
    """读设置；文件不在、坏了、某项不认识，都用默认值顶上。"""
    out = dict(DEFAULTS)
    if not data_dir:
        return out
    try:
        with open(os.path.join(data_dir, FILE), encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict):
            out.update({k: v for k, v in got.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
    except (OSError, ValueError):
        pass
    return out


def save(data_dir: str, changes: dict) -> dict:
    """改几项、存盘，返回改完的全部设置。不认识的项不存。先写临时文件再换名，断电也不会写坏。"""
    cur = load(data_dir)
    for k, v in (changes or {}).items():
        if k in DEFAULTS and isinstance(v, type(DEFAULTS[k])):
            cur[k] = v
    os.makedirs(data_dir, exist_ok=True)
    p = os.path.join(data_dir, FILE)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return cur
