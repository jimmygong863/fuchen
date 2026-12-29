"""启动管理：列出所有开机自启项，可禁用/启用，标出失效和可疑项。

禁用方式和 Windows 任务管理器一致（写 StartupApproved），不删原始条目，随时可以恢复；
计划任务用 schtasks /Disable，服务改为“手动”。
另外检查几类常被恶意程序利用的劫持点：Winlogon Shell/Userinit、映像劫持(IFEO)。
"""
from __future__ import annotations

from ..i18n import tr

import os
import re
import struct
import time
import xml.etree.ElementTree as ET

from ..backend.base import Backend, REG_BINARY, REG_DWORD, REG_SZ
from ..common import Finding, extract_path, path_exists
from .. import progress

SA = "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\StartupApproved"
RUN_SOURCES = [
    # (显示名, 注册表键, StartupApproved 键, 是否 RunOnce)
    (tr("modules.startup.1"), "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run", f"HKCU\\{SA}\\Run", False),
    (tr("modules.startup.2"), "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run", f"HKLM\\{SA}\\Run", False),
    (tr("modules.startup.3"), "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Run", f"HKLM\\{SA}\\Run32", False),
    (tr("modules.startup.4"), "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce", None, True),
    (tr("modules.startup.5"), "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\RunOnce", None, True),
]
USER_STARTUP = "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
COMMON_STARTUP = "C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\StartUp"
TASKS_DIR = "C:\\Windows\\System32\\Tasks"
SERVICES = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
WINLOGON = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"
IFEO = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options"

SUSPICIOUS_DIRS = re.compile(r"\\(temp|tmp|downloads|users\\public|appdata\\local\\temp|\$recycle\.bin)\\", re.I)
SCRIPT_HOSTS = re.compile(r"\b(mshta|wscript|cscript|powershell)(\.exe)?\b.*(-enc|-e\s|http|frombase64|\.vbs|\.js\b)", re.I)
RANDOM_NAME = re.compile(r"\\([a-z0-9]{8,})\.exe$", re.I)  # 先粗筛，再用 _looks_random 细判


def _looks_random(stem: str) -> bool:
    """病毒常用的乱码文件名：全小写/全数字字母乱拼。正常程序名多是大小写混写的单词
    （SecurityHealthSystray、RtkAudUService64），或者是有元音的可读单词。"""
    if len(stem) < 8 or not stem.isalnum() or not stem.isascii():
        return False
    if any(c.isupper() for c in stem) and any(c.islower() for c in stem):
        return False  # 驼峰命名，是正常程序名
    low = stem.lower()
    digits = sum(c.isdigit() for c in low)
    letters = len(low) - digits
    if re.fullmatch(r"[0-9a-f]{16,}", low) and digits >= 4 and letters >= 2:
        return True   # 长串十六进制
    if letters >= 6:
        vowels = sum(c in "aeiou" for c in low)
        if vowels / letters < 0.15:
            return True   # 几乎没有元音：xkqjzvbtnp
    return digits >= 4 and letters >= 4 and bool(re.search(r"\d[a-z]+\d", low))  # 数字字母交错：a8f3k2m9x1
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def _suspicion(be: Backend, cmd: str) -> list[str]:
    why = []
    exe = extract_path(be.expand(cmd or ""))
    if exe and path_exists(be, exe) is False:
        why.append(tr("modules.startup.6"))
    p = be.expand(exe or "")
    if SUSPICIOUS_DIRS.search(p + "\\"):
        why.append(tr("modules.startup.7"))
    if SCRIPT_HOSTS.search(cmd or ""):
        why.append(tr("modules.startup.8"))
    m = RANDOM_NAME.search(p)
    if m and _looks_random(m.group(1)) and not re.search(r"\{?[0-9a-f-]{36}\}?", p, re.I):
        why.append(tr("modules.startup.9"))
    return why


def approved_enabled(data) -> bool:
    """StartupApproved 值：首字节偶数=启用，奇数(03/07…)=禁用。"""
    if not data:
        return True
    b = bytes(data)
    return b[0] % 2 == 0


def approved_bytes(enabled: bool) -> bytes:
    if enabled:
        return bytes([2]) + bytes(11)
    ft = int((time.time() + 11644473600) * 10_000_000)
    return bytes([3, 0, 0, 0]) + struct.pack("<Q", ft)


_MY_COMPUTER = bytes.fromhex("e04fd020ea3a6910a2d808002b30309d")


