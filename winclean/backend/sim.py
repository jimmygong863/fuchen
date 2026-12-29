"""模拟 Windows 后端：在 Linux 上开发与回测用。

- 注册表：JSON 文件里的树，键名/值名大小写不敏感（同 Windows）。
- 磁盘：沙盒目录 <root>/C 对应 C:\\，路径大小写不敏感地解析。
- 网络：状态存在 net.json；“能不能上网”由当前代理、DNS、hosts、Winsock 状态
  推算出来，所以清理模块修好了配置，联网检测才会真的变绿。
"""
from __future__ import annotations

import base64
import json
import os
import re

from .base import Backend, REG_BINARY, norm_key
from .sim_devices import SimDevicesMixin
from .sim_fix import SimFixMixin  # noqa: E402

DEFAULT_NET = {
    "winhttp_proxy": None,
    "adapters_dns": {"以太网": []},
    "bad_dns": [],            # 这些 DNS 服务器“不可用/被劫持”
    "listening_ports": [],    # 本机正在监听的端口（代理还活着）
    "reachable_hosts": [],    # 能连通的 host:port（代理服务器、PAC 服务器）
    "winsock_corrupted": False,
    "locked_files": [],       # 被占用的 Windows 路径（小写）
    "disabled_tasks": [],
    "boot_events": {},        # 同 Backend.boot_events()
    "adapters": [],           # [{name, status, hw, desc, ip}]
    "ip_corrupted": False,    # TCP/IP 协议栈损坏，netsh int ip reset 能修
    "dhcp_broken": False,     # 没拿到 IP（169.254.x.x），重新获取能修
    "stopped_services": [],   # 已停止的服务
    "explorer_running": True,
    "restore_points": [],     # 已创建的还原点描述
    "restore_point_fail": "", # 非空时创建还原点失败，内容是原因
    "hibernate": {"enabled": False, "type": ""},
    "component_store": {},    # {"size", "reclaimable", "recommended"}
    "reserved_storage": "",
    "disk": {},               # {"total", "free"}；空时按沙箱目录实际大小算
    "log": [],
}

TEST_DOMAINS = ("www.msftconnecttest.com", "dns.msftncsi.com")


def _new_node(name: str) -> dict:
    return {"name": name, "values": {}, "subkeys": {}}


