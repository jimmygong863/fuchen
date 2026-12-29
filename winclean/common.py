"""各模块共用：扫描结果、命令行解析、注册表备份与还原。"""
from __future__ import annotations

from .i18n import tr

import datetime as _dt
import json
import os
import re
from dataclasses import dataclass, field, asdict

from .backend.base import (Backend, REG_BINARY, REG_DWORD, REG_EXPAND_SZ, REG_MULTI_SZ,
                           REG_QWORD, REG_SZ, ROOT_FULL, norm_key)


@dataclass
class Finding:
    module: str          # registry / network / startup / junk / dupfile / dupimage
    category: str        # 细分类，如 “失效卸载项”
    title: str
    detail: str = ""
    target: str = ""     # 注册表键 / 文件路径
    value: str | None = None   # 注册表值名（删整个键时为 None）
    size: int = 0
    risk: str = "low"    # low / medium / high —— high 默认不勾选
    selected: bool = True
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


# ---------- 命令行里取出可执行文件 ----------
_EXE_EXT = (".exe", ".com", ".bat", ".cmd", ".dll", ".ocx", ".cpl", ".scr", ".msc", ".vbs", ".js", ".ps1", ".lnk")
_HOSTS = {"rundll32.exe", "rundll32", "regsvr32.exe", "regsvr32", "wscript.exe", "cscript.exe",
          "mshta.exe", "powershell.exe", "cmd.exe"}


def extract_path(cmd: str) -> str | None:
    """从命令行/注册表数据里取出“真正要检查的文件路径”。

    "C:\\a b\\x.exe" -k   -> C:\\a b\\x.exe
    C:\\a b\\x.exe /min    -> C:\\a b\\x.exe （无引号但含空格，按扩展名截取）
    rundll32.exe C:\\x.dll,Run -> C:\\x.dll （宿主程序取参数）
    C:\\x\\icon.ico,0      -> C:\\x\\icon.ico
    """
    if not cmd:
        return None
    s = str(cmd).strip().strip("\x00")
    if s.startswith('"'):
        end = s.find('"', 1)
        first = s[1:end] if end > 0 else s[1:]
        rest = s[end + 1:].strip() if end > 0 else ""
    else:
        tok, _, after = s.partition(" ")
        if re.split(r"[\\/]", tok)[-1].lower() in _HOSTS and after.strip():
            first, rest = tok, after.strip()
            return _host_arg(first, rest)
        low = s.lower()
        cut = None
        for ext in _EXE_EXT:
            i = low.find(ext)
            while i >= 0:
                j = i + len(ext)
                if j == len(s) or s[j] in ' ,"\t/':
                    cut = j if cut is None else min(cut, j)
                    break
                i = low.find(ext, i + 1)
        if cut is None:
            first = re.split(r"[ ,]", s, 1)[0]
        else:
            first = s[:cut]
        rest = s[len(first):].strip()
    first = first.split(",")[0].strip()
    base = re.split(r"[\\/]", first)[-1].lower()
    if base in _HOSTS and rest:
        return _host_arg(first, rest)
    return first or None


def _host_arg(first: str, rest: str) -> str:
    """rundll32/regsvr32/wscript 等宿主：真正要检查的是参数里的文件。"""
    base = re.split(r"[\\/]", first)[-1].lower()
    if base.startswith(("powershell", "cmd", "mshta")):
        return first  # 脚本/网址内容无法可靠判断存在性，只检查宿主
    inner = re.sub(r"^(/[a-z]+\s+)+", "", rest, flags=re.I)  # regsvr32 /s 之类
    p = extract_path(inner)
    return p or first


