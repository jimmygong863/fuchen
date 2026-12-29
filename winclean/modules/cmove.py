"""C盘搬家：把 C 盘上的大文件夹搬到别的盘，系统和软件照样能找到。

三类（和 360 的做法一样）：
1. 个人文件夹：桌面、文档、下载、图片、视频、音乐。用 Windows 自己的“更改位置”
   （改 User Shell Folders + SHSetKnownFolderPath），搬完后系统从原来的入口照样能打开。最安全，默认勾选。
2. 聊天、剪辑软件的数据：微信、QQ、企业微信、钉钉、飞书、剪映。搬走后在原位置留一个“指路牌”
   （目录联接），软件不用改设置。软件开着时不能搬。默认勾选。
3. 装在 C 盘的大软件和大的软件数据（≥500MB）：同样留指路牌。个别软件搬了可能出问题，默认不勾选；
   系统的、驱动的、有系统服务在里面的一律不让搬。

搬的过程：先把原文件夹改名（改名失败说明有程序正占着，直接放弃，什么都没动）→ 复制到新位置 →
核对文件数和大小 → 留指路牌 → 删掉 C 盘上的旧文件。复制途中可以停止，停了就删掉复制了一半的，
把原文件夹改回来，等于没搬。每次搬家都记下来，可以一键搬回 C 盘。
"""
from __future__ import annotations

from ..i18n import tr

import json
import os
import shutil
import stat
import time

from ..backend.base import Backend, REG_EXPAND_SZ, REG_SZ
from ..common import human_size
from .. import progress

USF = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\User Shell Folders"
SF = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Shell Folders"
# (注册表里的名字, 中文名, 默认文件夹名, KNOWNFOLDERID)
KNOWN = [
    ("Desktop", tr("modules.cmove.1"), "Desktop", "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"),
    ("Personal", tr("modules.cmove.2"), "Documents", "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"),
    ("{374DE290-123F-4565-9164-39C4925E467B}", tr("modules.cmove.3"), "Downloads", "{374DE290-123F-4565-9164-39C4925E467B}"),
    ("My Pictures", tr("modules.cmove.4"), "Pictures", "{33E28130-4E1E-4676-835A-98395C3BC3BB}"),
    ("My Video", tr("modules.cmove.5"), "Videos", "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}"),
    ("My Music", tr("modules.cmove.6"), "Music", "{4BD8D571-6D19-48D3-BE97-422220080E43}"),
]
APPS = [
    (tr("modules.cmove.7"), ["%USERPROFILE%\\Documents\\WeChat Files", "%USERPROFILE%\\Documents\\xwechat_files"], ["wechat.exe", "weixin.exe"]),
    ("QQ", ["%USERPROFILE%\\Documents\\Tencent Files"], ["qq.exe"]),
    (tr("modules.cmove.8"), ["%USERPROFILE%\\Documents\\WXWork"], ["wxwork.exe"]),
    (tr("modules.cmove.9"), ["%APPDATA%\\DingTalk"], ["dingtalk.exe"]),
    (tr("modules.cmove.10"), ["%APPDATA%\\LarkShell"], ["feishu.exe", "lark.exe"]),
    (tr("modules.cmove.11"), ["%LOCALAPPDATA%\\JianyingPro"], ["jianyingpro.exe"]),
]
BIG_MIN = 500 << 20
BIG_ROOTS = ["%PROGRAMFILES%", "%PROGRAMFILES(X86)%", "%LOCALAPPDATA%\\Programs", "%LOCALAPPDATA%", "%APPDATA%"]
# 这些不让搬：系统的、微软的、驱动的、缓存（缓存该清理不该搬）、本来就是放程序的大目录
DENY = {"windowsapps", "windows defender", "windows defender advanced threat protection", "windows nt",
        "windows mail", "windows media player", "windows photo viewer", "windows portable devices",
        "windows security", "windows sidebar", "windowspowershell", "common files", "microsoft",
        "microsoft office", "microsoft.net", "msbuild", "reference assemblies", "dotnet", "internet explorer",
        "modifiablewindowsapps", "packages", "temp", "programs", "microsoft sdks", "windows kits", "nvidia corporation",
        "nvidia", "amd", "intel", "realtek", "installshield installation information", "uninstall information",
        "package cache", "crashdumps", "d3dscache", "connecteddevicesplatform", "comms", "virtualstore",
        "npm-cache", "pip", "temp", "history", "inetcache", "tencent"}