def _cstr(data: bytes, pos: int, unicode: bool) -> str:
    if unicode:
        end = pos
        while end + 1 < len(data) and data[end:end + 2] != b"\x00\x00":
            end += 2
        return data[pos:end].decode("utf-16-le", errors="ignore")
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("mbcs" if os.name == "nt" else "gbk", errors="ignore")


def _idlist_path(data: bytes, pos: int, end: int) -> str | None:
    """从 LinkTargetIDList 还原文件系统路径（只有 IDList、没有 LinkInfo 的快捷方式要靠它）。"""
    parts: list[str] = []
    while pos + 2 <= end:
        size = struct.unpack_from("<H", data, pos)[0]
        if size < 3:
            break
        item = data[pos:pos + size]
        typ = item[2]
        if typ == 0x1F:  # 根文件夹（我的电脑、桌面等）
            if item[4:20] != _MY_COMPUTER and not parts:
                return None  # 控制面板、网络等虚拟位置，不是文件
        elif typ & 0x70 == 0x20:  # 盘符 “C:\”
            parts = [item[3:].split(b"\x00", 1)[0].decode("ascii", errors="ignore").rstrip("\\")]
        elif typ & 0x70 == 0x30:  # 文件或文件夹
            uni = bool(typ & 0x04)
            short = _cstr(item, 14, uni)
            name = short
            sig = item.find(b"\x04\x00\xef\xbe")
            if sig >= 4:
                b = sig - 4
                ver = struct.unpack_from("<H", item, b + 2)[0]
                off = b + 18 + (18 if ver >= 7 else 0) + (2 if ver >= 3 else 0) + (4 if ver >= 9 else 0) + (4 if ver >= 8 else 0)
                try:
                    long = _cstr(item, off, True)
                    if long:
                        name = long
                except (ValueError, IndexError):
                    pass
            if not parts:
                return None
            parts.append(name)
        pos += size
    if len(parts) < 1:
        return None
    return "\\".join(parts) if len(parts) > 1 else parts[0] + "\\"


def parse_lnk(path: str) -> dict | None:
    """解析 .lnk：目标路径、参数、工作目录。

    依次用 LinkInfo（本地或网络路径，Unicode 优先）、LinkTargetIDList、环境变量数据块，
    覆盖资源管理器、安装包和第三方工具生成的常见快捷方式。
    """
    try:
        with open(path, "rb") as f:
            data = f.read(1 << 20)
        if len(data) < 0x4C or data[:4] != b"\x4c\x00\x00\x00":
            return None
        flags = struct.unpack_from("<I", data, 0x14)[0]
        uni = bool(flags & 0x80)
        pos = 0x4C
        target = None
        if flags & 0x01:  # HasLinkTargetIDList
            n = struct.unpack_from("<H", data, pos)[0]
            try:
                target = _idlist_path(data, pos + 2, pos + 2 + n)
            except (ValueError, IndexError, struct.error):
                target = None
            pos += 2 + n
        if flags & 0x02:  # HasLinkInfo
            li = pos
            li_size, hdr, li_flags, _vol, base_off, net_off, suffix_off = struct.unpack_from("<7I", data, li)
            base = None
            if li_flags & 0x01:
                if hdr >= 0x24:
                    uoff = struct.unpack_from("<I", data, li + 28)[0]
                    base = _cstr(data, li + uoff, True)
                if not base:
                    base = _cstr(data, li + base_off, False)
            elif li_flags & 0x02 and net_off:  # 网络共享
                nl = li + net_off
                name_off = struct.unpack_from("<I", data, nl + 8)[0]
                base = _cstr(data, nl + name_off, False)
            if base:
                suffix = _cstr(data, li + suffix_off, False) if suffix_off else ""
                if hdr >= 0x24:
                    usuf = struct.unpack_from("<I", data, li + 32)[0]
                    if usuf:
                        suffix = _cstr(data, li + usuf, True) or suffix
                if suffix:
                    base = base.rstrip("\\") + "\\" + suffix
                target = base
            pos += li_size
        strings = {}
        for bit, key in ((0x04, "name"), (0x08, "relpath"), (0x10, "workdir"), (0x20, "args"), (0x40, "icon")):
            if flags & bit:
                n = struct.unpack_from("<H", data, pos)[0]
                pos += 2
                raw = data[pos:pos + (n * 2 if uni else n)]
                strings[key] = raw.decode("utf-16-le" if uni else ("mbcs" if os.name == "nt" else "gbk"), errors="ignore")
                pos += n * 2 if uni else n
        # ExtraData：EnvironmentVariableDataBlock(0xA0000001)，形如 %ProgramFiles%\x\y.exe
        while pos + 8 <= len(data):
            bsize, sig = struct.unpack_from("<II", data, pos)
            if bsize < 4:
                break
            if sig == 0xA0000001 and not target and bsize >= 0x314:
                target = _cstr(data, pos + 8 + 260, True) or _cstr(data, pos + 8, False)
            pos += bsize
        if not target and strings.get("relpath"):
            target = os.path.normpath(os.path.join(os.path.dirname(path), strings["relpath"]))
        if not target:
            return None
        return {"target": target, "args": strings.get("args", ""), "workdir": strings.get("workdir", "")}
    except (OSError, ValueError, struct.error, IndexError):
        return None


