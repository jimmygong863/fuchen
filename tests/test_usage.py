"""占用排行：不重叠、加起来对得上、认得的说人话、不认得的不瞎猜、异常能指出来。"""
import json
import os
import re

import pytest

from winclean.backend.sim import SimBackend
from winclean.common import make_sparse
from winclean.modules import usage
from winclean.modules.diskspace import DiskScanner, real_size
from winclean.modules.usage import CATALOG, CLEAN, KEEP, LOOK, UsageReport, lookup, normal

MB, GB = 2**20, 2**30
U = "C:\\Users\\张三"


def put(be, path, size, n=1):
    """写 n 个稀疏文件，合计 size。"""
    for i in range(n):
        p = be.host_path(path if n == 1 else f"{path}\\f{i}.dat")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            make_sparse(f, size // n)                    # 不能直接 truncate：Windows 上会真的占满硬盘


@pytest.fixture
def be(tmp_path):
    b = SimBackend(str(tmp_path / "sim"))
    put(b, "C:\\Windows\\System32\\a.dll", 3 * GB)
    put(b, "C:\\Windows\\WinSxS\\b.dll", 2 * GB)
    put(b, "C:\\pagefile.sys", 4 * GB)
    put(b, U + "\\Downloads\\ubuntu.iso", 5 * GB)
    put(b, U + "\\Downloads\\小.zip", 10 * MB)
    put(b, U + "\\AppData\\Local\\npm-cache\\x", 1 * GB)
    put(b, U + "\\AppData\\Local\\没听过的软件\\data.bin", 700 * MB)
    put(b, U + "\\AppData\\Roaming\\Cursor\\User\\state.db", 1 * GB)
    put(b, U + "\\.cursor\\ext\\e.bin", 500 * MB)
    put(b, U + "\\Documents\\WeChat Files\\v.dat", 2 * GB)
    put(b, U + "\\Documents\\自己写的.docx", 300 * MB)
    put(b, "C:\\Program Files\\某软件\\s.exe", 600 * MB)
    put(b, "C:\\零碎\\x", 5 * MB)
    return b


def report(be, root="C:\\", used=0):
    ds = DiskScanner(be)
    ds.scan(root)
    r = UsageReport(ds, used).build()
    return r, {x["name"]: x for x in r["items"]}, ds


def test_items_never_overlap_and_add_up(be):
    r, by, ds = report(be)
    assert sum(x["size"] for x in r["items"]) == r["size"] == ds.total()[0]
    sizes = [x["size"] for x in r["items"] if x["kind"] == "item"]
    assert sizes == sorted(sizes, reverse=True) and len(sizes) >= 9
    assert [x["rank"] for x in r["items"] if x["kind"] == "item"] == list(range(1, len(sizes) + 1))
    assert by["Windows 系统"]["size"] == 3 * GB                 # 里面的 WinSxS 单独列，不重复算
    assert by["系统组件存储（WinSxS）"]["size"] == 2 * GB
    assert by["微信"]["size"] == 2 * GB and by["文档"]["size"] == 300 * MB
    assert by["虚拟内存文件"]["size"] == 4 * GB


def test_levels_names_and_links(be):
    _r, by, _ds = report(be)
    assert by["Windows 系统"]["level"] == KEEP and not by["Windows 系统"]["go"]
    assert by["npm 下载缓存"]["level"] == CLEAN
    assert by["下载文件夹"]["level"] == LOOK and by["下载文件夹"]["parts"][0]["name"] == "ubuntu.iso"
    assert by["微信"]["go"] == "imclean" and by["系统组件存储（WinSxS）"]["go"] == "slim"
    x = by["没听过的软件"]                                       # 不认得：照实写文件夹名，不猜
    assert not x["known"] and x["level"] == LOOK and "不认得" in x["advice"]
    assert by["某软件"]["known"] and by["某软件"]["go"] == "uninst"
    assert by["Cursor"]["size"] == 1 * GB + 500 * MB and len(by["Cursor"]["paths"]) == 2   # 散在两处的合并


def test_hidden_space_and_subfolder_scan(be):
    r, by, ds = report(be, used=40 * GB)
    assert by["系统保留、读不到的部分"]["size"] == 40 * GB - r["size"]
    assert sum(x["size"] for x in r["items"]) == 40 * GB and not r["blocked"]
    r, by, _ = report(be, U + "\\Downloads")                     # 单独扫一个认得的文件夹也要能看
    assert sum(x["size"] for x in r["items"]) == r["size"] > 5 * GB


def test_odd_places(be, monkeypatch):
    r, _by, _ = report(be)
    assert [o["name"] for o in r["odd"]] == ["npm 下载缓存"]
    monkeypatch.setattr(usage, "MANY_FILES", 300)
    monkeypatch.setattr(usage, "SMALL_AVG", 10 * MB)
    d = U + "\\.qoder-cn\\plugins\\data\\agent-config"
    put(be, d, 2 * GB, 400)
    put(be, "C:\\Windows\\很多", 2 * GB, 400)                    # 系统文件多是正常的
    put(be, U + "\\Documents\\backups\\b.bin", 3 * GB)           # 用户自己的备份不算异常
    r, _by, _ = report(be)
    assert r["odd"][0]["path"] == d and r["odd"][0]["name"] == "Qoder" and "400" in r["odd"][0]["why"]
    assert len(r["odd"]) == 2


def test_empty_disk(tmp_path):
    b = SimBackend(str(tmp_path / "sim"))
    os.makedirs(b.host_path("D:\\空"), exist_ok=True)
    r, _by, _ = report(b, "D:\\")
    assert r["items"] == [] and r["odd"] == []


def test_normal_and_catalog():
    assert normal("C:\\") == "\\" and normal("C:\\Users") == "\\users"
    assert normal("C:\\Users\\张三") == "~" and normal("C:\\Users\\张三\\Downloads") == "~\\downloads"
    assert normal("C:\\Users\\Public\\x") == "\\users\\public\\x"
    assert lookup("~\\.qoder-cn")[1] == "Qoder" and lookup("~\\.qoder-cn\\x") is None
    paths = [e[0] for e in CATALOG]
    assert len(paths) == len(set(paths)) and len(paths) >= 80 and all(p == p.lower() for p in paths)
    web = os.path.join(os.path.dirname(usage.__file__), "..", "gui", "web", "app.js")
    views = set(re.findall(r"VIEWS\.(\w+) = ", open(web, encoding="utf-8").read()))
    from winclean.gui import api
    for lang in ("zh", "en"):                                    # 每个名字、每条建议两种语言都有
        t = json.load(open(os.path.join(os.path.dirname(usage.__file__), "..", "i18n", lang + ".json"), encoding="utf-8"))
        for _p, name, level, tip, go in CATALOG:
            assert level in (CLEAN, LOOK, KEEP) and "modules.usage.tip." + tip in t
            assert not name.startswith("@") or "modules.usage.app." + name[1:] in t
    gos = {e[4] for e in CATALOG if e[4] and not e[4].startswith("settings:")}
    assert api and gos <= views | {"junk", "uninst"}, gos - views


def test_hard_link_counted_once(tmp_path):
    b = SimBackend(str(tmp_path / "sim"))
    os.makedirs(b.host_path("C:\\甲\\里"))
    with open(b.host_path("C:\\甲\\里\\a"), "wb") as f:
        f.write(os.urandom(2 * MB))
    put(b, "C:\\甲\\小", 1000)
    os.makedirs(b.host_path("C:\\乙"))
    os.link(b.host_path("C:\\甲\\里\\a"), b.host_path("C:\\乙\\b"))
    link, size = real_size(b.host_path("C:\\乙\\b"), 2 * MB)
    assert link
    b.name = "windows"                                           # 走真机那条路：先按名义大小记，再统一改
    ds = DiskScanner(b)
    r = ds.scan("C:\\", min_big_mb=1)
    small = ds.sizes["c:\\甲"][0] + ds.sizes["c:\\乙"][0] - size
    assert 0 <= small <= 4096 and r["files"] == 3 and len(ds.big) == 1
    assert sorted([ds.sizes["c:\\甲\\里"][0], ds.sizes["c:\\乙"][0]]) == [0, size]
    assert r["size"] == ds.sizes["c:"][0] == sum(ds.sizes[k][0] for k in ds.kids["c:"])


def test_api_gives_usage_and_updates_after_delete(be, tmp_path):
    from winclean.gui.api import Api
    api = Api(be, data_dir=str(tmp_path / "data"))
    r = api.disk_scan("C:\\", 100)
    before = {x["name"]: x["size"] for x in r["usage"]["items"]}
    assert before["下载文件夹"] > 5 * GB
    x = api.disk_recycle([U + "\\Downloads\\ubuntu.iso"])
    after = {i["name"]: i["size"] for i in x["usage"]["items"]}
    assert after.get("下载文件夹", 0) < 100 * MB
    json.dumps(r["usage"])


def test_unreadable_folders_do_not_break_the_ranking(be, tmp_path, monkeypatch):
    """没有管理员权限时，System Volume Information 之类的文件夹读不了：跳过，不能报错。"""
    from winclean.gui.api import Api
    put(be, "C:\\System Volume Information\\x", 1 * GB)
    locked = [be.host_path(p) for p in ("C:\\System Volume Information", "C:\\Windows\\WinSxS", U + "\\Downloads",
                                        U + "\\AppData\\Roaming\\Cursor\\User")]
    real = os.scandir

    def scandir(p):
        if str(p) in locked:
            raise PermissionError(13, "拒绝访问", str(p))
        return real(p)
    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(Api, "_admin", lambda self: False)
    r = Api(be, data_dir=str(tmp_path / "data")).disk_scan("C:\\", 100)
    assert r["errors"] == 4 and r["usage"]["blocked"] and "4 处" in r["usage"]["items"][-1]["advice"]   # 说清楚是没权限
    assert sum(x["size"] for x in r["usage"]["items"] if x["kind"] != "hidden") == r["size"]
    assert "Windows 系统" in [x["name"] for x in r["usage"]["items"]]
    r = Api(be, data_dir=str(tmp_path / "data")).disk_scan(U + "\\Downloads", 100)   # 选的文件夹本身就读不了
    assert r["usage"]["items"] == []


def test_exe_asks_for_admin_at_start():
    """双击就以管理员身份运行。两处要一致：PyInstaller 会用 spec 里的 uac_admin 盖掉 manifest 里写的。"""
    d = os.path.join(os.path.dirname(__file__), "..", "packaging")
    assert "uac_admin=True" in open(os.path.join(d, "fuchen.spec"), encoding="utf-8").read()
    assert 'level="requireAdministrator"' in open(os.path.join(d, "fuchen.manifest"), encoding="utf-8").read()


def test_no_admin_reminder_when_already_admin(be, tmp_path, monkeypatch):
    """已经是管理员了还读不到的，是 Windows 自己锁着的文件夹：不能再劝人“以管理员身份重新打开”。"""
    from winclean.gui.api import Api
    put(be, "C:\\System Volume Information\\x", 1 * GB)
    lock, real = be.host_path("C:\\System Volume Information"), os.scandir

    def scandir(p):
        if str(p) == lock:
            raise PermissionError(13, "拒绝访问", str(p))
        return real(p)
    monkeypatch.setattr(os, "scandir", scandir)
    api = Api(be, data_dir=str(tmp_path / "data"))
    for admin in (True, False):
        monkeypatch.setattr(api, "_admin", lambda: admin)
        u = api.disk_scan("C:\\", 100)["usage"]
        assert bool(u["blocked"]) is (not admin)
        assert ("管理员" in u["items"][-1]["advice"]) is (not admin)


def test_relaunch_admin(be, tmp_path, monkeypatch):
    """已经是管理员就不再开新窗口；要开新的，不能让它沿用这个进程的临时文件夹（不然退出时删不掉，会弹报错）。"""
    import ctypes
    from types import SimpleNamespace
    from winclean.gui import api as mod
    api = mod.Api(be, data_dir=str(tmp_path / "data"))
    be.name = "windows"
    started = []

    def shell_execute(*a):
        started.append({k: v for k, v in os.environ.items() if "PYI" in k})
        return result
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=shell_execute)), raising=False)
    monkeypatch.setattr(mod.threading, "Timer", lambda *a: SimpleNamespace(start=lambda: None))
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "C:\\Temp\\_MEI1")
    monkeypatch.setattr(api, "_admin", lambda: True)
    result = 42
    r = api.relaunch_admin()
    assert not r["ok"] and r["msg"] and not started
    monkeypatch.setattr(api, "_admin", lambda: False)
    assert api.relaunch_admin() == {"ok": True}
    assert started == [{"PYINSTALLER_RESET_ENVIRONMENT": "1"}]
    os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "C:\\Temp\\_MEI1")
    result = 5                                                   # 用户点了“否”：留在原来的窗口，环境改回去
    assert not api.relaunch_admin()["ok"]
    assert os.environ["_PYI_APPLICATION_HOME_DIR"] == "C:\\Temp\\_MEI1" and "PYINSTALLER_RESET_ENVIRONMENT" not in os.environ


