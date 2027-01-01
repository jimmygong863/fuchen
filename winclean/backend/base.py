"""平台抽象层：功能模块只通过这里的接口访问系统。

注册表路径统一写成 "HKLM\\SOFTWARE\\..." 形式（根键用缩写 HKLM/HKCU/HKCR/HKU）。
文件路径统一用 Windows 路径（如 C:\\Windows\\Temp），由后端换成本机真实路径。
"""
from __future__ import annotations

from ..i18n import tr

import abc
import os
import re

REG_SZ, REG_EXPAND_SZ, REG_BINARY, REG_DWORD, REG_MULTI_SZ, REG_QWORD = 1, 2, 3, 4, 7, 11

ROOT_ALIASES = {
    "HKEY_LOCAL_MACHINE": "HKLM",
    "HKEY_CURRENT_USER": "HKCU",
    "HKEY_CLASSES_ROOT": "HKCR",
    "HKEY_USERS": "HKU",
}
ROOT_FULL = {v: k for k, v in ROOT_ALIASES.items()}


def norm_key(path: str) -> str:
    path = path.strip().strip("\\").replace("/", "\\")
    root, _, rest = path.partition("\\")
    root = ROOT_ALIASES.get(root.upper(), root.upper())
    return root + ("\\" + rest if rest else "")


def join_key(*parts: str) -> str:
    return "\\".join(p.strip("\\") for p in parts if p)


