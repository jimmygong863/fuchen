"""界面与功能模块之间的桥。

Windows 上由 pywebview 以 js_api 暴露给页面（window.pywebview.api.xxx）；
Linux 预览时由 devserver.py 以 POST /api/<方法名> 暴露。返回值都是可 JSON 化的 dict/list。
"""
from __future__ import annotations

from ..i18n import tr

import base64
import glob
import io
import os
import sys
import threading
import time

from ..backend.base import Backend
from ..common import Finding, human_size, restore_backup
from .. import progress as _P

UNINSTALL_GRACE = 15  # 卸载窗口关掉后再等几秒（有的卸载程序会先退出、再由子进程接着删）

VERSION = "0.8.0"


DATA_NAME = "拂尘数据"
OLD_DATA_NAMES = ("净盾数据",)  # 改名前的旧版数据（备份、隔离区、开关原值）：继续用，不能丢


def data_dir_in(base: str) -> str:
    """base 下的数据文件夹。只有旧版的“净盾数据”时把它改名接着用；改不了名就直接用旧的。"""
    d = os.path.join(base, DATA_NAME)
    if not os.path.isdir(d):
        for old in OLD_DATA_NAMES:
            od = os.path.join(base, old)
            if os.path.isdir(od):
                try:
                    os.rename(od, d)
                except OSError:
                    return od
                break
    return d