def test_open_folder_locked_by_windows(be, tmp_path, monkeypatch):
    """Windows 锁着的文件夹（拂尘是管理员能看，资源管理器进不去）：说明原因，不让系统弹“拒绝访问”。"""
    from winclean.gui.api import Api
    api = Api(be, data_dir=str(tmp_path / "data"))
    dh = "C:\\ProgramData\\Microsoft\\Windows Defender\\Scans\\History\\Service\\DetectionHistory"
    put(be, dh + "\\01\\x", MB)
    put(be, "C:\\System Volume Information\\x", MB)
    asked = []
    monkeypatch.setattr(be, "explorer_blocked", lambda p: asked.append(p) or "Defender" in p or "Volume" in p, raising=False)
    n = len(be.net["log"])
    r = api.reveal(dh, True)
    assert not r["ok"] and "保护历史记录" in r["msg"]
    r = api.reveal("C:\\System Volume Information\\x")           # 选中文件：看的是它所在的文件夹
    assert not r["ok"] and "保护历史记录" not in r["msg"] and asked == [dh, "C:\\System Volume Information"]
    assert len(be.net["log"]) == n                               # 没有去开资源管理器
    assert api.reveal(U + "\\Downloads", True) == {"ok": True}


@pytest.mark.skipif(os.name != "nt", reason="只在真 Windows 上")
def test_explorer_blocked_on_real_windows(tmp_path):
    from winclean.backend.windows import WindowsBackend
    b = WindowsBackend()
    assert not b.explorer_blocked("C:\\Windows") and not b.explorer_blocked("C:\\Users")
    os.scandir(str(tmp_path)).close()                            # 查完要变回原来的身份


