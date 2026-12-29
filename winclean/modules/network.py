"""非法代理清理与断网修复。

检查项：
  1. 系统代理（IE/Edge/Chrome 共用）：ProxyEnable+ProxyServer、AutoConfigURL(PAC)、AutoDetect
     —— 指向的代理连不上、或是本机端口但没有程序在监听，判为“失效/非法代理”，这是断网最常见原因。
  2. 组策略锁定的代理（HKLM/HKCU Policies）——常见于流氓软件锁定主页/代理。
  3. WinHTTP 代理（系统服务、Windows 更新走这个）。
  4. 环境变量 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY。
  5. hosts 文件：劫持了常用/检测域名，或条目异常多。
  6. 网卡 DNS 被手工改成不可用或可疑的地址。
  7. 网卡被禁用、没拿到 IP 地址（169.254.x.x）。
  8. 上网必需的系统服务被禁用（DHCP 客户端、DNS 客户端、网络位置感知等）。
  9. IPv6 被整个关掉（微软不建议，部分功能会出问题；默认不勾选）。
 10. Chrome/Edge 里有能接管代理的扩展（只提示，请在浏览器扩展页里关）。
 11. Winsock（LSP 注入导致全部断网）、TCP/IP 协议栈——只能在修复时依次重置。
修复顺序按“影响小 → 影响大”，每步后重新做联网检测，通了就停（除非 force）。
"""
from __future__ import annotations

from ..i18n import tr

import glob
import ipaddress
import json
import os
import re

from ..backend.base import Backend, REG_DWORD, REG_SZ
from ..backend.sim import _proxy_endpoints
from ..common import Finding, RegBackup
from .. import progress

IS_KEY = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings"
POLICY_KEYS = [
    "HKCU\\Software\\Policies\\Microsoft\\Internet Explorer\\Control Panel",
    "HKLM\\SOFTWARE\\Policies\\Microsoft\\Internet Explorer\\Control Panel",
    "HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\CurrentVersion\\Internet Settings",
]
ENV_KEYS = ["HKCU\\Environment",
            "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment"]
PROXY_ENV = ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy")
HOSTS = "C:\\Windows\\System32\\drivers\\etc\\hosts"
DEFAULT_HOSTS = """# Copyright (c) 1993-2009 Microsoft Corp.
#
# This is a sample HOSTS file used by Microsoft TCP/IP for Windows.
#
# localhost name resolution is handled within DNS itself.
#\t127.0.0.1       localhost
#\t::1             localhost
"""
# 被劫持后影响上网/更新/安全软件的域名（出现在 hosts 里指向非本机地址时高危）
SENSITIVE_DOMAINS = re.compile(
    r"(msftconnecttest|msftncsi|windowsupdate|microsoft\.com|update\.microsoft|baidu\.com|qq\.com|"
    r"taobao\.com|alipay|google\.|bing\.com|163\.com|weixin|icbc|ccb\.com|boc\.cn|abchina|cmbchina)", re.I)
# 公认可用的公共 DNS，手工设置成这些不算问题
KNOWN_DNS = {"114.114.114.114", "114.114.115.115", "223.5.5.5", "223.6.6.6", "119.29.29.29",
             "180.76.76.76", "8.8.8.8", "8.8.4.4", "1.1.1.1", "1.0.0.1", "9.9.9.9",
             "208.67.222.222", "208.67.220.220", "2400:3200::1", "2400:3200:baba::1", "240c::6666"}


SERVICES = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
# 上网必需的服务和它们的默认启动方式（2 自动 / 3 手动）
NET_SERVICES = {"Dhcp": (tr("modules.network.1"), 2), "Dnscache": (tr("modules.network.2"), 2), "nsi": (tr("modules.network.3"), 2),
                "NlaSvc": (tr("modules.network.4"), 2), "netprofm": (tr("modules.network.5"), 3), "WlanSvc": (tr("modules.network.6"), 2),
                "Netman": (tr("modules.network.7"), 3)}