JOURNAL = "C盘搬家记录.json"
TAG = ".拂尘搬家中"


def _long(p: str) -> str:
    """Windows 上加 \\\\?\\ 前缀，超过 260 个字的长路径也能复制。"""
    if os.name == "nt" and not p.startswith("\\\\?\\"):
        return "\\\\?\\" + os.path.abspath(p)
    return p


def _is_link(p: str) -> bool:
    """是不是指路牌（目录联接/符号链接）。指路牌一律不往里走：里面的东西不是这个文件夹的。"""
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _walk(top: str):
    """像 os.walk，但遇到指路牌不进去（Python 3.12 的 os.walk 在 Windows 上会钻进目录联接）。
    产出 (目录, 子目录名, 文件名, 指路牌名)。"""
    dirs, files, links = [], [], []
    try:
        it = list(os.scandir(top))
    except OSError:
        return
    for e in it:
        if _is_link(e.path):
            links.append(e.name)
        elif e.is_dir(follow_symlinks=False):
            dirs.append(e.name)
        else:
            files.append(e.name)
    yield top, dirs, files, links
    for d in dirs:
        yield from _walk(os.path.join(top, d))


def _tree_size(path: str, stop=True) -> tuple[int, int]:
    total = n = 0
    for root, _, files, _ in _walk(_long(path)):
        if stop:
            progress.check()
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
                n += 1
            except OSError:
                pass
    return total, n


def _unlink_any(p: str):
    try:
        os.chmod(p, stat.S_IWRITE)
    except OSError:
        pass
    os.remove(p)


def _remove_link(p: str):
    """删指路牌本身，不碰它指向的东西。"""
    try:
        os.rmdir(p)  # Windows 目录联接
    except OSError:
        os.unlink(p)  # 符号链接


def _rmtree(path: str) -> int:
    """删整个文件夹；指路牌只删牌子本身。返回删不掉的文件数。"""
    path = _long(path)
    if _is_link(path):
        _remove_link(path)
        return 0
    left = 0
    for root, dirs, files, links in reversed(list(_walk(path))):
        for f in files:
            try:
                _unlink_any(os.path.join(root, f))
            except OSError:
                left += 1
        for ln in links:
            try:
                _remove_link(os.path.join(root, ln))
            except OSError:
                left += 1
        try:
            os.rmdir(root)
        except OSError:
            pass
    return left


def _copy_tree(src: str, dst: str, cp):
    """复制整个文件夹；里面的指路牌照原样再立一个（指向原来的地方），不复制它指向的东西。"""
    for root, dirs, files, links in _walk(src):
        rel = os.path.relpath(root, src)
        out = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(out, exist_ok=True)
        for f in files:
            cp(os.path.join(root, f), os.path.join(out, f))
        for ln in links:
            sp, dp = os.path.join(root, ln), os.path.join(out, ln)
            try:
                target = os.readlink(sp)
                if os.name == "nt" and not os.path.islink(sp):
                    import _winapi
                    _winapi.CreateJunction(target, dp)
                else:
                    os.symlink(target, dp, target_is_directory=True)
            except OSError:
                pass  # 立不起来也不要紧，比如系统自带的“My Music”这类旧入口
        try:
            shutil.copystat(root, out)
        except OSError:
            pass