def test_defender_item_jumps_to_protection_history(be, tmp_path):
    """Defender 那项有“去处理”按钮，点了打开 Windows 安全中心的保护历史记录，而不是去删它。"""
    from winclean.backend.win_devices import SETTINGS
    from winclean.modules.usage import CATALOG
    from winclean.gui.api import Api
    df = next(e for e in CATALOG if e[1] == "Windows Defender")
    assert df[2] == LOOK and df[4] == "settings:defender_history"   # 先看看；按钮去“设置”而不是删
    assert "defender_history" in SETTINGS and "windowsdefender://" in "".join(SETTINGS["defender_history"])
    put(be, "C:\\ProgramData\\Microsoft\\Windows Defender\\Scans\\History\\x", 9 * GB // 1)
    api = Api(be, data_dir=str(tmp_path / "data"))
    row = next(x for x in api.disk_scan("C:\\", 100)["usage"]["items"] if x["name"] == "Windows Defender")
    assert row["go"] == "settings:defender_history"
    assert api.open_settings("defender_history")["ok"]              # 白名单里有，能打开
    assert not api.open_settings("defender_删库")["ok"]             # 不在白名单的名字不行


def test_drilling_in_keeps_a_way_back_to_ranking():
    """从占用排行点“看里面”钻进文件夹后，要有明显的“返回占用排行”，不用重新扫描。"""
    import re
    js = open(os.path.join(os.path.dirname(usage.__file__), "..", "gui", "web", "app.js"), encoding="utf-8").read()
    assert "dived = true" in js and 'data-back' in js
    m = re.search(r'\[data-back\].*?onclick = \(\) => \{([^}]*)\}', js)
    assert m and 'tab = "usage"' in m.group(1)          # 返回键切回占用排行，没有重新扫描
    for lang in ("zh", "en"):
        t = json.load(open(os.path.join(os.path.dirname(usage.__file__), "..", "i18n", lang + ".json"), encoding="utf-8"))
        assert t["web.use.back"]