TCPIP6 = "HKLM\\SYSTEM\\CurrentControlSet\\Services\\Tcpip6\\Parameters"
BROWSER_DATA = {"Chrome": "%LOCALAPPDATA%\\Google\\Chrome\\User Data",
                "Edge": "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data"}


# 常用代理软件的本机端口（按常见程度排）。系统代理连不上时，在这里面找正在运行的。
LOCAL_PROXY_PORTS = [(7897, "Clash Verge"), (7890, "Clash / Mihomo"), (10808, "v2rayN"),
                     (10809, tr("modules.network.8")), (1080, tr("modules.network.9")), (2080, tr("modules.network.10"))]

def _is_private(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


class NetworkRepair:
    name = "network"

    def __init__(self, be: Backend):
        self.be = be

    # ---------- 扫描 ----------
    def scan(self) -> list[Finding]:
        return progress.phases([
            (tr("modules.network.11"), self._system_proxy), (tr("modules.network.12"), self._policy_proxy),
            (tr("modules.network.13"), self._winhttp), (tr("modules.network.14"), self._env_proxy),
            (tr("modules.network.15"), self._hosts), (tr("modules.network.16"), self._dns), (tr("modules.network.17"), self._adapters),
            (tr("modules.network.18"), self._net_services), (tr("modules.network.19"), self._ipv6),
            (tr("modules.network.20"), self._proxy_extensions)])

    def _adapters(self):
        ads = self.be.adapters()
        if not ads:
            return []
        out = []
        any_up = any(a["status"] == "up" for a in ads)
        for a in ads:
            if a["status"] == "disabled" and a.get("hw", True):
                out.append(Finding("network", tr("modules.network.21"), tr("modules.network.22", a['name']), (a.get("desc") or "") + (
                    tr("modules.network.23") if not any_up else tr("modules.network.24")),
                    a["name"], risk="low" if not any_up else "medium", selected=not any_up,
                    extra={"adapter": a["name"]}))
            if a["status"] == "up" and any(i.startswith("169.254.") for i in a.get("ip", [])):
                out.append(Finding("network", tr("modules.network.25"), tr("modules.network.26", a['name']),
                                   tr("modules.network.27"),
                                   a["name"], risk="low", selected=True, extra={"adapter": a["name"]}))
        return out

    def _net_services(self):
        out = []
        for svc, (title, start) in NET_SERVICES.items():
            key = f"{SERVICES}\\{svc}"
            if self.be.reg_key_exists(key) and self.be.reg_get(key, "Start") == 4:
                out.append(Finding("network", tr("modules.network.28"), tr("modules.network.29", title, svc),
                                   tr("modules.network.30"), key, value="Start",
                                   risk="low", selected=True, extra={"service": svc, "to": start, "name": title}))
        return out

    def _ipv6(self):
        v = self.be.reg_get(TCPIP6, "DisabledComponents")
        if not isinstance(v, int) or not (v & 0x01 or (v & 0xFF) == 0xFF):
            return []
        return [Finding("network", tr("modules.network.31"), tr("modules.network.32"),
                        tr("modules.network.33", v), TCPIP6, value="DisabledComponents",
                        risk="medium", selected=False)]

    def _proxy_extensions(self):
        out = []
        for browser, root in BROWSER_DATA.items():
            hroot = self.be.host_path(self.be.expand(root))
            for mf in glob.glob(os.path.join(glob.escape(hroot), "*", "Extensions", "*", "*", "manifest.json")):
                try:
                    with open(mf, encoding="utf-8-sig") as f:
                        m = json.load(f)
                except (OSError, ValueError):
                    continue
                perms = [p for p in (m.get("permissions") or []) if isinstance(p, str)]
                if "proxy" not in perms:
                    continue
                name = _ext_name(m, os.path.dirname(mf))
                ext_id = os.path.basename(os.path.dirname(os.path.dirname(mf)))
                out.append(Finding("network", tr("modules.network.34"), tr("modules.network.35", browser, name),
                                   tr("modules.network.36", ext_id), self.be.win_path(mf) if hasattr(self.be, "win_path") else mf,
                                   risk="medium", selected=False, extra={"fixable": False}))
        return out

    def _running_proxy(self, dead: str) -> tuple[str, str] | None:
        """系统代理连不上时，看看本机常用代理端口有没有正在运行的（换了代理软件、升级后端口变了）。
        要确认真是代理（发 CONNECT 试一下），只给能用的；一个都没有就返回 None。"""
        dead_eps = set(_proxy_endpoints(dead))
        for port, name in LOCAL_PROXY_PORTS:
            if ("127.0.0.1", port) in dead_eps:
                continue
            progress.note(tr("modules.network.37", port, name))
            if self.be.http_proxy_ok("127.0.0.1", port):
                return f"127.0.0.1:{port}", name
        return None

    def _proxy_alive(self, server: str) -> tuple[bool, str]:
        eps = _proxy_endpoints(server)
        if not eps:
            return False, tr("modules.network.38")
        for h, p in eps:
            if not self.be.tcp_port_open(h, p):
                where = tr("modules.network.39") if h in ("127.0.0.1", "localhost", "::1") else ""
                return False, tr("modules.network.40", where, h, p)
        return True, tr("modules.network.41")

    def _system_proxy(self):
        be, out = self.be, []
        v = be.reg_values(IS_KEY)
        get = lambda n, d=None: next((x[1] for k, x in v.items() if k.lower() == n.lower()), d)  # noqa: E731
        if get("ProxyEnable", 0):
            srv = str(get("ProxyServer", ""))
            alive, why = self._proxy_alive(srv)
            extra = {"alive": alive, "server": srv}
            if not alive:
                alt = self._running_proxy(srv)
                if alt:
                    extra.update(alt=alt[0], alt_name=alt[1])
                    why += tr("modules.network.42", alt[0], alt[1])
                else:
                    why += tr("modules.network.43")
            out.append(Finding(
                "network", tr("modules.network.44") if alive else tr("modules.network.45"),
                tr("modules.network.47", srv or tr("modules.network.46")), why, IS_KEY, value="ProxyEnable",
                risk="medium" if alive else "low", selected=not alive, extra=extra))
        pac = get("AutoConfigURL")
        if pac:
            m = re.match(r"(?:https?)://([^/:]+)(?::(\d+))?", str(pac), re.I)
            alive = bool(m) and be.tcp_port_open(m.group(1), int(m.group(2) or 80))
            if str(pac).lower().startswith("file:"):
                alive = be.exists(re.sub(r"^file:/*", "", str(pac)).replace("/", "\\"))
            out.append(Finding(
                "network", tr("modules.network.48") if alive else tr("modules.network.45"),
                tr("modules.network.49", pac),
                tr("modules.network.50") if alive else tr("modules.network.51"),
                IS_KEY, value="AutoConfigURL", risk="medium" if alive else "low", selected=not alive,
                extra={"alive": alive}))
        return out

    def _policy_proxy(self):
        out = []
        for k in POLICY_KEYS:
            vals = self.be.reg_values(k)
            for name in vals:
                if name.lower() in ("proxy", "autoconfig", "proxysettingsperuser", "connsettings",
                                    "proxyserver", "proxyenable", "autoconfigurl"):
                    out.append(Finding("network", tr("modules.network.52"), tr("modules.network.53", name),
                                       tr("modules.network.54", k, name),
                                       k, value=name, risk="medium", selected=True))
        return out

    def _winhttp(self):
        p = self.be.winhttp_proxy()
        if not p:
            return []
        alive, why = self._proxy_alive(p)
        return [Finding("network", tr("modules.network.55") if alive else tr("modules.network.45"), tr("modules.network.56", p),
                        why + tr("modules.network.57"), "winhttp",
                        risk="medium" if alive else "low", selected=not alive, extra={"alive": alive})]

    def _env_proxy(self):
        out = []
        for k in ENV_KEYS:
            for name, (_, data) in self.be.reg_values(k).items():
                if name.lower() in PROXY_ENV:
                    alive, why = self._proxy_alive(str(data))
                    out.append(Finding("network", tr("modules.network.58") if alive else tr("modules.network.45"),
                                       tr("modules.network.59", name, data), why, k, value=name,
                                       risk="medium" if alive else "low", selected=not alive))
        return out

    def _hosts(self):
        path = self.be.host_path(HOSTS)
        if not os.path.exists(path):
            return [Finding("network", tr("modules.network.60"), tr("modules.network.61"), tr("modules.network.62"), HOSTS, risk="low")]
        bad, total = [], 0
        with open(path, encoding="utf-8", errors="ignore") as f:
            for ln, line in enumerate(f, 1):
                body = line.split("#", 1)[0].split()
                if len(body) < 2:
                    continue
                total += 1
                ip, names = body[0], body[1:]
                sens = [n for n in names if SENSITIVE_DOMAINS.search(n)]
                local = ip in ("127.0.0.1", "0.0.0.0", "::1")
                if sens and not local:
                    bad.append((ln, line.strip(), "high"))
                elif sens and local:
                    bad.append((ln, line.strip(), "block"))
        out = []
        for ln, text, kind in bad:
            title = (tr("modules.network.63", text.split()[1]) if kind == "high"
                     else tr("modules.network.64", text.split()[1]))
            out.append(Finding("network", tr("modules.network.65") if kind == "high" else tr("modules.network.66"), title,
                               tr("modules.network.67", ln, text), HOSTS, risk="low" if kind == "high" else "medium",
                               selected=kind == "high", extra={"line": ln}))
        if total > 2000:
            out.append(Finding("network", tr("modules.network.68"), tr("modules.network.69", total), tr("modules.network.70"),
                               HOSTS, risk="high", selected=False, extra={"reset": True}))
        return out

    def _dns(self):
        out = []
        for ad, servers in self.be.adapters_dns().items():
            if not servers:
                continue
            unknown = [s for s in servers if s not in KNOWN_DNS and not _is_private(s)]
            if unknown:
                out.append(Finding("network", tr("modules.network.71"), tr("modules.network.72", ad, ', '.join(servers)),
                                   tr("modules.network.73"),
                                   ad, risk="low", selected=True, extra={"adapter": ad}))
        return out

    # ---------- 修复 ----------
    def fix(self, findings: list[Finding], backup_dir: str, force: bool = False,
            winsock_if_still_down: bool = True) -> dict:
        be = self.be
        bk = RegBackup(be, backup_dir)
        steps, errors = [], []
        sel = [f for f in findings if f.selected and f.module == "network"]
        for f in sel:
            if f.target.startswith("HK") and f.value:
                bk.add_value(f.target, f.value)
                if f.value == "ProxyEnable":
                    bk.add_value(f.target, "ProxyServer")
        backup = bk.write()

        def step(desc, fn):
            progress.note(desc)
            try:
                fn()
                steps.append(desc)
            except PermissionError:
                errors.append(tr("modules.network.74", desc))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.network.75", desc, e))

        for f in progress.track(sel, tr("modules.network.76"), lambda f: f.title):
            if f.target == IS_KEY and f.value == "ProxyEnable" and f.extra.get("alt"):
                alt = f.extra["alt"]

                def repoint(alt=alt):
                    be.reg_set(IS_KEY, "ProxyServer", REG_SZ, alt)
                    be.reg_set(IS_KEY, "ProxyEnable", REG_DWORD, 1)
                step(tr("modules.network.77", alt, f.extra.get('alt_name', '')), repoint)
            elif f.target == IS_KEY and f.value == "ProxyEnable":
                step(tr("modules.network.78"), lambda: be.reg_set(IS_KEY, "ProxyEnable", REG_DWORD, 0))
            elif f.target == IS_KEY and f.value == "AutoConfigURL":
                step(tr("modules.network.79"), lambda: be.reg_delete_value(IS_KEY, "AutoConfigURL"))
            elif f.category == tr("modules.network.52"):
                step(tr("modules.network.80", f.value), lambda f=f: be.reg_delete_value(f.target, f.value))
            elif f.target == "winhttp":
                step(tr("modules.network.81"), be.reset_winhttp_proxy)
            elif f.target in ENV_KEYS:
                step(tr("modules.network.82", f.value), lambda f=f: be.reg_delete_value(f.target, f.value))
            elif f.category == tr("modules.network.21"):
                step(tr("modules.network.83", f.extra['adapter']), lambda f=f: be.enable_adapter(f.extra["adapter"]))
            elif f.category == tr("modules.network.28"):
                step(tr("modules.network.84", f.extra.get("name") or f.extra["service"]), lambda f=f: be.set_service_start(f.extra["service"], f.extra["to"]))
            elif f.category == tr("modules.network.31"):
                step(tr("modules.network.85"), lambda f=f: be.reg_delete_value(f.target, f.value))
            elif f.category == tr("modules.network.71"):
                step(tr("modules.network.86", f.extra['adapter']),
                     lambda f=f: be.set_dns_auto(f.extra["adapter"]))
        hosts_fix = [f for f in sel if f.target == HOSTS]
        if hosts_fix:
            step(tr("modules.network.87"), lambda: self._fix_hosts(hosts_fix, backup_dir))
        if any(f.category == tr("modules.network.25") for f in sel):
            step(tr("modules.network.88"), be.dhcp_renew)
        be.notify_settings_changed()
        step(tr("modules.network.89"), be.flush_dns)

        conn = be.check_connectivity()
        ok = lambda c: c["dns"] and c["http"]  # noqa: E731
        if winsock_if_still_down and not ok(conn):
            step(tr("modules.network.90"), be.winsock_reset)
            conn = be.check_connectivity()
        if winsock_if_still_down and not ok(conn):
            step(tr("modules.network.91"), be.ip_reset)
            conn = be.check_connectivity()
        if hasattr(be, "save"):
            be.save()
        return {"steps": steps, "errors": errors, "backup": backup, "connectivity": conn}

    def _fix_hosts(self, items, backup_dir):
        path = self.be.host_path(HOSTS)
        old = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="ignore") as f:
                old = f.read()
            import shutil
            import time
            dst = os.path.join(backup_dir, f"hosts_{time.strftime('%Y%m%d_%H%M%S')}.bak")
            n = 1
            while os.path.exists(dst):  # 同一秒内再次修复不覆盖上一份备份
                n += 1
                dst = os.path.join(backup_dir, f"hosts_{time.strftime('%Y%m%d_%H%M%S')}_{n}.bak")
            shutil.copy2(path, dst)
        if not old or any(i.extra.get("reset") or i.category == tr("modules.network.60") for i in items):
            new = DEFAULT_HOSTS
        else:
            drop = {i.extra["line"] for i in items if "line" in i.extra}
            lines = old.splitlines(keepends=True)
            new = "".join(("# [已被拂尘注释] " + l) if i in drop else l for i, l in enumerate(lines, 1))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)

    def diagnose(self) -> dict:
        return self.be.check_connectivity()


def _ext_name(m: dict, folder: str) -> str:
    """扩展名称：manifest 里是 __MSG_xxx__ 时去 _locales 里查。"""
    name = str(m.get("name") or "")
    mm = re.match(r"^__MSG_(.+)__$", name)
    if not mm:
        return name
    key = mm.group(1).lower()
    for loc in ("zh_CN", m.get("default_locale") or "en", "en"):
        try:
            with open(os.path.join(folder, "_locales", loc, "messages.json"), encoding="utf-8-sig") as f:
                msgs = {k.lower(): v for k, v in json.load(f).items()}
            if key in msgs:
                return str(msgs[key].get("message") or name)
        except (OSError, ValueError, AttributeError):
            continue
    return name
