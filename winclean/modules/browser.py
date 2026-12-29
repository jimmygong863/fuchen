"""浏览器主页/默认搜索被篡改：检测与修复。

流氓软件常用的几种手法，按能否安全修复分开处理：
1. 浏览器快捷方式后面被加了网址（chrome.exe "http://导航站/?tn=推广号"）——去掉网址参数，保留其它参数；
2. 用“组策略”锁定主页、新标签页、默认搜索，或强制安装扩展（浏览器会显示“由你的组织管理”）——删除这些策略值；
3. IE/系统的起始页被改——恢复为 Windows 默认；
4. 火狐 user.js 里写死主页——注释掉那一行；
5. Chrome/Edge 设置文件里的主页和搜索被改——只提示，不直接改文件
   （浏览器对设置文件有完整性校验，外部修改会被当成篡改），引导用户在浏览器里“重置设置”。
所有修改前都备份（注册表值和被改的文件），可在“备份还原”里还原。
"""
from __future__ import annotations

from ..i18n import tr

import glob
import json
import os
import re
from urllib.parse import urlparse

from ..backend.base import Backend, REG_SZ
from ..common import Finding, RegBackup
from .startup import lnk_set_args, parse_lnk
from .. import progress

BROWSERS = {
    "chrome.exe": "Chrome", "msedge.exe": "Edge", "firefox.exe": "Firefox", "iexplore.exe": "IE",
    "opera.exe": "Opera", "brave.exe": "Brave", "360se.exe": tr("modules.browser.1"), "360chrome.exe": tr("modules.browser.2"),
    "qqbrowser.exe": tr("modules.browser.3"), "sogouexplorer.exe": tr("modules.browser.4"), "2345explorer.exe": tr("modules.browser.5"),
    "liebao.exe": tr("modules.browser.6"), "ucbrowser.exe": tr("modules.browser.7"), "vivaldi.exe": "Vivaldi",
}
# 常见的导航站/推广劫持特征（检测用数据）
HIJACK = re.compile(
    r"(hao123\.com|2345\.(com|cn)|hao\.360\.(cn|com)|duba\.(com|net)|114la\.com|7654\.com|9991\.com|"
    r"uc123\.com|hao\.qq\.com/\?unc|123\.sogou\.com|daohang|mystartsearch|search\.conduit|delta-search|"
    r"babylon\.com|trovi\.com|snap\.do|mysearch\.com|searchlock|yessearches|sweet-page|"
    r"baidu\.com/.*[?&](tn|ch)=|sogou\.com/.*[?&]pid=|so\.com/.*[?&]src=)", re.I)
URL_TOKEN = re.compile(r'"?((?:https?://|www\.)[^\s"]+)"?', re.I)
IE_DEFAULT = "https://go.microsoft.com/fwlink/p/?LinkId=255141"

POLICY_ROOTS = [("HKLM", tr("modules.browser.8")), ("HKCU", tr("modules.browser.9"))]
POLICY_BROWSERS = [("Google\\Chrome", "Chrome"), ("Microsoft\\Edge", "Edge")]
POLICY_VALUES = {
    "HomepageLocation": tr("modules.browser.10"), "NewTabPageLocation": tr("modules.browser.11"),
    "DefaultSearchProviderSearchURL": tr("modules.browser.12"), "DefaultSearchProviderName": tr("modules.browser.13"),
}
POLICY_LISTS = {"RestoreOnStartupURLs": tr("modules.browser.14"), "ExtensionInstallForcelist": tr("modules.browser.15")}

SHORTCUT_DIRS = [
    "%USERPROFILE%\\Desktop", "C:\\Users\\Public\\Desktop",
    "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs",
    "C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs",
    "%APPDATA%\\Microsoft\\Internet Explorer\\Quick Launch",
]
PREFS = [
    ("Chrome", "%LOCALAPPDATA%\\Google\\Chrome\\User Data"),
    ("Edge", "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data"),
]


def is_hijack(url: str) -> bool:
    return bool(url and HIJACK.search(url))


def _host(url: str) -> str:
    u = url if "://" in url else "http://" + url
    return urlparse(u).netloc or url