def read_lnk_target(path: str) -> str | None:
    r = parse_lnk(path)
    return r["target"] if r else None


def lnk_set_args(data: bytes, args: str) -> bytes:
    """返回把快捷方式“参数”改成 args 后的新内容，其余部分（目标、图标、扩展数据）原样保留。"""
    flags = struct.unpack_from("<I", data, 0x14)[0]
    uni = bool(flags & 0x80)
    pos = 0x4C
    if flags & 0x01:
        pos += 2 + struct.unpack_from("<H", data, pos)[0]
    if flags & 0x02:
        pos += struct.unpack_from("<I", data, pos)[0]
    out = bytearray(data[:pos])
    for bit in (0x04, 0x08, 0x10, 0x20, 0x40):
        if flags & bit:
            n = struct.unpack_from("<H", data, pos)[0]
            ln = 2 + (n * 2 if uni else n)
            chunk = data[pos:pos + ln]
            pos += ln
        else:
            chunk = b""
        if bit == 0x20:
            if args:
                enc = args.encode("utf-16-le") if uni else args.encode("gbk", errors="replace")
                chunk = struct.pack("<H", len(args) if uni else len(enc)) + enc
            else:
                chunk = b""
        out += chunk
    out += data[pos:]
    nf = (flags | 0x20) if args else (flags & ~0x20)
    struct.pack_into("<I", out, 0x14, nf)
    return bytes(out)


def _idlist_bytes(target: str) -> bytes:
    """按资源管理器的格式生成 IDList：我的电脑 → 盘符 → 各级文件夹/文件（带长文件名扩展块）。"""
    items = [b"\x1f\x50" + _MY_COMPUTER]
    drive, _, rest = target.partition("\\")
    d = (drive + "\\").encode("ascii")
    items.append(b"\x2f" + d + bytes(22 - len(d)))
    comps = [c for c in rest.split("\\") if c]
    for i, c in enumerate(comps):
        short = (c[:8].encode("ascii", errors="replace") if c.isascii() else b"SHORT~1") + b"\x00"
        if len(short) % 2:
            short += b"\x00"
        longn = c.encode("utf-16-le") + b"\x00\x00"
        ext = struct.pack("<HHI", 0, 9, 0xBEEF0004) + bytes(8) + struct.pack("<H", 0x2E) + bytes(18) + struct.pack("<H", 0) + bytes(8)
        ext += longn + struct.pack("<H", 0)
        ext = struct.pack("<H", len(ext)) + ext[2:]
        typ = 0x32 if i == len(comps) - 1 else 0x31
        body = bytes([typ, 0]) + bytes(4) + bytes(4) + struct.pack("<H", 0x20 if typ == 0x32 else 0x10) + short + ext
        items.append(body)
    out = b"".join(struct.pack("<H", len(b) + 2) + b for b in items) + b"\x00\x00"
    return struct.pack("<H", len(out)) + out


def make_lnk(target: str, args: str = "", idlist_only: bool = False) -> bytes:
    """生成测试用 .lnk。默认只含 LinkInfo；idlist_only=True 时只含 IDList（像很多安装包生成的那样）。"""
    flags = 0x80
    body = b""
    if idlist_only:
        flags |= 0x01
        body += _idlist_bytes(target)
    else:
        flags |= 0x02
        base = target.encode("gbk") + b"\x00"
        ubase = target.encode("utf-16-le") + b"\x00\x00"
        hdr = 0x24
        suf = hdr + len(base)
        uoff = suf + 1
        usuf = uoff + len(ubase)
        size = usuf + 2
        body += struct.pack("<9I", size, hdr, 1, 0, hdr, 0, suf, uoff, usuf) + base + b"\x00" + ubase + b"\x00\x00"
    if args:
        flags |= 0x20
        body += struct.pack("<H", len(args)) + args.encode("utf-16-le")
    head = struct.pack("<I16sII", 0x4C, bytes.fromhex("0114020000000000c000000000000046"), flags, 0x20)
    head += bytes(0x4C - len(head))
    return head + body + b"\x00\x00\x00\x00"