class Backend(abc.ABC):
    """所有后端共同接口。"""

    name = "base"
    is_simulated = False

    # ---------- 注册表 ----------
    @abc.abstractmethod
    def reg_key_exists(self, key: str) -> bool: ...

    @abc.abstractmethod
    def reg_subkeys(self, key: str) -> list[str]: ...

    @abc.abstractmethod
    def reg_values(self, key: str) -> dict[str, tuple[int, object]]:
        """返回 {值名: (类型, 数据)}，默认值名为 ""。键不存在返回 {}。"""

    @abc.abstractmethod
    def reg_set(self, key: str, name: str, typ: int, data) -> None: ...

    @abc.abstractmethod
    def reg_delete_value(self, key: str, name: str) -> None: ...

    @abc.abstractmethod
    def reg_delete_key(self, key: str) -> None:
        """递归删除键。"""

    def reg_get(self, key: str, name: str, default=None):
        v = self.reg_values(key).get(name)
        if v is None:
            # 值名大小写不敏感
            for k, val in self.reg_values(key).items():
                if k.lower() == name.lower():
                    return val[1]
            return default
        return v[1]

    def reg_create_key(self, key: str) -> None:
        raise NotImplementedError

    # ---------- 文件系统 ----------
    @abc.abstractmethod
    def host_path(self, winpath: str) -> str:
        """Windows 路径 -> 本机可直接 open() 的路径。"""

    def win_path(self, hostpath: str) -> str:
        """host_path 的反过来（真机上两者一样）。"""
        return hostpath

    @abc.abstractmethod
    def env(self) -> dict[str, str]:
        """系统环境变量（大写键）。"""

    def expand(self, s: str) -> str:
        e = self.env()
        return re.sub(r"%([^%]+)%", lambda m: e.get(m.group(1).upper(), m.group(0)), s)

    def exists(self, winpath: str) -> bool:
        return os.path.exists(self.host_path(self.expand(winpath)))

    def system_drive(self) -> str:
        return self.env().get("SYSTEMDRIVE", "C:")

    def is_file_locked(self, winpath: str) -> bool:
        return False

    # ---------- 网络 ----------
    @abc.abstractmethod
    def winhttp_proxy(self) -> str | None:
        """WinHTTP 代理服务器字符串，直连返回 None。"""

    @abc.abstractmethod
    def reset_winhttp_proxy(self) -> None: ...

    @abc.abstractmethod
    def flush_dns(self) -> None: ...

    @abc.abstractmethod
    def winsock_reset(self) -> None: ...

    @abc.abstractmethod
    def adapters_dns(self) -> dict[str, list[str]]:
        """{网卡名: [手工设置的 DNS 服务器]}，自动获取的返回空列表。"""

    @abc.abstractmethod
    def set_dns_auto(self, adapter: str) -> None: ...

    @abc.abstractmethod
    def check_connectivity(self) -> dict:
        """返回 {"dns": bool, "http": bool, "detail": str}。"""

    @abc.abstractmethod
    def tcp_port_open(self, host: str, port: int) -> bool: ...

    def http_proxy_ok(self, host: str, port: int) -> bool:
        """这个端口上是不是一个能用的 HTTP 代理（不只是端口开着）。"""
        from ..common import http_proxy_ok
        return http_proxy_ok(host, port)

    def adapters(self) -> list[dict]:
        """网卡列表：[{name, status: up/disabled/disconnected, hw: 是否物理网卡, desc, ip: [IPv4...]}]。
        取不到时返回 []（相关检查跳过）。"""
        return []

    def enable_adapter(self, name: str) -> None:
        raise NotImplementedError

    def ip_reset(self) -> None:
        """重置 TCP/IP 协议栈（netsh int ip reset），重启后生效。"""
        raise NotImplementedError

    def dhcp_renew(self) -> None:
        """重新向路由器要 IP 地址（ipconfig /release + /renew）。"""
        raise NotImplementedError

    def boot_events(self) -> dict:
        """系统实测的开机性能：{"boots": [{time, ms, main_ms}], "slow": [{name, path, ms, kind}]}。
        读不到（没有管理员权限等）返回 {}。"""
        return {}

    def notify_settings_changed(self) -> None:
        """通知系统代理设置已改（Windows 上调用 InternetSetOption）。"""

    # ---------- 计划任务 / 服务 ----------
    @abc.abstractmethod
    def set_task_enabled(self, task_path: str, enabled: bool) -> None: ...

    def delete_task(self, task_path: str) -> None:
        """删除计划任务（task_path 形如 \\厂商\\任务名）。"""
        p = self.host_path("C:\\Windows\\System32\\Tasks" + task_path)
        if os.path.isfile(p):
            os.remove(p)

    def delete_service(self, name: str) -> None:
        """删除服务（服务的程序已经不在了）。"""
        self.reg_delete_key(f"HKLM\\SYSTEM\\CurrentControlSet\\Services\\{name}")

    def recycle(self, winpath: str) -> None:
        """移到回收站（用户可以自己从回收站还原）。"""
        raise NotImplementedError

    def clear_clipboard(self) -> None:
        """清空剪贴板。"""

    def set_service_start(self, name: str, start: int) -> None:
        self.reg_set(f"HKLM\\SYSTEM\\CurrentControlSet\\Services\\{name}", "Start", REG_DWORD, start)

    # ---------- 第三批：常见问题一键修 ----------
    def stop_service(self, name: str) -> None:
        """停止服务（没在运行时不报错）。"""
        raise NotImplementedError

    def start_service(self, name: str) -> None:
        raise NotImplementedError

    def rename_path(self, winpath: str, new_name: str) -> str:
        """同目录改名，返回新 Windows 路径。"""
        import os
        dst = winpath.rstrip("\\").rsplit("\\", 1)[0] + "\\" + new_name
        os.rename(self.host_path(winpath), self.host_path(dst))
        return dst

    def reveal(self, path: str, inside: bool = False) -> None:
        """在资源管理器里显示：默认打开所在文件夹并选中它；inside=True 且是文件夹时直接打开这个文件夹。只看不改。"""
        raise NotImplementedError

    def explorer_blocked(self, folder: str) -> bool:
        """资源管理器打不开这个文件夹吗（Windows 锁着的）。拂尘是管理员身份，自己能看不代表资源管理器能看。"""
        return False

    def file_info(self, path: str) -> dict:
        """程序文件自带的说明：{"product": 产品名, "company": 厂商}。没有就是空的。"""
        return {}

    def launch(self, cmd: str) -> int:
        """运行一个程序（卸载程序），像双击一样：需要管理员时会弹 UAC。返回进程句柄（0 = 拿不到）。
        用户在 UAC 里点了“否”时抛 PermissionError。"""
        raise NotImplementedError

    def proc_running(self, handle: int) -> bool:
        """launch 返回的进程还在运行吗。"""
        return False

    def open_file(self, path: str) -> None:
        """用系统默认程序打开（只给图片用：看大图）。"""
        raise NotImplementedError

    # ---------- 找文件 ----------
    def fixed_drives(self) -> list[str]:
        return ["C:"]

    def volume_fs(self, drive: str) -> str:
        return ""

    def drive_trims(self, drive: str) -> bool:
        """这个盘是固态硬盘、而且开着 TRIM（删了的文件很快会被硬盘清掉）。"""
        return False

    def drive_usb(self, drive: str) -> bool:
        """U 盘、存储卡、移动硬盘（接在 USB 上的）。"""
        return False

    def volume_size(self, drive: str) -> int:
        """整个盘有多少字节（格式坏了的盘也能问）。"""
        raise RuntimeError(tr("backend.base.1"))

    def volume_reader(self, drive: str):
        """以只读方式打开整个盘，返回上下文管理器，给出 read(偏移, 长度) -> bytes。"""
        raise RuntimeError(tr("backend.base.2"))

    def volume_entries(self, drive: str, on_count=None):
        """快速列出整个盘的文件（Windows 上读 NTFS 目录表）；做不到就抛异常，调用方改为一个个翻文件夹。"""
        raise NotImplementedError

    # ---------- 各类小毛病修复 ----------
    def processes(self) -> list[dict]:
        """[{pid, name, exe, ppid}]"""
        return []

    def proc_scan(self, tick=None) -> dict:
        """进程明细：{"procs": [{pid, ppid, name, exe, start, denied, modules, inmem}], "hidden": [{pid, exe}]}。
        denied=系统不让看内部；inmem=普通内存里藏着几个完整程序；tick(比例, 名字) 报进度。"""
        return {"procs": [], "hidden": []}

    def signature(self, path: str) -> dict:
        """数字签名：{"state": ok/none/bad/changed/missing, "signer": 签名者}"""
        return {"state": "unknown", "signer": ""}

    def defender_scan(self, path: str) -> str:
        """让 Windows 自带杀毒查一个文件或文件夹，只查不删：clean/threat/failed/unavailable"""
        return "unavailable"

    def end_process(self, pid: int) -> None:
        raise NotImplementedError

    def who_locks(self, paths: list[str]) -> list[dict]:
        """哪些程序正打开着这些文件：[{pid, name, exe, app, service, critical}]"""
        return []

    def delete_on_reboot(self, path: str) -> None:
        raise NotImplementedError

    def delete_now(self, path: str) -> None:
        raise NotImplementedError

    def get_attrs(self, path: str):
        return None

    def clear_attrs(self, path: str, mask: int) -> None:
        pass

    def hotkey_taken(self, mod: int, vk: int):
        """True 被别的程序占了，False 空着，None 不知道。"""
        return None

    def clipboard_owner(self):
        return None

    def ctfmon_start(self) -> None:
        pass

    def restart_shell(self) -> None:
        raise NotImplementedError

    def appx_installed(self, name: str):
        return None

    def time_offset(self, servers: list[str]):
        return None, None

    def time_resync(self, peers: str) -> bool:
        raise NotImplementedError

    def wake_info(self) -> dict:
        return {"last": "", "armed": [], "timers": ""}

    def wake_set(self, name: str, on: bool) -> None:
        raise NotImplementedError

    def wake_timers_get(self):
        return None

    def wake_timers_set(self, on: bool) -> None:
        raise NotImplementedError

    def net_profiles(self) -> list[dict]:
        return []

    def set_net_category(self, alias: str, private: bool) -> None:
        raise NotImplementedError

    def fw_group(self, group: str) -> dict:
        return {"total": 0, "on": 0}

    def fw_group_set(self, group: str, on: bool) -> None:
        raise NotImplementedError

    def radios(self) -> list[dict]:
        return []

    def radio_on(self, kind: str) -> None:
        raise NotImplementedError

    def removable_drives(self) -> list[dict]:
        return []

    def close_explorer_windows(self, drive: str) -> int:
        return 0

    def eject(self, drive: str) -> bool:
        raise NotImplementedError

    def chkdsk(self, drive: str) -> int:
        raise NotImplementedError

    def bitlocker(self) -> list[dict]:
        return []

    def bitlocker_keys(self, drive: str) -> list[dict]:
        return []

    def power_schemes(self) -> list[dict]:
        return []

    def power_scheme_set(self, guid: str) -> None:
        raise NotImplementedError

    def power_scheme_add(self, base_guid: str) -> str:
        raise NotImplementedError

    def pc_info(self) -> dict:
        return {}

    def battery_report(self):
        return None

    def problem_devices(self) -> list[dict]:
        return []

    def proc_usage(self, secs: float = 1.0) -> list[dict]:
        return []

    def top_windows(self) -> list[dict]:
        return []

    def shutdown_in(self, secs: int) -> None:
        raise NotImplementedError

    def shutdown_cancel(self) -> None:
        raise NotImplementedError

    def net_speed(self, seconds: float = 8.0) -> dict:
        """测网速：先测几个国内大站的连接延迟，再从大文件的 CDN 下载几秒钟算速度。不上传任何东西。"""
        import socket
        import time as _t
        import urllib.request
        lat = {}
        for name, host in ((tr("backend.base.3"), "www.baidu.com"), (tr("backend.base.4"), "www.qq.com"), (tr("backend.base.5"), "www.taobao.com")):
            try:
                t0 = _t.time()
                socket.create_connection((host, 443), timeout=3).close()
                lat[name] = round((_t.time() - t0) * 1000)
            except OSError:
                lat[name] = None
        got, used, src = 0, 0.0, ""
        for name, url in ((tr("backend.base.6"), "https://dldir1.qq.com/weixin/Windows/WeChatSetup.exe"),
                          ("Cloudflare", "https://speed.cloudflare.com/__down?bytes=200000000")):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                t0 = _t.time()
                with urllib.request.urlopen(req, timeout=6) as r:
                    while _t.time() - t0 < seconds:
                        b = r.read(256 * 1024)
                        if not b:
                            break
                        got += len(b)
                used = _t.time() - t0
                src = name
                if got > 1 << 20:
                    break
            except OSError:
                continue
        return {"latency": lat, "bytes": got, "secs": round(used, 1), "src": src,
                "mbps": round(got * 8 / used / 1e6, 1) if used and got else None}

    # ---------- WiFi 和热点 ----------
    def wifi_profiles_xml(self) -> list[str]:
        """所有存过的 WiFi，每个一段 Windows 的配置 XML（密码是明文，需要管理员）。没有无线网卡返回 []。"""
        return []

    def wifi_current(self) -> dict | None:
        """正连着的 WiFi：{"ssid", "profile", "signal"(百分比)}；没连返回 None。"""
        return None

    def wifi_delete(self, name: str) -> None:
        raise NotImplementedError

    def wifi_add(self, xml: str) -> None:
        """把一段配置 XML 加回去（找回忘掉的 WiFi）。"""
        raise NotImplementedError

    def hotspot_get(self) -> dict:
        """{"ok": 能不能开, "why": 不能开的原因, "on", "ssid", "password", "clients", "max", "band"}"""
        return {"ok": False, "why": tr("backend.base.7")}

    def hotspot_set(self, on: bool) -> None:
        raise NotImplementedError

    def hotspot_config(self, ssid: str, password: str) -> None:
        raise NotImplementedError

    # ---------- C盘搬家 ----------
    def target_drives(self) -> list[dict]:
        """能搬去的盘：本机 NTFS 硬盘（不含系统盘、U 盘、移动硬盘），[{drive, free, total}]"""
        return []

    def make_junction(self, link: str, target: str) -> None:
        """在 link 处留一个“指路牌”（目录联接），程序照旧访问 link，实际读写的是 target。"""
        raise NotImplementedError

    def is_junction(self, path: str) -> bool:
        return False

    def remove_junction(self, path: str) -> None:
        raise NotImplementedError

    def known_folder_apply(self, guid: str, path: str) -> None:
        """注册表已经改好后，告诉系统“桌面/文档…”换位置了，马上生效。"""

    def running_exes(self) -> list[str]:
        """正在运行的程序的完整路径（小写）。"""
        return []

    # ---------- 设备和设置（电源、屏保、声音、摄像头、打印机、显示器），见 win_devices.py ----------
    def service_state(self, name: str) -> str:
        """running / stopped / missing"""
        raise NotImplementedError

    def power_get(self) -> dict:
        """{video, standby, hibernate, disk: (插电秒数, 用电池秒数) 或 None}；0 = 从不。"""
        raise NotImplementedError

    def power_set(self, item: str, ac, dc) -> None:
        raise NotImplementedError

    def has_battery(self) -> bool:
        return False

    def apply_screensaver(self, active: bool, timeout: int, secure: bool) -> None:
        pass

    def preview_screensaver(self, scr: str) -> None:
        raise NotImplementedError

    def audio_devices(self) -> list[dict]:
        """[{id, name, flow: render/capture, state: active/disabled/unplugged, default, muted, volume(0~1)}]"""
        return []

    def audio_set(self, dev_id: str, mute=None, volume=None) -> None:
        raise NotImplementedError

    def pnp_devices(self, classes: list[str]) -> list[dict]:
        """[{name, cls, status: ok/disabled/error, id, code}]"""
        return []

    def pnp_enable(self, instance_id: str) -> None:
        raise NotImplementedError

    def printers(self) -> list[dict]:
        """[{name, default, offline, status, error, port, jobs}]"""
        return []

    def printer_default(self, name: str) -> None:
        raise NotImplementedError

    def printer_online(self, name: str) -> None:
        raise NotImplementedError

    def printer_test(self, name: str) -> None:
        raise NotImplementedError

    def spool_clear(self) -> int:
        raise NotImplementedError

    def displays(self) -> list[dict]:
        """[{device, name, primary, w, h, hz, native_w, native_h, scale}]"""
        return []

    def display_set_res(self, device: str, width: int, height: int) -> None:
        raise NotImplementedError

    def display_switch(self, mode: str) -> None:
        raise NotImplementedError

    def cast_panel(self) -> None:
        raise NotImplementedError

    def open_settings(self, name: str) -> None:
        raise NotImplementedError

    def stop_explorer(self) -> None:
        """结束资源管理器（重建图标缓存时缓存文件被它占着）。"""
        raise NotImplementedError

    def start_explorer(self) -> None:
        raise NotImplementedError

    def run_wsreset(self) -> None:
        """调用系统自带的 wsreset.exe 清应用商店缓存。"""
        raise NotImplementedError

    def create_restore_point(self, desc: str) -> None:
        """创建系统还原点；失败抛异常（系统保护没开、24 小时内已建过等）。"""
        raise NotImplementedError

    # ---------- 第五批：C 盘瘦身（只用系统自带的办法） ----------
    def disk_usage(self, drive: str = "C:") -> dict:
        """{"total": 字节, "free": 字节}"""
        import shutil
        u = shutil.disk_usage(self.host_path(drive + "\\"))
        return {"total": u.total, "free": u.free}

    def hibernate_info(self) -> dict:
        """{"enabled": bool, "type": "full"/"reduced"/"", "size": hiberfil.sys 字节数}"""
        return {"enabled": False, "type": "", "size": 0}

    def set_hibernate(self, mode: str) -> None:
        """mode: off / on / reduced / full（powercfg /h ...）"""
        raise NotImplementedError

    def component_store(self) -> dict:
        """DISM 分析组件存储：{"size": 字节, "reclaimable": 可回收包数, "recommended": bool}；读不到返回 {}"""
        return {}

    def component_cleanup(self) -> None:
        """DISM /StartComponentCleanup（不加 /ResetBase）"""
        raise NotImplementedError

    def reserved_storage(self) -> str:
        """保留的存储状态：enabled / disabled / 空字符串（读不到）"""
        return ""