def looks_absolute(p: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:\\", p)) or p.startswith("\\\\")


def path_exists(be: Backend, p: str) -> bool | None:
    """True/False；无法判断（相对路径、网络路径、系统命令）返回 None。"""
    if not p:
        return None
    p = be.expand(p)
    if p.startswith("\\\\"):
        return None
    if not looks_absolute(p):
        # 只有一个文件名：在 System32 / Windows 下找
        for d in ("C:\\Windows\\System32", "C:\\Windows", "C:\\Windows\\SysWOW64"):
            if be.exists(d + "\\" + p) or be.exists(d + "\\" + p + ".exe"):
                return True
        return None
    if be.exists(p):
        return True
    # 命令里常省略 .exe（如 %SystemRoot%\system32\perfmon /sys）
    if not re.search(r"\.[A-Za-z0-9]{1,4}$", p) and be.exists(p + ".exe"):
        return True
    # 32 位程序眼里的 System32 其实是 SysWOW64（WOW6432Node 下的记录都是这样）
    m = re.match(r"^([A-Za-z]:\\Windows)\\System32\\(.+)$", p, re.I)
    if m and be.exists(m.group(1) + "\\SysWOW64\\" + m.group(2)):
        return True
    return False


# ---------- 注册表备份 ----------
def _reg_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _reg_value_line(name, typ, data) -> str:
    n = "@" if name == "" else f'"{_reg_escape(name)}"'
    if typ == REG_SZ:
        return f'{n}="{_reg_escape(str(data))}"'
    if typ == REG_DWORD:
        return f"{n}=dword:{int(data) & 0xFFFFFFFF:08x}"
    if typ == REG_EXPAND_SZ:
        raw = (str(data) + "\x00").encode("utf-16-le")
    elif typ == REG_MULTI_SZ:
        raw = ("\x00".join(data) + "\x00\x00").encode("utf-16-le")
    elif typ == REG_QWORD:
        raw = int(data).to_bytes(8, "little")
    else:
        raw = bytes(data or b"")
    hexs = ",".join(f"{b:02x}" for b in raw)
    tag = {REG_EXPAND_SZ: "hex(2)", REG_MULTI_SZ: "hex(7)", REG_QWORD: "hex(b)", REG_BINARY: "hex"}.get(typ, f"hex({typ:x})")
    return f"{n}={tag}:{hexs}"


class RegBackup:
    """删除前备份：同时写 .reg（人能看、能双击导入）和 .json（程序还原用）。"""

    def __init__(self, be: Backend, folder: str):
        self.be = be
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.reg_path = os.path.join(folder, "注册表备份_{0}.reg".format(stamp))
        self.json_path = self.reg_path[:-4] + ".json"
        self.items: list[dict] = []

    def _dump_key(self, key):
        tree = {"key": key, "values": [], "subkeys": []}
        for name, (typ, data) in self.be.reg_values(key).items():
            if isinstance(data, (bytes, bytearray)):
                data = {"b64": __import__("base64").b64encode(bytes(data)).decode()}
            tree["values"].append([name, typ, data])
        for sk in self.be.reg_subkeys(key):
            tree["subkeys"].append(self._dump_key(key + "\\" + sk))
        return tree

    def add_key(self, key):
        self.items.append({"kind": "key", "tree": self._dump_key(norm_key(key))})

    def add_value(self, key, name):
        v = self.be.reg_values(key).get(name)
        if v is None:
            # 原来没有这个值：记下来，还原时把我们加的值删掉
            self.items.append({"kind": "absent", "key": norm_key(key), "name": name})
            return
        typ, data = v
        if isinstance(data, (bytes, bytearray)):
            data = {"b64": __import__("base64").b64encode(bytes(data)).decode()}
        self.items.append({"kind": "value", "key": norm_key(key), "name": name, "type": typ, "data": data})

    def add_file(self, winpath: str):
        """修改文件前备份整个文件（快捷方式、user.js 等小文件）。"""
        hp = self.be.host_path(winpath)
        with open(hp, "rb") as f:
            data = f.read()
        self.items.append({"kind": "file", "path": winpath, "b64": __import__("base64").b64encode(data).decode()})

    def add_dir(self, winpath: str):
        """删除空文件夹前记下路径，还原时重新建出来。"""
        self.items.append({"kind": "dir", "path": winpath})

    def write(self):
        if not self.items:
            return None
        # Windows 的时钟精度只有十几毫秒，同一时刻建的两份备份文件名会相同，后写的会把先写的覆盖：加序号避开
        base, i = self.reg_path[:-4], 1
        while os.path.exists(self.reg_path) or os.path.exists(self.json_path):
            i += 1
            self.reg_path = f"{base}_{i}.reg"
            self.json_path = f"{base}_{i}.json"
        lines = ["Windows Registry Editor Version 5.00", ""]

        def full(k):
            r, _, rest = k.partition("\\")
            return ROOT_FULL.get(r, r) + ("\\" + rest if rest else "")

        def emit(tree):
            lines.append(f"[{full(tree['key'])}]")
            for name, typ, data in tree["values"]:
                lines.append(_reg_value_line(name, typ, _undata(data)))
            lines.append("")
            for st in tree["subkeys"]:
                emit(st)

        for it in self.items:
            if it["kind"] == "key":
                emit(it["tree"])
            elif it["kind"] == "dir":
                lines += [tr("common.2", it['path']), ""]
            elif it["kind"] == "file":
                lines += [tr("common.3", it['path']), ""]
            elif it["kind"] == "absent":
                nm = "@" if it["name"] == "" else '"' + it["name"].replace("\\", "\\\\").replace('"', '\\"') + '"'
                lines += [f"[{full(it['key'])}]", f"{nm}=-", ""]
            else:
                lines += [f"[{full(it['key'])}]", _reg_value_line(it["name"], it["type"], _undata(it["data"])), ""]
        with open(self.reg_path, "w", encoding="utf-16") as f:  # regedit 要求 UTF-16 LE BOM
            f.write("\r\n".join(lines) + "\r\n")
        with open(self.json_path, "w", encoding="utf-8") as f:
            json.dump(self.items, f, ensure_ascii=False, indent=1)
        return self.reg_path


def _undata(d):
    if isinstance(d, dict) and "b64" in d:
        return __import__("base64").b64decode(d["b64"])
    return d


def restore_backup(be: Backend, json_path: str) -> int:
    with open(json_path, encoding="utf-8") as f:
        items = json.load(f)
    n = 0

    def put(tree):
        nonlocal n
        be.reg_create_key(tree["key"])
        for name, typ, data in tree["values"]:
            be.reg_set(tree["key"], name, typ, _undata(data))
        n += 1
        for st in tree["subkeys"]:
            put(st)

    from . import progress
    for it in progress.track(items, tr("common.4"), lambda it: it.get("key") or it.get("path") or ""):
        if it["kind"] == "key":
            put(it["tree"])
        elif it["kind"] == "absent":
            be.reg_delete_value(it["key"], it["name"])
            n += 1
        elif it["kind"] == "dir":
            os.makedirs(be.host_path(it["path"]), exist_ok=True)
            n += 1
        elif it["kind"] == "file":
            hp = be.host_path(it["path"])
            os.makedirs(os.path.dirname(hp), exist_ok=True)
            with open(hp, "wb") as f:
                f.write(_undata({"b64": it["b64"]}))
            n += 1
        else:
            be.reg_set(it["key"], it["name"], it["type"], _undata(it["data"]))
            n += 1
    return n


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def default_data_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "WinCleaner")
    os.makedirs(d, exist_ok=True)
    return d