class CMove:
    def __init__(self, be: Backend, data_dir: str):
        self.be = be
        self.journal_file = os.path.join(data_dir, JOURNAL)

    # ---------- 记录 ----------
    def journal(self) -> list[dict]:
        try:
            with open(self.journal_file, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def _save_journal(self, rows):
        os.makedirs(os.path.dirname(self.journal_file), exist_ok=True)
        with open(self.journal_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)

    # ---------- 看看能搬什么 ----------
    def _known_path(self, key, default):
        v = self.be.reg_get(USF, key, None) or f"%USERPROFILE%\\{default}"
        return str(v), self.be.expand(str(v))

    def _sysdrive(self):
        return self.be.expand("%SYSTEMDRIVE%").upper()

    def _on_c(self, path):
        return path.upper().startswith(self._sysdrive() + "\\")

    def scan(self) -> dict:
        be = self.be
        sysd = self._sysdrive()
        c = be.disk_usage(sysd)
        targets = be.target_drives()
        best = max(targets, key=lambda t: t["free"])["drive"] if targets else ""
        running = be.running_exes()
        items, covered = [], []
        progress.set_text(tr("modules.cmove.14"))
        for key, cn, default, guid in KNOWN:
            raw, path = self._known_path(key, default)
            if not self._on_c(path):
                continue  # 已经不在 C 盘（自己挪过，或者在别的盘）
            covered.append(path.lower())
            note, blocked = "", ""
            if "onedrive" in path.lower():
                blocked = tr("modules.cmove.15")
            elif not os.path.isdir(be.host_path(path)):
                continue
            progress.note(path)
            size, n = _tree_size(be.host_path(path)) if not blocked else (0, 0)
            if size < (1 << 20) and not blocked:
                continue  # 不到 1MB，搬了也腾不出地方
            items.append({"id": f"known:{key}", "kind": "known", "name": cn, "path": path, "size": size, "files": n,
                          "rel": cn, "selected": not blocked and size > 0, "note": note, "blocked": blocked,
                          "desc": tr("modules.cmove.16") + cn + tr("modules.cmove.17")})
        progress.set_text(tr("modules.cmove.18"))
        for name, paths, exes in APPS:
            for raw in paths:
                path = be.expand(raw)
                hp = be.host_path(path)
                if not os.path.isdir(hp) or be.is_junction(path) or not self._on_c(path):
                    continue
                if any(path.lower().startswith(k + "\\") for k in covered):
                    note = tr("modules.cmove.19")
                else:
                    note = ""
                progress.note(path)
                size, n = _tree_size(hp)
                if size < (50 << 20):
                    continue
                run = any(r.rsplit("\\", 1)[-1] in exes for r in running)
                items.append({"id": f"app:{path}", "kind": "app", "name": tr("modules.cmove.20", name) if name not in (tr("modules.cmove.11"),) else tr("modules.cmove.21"),
                              "path": path, "size": size, "files": n, "rel": path[3:], "selected": not note,
                              "note": note, "blocked": tr("modules.cmove.22", name, name) if run else "",
                              "desc": tr("modules.cmove.23") + name + tr("modules.cmove.24")})
        progress.set_text(tr("modules.cmove.25"))
        svc_paths = self._service_paths()
        seen = {i["path"].lower() for i in items} | set(covered)
        for root_raw in BIG_ROOTS:
            root = be.expand(root_raw)
            hr = be.host_path(root)
            if not os.path.isdir(hr):
                continue
            try:
                names = sorted(os.listdir(hr))
            except OSError:
                continue
            for d in names:
                path = root + "\\" + d
                low = path.lower()
                if d.lower() in DENY or low in seen or any(low.startswith(s + "\\") or s.startswith(low + "\\")
                                                           for s in seen):
                    continue
                hp = be.host_path(path)
                if not os.path.isdir(hp) or be.is_junction(path):
                    continue
                progress.note(path)
                size, n = _tree_size(hp)
                if size < BIG_MIN:
                    continue
                blocked = ""
                if any(s.startswith(low + "\\") for s in svc_paths):
                    blocked = tr("modules.cmove.26")
                elif any(r.startswith(low + "\\") for r in running):
                    blocked = tr("modules.cmove.27")
                items.append({"id": f"big:{path}", "kind": "big", "name": d, "path": path, "size": size, "files": n,
                              "rel": path[3:], "selected": False, "note": "", "blocked": blocked,
                              "desc": tr("modules.cmove.28")})
                seen.add(low)
        for i in items:
            i["size_text"] = human_size(i["size"])
        kinds = {"known": 0, "app": 1, "big": 2}
        items.sort(key=lambda i: (kinds[i["kind"]], -i["size"]))
        return {"c": {"drive": sysd, "total": c["total"], "free": c["free"], "total_text": human_size(c["total"]),
                      "free_text": human_size(c["free"])},
                "targets": [dict(t, free_text=human_size(t["free"])) for t in targets], "best": best,
                "items": items, "moved": self.journal()}

    def _service_paths(self) -> list[str]:
        """系统服务的程序在哪（小写路径）；这些文件夹不能搬。"""
        out = []
        base = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
        for s in self.be.reg_subkeys(base):
            v = self.be.reg_get(f"{base}\\{s}", "ImagePath", None)
            if not v:
                continue
            v = self.be.expand(str(v)).strip().lower()
            v = v[1:].split('"', 1)[0] if v.startswith('"') else v.split(" -", 1)[0].split(" /", 1)[0]
            out.append(v)
        return out

    # ---------- 搬 ----------
    def dest_of(self, item: dict, target: str) -> str:
        if item["kind"] == "known":
            return tr("modules.cmove.29", target, item['name'])
        return tr("modules.cmove.30", target, item['rel'])

    def move(self, item: dict, target: str) -> dict:
        """搬一项。返回 {ok, msg}；途中按停止会抛 progress.Stopped（已经还原）。"""
        be = self.be
        if item.get("blocked"):
            return {"ok": False, "msg": item["blocked"]}
        targets = {t["drive"].upper(): t for t in be.target_drives()}
        if target.upper() not in targets:
            return {"ok": False, "msg": tr("modules.cmove.31", target)}
        src = item["path"]
        dst = self.dest_of(item, target)
        hs, hd = be.host_path(src), be.host_path(dst)
        size, n = _tree_size(hs, stop=False)
        if targets[target.upper()]["free"] < size * 1.05 + (200 << 20):
            return {"ok": False, "msg": tr("modules.cmove.32", target, human_size(size), human_size(targets[target.upper()]['free']))}
        if os.path.exists(hd) and os.listdir(hd):
            return {"ok": False, "msg": tr("modules.cmove.33", dst)}
        raw_before = ""
        if item["kind"] == "known":
            key = item["id"].split(":", 1)[1]
            raw_before = self._known_path(key, next(k[2] for k in KNOWN if k[0] == key))[0]
        if item["kind"] == "known":
            r = self._move_known(item, src, dst, hs, hd, size, n)
        else:
            r = self._move_link(item, src, dst, hs, hd, size, n)
        if r["ok"]:
            rows = self.journal()
            rows.append({"id": f"{int(time.time() * 1000)}", "kind": item["kind"], "name": item["name"], "src": src,
                         "dst": dst, "size": size, "time": time.strftime("%Y-%m-%d %H:%M"),
                         "key": item["id"].split(":", 1)[1] if item["kind"] == "known" else "",
                         "raw": raw_before})
            self._save_journal(rows)
        return r

    def _copy(self, src_host, dst_host, size, n, label):
        """复制整个文件夹，显示进度，可以停；复制完核对文件数和大小。"""
        done = [0, 0]
        t0 = time.time()

        def cp(s, d):
            progress.check()
            shutil.copy2(s, d)
            done[0] += os.path.getsize(d)
            done[1] += 1
            if size:
                progress.frac(min(1.0, done[0] / size))
            sp = done[0] / max(0.1, time.time() - t0)
            left = (size - done[0]) / sp if sp > 0 else 0
            progress.set_text(tr("modules.cmove.34", label, human_size(done[0]), human_size(size))
                              + (tr("modules.cmove.35", int(left // 60), int(left % 60)) if done[0] > (8 << 20) else ""))
            progress.note(s.replace("\\\\?\\", ""))
        os.makedirs(os.path.dirname(_long(dst_host)), exist_ok=True)
        _copy_tree(_long(src_host), _long(dst_host), cp)
        s2, n2 = _tree_size(dst_host, stop=False)
        if s2 != size or n2 != n:
            raise OSError(tr("modules.cmove.36", n, human_size(size), n2, human_size(s2)))

    def _move_link(self, item, src, dst, hs, hd, size, n):
        be = self.be
        tmp_win = src + TAG
        tmp = be.host_path(tmp_win)
        try:
            os.rename(hs, tmp)
        except OSError:
            return {"ok": False, "msg": tr("modules.cmove.37", item['name'])}
        try:
            self._copy(tmp, hd, size, n, item["name"])
            be.make_junction(src, dst)
        except BaseException as e:  # 包括按了停止：删掉复制了一半的，改回原名，等于没搬
            if os.path.exists(hd):
                _rmtree(hd)
            if os.path.lexists(hs):
                try:
                    be.remove_junction(src)
                except OSError:
                    pass
            os.rename(tmp, hs)
            if isinstance(e, progress.Stopped):
                raise
            return {"ok": False, "msg": tr("modules.cmove.38", e)}
        progress.set_text(tr("modules.cmove.39", item['name']))
        left = _rmtree(tmp)
        if left:
            return {"ok": True, "msg": tr("modules.cmove.40", item['name'], dst, human_size(size), left, tmp_win)}
        return {"ok": True, "msg": tr("modules.cmove.41", item['name'], dst, human_size(size))}

    def _move_known(self, item, src, dst, hs, hd, size, n):
        be = self.be
        key = item["id"].split(":", 1)[1]
        guid = next(k[3] for k in KNOWN if k[0] == key)
        try:
            self._copy(hs, hd, size, n, item["name"])
        except BaseException as e:
            if os.path.exists(hd):
                _rmtree(hd)
            if isinstance(e, progress.Stopped):
                raise
            return {"ok": False, "msg": tr("modules.cmove.38", e)}
        be.reg_set(USF, key, REG_EXPAND_SZ, dst)
        be.reg_set(SF, key, REG_SZ, dst)
        try:
            be.known_folder_apply(guid, dst)
        except Exception:  # noqa: BLE001  注册表已改，重新登录后一样生效
            pass
        progress.set_text(tr("modules.cmove.39", item['name']))
        left = self._clear_dir(hs)
        msg = tr("modules.cmove.41", item['name'], dst, human_size(size))
        if left:
            msg += tr("modules.cmove.42", left, src)
        return {"ok": True, "msg": msg}

    @staticmethod
    def _clear_dir(hp) -> int:
        return _rmtree(hp)

    # ---------- 搬回 C 盘 ----------
    def undo(self, jid: str) -> dict:
        be = self.be
        rows = self.journal()
        row = next((r for r in rows if r["id"] == jid), None)
        if row is None:
            return {"ok": False, "msg": tr("modules.cmove.43")}
        src, dst = row["src"], row["dst"]
        hs, hd = be.host_path(src), be.host_path(dst)
        if not os.path.isdir(hd):
            return {"ok": False, "msg": tr("modules.cmove.44", dst)}
        size, n = _tree_size(hd, stop=False)
        free = be.disk_usage(self._sysdrive())["free"]
        if free < size * 1.05 + (500 << 20):
            return {"ok": False, "msg": tr("modules.cmove.45", human_size(size), human_size(free))}
        if row["kind"] == "known":
            if os.path.exists(hs) and os.listdir(hs):
                return {"ok": False, "msg": tr("modules.cmove.46", src)}
            try:
                self._copy(hd, hs, size, n, row["name"])
            except BaseException as e:
                if isinstance(e, progress.Stopped):
                    raise
                return {"ok": False, "msg": tr("modules.cmove.47", e)}
            key = row["key"]
            default = next(k[2] for k in KNOWN if k[0] == key)
            guid = next(k[3] for k in KNOWN if k[0] == key)
            be.reg_set(USF, key, REG_EXPAND_SZ, row.get("raw") or f"%USERPROFILE%\\{default}")
            be.reg_set(SF, key, REG_SZ, src)
            try:
                be.known_folder_apply(guid, src)
            except Exception:  # noqa: BLE001
                pass
            self._clear_dir(hd)
        else:
            if not be.is_junction(src):
                return {"ok": False, "msg": tr("modules.cmove.48", src)}
            tmp = hd + TAG
            try:
                os.rename(hd, tmp)
            except OSError:
                return {"ok": False, "msg": tr("modules.cmove.49", row['name'])}
            be.remove_junction(src)
            try:
                self._copy(tmp, hs, size, n, row["name"])
            except BaseException as e:
                if os.path.exists(hs):
                    _rmtree(hs)
                os.rename(tmp, hd)
                be.make_junction(src, dst)
                if isinstance(e, progress.Stopped):
                    raise
                return {"ok": False, "msg": tr("modules.cmove.50", e)}
            _rmtree(tmp)
        rows = [r for r in rows if r["id"] != jid]
        self._save_journal(rows)
        return {"ok": True, "msg": tr("modules.cmove.51", row['name'], src)}