def app_dir() -> str:
    """绿色软件：数据放在 exe 旁边的“拂尘数据”文件夹；不可写时退回到用户目录。"""
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()
    d = data_dir_in(base)
    try:
        os.makedirs(d, exist_ok=True)
        test = os.path.join(d, ".w")
        open(test, "w").close()
        os.remove(test)
        return d
    except OSError:
        d = data_dir_in(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"))
        os.makedirs(d, exist_ok=True)
        return d


class Api:
    def __init__(self, be: Backend, data_dir: str | None = None):
        from .. import progress as _P
        self._be = _P.Watched(be)  # 读注册表、看文件夹时自动更新进度里的“正在做什么”
        self._data = data_dir or app_dir()
        self._backup_dir = os.path.join(self._data, "备份")
        self._quarantine_dir = os.path.join(self._data, "隔离区")
        self._findings: dict[str, list[Finding]] = {}
        self._dup = []
        self._img = []
        self._progress = {"busy": False, "pct": 0, "text": ""}
        self._lock = threading.Lock()
        self._stop = False

    # ---------- 通用 ----------
    def _prog(self, pct, text):
        pass  # 体检进度现在由各模块直接报给 progress（更细）；保留这个口子给命令行用

    def _busy(self, on, text="", stoppable=False):
        """stoppable=True 只给扫描：按“停止”立刻停。修复、删除不让半路停（免得改到一半）。"""
        from .. import progress as _P
        self._progress["busy"] = on
        if on:
            _P.reset(text, stoppable)
            self._stop = False
        else:
            _P.done()

    def progress(self):
        """界面每 0.3 秒来取一次：百分比、正在做哪一步、正在看哪一项、已用秒数。"""
        from .. import progress as _P
        return {"busy": self._progress["busy"], **_P.snapshot()}

    def progress_reset(self, text=""):
        from .. import progress as _P
        _P.reset(text)
        return True

    def stop(self):
        from .. import progress as _P
        self._stop = True
        _P.request_stop()
        return True

    def relaunch_admin(self):
        """以管理员身份重新启动自己（弹一次 UAC），成功后关闭当前窗口。"""
        if self._be.name != "windows":
            return {"ok": False, "msg": tr("gui.api.5")}
        if self._admin():                      # 已经是了：不再多开一个窗口
            return {"ok": False, "msg": tr("gui.api.isadmin")}
        import ctypes
        if getattr(sys, "frozen", False):
            exe, params = sys.executable, ""
        else:
            exe = sys.executable
            params = " ".join(f'"{a}"' for a in sys.argv)
        # 新进程会继承环境变量。不能让它沿用这个进程解压出来的临时文件夹，不然退出时删不掉，会弹报错（restart 里也是这样处理）
        old = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("_PYI") or k == "_MEIPASS2"}
        os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, os.getcwd(), 1)
        if r <= 32:  # 用户在 UAC 里点了“否”：留在这个窗口，环境改回去
            del os.environ["PYINSTALLER_RESET_ENVIRONMENT"]
            os.environ.update(old)
            return {"ok": False, "msg": tr("gui.api.6")}
        threading.Timer(0.5, lambda: os._exit(0)).start()
        return {"ok": True}

    # ---------- 设置 ----------
    on_restart = None    # 预览服务器填一个“重启自己”的办法；真 Windows 用不着

    def settings_get(self):
        """设置页要的：现在的设置、有哪些语种、系统语言是哪种、当前界面用的哪种。"""
        from .. import i18n, settings
        return {"settings": settings.load(self._data), "languages": i18n.available(),
                "system": i18n.system_lang(), "current": i18n.LANG}

    def settings_set(self, changes):
        """存设置。返回 restart=True 表示要重新打开拂尘才生效（比如换了语言）。"""
        from .. import i18n, settings
        cur = settings.save(self._data, changes or {})
        want = cur["language"] if cur["language"] != "auto" else i18n.system_lang()
        return {"ok": True, "settings": cur, "restart": "language" in (changes or {}) and want != i18n.LANG}

    def restart(self):
        """重新打开拂尘（换语言后用）：先起一个新的，再关掉自己。管理员身份会跟着带过去。"""
        if self._be.name != "windows":
            if self.on_restart:
                threading.Timer(0.3, self.on_restart).start()
                return {"ok": True, "reload": True}
            return {"ok": False, "msg": tr("gui.api.norestart")}
        import subprocess
        # 打包成单个 exe 时，新进程不能沿用这个进程解压出来的临时文件夹（它马上要被删掉）
        env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k != "_MEIPASS2"}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "launcher.py")]
        try:
            subprocess.Popen(cmd, cwd=os.getcwd(), env=env, close_fds=True,
                             creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        except OSError as e:
            return {"ok": False, "msg": tr("gui.api.restart_fail", e)}
        threading.Timer(0.8, lambda: os._exit(0)).start()
        return {"ok": True}

    def _save(self):
        if hasattr(self._be, "save"):
            self._be.save()

    def _admin(self) -> bool:
        if self._be.name != "windows":
            return True
        from ..backend.windows import is_admin
        return is_admin()

    def info(self):
        admin = self._admin()
        e = self._be.env()
        return {"version": VERSION, "simulated": self._be.is_simulated, "admin": admin,
                "data_dir": self._data, "user": e.get("USERNAME", ""),
                "profile": e.get("USERPROFILE", ""),
                "pictures": e.get("USERPROFILE", "") + "\\Pictures",
                "documents": e.get("USERPROFILE", "") + "\\Documents"}

    # ---------- 各类小毛病修复 ----------
    def _qf(self):
        from ..modules.quickfix import QuickFix
        return QuickFix(self._be, self._data)

    def qf_page(self, pid):
        self._busy(True, tr("gui.api.7"))
        try:
            return self._qf().page(pid)
        finally:
            self._busy(False)

    def qf_check(self, fid, arg=None):
        return self._qf().check(fid, arg)

    def qf_fix(self, fid, opts, arg=None):
        self._busy(True, tr("gui.api.8"))
        try:
            return self._qf().fix(fid, opts, arg)
        finally:
            self._save()
            self._busy(False)

    def qf_undo(self, fid):
        try:
            return self._try(lambda: self._qf().undo(fid))
        finally:
            self._save()

    # ---------- 误删恢复 ----------
    def _ud(self):
        if not hasattr(self, "_undel"):
            from ..modules.undelete import Undelete
            self._undel = Undelete(self._be, self._data)
        return self._undel

    def undel_drives(self):
        return {"drives": self._ud().drives(), "admin": self.info()["admin"]}

    def undel_scan(self, drive):
        self._busy(True, tr("gui.api.9", drive), stoppable=True)
        try:
            return self._try(lambda: self._ud().scan(drive))
        except _P.Stopped:
            return {"ok": False, "stopped": True, "msg": tr("gui.api.10")}
        finally:
            self._busy(False)

    def undel_carve(self, drive):
        self._busy(True, tr("gui.api.11", drive), stoppable=True)
        try:
            return self._try(lambda: self._ud().carve(drive))
        except _P.Stopped:
            return {"ok": False, "stopped": True, "msg": tr("gui.api.10")}
        finally:
            self._busy(False)

    def undel_items(self, q="", kind="", only_good=False, show_noise=False):
        return self._ud().items(q, kind, only_good, show_noise)

    def undel_recover(self, ids, dest):
        self._busy(True, tr("gui.api.12"), stoppable=True)
        try:
            return self._try(lambda: self._ud().recover(ids, dest))
        except _P.Stopped:
            return {"ok": False, "stopped": True, "msg": tr("gui.api.13")}
        finally:
            self._busy(False)

    # ---------- WiFi 密码与热点 ----------
    def _wf(self):
        from ..modules.wifi import WiFi
        return WiFi(self._be, self._data)

    def wifi_status(self):
        r = self._wf().status()
        r["admin"] = self.info()["admin"]
        return r

    def wifi_password(self, name):
        return self._wf().password(name)

    def wifi_qr(self, name):
        return self._wf().qr(name)

    def wifi_forget(self, names):
        try:
            return self._wf().forget(names)
        finally:
            self._save()

    def wifi_restore(self, name):
        try:
            return self._try(lambda: self._wf().restore(name))
        finally:
            self._save()

    def hotspot_status(self):
        return self._wf().hotspot()

    def hotspot_set(self, on):
        self._busy(True, tr("gui.api.14") if on else tr("gui.api.15"))
        try:
            return self._try(lambda: self._wf().hotspot_set(on))
        finally:
            self._save()
            self._busy(False)

    def hotspot_config(self, ssid, password):
        try:
            return self._wf().hotspot_config(ssid, password)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": tr("gui.api.16", e)}
        finally:
            self._save()

    # ---------- C盘搬家 ----------
    def _cm(self):
        from ..modules.cmove import CMove
        return CMove(self._be, self._data)

    def cmove_scan(self):
        self._busy(True, tr("gui.api.17"), stoppable=True)
        try:
            r = self._cm().scan()
            self._cmove_items = {i["id"]: i for i in r["items"]}
            return r
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def cmove_run(self, ids, target):
        """一项一项搬；按停止时正在搬的那一项会还原，已经搬好的保留。"""
        cm = self._cm()
        items = [self._cmove_items[i] for i in ids if i in getattr(self, "_cmove_items", {})]
        done, errors = [], []
        self._busy(True, tr("gui.api.18"), stoppable=True)
        try:
            for it in items:
                r = cm.move(it, target)
                (done if r["ok"] else errors).append(r["msg"])
            return {"done": done, "errors": errors}
        except _P.Stopped:
            return {"done": done, "errors": errors, "stopped": True}
        finally:
            self._save()
            self._busy(False)

    def cmove_undo(self, jid):
        self._busy(True, tr("gui.api.19"), stoppable=True)
        try:
            return self._cm().undo(jid)
        except _P.Stopped:
            return {"ok": False, "stopped": True, "msg": tr("gui.api.20")}
        finally:
            self._save()
            self._busy(False)

    # ---------- 找文件 ----------
    def _fsx(self):
        if getattr(self, "_fs", None) is None:
            from ..modules.filesearch import FileSearch
            self._fs = FileSearch(self._be, self._data)
        return self._fs

    def fs_status(self):
        st = self._fsx().status()
        st["admin"] = self.info()["admin"]
        return st

    def fs_drives(self):
        return self._be.fixed_drives()

    def fs_build(self):
        """在后台列出所有盘的文件；页面用 fs_status() 看进度。已有旧索引时照样能搜。"""
        return {"started": self._fsx().start_build()}

    def fs_search(self, q, opts=None):
        r = self._fsx().search(q or "", opts or {})
        for x in r["items"]:
            x["size_text"] = "" if x["dir"] else human_size(x["size"])
            x["mtime_text"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(x["mtime"])) if x["mtime"] else ""
        return r

    def fs_content(self, q, opts=None):
        """搜文件里的文字；途中界面用 fs_content_live() 取已经找到的；按停止时返回已经找到的。"""
        from ..modules.filesearch import ContentLive
        fs = self._fsx()
        if fs.idx is None:
            return {"ok": False, "msg": tr("gui.api.21")}
        self._fs_live = live = ContentLive()
        self._busy(True, tr("gui.api.22"), stoppable=True)
        try:
            r = fs.content_search(q or "", opts or {}, live)
            return {"ok": True, **r}
        except _P.Stopped:
            return {"ok": True, "stopped": True, "count": live.count()}
        finally:
            self._busy(False)

    def fs_content_live(self):
        live = getattr(self, "_fs_live", None)
        if live is None:
            return {"items": [], "count": 0}
        new = live.take()
        for x in new:
            x["size_text"] = human_size(x["size"])
            x["mtime_text"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(x["mtime"]))
        return {"items": new, "count": live.count()}

    def fs_open(self, path):
        if not os.path.exists(self._be.host_path(path)):
            return {"ok": False, "msg": tr("gui.api.23")}
        try:
            self._be.open_file(path)
            return {"ok": True}
        except OSError as e:
            return {"ok": False, "msg": tr("gui.api.24", e)}

    # ---------- 实用工具：屏幕与电源、声音、摄像头、打印机、显示与投屏 ----------
    def _try(self, fn, ok_msg=""):
        try:
            r = fn()
            self._save()
            return {"ok": True, "msg": ok_msg, **(r if isinstance(r, dict) else {})}
        except PermissionError:
            return {"ok": False, "msg": tr("gui.api.25")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": str(e)}

    def _power(self):
        from ..modules.power import PowerSettings
        return PowerSettings(self._be, self._data)

    def power_get(self):
        return self._power().get()

    def power_set(self, item, ac, dc):
        return self._try(lambda: self._power().set(item, ac, dc), tr("gui.api.26"))

    def power_preset(self, pid):
        return self._try(lambda: self._power().preset(pid), tr("gui.api.27"))

    def power_saver(self, active, minutes, secure, file=""):
        return self._try(lambda: self._power().set_screensaver(bool(active), int(minutes), bool(secure), file or ""),
                         tr("gui.api.28"))

    def power_preview(self, file):
        return self._try(lambda: self._power().preview(file))

    def power_restore(self):
        def go():
            if not self._power().restore():
                raise ValueError(tr("gui.api.29"))
        return self._try(go, tr("gui.api.30"))

    def sound_status(self):
        from ..modules.devfix import SoundFix
        try:
            return SoundFix(self._be).status()
        except Exception as e:  # noqa: BLE001
            return {"devices": [], "error": str(e)}

    def sound_set(self, dev_id, mute=None, volume=None):
        return self._try(lambda: self._be.audio_set(dev_id, mute=mute, volume=volume))

    def camera_usage(self):
        from ..modules.devfix import CameraFix
        return CameraFix(self._be).usage()

    def camera_access(self, cap, who, allow):
        from ..modules.devfix import CameraFix
        return self._try(lambda: {"backup": CameraFix(self._be).set_access(cap, who, bool(allow), self._backup_dir)},
                         tr("gui.api.31") if allow else tr("gui.api.32"))

    def printer_status(self):
        from ..modules.devfix import PrinterFix
        try:
            return PrinterFix(self._be).status()
        except Exception as e:  # noqa: BLE001
            return {"printers": [], "error": str(e)}

    def printer_default(self, name):
        return self._try(lambda: self._be.printer_default(name), tr("gui.api.33", name))

    def printer_test(self, name):
        return self._try(lambda: self._be.printer_test(name), tr("gui.api.34"))

    def display_info(self):
        try:
            ds = self._be.displays()
        except Exception as e:  # noqa: BLE001
            return {"displays": [], "error": str(e)}
        return {"displays": ds}

    def display_switch(self, mode):
        names = {"internal": tr("gui.api.35"), "clone": tr("gui.api.36"), "extend": tr("gui.api.37"), "external": tr("gui.api.38")}
        return self._try(lambda: self._be.display_switch(mode), tr("gui.api.39", names.get(mode, mode)))

    def display_res(self, device, width, height):
        return self._try(lambda: self._be.display_set_res(device, int(width), int(height)))

    def display_cast(self):
        return self._try(lambda: self._be.cast_panel())

    def open_settings(self, name):
        return self._try(lambda: self._be.open_settings(name))

    def open_url(self, url):
        """在系统默认浏览器里打开网页（关于页的开发者网站链接）。只允许 http/https。"""
        u = str(url or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            return {"ok": False, "msg": tr("gui.api.badurl")}
        try:
            if sys.platform == "win32":
                os.startfile(u)
            else:
                import webbrowser
                webbrowser.open(u)
            return {"ok": True}
        except OSError as e:
            return {"ok": False, "msg": tr("gui.api.openfail", e)}

    # ---------- 软件卸载 ----------
    def soft_list(self):
        from ..modules.uninstaller import Uninstaller
        self._busy(True, tr("gui.api.40"), stoppable=True)
        try:
            items = Uninstaller(self._be).list()
            self._soft = {x["key"]: x for x in items}
            return {"items": items}
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    # 进程体检
    def proc_check(self):
        from ..modules.proccheck import ProcCheck
        self._busy(True, tr("modules.proccheck.p1"), stoppable=True)
        try:
            c = ProcCheck(self._be)
            c.scan()
            self._proc = c
            return {"ok": True, **c.view()}
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def proc_last(self):
        """上一次的结果（电脑体检刚查过的话，点进来直接看）。"""
        c = getattr(self, "_proc", None)
        return {"ok": True, **c.view()} if c and c.signed else {"ok": False}

    def proc_sign(self):
        """核对签名，在后台跑，不挡界面。"""
        c = getattr(self, "_proc", None)
        if not c:
            return {"ok": False}
        c.sign()
        return {"ok": True, **c.view()}

    def proc_end(self, rid):
        c = getattr(self, "_proc", None)
        try:
            r = c.end(rid) if c else {"done": 0, "errors": [tr("modules.proccheck.lost")]}
        except (ValueError, OSError, RuntimeError) as e:
            return {"ok": False, "msg": str(e)}
        self._save()
        if r["errors"]:
            return {"ok": False, "msg": r["errors"][0]}
        return {"ok": True, "msg": tr("modules.proccheck.ended", r["done"])}

    def proc_boot_off(self, rid):
        c = getattr(self, "_proc", None)
        try:
            r = c.boot_off(rid, self._backup_dir) if c else {"errors": [tr("modules.proccheck.lost")]}
        except (ValueError, OSError, RuntimeError) as e:
            return {"ok": False, "msg": str(e)}
        self._save()
        if r.get("errors"):
            return {"ok": False, "msg": str(r["errors"][0])}
        return {"ok": True, "msg": tr("modules.proccheck.booted")}

    def proc_defender(self, rid):
        c = getattr(self, "_proc", None)
        self._busy(True, tr("modules.proccheck.p3"))
        try:
            x = c._row(rid) if c else None
            r = self._be.defender_scan(x["path"]) if x and x["path"] else "failed"
        except Exception:  # noqa: BLE001
            r = "failed"
        finally:
            self._busy(False)
        return {"ok": r == "clean", "state": r, "msg": tr(f"modules.proccheck.scan_{r}")}

    # AI 工具瘦身
    def ai_scan(self):
        from ..modules.aitools import AiTools
        self._busy(True, tr("modules.aitools.p1"), stoppable=True)
        try:
            return AiTools(self._be).scan()
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def ai_projects(self):
        from ..modules.aiprojects import AiProjects
        self._busy(True, tr("modules.aitools.p4"), stoppable=True)
        try:
            a = AiProjects(self._be)
            v = a.scan()
            self._aiproj = a
            return v
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def ai_clean(self, ids):
        from ..modules.aitools import AiTools
        return self._ai_clean(AiTools(self._be), ids)

    def ai_project_clean(self, ids):
        a = getattr(self, "_aiproj", None)
        return self._ai_clean(a, ids) if a else {"ok": False, "msg": tr("modules.aitools.none")}

    def _ai_clean(self, tool, ids):
        self._busy(True, tr("modules.aitools.p3"))
        try:
            r = tool.clean(list(ids))
            self._save()
        finally:
            self._busy(False)
        msg = [tr("modules.aitools.done", r["done"], r["freed_text"])] if r["done"] else []
        if r["busy"]:
            msg.append(tr("modules.aitools.busy", ", ".join(r["busy"])))
        if r["errors"]:
            msg.append(tr("modules.aitools.part", len(r["errors"]), "; ".join(r["errors"][:2])))
        return {**r, "ok": r["done"] > 0, "msg": " ".join(msg) or tr("modules.aitools.none")}

    # 没登记卸载信息的软件
    def unlisted_list(self):
        from ..modules.unlisted import UnlistedApps, view
        self._busy(True, tr("modules.unlisted.p1"), stoppable=True)
        try:
            xs = UnlistedApps(self._be).list()
            self._unlisted = {x["id"]: x for x in xs}
            return {"items": [view(self._be, x) for x in xs]}
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def unlisted_uninstall(self, key):
        from ..modules.unlisted import UnlistedApps
        x = getattr(self, "_unlisted", {}).get(key)
        if not x or not x["uninstaller"]:
            return {"ok": False, "msg": tr("modules.unlisted.gone")}
        try:
            UnlistedApps(self._be).uninstall(x)
        except OSError as e:                   # 包括在系统询问里点了“否”
            return {"ok": False, "msg": str(e)}
        return {"ok": True}

    def unlisted_remove(self, key):
        from ..modules.unlisted import UnlistedApps
        x = getattr(self, "_unlisted", {}).get(key)
        if not x:
            return {"ok": False, "msg": tr("modules.unlisted.gone")}
        self._busy(True, tr("modules.unlisted.removing", x["name"]))
        try:
            r = UnlistedApps(self._be).remove(x, self._backup_dir)
            self._save()
        except ValueError as e:
            return {"ok": False, "msg": str(e)}
        finally:
            self._busy(False)
        if r["done"]:
            return {"ok": True, "msg": tr("modules.unlisted.removed", x["name"]), "errors": r["errors"]}
        return {"ok": False, "msg": tr("modules.unlisted.partly", x["name"], "; ".join(r["errors"][:2]))}

    def soft_uninstall(self, key):
        """运行软件自带的卸载程序，等它卸完（卸载记录消失）再找残留。
        卸载窗口关了但软件还在（多半点了取消），返回 unsure，让用户自己说卸没卸完。"""
        from ..modules.uninstaller import Uninstaller
        u = Uninstaller(self._be)
        info = getattr(self, "_soft", {}).get(key) or u.info(key)
        if not info or not u.installed(key):
            return {"status": "gone", "msg": tr("gui.api.41")}
        if info.get("no_remove"):
            return {"status": "error", "msg": tr("gui.api.42")}
        name = info["name"]
        self._busy(True, tr("gui.api.43", name), stoppable=True)
        try:
            try:
                h = self._be.launch(u.command(key))
            except PermissionError as e:
                return {"status": "denied", "msg": str(e)}
            except OSError as e:
                return {"status": "error", "msg": str(e)}
            _P.set_text(tr("gui.api.44", name))
            _P.note(tr("gui.api.45"))
            t0, t_exit, t_gone = time.time(), None, None
            while True:
                _P.check()
                gone, run = not u.installed(key), self._be.proc_running(h)
                now = time.time()
                if gone:
                    t_gone = t_gone or now
                    if not run or now - t_gone > 60:  # 记录没了；卸载程序还在删文件就再等它一会儿
                        break
                elif not run:
                    t_exit = t_exit or now
                    if now - t_exit > UNINSTALL_GRACE:  # 卸载窗口关了一会儿，软件还在：多半是点了取消
                        return {"status": "unsure", "name": name}
                _P.frac(0.9 * _P.soft(int(now - t0), 40))
                time.sleep(0.5)
        except _P.Stopped:
            return {"status": "unsure", "name": name}
        finally:
            self._busy(False)
        return self._after_uninstall(info)

    def soft_check(self, key):
        """用户说“已经卸完了”：再看一次。"""
        from ..modules.uninstaller import Uninstaller
        if Uninstaller(self._be).installed(key):
            return {"status": "still"}
        info = getattr(self, "_soft", {}).get(key)
        return self._after_uninstall(info) if info else {"status": "done", "leftovers": []}

    def soft_force(self, key):
        """卸载程序已经丢失：备份后删掉卸载记录，再找残留。"""
        from ..modules.uninstaller import Uninstaller
        u = Uninstaller(self._be)
        info = getattr(self, "_soft", {}).get(key) or u.info(key)
        if not info:
            return {"status": "gone", "msg": tr("gui.api.41")}
        if not info.get("broken"):
            return {"status": "error", "msg": tr("gui.api.46")}
        backup = u.remove_entry(key, self._backup_dir)
        self._save()
        r = self._after_uninstall(info)
        r["backup"] = backup
        return r

    def _after_uninstall(self, info):
        from ..modules.uninstaller import Uninstaller
        self._busy(True, tr("gui.api.47", info['name']), stoppable=True)
        try:
            fs = Uninstaller(self._be).leftovers(info)
        except _P.Stopped:
            fs = []
        finally:
            self._busy(False)
        self._findings["leftovers"] = fs
        return {"status": "done", "name": info["name"], "leftovers": [self._f(i, f) for i, f in enumerate(fs)]}

    # ---------- 打开所在文件夹 / 看大图（只看不改） ----------
    def reveal(self, path, inside=False):
        """在资源管理器里显示这个文件（打开所在文件夹并选中它）；inside=True 时直接打开这个文件夹。"""
        hp = self._be.host_path(path)
        if not os.path.exists(hp):
            return {"ok": False, "msg": tr("gui.api.48")}
        inside = bool(inside) and os.path.isdir(hp)
        folder = path if inside else path.rstrip("\\").rsplit("\\", 1)[0]
        if self._be.explorer_blocked(folder + "\\" if folder.endswith(":") else folder):
            return {"ok": False, "msg": tr("gui.api.locked_defender") if "\\windows defender" in path.lower() else tr("gui.api.locked")}
        self._be.reveal(path, inside)
        return {"ok": True}

    def open_image(self, path):
        """双击图片：用系统看图软件打开大图。只允许图片，免得误打开程序。"""
        from ..modules.dupimage import IMAGE_EXTS
        if os.path.splitext(path)[1].lower() not in IMAGE_EXTS:
            return {"ok": False, "msg": tr("gui.api.49")}
        if not os.path.exists(self._be.host_path(path)):
            return {"ok": False, "msg": tr("gui.api.50")}
        self._be.open_file(path)
        return {"ok": True}

    def _reveal_of(self, f: Finding):
        """这一项对应的文件/文件夹（界面上显示“打开所在文件夹”）；没有就返回 None。"""
        if f.module == "junk":
            ps = f.extra.get("places") or []
            return {"path": ps[0], "inside": True} if ps else None
        if f.module == "leftovers" and f.extra.get("kind") == "dir":
            return {"path": f.target, "inside": False}
        if f.module == "startup" and f.target and ("\\" in f.target):
            try:
                if os.path.exists(self._be.host_path(f.target)):
                    return {"path": f.target, "inside": False}
            except Exception:  # noqa: BLE001
                pass
        return None

    def _f(self, i, f: Finding):
        d = f.to_dict()
        d["reveal"] = self._reveal_of(f)
        d["id"] = i
        d["size_text"] = human_size(f.size) if f.size else ""
        return d

    # ---------- 一键体检 ----------
    def checkup(self):
        from ..modules.checkup import run_checkup
        self._busy(True, tr("gui.api.51"), stoppable=True)
        try:
            r = run_checkup(self._be, progress=self._prog, data_dir=self._data)
            self._findings.update(r.findings)
            if r.proc:
                self._proc = r.proc
            return {"score": r.score, "grade": r.grade, "seconds": round(r.seconds, 1),
                    "connectivity": r.connectivity,
                    "items": [{"key": i.key, "level": i.level, "text": i.text, "deduct": i.deduct} for i in r.items]}
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def fix_all(self, restore_point=False):
        """体检后“一键修复”：只处理默认勾选的低风险项。启动项只处理劫持和可疑项（禁用，可恢复）。
        restore_point=True 时先创建系统还原点；建不成只提示，不影响修复（拂尘自己也有备份）。"""
        out = {}
        if restore_point:
            from ..modules.fixtools import FixTools
            out["restore_point"] = FixTools(self._be, self._data).restore_point(tr("gui.api.52"))
        for key in ("network", "registry", "junk", "startup", "contextmenu", "browser", "sysrepair"):
            fs = self._findings.get(key)
            if fs is None:
                fs = self._mod(key).scan()
            if key == "startup":
                for f in fs:
                    w = f.extra.get("warnings") or []
                    # 劫持项还原；可疑项、文件已不存在的项禁用（可在启动管理里重新启用）
                    f.selected = f.extra.get("kind") in ("winlogon", "ifeo") or (
                        bool(f.extra.get("enabled")) and bool(w))
            out[key] = self.fix(key, [i for i, f in enumerate(fs) if f.selected], _fs=fs)
        return out

    # ---------- 四个扫描类模块 ----------
    def _mod(self, key):
        from ..modules.junk import JunkCleaner
        from ..modules.network import NetworkRepair
        from ..modules.registry import RegistryCleaner
        from ..modules.startup import StartupManager
        from ..modules.contextmenu import ContextMenuCleaner
        from ..modules.browser import BrowserGuard
        from ..modules.services import ServiceAdvisor
        from ..modules.privacy import PrivacyCleaner
        from ..modules.leftovers import LeftoverFinder
        from ..modules.sysrepair import SystemRepair
        from ..modules.devfix import SoundFix, CameraFix, PrinterFix
        return {"sound": SoundFix, "camera": CameraFix, "printer": PrinterFix,"services": ServiceAdvisor, "privacy": PrivacyCleaner, "leftovers": LeftoverFinder,
                "sysrepair": SystemRepair, "registry": RegistryCleaner, "network": NetworkRepair, "contextmenu": ContextMenuCleaner,
                "browser": BrowserGuard,
                "startup": StartupManager, "junk": JunkCleaner}[key](self._be)

    def scan(self, key):
        self._busy(True, tr("gui.api.53"), stoppable=True)
        try:
            fs = self._mod(key).scan()
            self._findings[key] = fs
            res = {"items": [self._f(i, f) for i, f in enumerate(fs)]}
            if key == "network":
                res["connectivity"] = self._be.check_connectivity()
            return res
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def fix(self, key, ids, _fs=None, restore_point=False):
        fs = _fs if _fs is not None else self._findings.get(key, [])
        rp = None
        if restore_point:  # 用户勾了“先创建还原点”：建不成只提示，照样修（拂尘自己也备份）
            from ..modules.fixtools import FixTools
            rp = FixTools(self._be, self._data).restore_point(tr("gui.api.54"))
        ids = set(ids)
        for i, f in enumerate(fs):
            f.selected = i in ids
        mod = self._mod(key)
        self._busy(True, tr("gui.api.55"))
        try:
            if key == "junk":
                r = mod.fix(fs)
                r["freed_text"] = human_size(r["freed"])
            else:
                r = mod.fix(fs, self._backup_dir)
            if rp is not None:
                r["restore_point"] = rp
            self._save()
            return r
        finally:
            self._busy(False)
            self._findings.pop(key, None)

    def boot_report(self):
        """开机速度分析。启动项列表同时缓存给“启动管理”，界面上可以直接禁用（同一套可恢复的逻辑）。"""
        from ..modules.bootspeed import BootAnalyzer
        from ..modules.startup import StartupManager
        self._busy(True, tr("gui.api.56"), stoppable=True)
        try:
            fs = StartupManager(self._be).scan()
            self._findings["startup"] = fs
            r = BootAnalyzer(self._be).report(fs)
            for x in r.get("items", []):
                rv = self._reveal_of(fs[x["id"]])
                x["reveal"] = rv and rv["path"]
            return r
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    # ---------- 去广告和打扰开关 ----------
    def _tweaks(self):
        from ..modules.tweaks import Tweaks
        return Tweaks(self._be, self._data)

    def tweaks_list(self):
        from ..modules.tweaks import AD_GROUPS, GROUPS
        t = self._tweaks()
        return {"groups": GROUPS, "ad_groups": AD_GROUPS, "items": [x for x in t.list() if x["group"] in GROUPS],
                "recall": t.has_recall()}

    # ---------- C 盘瘦身 ----------
    def slim_report(self):
        from ..modules.slimdown import SlimDown
        self._busy(True, tr("gui.api.57"), stoppable=True)
        try:
            r = SlimDown(self._be, self._data).report()
            r["switches"] = [x for x in self._tweaks().list() if x["group"] == tr("gui.api.58")]
            return r
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def slim_act(self, action):
        from ..modules.slimdown import SlimDown
        self._busy(True, tr("gui.api.59"))
        try:
            r = SlimDown(self._be, self._data).act(action)
            self._save()
            return r
        finally:
            self._busy(False)

    def tweak_set(self, tid, on):
        r = self._tweaks().set(tid, bool(on), self._backup_dir)
        self._save()
        return r

    def tweak_set_many(self, ids, on):
        r = self._tweaks().set_many(list(ids), bool(on), self._backup_dir)
        self._save()
        return r

    # ---------- 常见问题一键修 ----------
    def _fixtools(self):
        from ..modules.fixtools import FixTools
        return FixTools(self._be, self._data)

    def fixtools_list(self):
        return self._fixtools().list()

    def fixtool_run(self, aid):
        self._busy(True, tr("gui.api.8"))
        try:
            r = self._fixtools().run(aid)
            self._save()
            return r
        finally:
            self._busy(False)

    def fixtool_undo(self, aid):
        r = self._fixtools().undo(aid)
        self._save()
        return r

    def set_startup(self, i, enabled):
        f = self._findings["startup"][i]
        from ..modules.startup import StartupManager
        StartupManager(self._be).set_enabled(f, bool(enabled))
        return {"ok": True, "enabled": f.extra["enabled"]}

    def set_contextmenu(self, i, enabled):
        f = self._findings["contextmenu"][i]
        from ..modules.contextmenu import ContextMenuCleaner
        ContextMenuCleaner(self._be).set_enabled(f, bool(enabled))
        self._save()
        return {"ok": True, "enabled": f.extra["enabled"]}

    # ---------- 磁盘分析 / 大文件 / 空文件夹 ----------
    def disk_scan(self, path, min_mb=100):
        from ..modules.diskspace import DiskScanner
        self._busy(True, tr("gui.api.60"), stoppable=True)
        try:
            ds = DiskScanner(self._be)
            r = ds.scan(path, float(min_mb or 100), progress=None,
                        should_stop=lambda: self._stop)
            self._disk = ds
            r["size_text"] = human_size(r["size"])
            r["children"] = ds.children(r["root"])
            r["big"] = ds.big_files()
            r["empty"] = sorted(ds.empty)
            r["usage"] = self._disk_usage_report()
            return r
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def _disk_usage_report(self):
        """占用排行。扫的是整个盘时，顺便和这个盘实际已用的空间对一下，扫不到的部分单独列出来。"""
        from ..modules.usage import UsageReport
        ds, used = self._disk, 0
        if len(ds.root) == 2:
            try:
                du = self._be.disk_usage(ds.root)
                used = du["total"] - du["free"]
            except Exception:  # noqa: BLE001
                used = 0
        return UsageReport(ds, used, self._admin()).build()

    def disk_children(self, path):
        return self._disk.children(path)

    def disk_recycle(self, paths):
        r = self._disk.recycle(list(paths))
        self._save()
        size, files = self._disk.total()
        r.update(size=size, files=files, size_text=human_size(size), usage=self._disk_usage_report())
        return r

    def disk_remove_empty(self, paths):
        r = self._disk.remove_empty(list(paths), self._backup_dir)
        self._save()
        return r

    def net_check(self):
        return self._be.check_connectivity()

    # ---------- 重复文件 ----------
    def dup_scan(self, dirs, min_kb=1):
        from ..modules import dupfile
        self._busy(True, tr("gui.api.61"), stoppable=True)
        try:
            hp = [self._be.host_path(d) for d in dirs]
            groups = dupfile.find_duplicates(hp, max(1, int(min_kb * 1024)),
                                             progress=None,
                                             should_stop=lambda: self._stop)
            self._dup = groups
            to_win = getattr(self._be, "win_path", lambda p: p)
            return {"groups": [{"id": gi, "size": g.size, "size_text": human_size(g.size), "crc": f"{g.crc:08X}",
                                "wasted_text": human_size(g.wasted),
                                "files": [{"path": to_win(f["path"]), "keep": f["path"] == g.keep,
                                           "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(f["mtime"]))}
                                          for f in g.files]} for gi, g in enumerate(groups)],
                    "total_text": human_size(sum(g.wasted for g in groups))}
        except _P.Stopped:
            return {"stopped": True}
        finally:
            self._busy(False)

    def dup_remove(self, keep_map):
        """keep_map: {组id: 保留的文件路径(Windows 路径)}；其余移入隔离区。"""
        from ..modules import dupfile
        to_host = self._be.host_path
        groups = []
        for gi, keep in keep_map.items():
            g = self._dup[int(gi)]
            g.keep = to_host(keep)
            groups.append(g)
        r = dupfile.remove_duplicates(groups, dupfile.Quarantine(self._quarantine_dir))
        r["freed_text"] = human_size(r["freed"])
        return r

    def quarantine_restore(self):
        from ..modules import dupfile
        return {"restored": dupfile.Quarantine(self._quarantine_dir).restore_all()}

    # ---------- 相似图片 ----------
    def _img_json(self, gi, g):
        to_win = getattr(self._be, "win_path", lambda p: p)
        th = self._thumbs
        for i in g.images:
            if i.path not in th:
                th[i.path] = _thumb(i.path)
        return {"id": gi, "kind": g.kind, "wasted_text": human_size(g.wasted),
                "images": [{"path": to_win(i.path), "keep": i.path == g.keep,
                            "remove": i.path in g.same,  # 默认只删“完全相同”的副本
                            "dim": f"{i.width}×{i.height}", "size_text": human_size(i.size),
                            "thumb": th[i.path]} for i in g.images]}

    def img_scan(self, dirs, threshold=10):
        """扫描途中界面用 img_live() 取已经找到的组；按停止时返回已经找到的（stopped=True）。"""
        from ..modules import dupimage
        self._busy(True, tr("gui.api.62"), stoppable=True)
        self._thumbs = {}
        live = self._img_live = dupimage.Live()
        stopped = False
        try:
            hp = [self._be.host_path(d) for d in dirs]
            try:
                groups = dupimage.find_similar(hp, p_thresh=int(threshold), live=live,
                                               should_stop=lambda: self._stop)
            except _P.Stopped:
                stopped, groups = True, live.result()
            self._img = groups
            _P.done()  # 下面只是做缩略图，不再响应停止
            _P.set_text(tr("gui.api.63"))
            out = []
            for gi, g in enumerate(groups):
                if gi % 10 == 0:
                    _P.note(tr("gui.api.64", gi + 1, len(groups)))
                    _P.frac(gi / max(1, len(groups)))
                out.append(self._img_json(gi, g))
            return {"groups": out, "stopped": stopped,
                    "same_groups": sum(1 for g in groups if g.kind == "same"),
                    "total_text": human_size(sum(g.wasted for g in groups))}
        finally:
            self._img_live = None
            self._busy(False)

    def img_live(self):
        """扫描途中：上次以来新找到或有变化的组（最多 30 组一次，免得一次传太多图）。"""
        live = getattr(self, "_img_live", None)
        if live is None:
            return {"groups": [], "count": 0}
        ch = live.take()
        if len(ch) > 30:  # 没取完的放回去，下次再取
            for gi, g in ch[30:]:
                live.put(gi, g)
            ch = ch[:30]
        return {"groups": [self._img_json(gi, g) for gi, g in ch], "count": len(live.groups),
                "same": sum(1 for g in list(live.groups) if g.kind == "same")}

    def img_remove(self, remove_map):
        """remove_map: {组id: [要删的图片路径(Windows 路径)]}；移入隔离区。每组至少留一张。"""
        from ..modules import dupfile
        from .. import progress as _P
        q = dupfile.Quarantine(self._quarantine_dir)
        moved = freed = 0
        errors = []
        for gi, paths in _P.track(list(remove_map.items()), tr("gui.api.65"), lambda x: x[0]):
            g = self._img[int(gi)]
            members = {os.path.abspath(i.path): i for i in g.images}
            want = [os.path.abspath(self._be.host_path(p)) for p in (paths or [])]
            want = [w for w in want if w in members]  # 只认这一组里的图
            if len(set(want)) >= len(members):
                errors.append(tr("gui.api.66", int(gi) + 1))
                continue
            keep = next(p for p in members if p not in want)
            for w in dict.fromkeys(want):
                i = members[w]
                _P.note(i.path)
                try:
                    q.put(i.path, tr("gui.api.67", keep))
                    moved += 1
                    freed += i.size
                except OSError as e:
                    errors.append(tr("gui.api.68", i.path, e))
        return {"removed": moved, "freed_text": human_size(freed), "errors": errors}

    # ---------- 文件粉碎 ----------
    def shred(self, paths, passes=1):
        from ..modules.shred import shred
        r = shred(self._be, paths, int(passes))
        r["bytes_text"] = human_size(r["bytes"])
        return r

    # ---------- 备份还原 ----------
    def backups(self):
        out = []
        for p in sorted(glob.glob(os.path.join(self._backup_dir, "*.json")), reverse=True):
            out.append({"file": p, "name": os.path.basename(p)[:-5],
                        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(p)))})
        qn = 0
        mf = os.path.join(self._quarantine_dir, "manifest.json")
        if os.path.exists(mf):
            import json
            qn = len(json.load(open(mf, encoding="utf-8")))
        return {"backups": out, "quarantine": qn}

    def restore(self, file):
        if not os.path.abspath(file).startswith(os.path.abspath(self._backup_dir)):
            return {"error": tr("gui.api.69")}
        n = restore_backup(self._be, file)
        self._save()
        return {"restored": n}

    # ---------- 选择文件夹/文件（pywebview 下由 app.py 覆盖） ----------
    def pick_folder(self):
        return None

    def pick_files(self):
        return []


def _thumb(path, size=160):
    try:
        from PIL import Image, ImageOps
        im = Image.open(path)
        im.draft("RGB", (size * 2, size * 2))
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((size, size))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=75)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:  # noqa: BLE001
        return ""