class SimBackend(SimFixMixin, SimDevicesMixin, Backend):
    name = "sim"
    is_simulated = True

    def __init__(self, root: str, user: str = "gong"):
        self.root = os.path.abspath(root)
        os.makedirs(os.path.join(self.root, "C"), exist_ok=True)
        self.user = user
        self._reg_file = os.path.join(self.root, "registry.json")
        self._net_file = os.path.join(self.root, "net.json")
        self._reg = self._load(self._reg_file, None) or {"roots": {}}
        net = self._load(self._net_file, None) or {}
        self.net = {**json.loads(json.dumps(DEFAULT_NET)), **net}

    # ---------- 持久化 ----------
    @staticmethod
    def _load(path, default):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        return default

    def save(self):
        with open(self._reg_file, "w", encoding="utf-8") as f:
            json.dump(self._reg, f, ensure_ascii=False, indent=1)
        with open(self._net_file, "w", encoding="utf-8") as f:
            json.dump(self.net, f, ensure_ascii=False, indent=1)

    # ---------- 注册表 ----------
    def _walk(self, key: str, create: bool = False):
        parts = norm_key(key).split("\\")
        roots = self._reg["roots"]
        node = roots.get(parts[0])
        if node is None:
            if not create:
                return None
            node = roots[parts[0]] = _new_node(parts[0])
        for p in parts[1:]:
            nxt = node["subkeys"].get(p.lower())
            if nxt is None:
                if not create:
                    return None
                nxt = node["subkeys"][p.lower()] = _new_node(p)
            node = nxt
        return node

    def reg_key_exists(self, key):
        return self._walk(key) is not None

    def reg_create_key(self, key):
        self._walk(key, create=True)

    def reg_subkeys(self, key):
        n = self._walk(key)
        return [s["name"] for s in n["subkeys"].values()] if n else []

    def reg_values(self, key):
        n = self._walk(key)
        if not n:
            return {}
        out = {}
        for name, typ, data in n["values"].values():
            if typ == REG_BINARY and isinstance(data, str):
                data = base64.b64decode(data)
            out[name] = (typ, data)
        return out

    def reg_set(self, key, name, typ, data):
        n = self._walk(key, create=True)
        if isinstance(data, (bytes, bytearray)):
            data = base64.b64encode(bytes(data)).decode()
        n["values"][name.lower()] = [name, typ, data]

    def reg_delete_value(self, key, name):
        n = self._walk(key)
        if n:
            n["values"].pop(name.lower(), None)

    def reg_delete_key(self, key):
        parts = norm_key(key).split("\\")
        if len(parts) < 2:
            raise ValueError("不能删除根键")
        parent = self._walk("\\".join(parts[:-1]))
        if parent:
            parent["subkeys"].pop(parts[-1].lower(), None)

    # ---------- 文件系统 ----------
    def host_path(self, winpath):
        p = winpath.replace("/", "\\")
        m = re.match(r"^([A-Za-z]):\\?(.*)$", p)
        if not m:
            # 相对路径：按 C:\Windows\System32 解析（同 Windows 搜索路径的主要情况）
            return self.host_path("C:\\Windows\\System32\\" + p)
        drive, rest = m.group(1).upper(), m.group(2)
        cur = os.path.join(self.root, drive)
        for comp in [c for c in rest.split("\\") if c]:
            exact = os.path.join(cur, comp)
            if not os.path.exists(exact) and os.path.isdir(cur):
                low = comp.lower()
                for entry in os.listdir(cur):
                    if entry.lower() == low:
                        exact = os.path.join(cur, entry)
                        break
            cur = exact
        return cur

    def win_path(self, hostpath: str) -> str:
        rel = os.path.relpath(os.path.abspath(hostpath), self.root)
        drive, _, rest = rel.partition(os.sep)
        return f"{drive}:\\" + rest.replace(os.sep, "\\")

    def env(self):
        u = self.user
        return {
            "SYSTEMDRIVE": "C:",
            "SYSTEMROOT": "C:\\Windows",
            "WINDIR": "C:\\Windows",
            "PROGRAMFILES": "C:\\Program Files",
            "PROGRAMFILES(X86)": "C:\\Program Files (x86)",
            "PROGRAMDATA": "C:\\ProgramData",
            "USERPROFILE": f"C:\\Users\\{u}",
            "APPDATA": f"C:\\Users\\{u}\\AppData\\Roaming",
            "LOCALAPPDATA": f"C:\\Users\\{u}\\AppData\\Local",
            "TEMP": f"C:\\Users\\{u}\\AppData\\Local\\Temp",
            "TMP": f"C:\\Users\\{u}\\AppData\\Local\\Temp",
            "USERNAME": u,
        }

    def is_file_locked(self, winpath):
        return winpath.lower() in self.net["locked_files"]

    # ---------- 网络（由状态推算） ----------
    def recycle(self, winpath):
        import shutil
        src = self.host_path(winpath)
        dst_dir = self.host_path("C:\\$Recycle.Bin\\S-1-5-21-sim")
        os.makedirs(dst_dir, exist_ok=True)
        shutil.move(src, os.path.join(dst_dir, os.path.basename(src)))
        self._log(f"recycle {winpath}")

    def stop_service(self, name):
        s = self.net["stopped_services"]
        if name.lower() not in s:
            s.append(name.lower())
        self._log(f"net stop {name}")

    def start_service(self, name):
        s = self.net["stopped_services"]
        if name.lower() in s:
            s.remove(name.lower())
        self._log(f"net start {name}")

    def stop_explorer(self):
        self.net["explorer_running"] = False
        self._log("taskkill explorer")

    def start_explorer(self):
        self.net["explorer_running"] = True
        self._log("start explorer")

    def run_wsreset(self):
        import shutil
        d = self.host_path(self.expand("%LOCALAPPDATA%\\Packages\\Microsoft.WindowsStore_8wekyb3d8bbwe\\LocalCache"))
        if os.path.isdir(d):
            shutil.rmtree(d)
            os.makedirs(d)
        self._log("wsreset.exe")

    def create_restore_point(self, desc):
        if self.net.get("restore_point_fail"):
            raise RuntimeError(self.net["restore_point_fail"])
        self.net["restore_points"].append(desc)
        self._log(f"restore point {desc}")

    def disk_usage(self, drive="C:"):
        d = self.net.get("disk") or {}
        if d:
            return dict(d)
        used = 0
        for dp, _, fns in os.walk(self.host_path(drive + "\\")):
            for n in fns:
                try:
                    used += os.path.getsize(os.path.join(dp, n))
                except OSError:
                    pass
        total = 256 * 1024 ** 3
        return {"total": total, "free": total - used - 40 * 1024 ** 3}

    def hibernate_info(self):
        h = self.net["hibernate"]
        p = self.host_path("C:\\hiberfil.sys")
        return {"enabled": bool(h.get("enabled")), "type": h.get("type", ""),
                "size": os.path.getsize(p) if os.path.exists(p) else 0}

    def set_hibernate(self, mode):
        h = self.net["hibernate"]
        p = self.host_path("C:\\hiberfil.sys")
        full = int(self.net.get("ram", 16 * 1024 ** 2))  # 模拟：内存大小（缩小 1024 倍）
        if mode == "off":
            h.update(enabled=False, type="")
            if os.path.exists(p):
                os.remove(p)
        else:
            typ = "reduced" if mode == "reduced" else "full"
            h.update(enabled=True, type=typ)
            with open(p, "wb") as f:
                from ..common import make_sparse
                make_sparse(f, int(full * (0.4 if typ == "reduced" else 0.75)))
        self._log(f"powercfg /h {mode}")

    def component_store(self):
        return dict(self.net.get("component_store") or {})

    def component_cleanup(self):
        cs = self.net.get("component_store") or {}
        if cs:
            cs["size"] = int(cs["size"] * 0.8)
            cs.update(reclaimable=0, recommended=False)
        self._log("dism /StartComponentCleanup")

    def reserved_storage(self):
        return self.net.get("reserved_storage", "")

    def clear_clipboard(self):
        self._log("clear clipboard")

    def _log(self, msg):
        self.net["log"].append(msg)

    def reveal(self, path, inside=False):
        self._log(f"explorer {'open' if inside else '/select,'} {path}")

    def open_file(self, path):
        self._log(f"open {path}")

    def launch(self, cmd):
        """模拟卸载程序：删掉自己的卸载记录和程序文件，故意留下一点残留（和很多真卸载程序一样）。
        命令里带 /cancel 时模拟“用户点了取消”：什么都不删。"""
        from ..modules.uninstaller import split_cmd
        self._log(f"launch {cmd}")
        exe, args = split_cmd(cmd)
        if "/cancel" in args.lower():
            return 0
        for root in ("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
                     "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
                     "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall"):
            for sk in self.reg_subkeys(root):
                u = str(self.reg_get(f"{root}\\{sk}", "UninstallString", "") or "")
                if u and (u == cmd or split_cmd(u)[0].lower() == exe.lower() or
                          ("msiexec" in u.lower() and sk.lower() in cmd.lower())):
                    self.reg_delete_key(f"{root}\\{sk}")
        hp = self.host_path(exe) if "\\" in exe else ""
        if hp and os.path.isdir(os.path.dirname(hp)):
            for fn in os.listdir(os.path.dirname(hp)):
                if fn.lower().endswith((".exe", ".dll")):
                    os.remove(os.path.join(os.path.dirname(hp), fn))
        if hasattr(self, "save"):
            self.save()
        return 0

    def winhttp_proxy(self):
        return self.net["winhttp_proxy"]

    def reset_winhttp_proxy(self):
        self.net["winhttp_proxy"] = None
        self._log("netsh winhttp reset proxy")

    def flush_dns(self):
        self._log("ipconfig /flushdns")

    def winsock_reset(self):
        self.net["winsock_corrupted"] = False
        self._log("netsh winsock reset")

    def adapters_dns(self):
        return {k: list(v) for k, v in self.net["adapters_dns"].items()}

    def set_dns_auto(self, adapter):
        self.net["adapters_dns"][adapter] = []
        self._log(f"set dns auto: {adapter}")

    def adapters(self):
        out = [dict(a) for a in self.net["adapters"]]
        for a in out:
            if a["status"] == "up" and self.net["dhcp_broken"]:
                a["ip"] = ["169.254.23.7"]
        return out

    def boot_events(self):
        return json.loads(json.dumps(self.net["boot_events"]))

    def enable_adapter(self, name):
        for a in self.net["adapters"]:
            if a["name"] == name:
                a["status"] = "up"
        self._log(f"enable adapter {name}")

    def ip_reset(self):
        self.net["ip_corrupted"] = False
        self._log("netsh int ip reset")

    def dhcp_renew(self):
        self.net["dhcp_broken"] = False
        self._log("ipconfig /renew")

    def http_proxy_ok(self, host, port):
        return self.tcp_port_open(host, port)  # 模拟环境：监听着的本机端口就当是代理

    def tcp_port_open(self, host, port):
        if host in ("127.0.0.1", "localhost", "::1"):
            return int(port) in self.net["listening_ports"]
        return f"{host}:{port}" in self.net["reachable_hosts"]

    def _hosts_hijacked(self):
        path = self.host_path("C:\\Windows\\System32\\drivers\\etc\\hosts")
        if not os.path.exists(path):
            return False
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.split("#", 1)[0].split()
                if len(line) >= 2 and any(d in (x.lower() for x in line[1:]) for d in TEST_DOMAINS):
                    return True
        return False

    def check_connectivity(self):
        reasons = []
        ads = self.net["adapters"]
        if ads and not any(a["status"] == "up" for a in ads):
            return {"dns": False, "http": False, "detail": "没有可用的网卡（被禁用或没插网线）"}
        if ads and self.net["dhcp_broken"]:
            return {"dns": False, "http": False, "detail": "没有拿到 IP 地址（169.254.x.x）"}
        if self.net["ip_corrupted"]:
            reasons.append("TCP/IP 协议栈损坏")
        if self.net["winsock_corrupted"]:
            reasons.append("Winsock 损坏")
        for ad, servers in self.net["adapters_dns"].items():
            if servers and all(s in self.net["bad_dns"] for s in servers):
                reasons.append(f"{ad} 的 DNS 不可用")
        if self._hosts_hijacked():
            reasons.append("hosts 劫持了检测域名")
        dns_ok = not reasons
        # 系统代理
        isk = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings"
        if self.reg_get(isk, "ProxyEnable", 0):
            srv = str(self.reg_get(isk, "ProxyServer", ""))
            for hp in _proxy_endpoints(srv):
                if not self.tcp_port_open(*hp):
                    reasons.append(f"系统代理 {hp[0]}:{hp[1]} 连不上")
                    break
        pac = self.reg_get(isk, "AutoConfigURL")
        if pac:
            m = re.match(r"https?://([^/:]+)(?::(\d+))?", str(pac))
            if m and not self.tcp_port_open(m.group(1), int(m.group(2) or 80)):
                reasons.append("PAC 脚本地址连不上")
        http_ok = not reasons
        return {"dns": dns_ok, "http": http_ok, "detail": "；".join(reasons) or "正常"}

    # ---------- 计划任务 ----------
    def set_task_enabled(self, task_path, enabled):
        s = set(self.net["disabled_tasks"])
        (s.discard if enabled else s.add)(task_path.lower())
        self.net["disabled_tasks"] = sorted(s)


def _proxy_endpoints(server: str):
    """解析 ProxyServer：'127.0.0.1:8888' 或 'http=1.2.3.4:80;https=...'。"""
    out = []
    for part in server.split(";"):
        part = part.split("=", 1)[-1].strip()
        part = re.sub(r"^[a-z]+://", "", part)
        if ":" in part:
            h, p = part.rsplit(":", 1)
            if p.isdigit():
                out.append((h, int(p)))
        elif part:
            out.append((part, 80))
    return out