class BrowserGuard:
    name = "browser"

    def __init__(self, be: Backend):
        self.be = be

    def scan(self) -> list[Finding]:
        out: list[Finding] = []
        fns = (self._shortcuts, self._policies, self._ie, self._firefox, self._prefs, self._extensions)
        names = {"_shortcuts": tr("modules.browser.16"), "_policies": tr("modules.browser.17"), "_ie": tr("modules.browser.18"),
                 "_firefox": tr("modules.browser.19"), "_prefs": tr("modules.browser.20"), "_extensions": tr("modules.browser.21")}
        for fn in progress.track(fns):
            progress.set_text(names.get(fn.__name__, tr("modules.browser.22")))
            try:
                out += fn()
            except Exception as e:  # noqa: BLE001  某一类失败不影响其它
                out.append(Finding("browser", tr("modules.browser.23"), fn.__name__, str(e), "", risk="medium",
                                   selected=False, extra={"kind": "error", "fixable": False}))
        return out

    # ---------- 1. 快捷方式 ----------
    def _shortcuts(self):
        out, seen = [], set()
        for d in SHORTCUT_DIRS:
            wd = self.be.expand(d)
            hd = self.be.host_path(wd)
            if not os.path.isdir(hd):
                continue
            for root, _dirs, files in os.walk(hd):
                for fn in files:
                    if not fn.lower().endswith(".lnk"):
                        continue
                    hp = os.path.join(root, fn)
                    if hp in seen:
                        continue
                    seen.add(hp)
                    info = parse_lnk(hp)
                    if not info:
                        continue
                    exe = info["target"].replace("/", "\\").rsplit("\\", 1)[-1].lower()
                    if exe not in BROWSERS:
                        continue
                    urls = [m.group(1) for m in URL_TOKEN.finditer(info["args"])]
                    if not urls:
                        continue
                    rest = URL_TOKEN.sub("", info["args"]).strip()
                    rest = re.sub(r"\s{2,}", " ", rest)
                    bad = any(is_hijack(u) for u in urls)
                    winp = wd + hp[len(hd):].replace(os.sep, "\\")
                    out.append(Finding(
                        "browser", tr("modules.browser.24"), tr("modules.browser.25", fn[:-4], BROWSERS[exe]),
                        tr("modules.browser.26", ', '.join(_host(u) for u in urls)), winp,
                        risk="low" if bad else "medium", selected=bad,
                        extra={"kind": "lnk", "urls": urls, "keep_args": rest, "fixable": True,
                               "warnings": [tr("modules.browser.27")] if bad else []}))
        return out

    # ---------- 2. 组策略锁定 ----------
    def _policies(self):
        out = []
        for root, who in POLICY_ROOTS:
            for sub, bname in POLICY_BROWSERS:
                key = f"{root}\\SOFTWARE\\Policies\\{sub}"
                vals = self.be.reg_values(key)
                for name, label in POLICY_VALUES.items():
                    if name in vals:
                        url = str(vals[name][1])
                        bad = is_hijack(url)
                        out.append(self._policy(tr("modules.browser.28", bname, label), url, key, name, who, bad))
                for lname, label in POLICY_LISTS.items():
                    for name, (_t, v) in self.be.reg_values(f"{key}\\{lname}").items():
                        v = str(v)
                        bad = is_hijack(v)
                        out.append(self._policy(f"{bname} {label}", v, f"{key}\\{lname}", name, who, bad,
                                                ext=lname == "ExtensionInstallForcelist"))
        return out

    def _policy(self, title, value, key, name, who, bad, ext=False):
        detail = (tr("modules.browser.29", value.split(';')[0], who) if ext else tr("modules.browser.30", value, who))
        warn = [tr("modules.browser.27")] if bad else []
        return Finding("browser", tr("modules.browser.31"), title, detail + tr("modules.browser.32"),
                       key, value=name, risk="low" if bad else "medium", selected=bad,
                       extra={"kind": "policy", "fixable": True, "warnings": warn})

    # ---------- 3. IE / 系统起始页 ----------
    def _ie(self):
        out = []
        for root in ("HKCU", "HKLM"):
            key = f"{root}\\Software\\Microsoft\\Internet Explorer\\Main"
            for name, label in (("Start Page", tr("modules.browser.33")), ("Search Page", tr("modules.browser.34")), ("Default_Page_URL", tr("modules.browser.35"))):
                v = self.be.reg_get(key, name)
                if v and is_hijack(str(v)):
                    out.append(Finding("browser", tr("modules.browser.36"), f"IE {label}", str(v), key, value=name,
                                       risk="low", selected=True,
                                       extra={"kind": "ie", "fixable": True, "warnings": [tr("modules.browser.27")]}))
        return out

    # ---------- 4. 火狐 user.js ----------
    def _firefox(self):
        out = []
        base = self.be.host_path(self.be.expand("%APPDATA%\\Mozilla\\Firefox\\Profiles"))
        for uj in glob.glob(os.path.join(base, "*", "user.js")):
            with open(uj, encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()
            bad = [ln for ln in lines if re.search(r'user_pref\(\s*"(browser\.startup\.homepage|browser\.newtab\.url|'
                                                    r'keyword\.URL|browser\.search\.defaulturl)"', ln)
                   and is_hijack(ln) and not ln.lstrip().startswith("//")]
            if bad:
                winp = self.be.expand("%APPDATA%\\Mozilla\\Firefox\\Profiles") + uj[len(base):].replace(os.sep, "\\")
                out.append(Finding("browser", tr("modules.browser.37"), "Firefox user.js", tr("modules.browser.38").join(b.strip() for b in bad),
                                   winp, risk="low", selected=True,
                                   extra={"kind": "userjs", "fixable": True, "lines": bad,
                                          "warnings": [tr("modules.browser.27")]}))
        return out

    # ---------- 5. Chrome/Edge 设置文件（只提示） ----------
    def _prefs(self):
        out = []
        for bname, d in PREFS:
            base = self.be.host_path(self.be.expand(d))
            for pf in glob.glob(os.path.join(base, "*", "Preferences")):
                try:
                    with open(pf, encoding="utf-8") as f:
                        p = json.load(f)
                except (OSError, ValueError):
                    continue
                prof = os.path.basename(os.path.dirname(pf))
                urls = [p.get("homepage", "")] + list((p.get("session") or {}).get("startup_urls") or [])
                srch = (((p.get("default_search_provider_data") or {}).get("template_url_data") or {}).get("url", ""))
                bad = [u for u in urls + [srch] if is_hijack(u)]
                if bad:
                    out.append(Finding("browser", tr("modules.browser.39"), tr("modules.browser.40", bname, prof),
                                       tr("modules.browser.41").join(_host(u) for u in bad) + tr("modules.browser.42"),
                                       self.be.expand(d) + "\\" + prof, risk="medium", selected=False,
                                       extra={"kind": "prefs", "fixable": False, "browser": bname,
                                              "warnings": [tr("modules.browser.27")]}))
        return out

    def _extensions(self):
        """普通安装的扩展里，改主页、改搜索引擎、改启动页或新标签页的（常见的捆绑推广手法）。
        扩展要在浏览器里移除，这里只提示，不动文件。"""
        from .network import _ext_name
        out = []
        for bname, d in PREFS:
            base = self.be.host_path(self.be.expand(d))
            for mf in glob.glob(os.path.join(glob.escape(base), "*", "Extensions", "*", "*", "manifest.json")):
                try:
                    with open(mf, encoding="utf-8-sig") as f:
                        m = json.load(f)
                except (OSError, ValueError):
                    continue
                so = m.get("chrome_settings_overrides") or {}
                what = []
                if so.get("homepage"):
                    what.append(tr("modules.browser.10"))
                if so.get("search_provider"):
                    what.append(tr("modules.browser.43"))
                if so.get("startup_pages"):
                    what.append(tr("modules.browser.44"))
                if (m.get("chrome_url_overrides") or {}).get("newtab"):
                    what.append(tr("modules.browser.11"))
                if not what:
                    continue
                urls = [str(so.get("homepage") or ""), str((so.get("search_provider") or {}).get("search_url") or "")]
                urls += [str(u) for u in (so.get("startup_pages") or [])]
                bad = any(is_hijack(u) for u in urls if u)
                name = _ext_name(m, os.path.dirname(mf))
                ext_id = os.path.basename(os.path.dirname(os.path.dirname(mf)))
                prof = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(mf)))))
                out.append(Finding("browser", tr("modules.browser.45"), tr("modules.browser.46", bname, prof, name) + tr("modules.browser.41").join(what),
                                   tr("modules.browser.47", ext_id, bname), self.be.expand(d) + "\\" + prof,
                                   risk="high" if bad else "medium", selected=False,
                                   extra={"kind": "extension", "fixable": False, "browser": bname,
                                          "warnings": [tr("modules.browser.27")] if bad else []}))
        return out

    # ---------- 修复 ----------
    def fix(self, findings, backup_dir=None) -> dict:
        sel = [f for f in findings if f.selected and f.extra.get("fixable")]
        bk = RegBackup(self.be, backup_dir) if backup_dir and sel else None
        done, errors = 0, []
        for f in progress.track(sel, tr("modules.browser.48"), lambda f: f.title):
            k = f.extra["kind"]
            try:
                if k == "lnk":
                    hp = self.be.host_path(f.target)
                    if bk:
                        bk.add_file(f.target)
                    with open(hp, "rb") as fh:
                        data = fh.read()
                    with open(hp, "wb") as fh:
                        fh.write(lnk_set_args(data, f.extra["keep_args"]))
                elif k == "policy":
                    if bk:
                        bk.add_value(f.target, f.value)
                    self.be.reg_delete_value(f.target, f.value)
                elif k == "ie":
                    if bk:
                        bk.add_value(f.target, f.value)
                    self.be.reg_set(f.target, f.value, REG_SZ, IE_DEFAULT)
                elif k == "userjs":
                    hp = self.be.host_path(f.target)
                    if bk:
                        bk.add_file(f.target)
                    with open(hp, encoding="utf-8", errors="ignore") as fh:
                        lines = fh.read().splitlines()
                    bad = set(f.extra["lines"])
                    lines = ["// [已被拂尘注释] " + ln if ln in bad else ln for ln in lines]
                    with open(hp, "w", encoding="utf-8") as fh:
                        fh.write("\n".join(lines) + "\n")
                done += 1
            except PermissionError:
                errors.append(tr("modules.browser.50", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.browser.51", f.title, e))
        path = bk.write() if bk else None
        return {"done": done, "fixed": done, "errors": errors, "backup": path}