def make_sparse(f, size: int) -> None:
    """把已打开的空文件扩到 size 字节，不真正写零（模拟环境造大文件用）。
    Linux 上 truncate 本来就是稀疏的。Windows 上 Python 的 truncate 会真的写满零（几 GB 要几十秒），
    所以先标成稀疏文件，再用 SetFilePointerEx + SetEndOfFile 直接设文件长度。"""
    if os.name != "nt":
        f.truncate(size)
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
    k.SetEndOfFile.argtypes = [wintypes.HANDLE]
    f.flush()
    h = msvcrt.get_osfhandle(f.fileno())
    ret = wintypes.DWORD()
    k.DeviceIoControl(h, 0x900C4, None, 0, None, 0, ctypes.byref(ret), None)  # FSCTL_SET_SPARSE
    if not (k.SetFilePointerEx(h, size, None, 0) and k.SetEndOfFile(h)):
        f.truncate(size)  # 不支持稀疏的磁盘：退回普通做法
    f.seek(0)


# ---------- 本机代理端口探测 ----------
def http_proxy_ok(host: str, port: int, timeout: float = 2.0) -> bool:
    """这个端口上真的是 HTTP 代理吗？发一个 CONNECT，代理会回 200（或 407 要密码）。
    只看端口开没开不够：别的程序（网页服务、数据库）也可能占着这个端口。"""
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"CONNECT www.msftconnecttest.com:80 HTTP/1.1\r\nHost: www.msftconnecttest.com:80\r\n\r\n")
            line = s.recv(64).split(b"\r\n", 1)[0]
        return bool(re.match(rb"HTTP/1\.[01] (200|407)\b", line))
    except OSError:
        return False