class StartupManager:
    name = "startup"

    def __init__(self, be: Backend):
        self.be = be

    def scan(self, include_microsoft: bool = False) -> list[Finding]:
        return progress.phases([(tr("modules.startup.10"), self._run_keys), (tr("modules.startup.11"), self._folders),
                                (tr("modules.startup.12"), lambda: self._tasks(include_microsoft)),
                                (tr("modules.startup.13"), self._services), (tr("modules.startup.14"), self._hijacks)])

    def _item(self, cat, name, cmd, target, value, enabled, kind, **extra):
        why = _suspicion(self.be, cmd)
        # “文件不存在”只是失效；其余警告（脚本宿主、临时目录、随机名）才算可疑
        risk = "high" if any(w != tr("modules.startup.6") for w in why) else "low"
        return Finding("startup", cat, name, cmd, target, value=value, risk=risk,
                       selected=False, extra={"enabled": enabled, "kind": kind, "warnings": why, **extra})

    def _run_keys(self):
        out = []
        for label, key, sa, once in RUN_SOURCES:
            approved = self.be.reg_values(sa) if sa else {}
            for name, (_, data) in self.be.reg_values(key).items():
                en = approved_enabled(approved.get(name, (0, None))[1])
                out.append(self._item(label, name, str(data), key, name, en, "run", approved_key=sa))
        return out

    def _folders(self):
        out = []
        for label, folder, sa in ((tr("modules.startup.15"), USER_STARTUP, f"HKCU\\{SA}\\StartupFolder"),
                                  (tr("modules.startup.16"), COMMON_STARTUP, f"HKLM\\{SA}\\StartupFolder")):
            hp = self.be.host_path(self.be.expand(folder))
            if not os.path.isdir(hp):
                continue
            approved = self.be.reg_values(sa)
            for fn in sorted(os.listdir(hp)):
                if fn.lower() == "desktop.ini":
                    continue
                full = os.path.join(hp, fn)
                tgt = self.be.expand(folder) + "\\" + fn
                if fn.lower().endswith(".lnk"):
                    info = parse_lnk(full)
                    tgt = None
                    if info:
                        t = info["target"]
                        tgt = (f'"{t}" ' + info["args"]).strip() if info["args"] else t
                en = approved_enabled(approved.get(fn, (0, None))[1])
                out.append(self._item(label, fn, tgt or fn, self.be.expand(folder) + "\\" + fn, fn, en,
                                      "folder", approved_key=sa))
        return out

    def _tasks(self, include_microsoft):
        out = []
        root = self.be.host_path(TASKS_DIR)
        if not os.path.isdir(root):
            return out
        disabled = set(getattr(self.be, "net", {}).get("disabled_tasks", []))
        for dp, _, files in os.walk(root):
            for fn in files:
                rel = os.path.relpath(os.path.join(dp, fn), root).replace(os.sep, "\\")
                tpath = "\\" + rel
                if not include_microsoft and tpath.lower().startswith("\\microsoft\\"):
                    continue
                try:
                    tree = ET.parse(os.path.join(dp, fn))
                except (ET.ParseError, OSError):
                    continue
                r = tree.getroot()
                trig = r.find("t:Triggers", NS)
                if trig is None or not any(t.tag.endswith(("LogonTrigger", "BootTrigger")) for t in trig):
                    continue
                ex = r.find("t:Actions/t:Exec", NS)
                if ex is None:
                    continue
                cmd = (ex.findtext("t:Command", "", NS) or "").strip()
                args = (ex.findtext("t:Arguments", "", NS) or "").strip()
                en_txt = r.findtext("t:Settings/t:Enabled", "true", NS).strip().lower()
                enabled = en_txt != "false" and tpath.lower() not in disabled
                full = f'"{cmd}" {args}'.strip() if " " in cmd and not cmd.startswith('"') else f"{cmd} {args}".strip()
                out.append(self._item(tr("modules.startup.17"), tpath, full, tpath, None, enabled, "task"))
        return out

    def _services(self):
        out = []
        for sk in self.be.reg_subkeys(SERVICES):
            key = f"{SERVICES}\\{sk}"
            v = {k.lower(): d for k, (_, d) in self.be.reg_values(key).items()}
            if v.get("start") != 2 or v.get("type") not in (0x10, 0x20, 0x110, 0x120):
                continue
            img = str(v.get("imagepath", ""))
            low = self.be.expand(img).lower()
            if "\\windows\\system32\\" in low or "\\windows\\syswow64\\" in low or low.startswith("system32\\"):
                continue  # 系统自带服务不列出，避免误操作
            name = v.get("displayname") or sk
            out.append(self._item(tr("modules.startup.18"), str(name), img, key, sk, True, "service"))
        return out

    def _hijacks(self):
        out, be = [], self.be
        shell = str(be.reg_get(WINLOGON, "Shell", "explorer.exe") or "")
        if shell.strip().lower() not in ("explorer.exe", "c:\\windows\\explorer.exe"):
            out.append(Finding("startup", tr("modules.startup.19"), tr("modules.startup.20"), tr("modules.startup.21", shell),
                               WINLOGON, value="Shell", risk="low", selected=True,
                               extra={"kind": "winlogon", "restore": "explorer.exe", "enabled": True, "warnings": [tr("modules.startup.22")]}))
        ui = str(be.reg_get(WINLOGON, "Userinit", "") or "")
        if ui and ui.strip().rstrip(",").lower() != "c:\\windows\\system32\\userinit.exe":
            out.append(Finding("startup", tr("modules.startup.19"), tr("modules.startup.23"), tr("modules.startup.24", ui),
                               WINLOGON, value="Userinit", risk="low", selected=True,
                               extra={"kind": "winlogon", "restore": "C:\\Windows\\system32\\userinit.exe,",
                                      "enabled": True, "warnings": [tr("modules.startup.22")]}))
        for sk in be.reg_subkeys(IFEO):
            dbg = be.reg_get(f"{IFEO}\\{sk}", "Debugger")
            if dbg:
                out.append(Finding("startup", tr("modules.startup.25"), tr("modules.startup.26", sk), f"Debugger = {dbg}",
                                   f"{IFEO}\\{sk}", value="Debugger", risk="low", selected=True,
                                   extra={"kind": "ifeo", "enabled": True, "warnings": [tr("modules.startup.22")]}))
        return out

    # ---------- 操作 ----------
    def set_enabled(self, f: Finding, enabled: bool) -> None:
        kind = f.extra.get("kind")
        be = self.be
        if kind in ("run", "folder"):
            sa = f.extra.get("approved_key")
            if not sa:  # RunOnce 没有禁用机制，只能删除
                if not enabled:
                    be.reg_delete_value(f.target, f.value)
            else:
                be.reg_set(sa, f.value, REG_BINARY, approved_bytes(enabled))
        elif kind == "task":
            be.set_task_enabled(f.target, enabled)
        elif kind == "service":
            be.set_service_start(f.value, 2 if enabled else 3)
        elif kind == "winlogon" and not enabled:
            be.reg_set(f.target, f.value, REG_SZ, f.extra["restore"])
        elif kind == "ifeo" and not enabled:
            be.reg_delete_value(f.target, "Debugger")
        else:
            raise ValueError(tr("modules.startup.27", kind))
        f.extra["enabled"] = enabled
        if hasattr(be, "save"):
            be.save()

    def fix(self, findings, backup_dir=None) -> dict:
        """“修复”= 禁用所有勾选的项（劫持项还原）。"""
        from ..common import RegBackup
        bk = RegBackup(self.be, backup_dir) if backup_dir else None
        done, errors = 0, []
        for f in progress.track(findings, tr("modules.startup.28"), lambda f: f.title):
            if not (f.selected and f.module == "startup"):
                continue
            if bk and f.target.startswith("HK") and f.value:
                bk.add_value(f.target, f.value)
            if bk and f.extra.get("approved_key"):
                # 禁用是写 StartupApproved；备份它，还原时才能重新启用
                bk.add_value(f.extra["approved_key"], f.value)
            try:
                self.set_enabled(f, False)
                done += 1
            except PermissionError:
                errors.append(tr("modules.startup.29", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.startup.30", f.title, e))
        return {"done": done, "errors": errors, "backup": bk.write() if bk else None}


_ = REG_DWORD
