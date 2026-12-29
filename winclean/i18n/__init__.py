"""界面文字（多语种）：所有给人看的文字都放在这个文件夹的语言资源里，代码里只写名字。

- zh.json 中文、en.json 英文；以后加语种，加一个 xx.json 就行，不用改代码。
- 自动认语言：Windows 显示语言是中文就用中文，其他一律英文；用户在“设置”里选过就用选的（存在 设置.json）；
  测试时可以用环境变量 FUCHEN_LANG=zh/en 指定。
- 某个语种缺了哪条，就用中文那条顶上，不会显示空白。
- 打包时这些文件一起打进 exe 里，始终只有一个 exe。
"""
from __future__ import annotations

import json
import os
import sys



def _dir() -> str:
    base = getattr(sys, "_MEIPASS", None)
    if base and os.path.isdir(os.path.join(base, "i18n")):
        return os.path.join(base, "i18n")
    return os.path.dirname(os.path.abspath(__file__))


# Windows 语言号的低 10 位是主语言。以后加语种：放一个 xx.json 进来就行，这里已经认得常见的几种。
PRIMARY = {0x04: "zh", 0x09: "en", 0x11: "ja", 0x12: "ko", 0x07: "de", 0x0C: "fr", 0x0A: "es",
           0x19: "ru", 0x16: "pt", 0x10: "it", 0x1F: "tr", 0x2A: "vi", 0x1E: "th", 0x21: "id", 0x01: "ar"}


def _from_langid(lid: int) -> str:
    """中文（简体、繁体、香港、新加坡都算）用中文；其他语种有资源文件就用它，没有就用英文。"""
    code = PRIMARY.get(lid & 0x3FF, "en")
    return code if code in ("zh", "en") or os.path.exists(os.path.join(_dir(), code + ".json")) else "en"


def system_lang() -> str:
    """Windows 显示语言对应的语种（不看用户设置）。"""
    if sys.platform == "win32":
        try:
            import ctypes
            return _from_langid(ctypes.windll.kernel32.GetUserDefaultUILanguage())
        except Exception:  # noqa: BLE001
            return "en"
    return "zh"          # 开发用的 Linux 模拟环境默认中文


def _have(code: str) -> bool:
    return bool(code) and os.path.exists(os.path.join(_dir(), code + ".json"))


def detect() -> str:
    """先看环境变量 FUCHEN_LANG（测试用），再看用户在“设置”里选的，最后跟随 Windows。"""
    env = (os.environ.get("FUCHEN_LANG") or "").strip().lower()
    if env:
        return env if _have(env) else "en"
    try:
        from .. import settings
        chosen = settings.load(settings.find_data_dir()).get("language", "auto")
    except Exception:  # noqa: BLE001
        chosen = "auto"
    if chosen != "auto" and _have(chosen):
        return chosen
    return system_lang()


def available() -> list:
    """有资源文件的语种：[{code, name}]，name 是这个语种自己的叫法（中文、English…）。"""
    out = []
    for f in sorted(os.listdir(_dir())):
        if f.endswith(".json"):
            code = f[:-5]
            out.append({"code": code, "name": _load(code).get("lang.name", code)})
    out.sort(key=lambda x: (x["code"] != "zh", x["code"] != "en", x["code"]))
    return out


def _load(lang: str) -> dict:
    try:
        with open(os.path.join(_dir(), lang + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


LANG = detect()
_ZH = _load("zh")
_CUR = _ZH if LANG == "zh" else {**_ZH, **_load(LANG)}


def tr(key: str, *args) -> str:
    """按名字取当前语种的文字；有参数时把 {0} {1} … 换成参数。"""
    s = _CUR.get(key, key)
    return s.format(*args) if args else s


def table() -> dict:
    """给界面用：当前语种的全部文字（缺的已用中文补上）。"""
    return _CUR


def js() -> str:
    """界面一打开就要用的 lang.js：当前语种和全部文字。"""
    return "window.LANG=" + json.dumps(LANG) + ";window.I18N=" + json.dumps(_CUR, ensure_ascii=False) + ";"
