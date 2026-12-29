"""在模拟的“脏 Windows”上回测全部六个功能。"""
import glob
import struct
import threading
import time
import os
import shutil

import pytest

from winclean.backend.sim import SimBackend
from winclean.common import extract_path, restore_backup
from winclean.modules import dupfile, dupimage
from winclean.modules.junk import JunkCleaner
from winclean.modules.network import NetworkRepair, HOSTS
from winclean.modules.registry import RegistryCleaner
from winclean.modules.startup import StartupManager, read_lnk_target, make_lnk
from winclean.simdirty import build


@pytest.fixture(scope="module")
def images_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("img")
    return build(str(root), with_images=True)


@pytest.fixture
def env(tmp_path):
    be, E = build(str(tmp_path / "sim"), with_images=False)
    return be, E, str(tmp_path / "backup")


def counts(findings):
    c = {}
    for f in findings:
        c[f.category] = c.get(f.category, 0) + 1
    return c


# ---------------- 工具函数 ----------------
@pytest.mark.parametrize("cmd,exp", [
    ('"C:\\Program Files\\A B\\x.exe" -k', "C:\\Program Files\\A B\\x.exe"),
    ("C:\\Program Files\\A B\\x.exe /min", "C:\\Program Files\\A B\\x.exe"),
    ("rundll32.exe C:\\x\\y.dll,Entry", "C:\\x\\y.dll"),
    ("regsvr32 /s C:\\x\\z.ocx", "C:\\x\\z.ocx"),
    ("C:\\x\\icon.ico,0", "C:\\x\\icon.ico"),
    ("%ProgramFiles%\\x\\a.exe", "%ProgramFiles%\\x\\a.exe"),
    ("MsiExec.exe /X{1234}", "MsiExec.exe"),
    ("", None),
])
def test_extract_path(cmd, exp):
    assert extract_path(cmd) == exp


def test_lnk_roundtrip(tmp_path):
    p = tmp_path / "a.lnk"
    p.write_bytes(make_lnk("C:\\Program Files\\好软件\\a.exe"))
    assert read_lnk_target(str(p)) == "C:\\Program Files\\好软件\\a.exe"


def test_sim_registry_case_insensitive(tmp_path):
    be = SimBackend(str(tmp_path))
    be.reg_set("HKEY_CURRENT_USER\\Software\\Foo", "Bar", 1, "v")
    assert be.reg_get("hkcu\\SOFTWARE\\foo", "bar") == "v"
    be.reg_delete_key("HKCU\\software\\FOO")
    assert not be.reg_key_exists("HKCU\\Software\\Foo")


# ---------------- 1. 注册表清理 ----------------
def test_registry_scan_counts(env):
    be, E, _ = env
    c = counts(RegistryCleaner(be).scan())
    for cat, n in E["registry"].items():
        assert c.get(cat) == n, (cat, c)


def test_registry_no_false_positive(env):
    be, _, _ = env
    titles = " ".join(f.target + f.title for f in RegistryCleaner(be).scan())
    for good in ("GoodApp", "KB5034441", "11111111-2222", "helper.dll", "good.exe", "HKLM\\SYSTEM",
                 "Edge Update Marker"):
        assert good not in titles, good


def test_registry_fix_backup_restore(env):
    be, _, bk = env
    rc = RegistryCleaner(be)
    before = rc.scan()
    sel = [f for f in before if f.selected]
    r = rc.fix(before, bk)
    assert r["done"] == len(sel) and not r["errors"]
    assert os.path.exists(r["backup"])
    with open(r["backup"], encoding="utf-16") as f:
        txt = f.read()
    assert txt.startswith("Windows Registry Editor Version 5.00")
    assert "[HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\OldPlayer]" in txt
    left = rc.scan()
    assert all(not f.selected for f in left)  # 只剩默认不勾的
    # 还原后问题全部回来
    restore_backup(be, r["backup"][:-4] + ".json")
    assert len(rc.scan()) == len(before)


# ---------------- 2. 代理/断网修复 ----------------
def test_network_scan(env):
    be, E, _ = env
    c = counts(NetworkRepair(be).scan())
    for cat, n in E["network"].items():
        assert c.get(cat) == n, (cat, c)


def test_network_fix_restores_internet(env):
    be, _, bk = env
    nr = NetworkRepair(be)
    assert not be.check_connectivity()["http"]
    r = nr.fix(nr.scan(), bk)
    assert r["connectivity"] == {"dns": True, "http": True, "detail": "正常"}, r
    isk = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings"
    assert be.reg_get(isk, "ProxyEnable") == 0
    assert be.reg_get(isk, "AutoConfigURL") is None
    assert be.winhttp_proxy() is None
    assert be.reg_get("HKCU\\Environment", "Path") is not None  # 非代理环境变量不动
    hosts = open(be.host_path(HOSTS), encoding="utf-8").read()
    assert "127.0.0.1 localhost" in hosts and "\n0.0.0.0 ad.doubleclick.net" in hosts  # 去广告规则保留
    assert "# [已被拂尘注释] 1.2.3.4 www.baidu.com" in hosts
    assert be.adapters_dns()["WLAN"] == ["223.5.5.5"]  # 正常公共 DNS 不动
    assert not [f for f in nr.scan() if f.selected]


def test_network_live_proxy_not_selected(env):
    be, _, _ = env
    be.net["listening_ports"] = [7890, 1080]
    fs = [f for f in NetworkRepair(be).scan() if f.target.endswith("Internet Settings")]
    assert fs and all(not f.selected for f in fs)  # 代理软件在运行：只提示，不默认清


def test_network_winsock(env):
    be, _, bk = env
    be.net["winsock_corrupted"] = True
    nr = NetworkRepair(be)
    r = nr.fix(nr.scan(), bk)
    assert "重置 Winsock（需重启生效）" in r["steps"]
    assert r["connectivity"]["http"]


# ---------------- 3. 启动管理 ----------------
def test_startup_scan(env):
    be, E, _ = env
    fs = StartupManager(be).scan()
    kinds = {}
    for f in fs:
        kinds[f.extra["kind"]] = kinds.get(f.extra["kind"], 0) + 1
    S = E["startup"]
    assert kinds["run"] == S["run_total"]
    assert kinds["folder"] == S["folder_total"]
    assert kinds["task"] == S["task_total"]   # Microsoft 自带任务默认不列
    assert kinds["service"] == S["service_total"]  # 系统服务、手动服务不列
    assert kinds.get("winlogon", 0) + kinds.get("ifeo", 0) == S["hijack_total"]
    sus = {f.title for f in fs if f.extra["warnings"] and "文件不存在" not in f.extra["warnings"]
           and f.extra["kind"] not in ("winlogon", "ifeo")}
    assert sus == S["suspicious"] - {"BadSvc"}
    good = next(f for f in fs if f.title == "GoodApp")
    assert good.extra["enabled"] is False  # 已被任务管理器禁用


def test_startup_toggle(env):
    be, _, _ = env
    sm = StartupManager(be)
    for f in sm.scan():
        if f.extra["kind"] in ("run", "folder", "task", "service"):
            sm.set_enabled(f, False)
    assert all(not f.extra["enabled"] for f in sm.scan() if f.extra["kind"] not in ("winlogon", "ifeo"))
    for f in sm.scan():
        if f.extra["kind"] in ("run", "folder", "task", "service"):
            sm.set_enabled(f, True)
    assert all(f.extra["enabled"] for f in sm.scan())
    # 原始启动项一个都没删
    assert be.reg_get("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run", "GoodApp")


def test_startup_hijack_fix(env):
    be, _, bk = env
    sm = StartupManager(be)
    r = sm.fix([f for f in sm.scan() if f.extra["kind"] in ("winlogon", "ifeo")], bk)
    assert r["done"] == 2
    wl = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"
    assert be.reg_get(wl, "Userinit") == "C:\\Windows\\system32\\userinit.exe,"
    assert not [f for f in sm.scan() if f.extra["kind"] in ("winlogon", "ifeo")]


# ---------------- 4. C 盘垃圾 ----------------
def test_junk_scan_and_clean(env):
    be, E, _ = env
    jc = JunkCleaner(be)
    fs = jc.scan()
    got = {f.category: f.size for f in fs}
    for cat, size in E["junk"].items():
        exp = size + (7000 if cat == "用户临时文件" else 0)  # 被占用文件扫描时算入
        assert got.get(cat) == exp, (cat, got.get(cat), exp)
    r = jc.fix(fs)
    assert r["skipped"] == 1  # locked.tmp
    expected_freed = sum(v for k, v in E["junk"].items() if k != "预读取文件")
    assert r["freed"] == expected_freed
    # 不该删的都还在
    for keep in (E["temp_new_kept"], "C:\\Windows\\Logs\\CBS\\CBS.log", "C:\\Windows\\System32\\config\\SYSTEM",
                 "C:\\$Recycle.Bin\\S-1-5-21-1000\\desktop.ini", "C:\\Windows\\Prefetch\\CHROME.EXE-1234.pf",
                 "%LOCALAPPDATA%\\Microsoft\\Windows\\Explorer\\ExplorerStartupLog.etl"):
        assert be.exists(keep), keep
    assert be.exists("C:\\Windows\\SoftwareDistribution\\Download")  # 根目录保留
    left = {f.category for f in jc.scan()}
    assert left <= {"用户临时文件", "预读取文件"}


# ---------------- 5. 重复文件（CRC） ----------------
def test_dupfile(env):
    be, E, _ = env
    root = be.host_path(be.expand("%USERPROFILE%"))
    groups = dupfile.find_duplicates([root], excludes=())
    assert len(groups) == E["dupfile"]["groups"]
    assert sum(g.wasted for g in groups) == E["dupfile"]["wasted"]
    names = [sorted(os.path.basename(f["path"]) for f in g.files) for g in groups]
    assert ["报告 - 副本.docx", "报告(1).docx", "报告.docx"] in names
    assert os.path.basename(groups[0].keep) == "报告.docx"  # 默认保留最早的
    # 同大小同头部不同尾部 → 不重复
    assert not any("v1.bin" in str(n) for n in names)


def test_dupfile_crc_collision_guarded(tmp_path):
    """强行让 CRC 相同（伪造），逐字节比对必须把它们分开。"""
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"A" * 100)
    b.write_bytes(b"B" * 100)
    orig = dupfile.crc32_file
    dupfile.crc32_file = lambda p, limit=None: 42
    try:
        assert dupfile.find_duplicates([str(tmp_path)], excludes=()) == []
    finally:
        dupfile.crc32_file = orig


def test_dupfile_remove_and_restore(env, tmp_path):
    be, _, _ = env
    root = be.host_path(be.expand("%USERPROFILE%"))
    groups = dupfile.find_duplicates([root], excludes=())
    q = dupfile.Quarantine(str(tmp_path / "q"))
    r = dupfile.remove_duplicates(groups, q)
    assert r["removed"] == 3 and not r["errors"]
    assert dupfile.find_duplicates([root], excludes=()) == []
    assert q.restore_all() == 3
    assert len(dupfile.find_duplicates([root], excludes=())) == 2


def test_dupfile_hardlink(tmp_path):
    a = tmp_path / "a.bin"
    a.write_bytes(os.urandom(1000))
    os.link(a, tmp_path / "b.bin")
    assert dupfile.find_duplicates([str(tmp_path)], excludes=()) == []


# ---------------- 6. 重复图片（内容） ----------------
def test_dupimage_groups(images_env):
    be, E = images_env
    root = be.host_path(be.expand("%USERPROFILE%\\Pictures"))
    groups = dupimage.find_similar([root])
    got = sorted(sorted(i.path for i in g.images) for g in groups)
    exp = sorted(E["dupimage"]["groups"])
    assert got == exp
    singles = set(E["dupimage"]["singles"])
    assert not any(i.path in singles for g in groups for i in g.images)


def test_dupimage_keep_best(images_env):
    be, _ = images_env
    root = be.host_path(be.expand("%USERPROFILE%\\Pictures"))
    for g in dupimage.find_similar([root]):
        best = max(g.images, key=lambda x: x.width * x.height)
        kept = next(i for i in g.images if i.path == g.keep)
        assert kept.width * kept.height == best.width * best.height
        assert "缩小" not in g.keep


def test_dupimage_rotation_and_corrupt(tmp_path):
    from PIL import Image
    import numpy as np
    rng = np.random.default_rng(1)
    arr = (rng.random((60, 80, 3)) * 255).astype("uint8")
    im = Image.fromarray(arr).resize((800, 600), Image.BICUBIC)
    im.save(tmp_path / "a.jpg", quality=92)
    # 同一图片，像素旋转 90° 后用 EXIF 标记转回来（手机常见）
    rot = im.rotate(90, expand=True)
    exif = Image.Exif()
    exif[0x0112] = 6
    rot.save(tmp_path / "b.jpg", quality=92, exif=exif)
    (tmp_path / "bad.jpg").write_bytes(b"\xff\xd8 not an image" * 200)
    groups = dupimage.find_similar([str(tmp_path)])
    assert len(groups) == 1 and len(groups[0].images) == 2


def test_junk_keeps_unrelated_empty_dirs(env):
    be, _, _ = env
    for d in ("C:\\Windows\\EmptyKeep", "C:\\Windows\\Logs\\EmptyKeep", "%TEMP%\\EmptyKeep"):
        os.makedirs(be.host_path(be.expand(d)), exist_ok=True)
    jc = JunkCleaner(be)
    jc.fix(jc.scan())
    for d in ("C:\\Windows\\EmptyKeep", "C:\\Windows\\Logs\\EmptyKeep", "%TEMP%\\EmptyKeep",
              "C:\\Windows\\Minidump", "C:\\Windows\\System32"):
        assert be.exists(d), d
    assert not be.exists("C:\\Windows\\SoftwareDistribution\\Download\\abc")  # 清空的子目录删掉


# ---------------- 一键体检 ----------------
def test_checkup_dirty_then_clean(env):
    from winclean.modules.checkup import run_checkup
    from winclean.modules.network import NetworkRepair
    be, _, bk = env
    r = run_checkup(be)
    assert r.score < 40, r.items
    assert r.items[0].level == "danger"
    assert any("无法正常上网" in i.text for i in r.items)
    assert any("系统被劫持" in i.text for i in r.items)
    # 修好网络、劫持、启动项、垃圾、注册表后分数应接近满分
    nr = NetworkRepair(be); nr.fix(nr.scan(), bk)
    sm = StartupManager(be)
    todo = [f for f in sm.scan() if f.extra["kind"] in ("winlogon", "ifeo") or
            (f.extra["warnings"] and "文件不存在" not in f.extra["warnings"])]
    for f in todo:
        f.selected = True
    sm.fix(todo, bk)
    jc = JunkCleaner(be); jc.fix(jc.scan())
    rc = RegistryCleaner(be); rc.fix(rc.scan(), bk)
    from winclean.modules.contextmenu import ContextMenuCleaner
    cm = ContextMenuCleaner(be); cm.fix(cm.scan(), bk)
    from winclean.modules.browser import BrowserGuard
    bg = BrowserGuard(be); bg.fix(bg.scan(), bk)
    from winclean.modules.sysrepair import SystemRepair
    sr = SystemRepair(be); sr.fix(sr.scan(), bk)
    r2 = run_checkup(be)
    assert r2.score >= 95, [(i.text, i.deduct) for i in r2.items]
    assert not any(i.level == "danger" for i in r2.items)


def test_checkup_clean_machine(tmp_path):
    from winclean.modules.checkup import run_checkup
    from winclean.modules.network import DEFAULT_HOSTS
    be = SimBackend(str(tmp_path))
    p = be.host_path(HOSTS)
    os.makedirs(os.path.dirname(p))
    open(p, "w").write(DEFAULT_HOSTS)
    r = run_checkup(be)
    assert r.score == 100 and r.grade == "很健康"


# ---------------- 文件粉碎 ----------------
def test_shred(env):
    from winclean.modules.shred import shred, is_protected
    be, _, _ = env
    secret = b"TOP-SECRET-" * 5000
    p = be.host_path("C:\\Users\\gong\\Documents\\密码.txt")
    open(p, "wb").write(secret)
    os.makedirs(be.host_path("C:\\Users\\gong\\Documents\\私密\\子"), exist_ok=True)
    open(be.host_path("C:\\Users\\gong\\Documents\\私密\\子\\a.jpg"), "wb").write(b"x" * 3000)
    r = shred(be, ["C:\\Users\\gong\\Documents\\密码.txt", "C:\\Users\\gong\\Documents\\私密"])
    assert r["files"] == 2 and not r["errors"]
    assert not os.path.exists(p)
    assert not be.exists("C:\\Users\\gong\\Documents\\私密")
    assert be.exists("C:\\Users\\gong\\Documents\\a.txt")  # 旁边的文件不受影响
    for bad in ("C:\\", "C:\\Windows", "c:\\windows\\system32\\x.dll", "C:\\Program Files (x86)",
                "C:\\Users\\gong", "C:\\Users"):
        assert is_protected(bad), bad
    assert not is_protected("C:\\Users\\gong\\Documents\\x.txt")
    r = shred(be, ["C:\\Windows"])
    assert r["refused"] == ["C:\\Windows"] and be.exists("C:\\Windows\\explorer.exe")


def test_shred_overwrites_content(tmp_path):
    from winclean.modules.shred import _overwrite
    p = tmp_path / "f"
    p.write_bytes(b"SECRET" * 1000)
    # 用 passes=1 覆盖但不截断，检查内容变化：临时拦截 truncate
    import builtins
    data_after = {}
    real_open = builtins.open
    class F:
        def __init__(self, *a, **k): self.f = real_open(*a, **k)
        def __enter__(self): return self
        def __exit__(self, *a):
            self.f.seek(0); data_after["d"] = self.f.read(); self.f.close()
        def truncate(self, n): pass
        def __getattr__(self, n): return getattr(self.f, n)
    import winclean.modules.shred as S
    S.open = F
    try:
        _overwrite(str(p), 1)
    finally:
        del S.open
    assert len(data_after["d"]) == 6000 and b"SECRET" not in data_after["d"]


# ---------------- 界面桥 Api ----------------
def test_backup_names_never_collide(env, monkeypatch):
    """同一时刻建的多份备份不能互相覆盖（Windows 时钟精度粗，真机上出现过）。"""
    import datetime as dt
    from winclean.common import RegBackup
    be, E, bk = env
    fixed = dt.datetime(2026, 12, 28, 9, 0, 0, 0)

    class FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed
    import winclean.common as C
    monkeypatch.setattr(C._dt, "datetime", FakeDT)
    outs = []
    for i in range(3):
        b = RegBackup(be, bk)
        b.add_value("HKCU\\Software\\GoodApp", "Theme")
        outs.append(b.write())
    assert len(set(outs)) == 3 and all(os.path.exists(o) for o in outs)
    assert len(glob.glob(os.path.join(bk, "*.json"))) == 3


def test_api_fix_all_reaches_full_score(env, tmp_path):
    from winclean.gui.api import Api
    be, _, _ = env
    api = Api(be, str(tmp_path / "data"))
    assert api.checkup()["score"] < 40
    r = api.fix_all()
    assert all(not x.get("errors") for x in r.values()), r
    c = api.checkup()
    assert c["score"] == 100, c["items"]
    assert c["connectivity"]["http"]
    assert len(api.backups()["backups"]) == 6  # 网络、注册表、启动项、右键菜单、浏览器、系统修复各一份
    # pywebview 会把 js_api 的公开属性暴露给页面：内部对象必须是私有的
    assert not [k for k in vars(api) if not k.startswith("_")]


def test_api_dup_and_img_roundtrip(images_env, tmp_path):
    from winclean.gui.api import Api
    be, E = images_env
    api = Api(be, str(tmp_path / "data"))
    r = api.img_scan([be.expand("%USERPROFILE%\\Pictures")])
    assert len(r["groups"]) == len(E["dupimage"]["groups"])
    assert all(i["thumb"].startswith("data:image/jpeg") for g in r["groups"] for i in g["images"])
    # 默认：只删“完全相同”的副本
    default = {g["id"]: [i["path"] for i in g["images"] if i["remove"]] for g in r["groups"]}
    assert all(not i["remove"] for g in r["groups"] for i in g["images"] if i["keep"])
    # 用户改成：每组保留第一张，其余都删
    rm = {g["id"]: [i["path"] for i in g["images"][1:]] for g in r["groups"]}
    x = api.img_remove(rm)
    assert x["removed"] == sum(len(g) - 1 for g in E["dupimage"]["groups"])
    for g in r["groups"]:
        assert be.exists(g["images"][0]["path"])
    assert api.quarantine_restore()["restored"] == x["removed"]
    # 不能一张都不留；也不能借机删别的组/别处的文件
    allrm = {r["groups"][0]["id"]: [i["path"] for i in r["groups"][0]["images"]] + [be.expand("%USERPROFILE%\\Documents\\x.jpg")]}
    y = api.img_remove(allrm)
    assert y["removed"] == 0 and y["errors"]
    assert sum(len(v) for v in default.values()) >= 1
    d = api.dup_scan([be.expand("%USERPROFILE%\\Documents"), be.expand("%USERPROFILE%\\Desktop"),
                      be.expand("%USERPROFILE%\\Downloads")], 0)
    assert len(d["groups"]) == 2
    y = api.dup_remove({g["id"]: g["files"][-1]["path"] for g in d["groups"]})
    assert y["removed"] == 3 and not y["errors"]


def test_api_restore_rejects_outside_files(env, tmp_path):
    from winclean.gui.api import Api
    be, _, _ = env
    api = Api(be, str(tmp_path / "data"))
    assert "error" in api.restore("/etc/passwd")


# ---------------- 边界情况 ----------------
def test_edge_readonly_junk_and_unreadable_dir(env):
    be, _, _ = env
    p = be.host_path(be.expand("%TEMP%") + "\\ro.tmp")
    open(p, "wb").write(b"x" * 100)
    os.utime(p, (0, 0))
    os.chmod(p, 0o444)
    jc = JunkCleaner(be)
    jc.fix(jc.scan())
    assert not os.path.exists(p)  # 只读文件也能清掉
    # 无权限的目录：扫描重复文件时跳过，不崩溃
    d = be.host_path("C:\\Users\\gong\\Documents\\locked")
    os.makedirs(d)
    open(os.path.join(d, "x.docx"), "wb").write(b"y" * 300)
    os.chmod(d, 0)
    try:
        groups = dupfile.find_duplicates([be.host_path("C:\\Users\\gong")], excludes=())
        assert len(groups) == 2
    finally:
        os.chmod(d, 0o755)


def test_edge_long_and_unicode_paths(tmp_path):
    deep = tmp_path
    for i in range(30):  # 超过 Windows 传统 260 字符限制的深路径
        deep = deep / f"很长的目录名_{i:02d}"
    deep.mkdir(parents=True)
    data = os.urandom(2000)
    (deep / "文件 (1).bin").write_bytes(data)
    (tmp_path / "😀 emoji.bin").write_bytes(data)
    assert len(str(deep)) > 260
    g = dupfile.find_duplicates([str(tmp_path)], excludes=())
    assert len(g) == 1 and len(g[0].files) == 2


def test_edge_registry_binary_multisz_backup(tmp_path):
    from winclean.common import RegBackup
    be = SimBackend(str(tmp_path / "s"))
    k = "HKCU\\Software\\Test\\Sub"
    be.reg_set(k, "bin", 3, b"\x00\x01\xfe\xff")
    be.reg_set(k, "multi", 7, ["甲", "乙"])
    be.reg_set(k, "exp", 2, "%TEMP%\\x")
    be.reg_set(k, "q", 11, 2**40)
    be.reg_set(k + "\\Child", "", 1, "默认值")
    bk = RegBackup(be, str(tmp_path / "bk"))
    bk.add_key("HKCU\\Software\\Test")
    path = bk.write()
    txt = open(path, encoding="utf-16").read()
    assert '"bin"=hex:00,01,fe,ff' in txt and '"multi"=hex(7):' in txt and "@=\"默认值\"" in txt
    be.reg_delete_key("HKCU\\Software\\Test")
    restore_backup(be, path[:-4] + ".json")
    assert be.reg_get(k, "bin") == b"\x00\x01\xfe\xff"
    assert be.reg_get(k, "multi") == ["甲", "乙"]
    assert be.reg_get(k, "q") == 2**40
    assert be.reg_get(k + "\\Child", "") == "默认值"


def test_edge_empty_and_missing_paths(tmp_path):
    assert dupfile.find_duplicates([str(tmp_path / "不存在")], excludes=()) == []
    assert dupimage.find_similar([str(tmp_path / "不存在")]) == []
    be = SimBackend(str(tmp_path / "s"))
    for M in (RegistryCleaner, NetworkRepair, StartupManager, JunkCleaner):
        M(be).scan()  # 空系统上各模块都不崩


# ---------- 第3天：.lnk 解析 ----------
def test_lnk_idlist_only_and_args(tmp_path):
    from winclean.modules.startup import parse_lnk
    p = tmp_path / "b.lnk"
    p.write_bytes(make_lnk("C:\\Program Files (x86)\\长文件名软件\\launcher.exe", args="--tray", idlist_only=True))
    info = parse_lnk(str(p))
    assert info["target"] == "C:\\Program Files (x86)\\长文件名软件\\launcher.exe"
    assert info["args"] == "--tray"
    p.write_bytes(make_lnk("D:\\", idlist_only=True))
    assert parse_lnk(str(p))["target"] == "D:\\"
    p.write_bytes(b"garbage" * 20)
    assert parse_lnk(str(p)) is None
    p.write_bytes(make_lnk("C:\\a.exe")[:0x50])  # 截断的文件不能崩
    assert read_lnk_target(str(p)) in (None, "C:\\a.exe")


def test_startup_lnk_with_script_args(env):
    be, E, _ = env
    folder = be.host_path(be.expand("%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"))
    with open(os.path.join(folder, "Updater.lnk"), "wb") as f:
        f.write(make_lnk("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
                         args="-w hidden -enc SQBFAFgA", idlist_only=True))
    items = {f.title: f for f in StartupManager(be).scan()}
    it = items["Updater.lnk"]
    assert "powershell.exe" in it.detail and "-enc" in it.detail
    assert any("脚本" in w for w in it.extra["warnings"]) and it.risk == "high"


def test_windows_backend_imports_with_stub(monkeypatch):
    """Linux 上没有 winreg：塞一个假模块，至少保证 windows.py 能导入、路径处理正确。"""
    import sys, types
    fake = types.ModuleType("winreg")
    for i, n in enumerate(["HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER", "HKEY_CLASSES_ROOT", "HKEY_USERS"]):
        setattr(fake, n, i)
    for n in ["KEY_WOW64_64KEY", "KEY_READ", "KEY_WRITE", "KEY_SET_VALUE"]:
        setattr(fake, n, 0)
    monkeypatch.setitem(sys.modules, "winreg", fake)
    sys.modules.pop("winclean.backend.windows", None)
    from winclean.backend import windows
    be = windows.WindowsBackend()
    assert windows._split("HKEY_CURRENT_USER\\Software\\X") == (1, "Software\\X")
    assert be.host_path("C:\\a.txt") == "C:\\a.txt"
    long = "C:\\" + "d" * 250
    assert be.host_path(long).startswith("\\\\?\\")
    sys.modules.pop("winclean.backend.windows", None)


def test_api_relaunch_admin_in_sim(env):
    from winclean.gui.api import Api
    be, E, bk = env
    r = Api(be, bk).relaunch_admin()
    assert r["ok"] is False


def test_large_tree_performance(tmp_path):
    """3 万个小文件：垃圾扫描和重复文件扫描都要在合理时间内完成。"""
    import time
    be, E = build(str(tmp_path / "sim"), with_images=False)
    tmp = be.host_path(be.expand("%TEMP%")) + "/big"
    old = time.time() - 3 * 86400
    for d in range(300):
        dd = os.path.join(tmp, f"d{d}")
        os.makedirs(dd)
        for i in range(100):
            fp = os.path.join(dd, f"f{i}.tmp")
            with open(fp, "wb") as f:
                f.write(b"x" * (i + 1) + bytes([d % 256]))
            os.utime(fp, (old, old))
    t = time.time()
    fs = JunkCleaner(be).scan()
    t_junk = time.time() - t
    assert sum(f.extra.get("count", 0) for f in fs) >= 30000
    t = time.time()
    groups = dupfile.find_duplicates([tmp], min_size=0, excludes=())
    t_dup = time.time() - t
    # d 和 d+256 内容相同：d=0..43 各 100 个文件 → 4400 组，每组 2 个
    assert len(groups) == 4400 and all(len(g.files) == 2 for g in groups)
    print(f"junk {t_junk:.2f}s dup {t_dup:.2f}s")
    assert t_junk < 20 and t_dup < 30


# ---------- 第3天：右键菜单 ----------
def test_contextmenu_scan_fix_restore(env):
    from winclean.modules.contextmenu import ContextMenuCleaner, BLOCKED
    be, E, bk = env
    cm = ContextMenuCleaner(be)
    fs = cm.scan()
    assert len(fs) == E["contextmenu"]["total"]
    dead = {f.title for f in fs if f.selected}
    assert dead == E["contextmenu"]["dead_titles"]
    r = cm.fix(fs, bk)
    assert r["fixed"] == 4 and not r["errors"]
    after = {f.title: f for f in cm.scan()}
    assert not after["用旧播放器打开"].extra["enabled"]
    assert not after["旧压缩软件右键扩展"].extra["enabled"]
    assert after["用 GoodApp 打开"].extra["enabled"] and after["GoodApp 右键扩展"].extra["enabled"]
    # 第二次修复不会重复处理已关闭的项
    assert cm.fix(cm.scan(), bk)["fixed"] == 0
    # 从备份还原：加的 LegacyDisable 和 Blocked 值都被删掉
    restore_backup(be, r["backup"][:-4] + ".json")
    assert all(f.extra["enabled"] for f in cm.scan())
    assert be.reg_values(BLOCKED) == {}
    with open(r["backup"], encoding="utf-16") as fh:
        assert '"LegacyDisable"=-' in fh.read()


def test_startup_disable_restored_from_backup(env):
    be, E, bk = env
    sm = StartupManager(be)
    fs = [f for f in sm.scan() if f.extra["kind"] in ("run", "folder") and f.extra["enabled"]]
    for f in fs:
        f.selected = True
    r = sm.fix(fs, bk)
    assert r["done"] == len(fs) > 0
    assert not any(f.extra["enabled"] for f in sm.scan() if f.extra["kind"] in ("run", "folder") and f.title in {x.title for x in fs})
    restore_backup(be, r["backup"][:-4] + ".json")
    now = {f.title: f.extra["enabled"] for f in sm.scan()}
    assert all(now[f.title] for f in fs)


def test_simdirty_persists_everything(tmp_path):
    """build() 在内存里造的内容必须全部写到磁盘（界面和命令行是重新加载的）。"""
    from winclean.modules.contextmenu import ContextMenuCleaner
    be, E = build(str(tmp_path / "sim"), with_images=False)
    be2 = SimBackend(str(tmp_path / "sim"))
    assert len(ContextMenuCleaner(be2).scan()) == E["contextmenu"]["total"]
    assert len(RegistryCleaner(be2).scan()) == len(RegistryCleaner(be).scan())


# ---------- 第3天：浏览器防篡改 ----------
def test_browser_scan_fix_restore(env):
    from winclean.modules.browser import BrowserGuard
    from winclean.modules.startup import parse_lnk
    be, E, bk = env
    bg = BrowserGuard(be)
    fs = bg.scan()
    ext = [f for f in fs if f.extra["kind"] == "extension"]
    assert len(fs) - len(ext) == E["browser"]["total"]
    assert {f.title for f in fs if f.selected} == E["browser"]["selected"]
    # 改主页/搜索的扩展：只提示、不勾选；指向推广网址的标“谨慎”，正常的新标签页扩展不算劫持
    hj = next(f for f in ext if E["browser_ext"]["hijack"] in f.title)
    ok = next(f for f in ext if E["browser_ext"]["benign"] in f.title)
    assert len(ext) == 2 and "主页" in hj.title and "搜索引擎" in hj.title and hj.risk == "high"
    assert hj.extra["warnings"] and not ok.extra["warnings"] and ok.risk == "medium"
    assert not hj.selected and not hj.extra["fixable"]
    lnk = be.host_path(be.expand("%USERPROFILE%\\Desktop\\Google Chrome.lnk"))
    uj = next(f.target for f in fs if f.extra["kind"] == "userjs")
    before_lnk = open(lnk, "rb").read()
    r = bg.fix(fs, bk)
    assert r["fixed"] == 4 and not r["errors"]
    assert parse_lnk(lnk)["args"] == "--profile-directory=Default"
    assert parse_lnk(lnk)["target"].endswith("chrome.exe")
    assert be.reg_get("HKLM\\SOFTWARE\\Policies\\Google\\Chrome", "HomepageLocation") is None
    assert be.reg_get("HKLM\\SOFTWARE\\Policies\\Google\\Chrome\\ExtensionInstallForcelist", "1")  # 没勾选的不动
    assert "LinkId" in be.reg_get("HKCU\\Software\\Microsoft\\Internet Explorer\\Main", "Start Page")
    txt = open(be.host_path(uj), encoding="utf-8").read()
    assert txt.startswith("// [已被拂尘注释]") and 'user_pref("general.smoothScroll", true);' in txt
    left = bg.scan()
    assert {f.extra["kind"] for f in left if f.selected} == set()
    # 还原
    restore_backup(be, r["backup"][:-4] + ".json")
    assert open(lnk, "rb").read() == before_lnk
    assert "2345" in be.reg_get("HKLM\\SOFTWARE\\Policies\\Google\\Chrome", "HomepageLocation")
    assert len([f for f in bg.scan() if f.selected]) == 4


def test_browser_hijack_patterns():
    from winclean.modules.browser import is_hijack
    for u in ("https://www.hao123.com/?tn=1", "https://www.baidu.com/index.php?tn=monline_3_dg",
              "http://www.2345.com/?k1", "https://hao.360.com/?src=lm"):
        assert is_hijack(u), u
    for u in ("https://www.baidu.com/", "https://www.bing.com/", "https://www.google.com/", "https://intranet.corp/", ""):
        assert not is_hijack(u), u


# ---------- 第4天：服务优化 ----------
def test_services_advice_fix_restore(env):
    from winclean.modules.services import ServiceAdvisor
    be, E, bk = env
    sa = ServiceAdvisor(be)
    fs = sa.scan()
    assert len(fs) == E["services"]["total"]
    assert {f.extra["service"] for f in fs if f.selected} == E["services"]["selected"]
    assert "延迟" in next(f.detail for f in fs if f.extra["service"] == "MapsBroker")
    r = sa.fix(fs, bk)
    assert r["done"] == 3
    S = "HKLM\\SYSTEM\\CurrentControlSet\\Services\\"
    assert be.reg_get(S + "DiagTrack", "Start") == 3 and be.reg_get(S + "RemoteRegistry", "Start") == 4
    assert be.reg_get(S + "Spooler", "Start") == 2  # 没勾选的不动
    assert len(sa.scan()) == 3
    restore_backup(be, r["backup"][:-4] + ".json")
    assert be.reg_get(S + "DiagTrack", "Start") == 2 and len(sa.scan()) == 6
    # 启动管理里不应出现这些系统服务
    assert not any(f.extra["kind"] == "service" and "svchost" in f.detail for f in StartupManager(be).scan())


# ---------- 第4天：隐私痕迹 ----------
def test_privacy_scan_fix_restore(env):
    from winclean.modules.privacy import PrivacyCleaner, EXP
    be, E, bk = env
    pc = PrivacyCleaner(be)
    fs = pc.scan()
    assert len(fs) == E["privacy"]["total"] and sum(f.selected for f in fs) == E["privacy"]["selected"]
    assert next(f for f in fs if "运行" in f.title).extra["count"] == 2  # MRUList 不算一条
    rec = be.host_path(be.expand("%APPDATA%\\Microsoft\\Windows\\Recent"))
    r = pc.fix(fs, bk)
    assert r["done"] == 4 and not r["errors"]
    assert be.reg_values(f"{EXP}\\RunMRU") == {} and not be.reg_key_exists(f"{EXP}\\RecentDocs")
    assert not [x for x in os.listdir(rec) if x.endswith(".lnk")]
    assert os.listdir(os.path.join(rec, "AutomaticDestinations"))  # 跳转列表没勾选，不动
    assert "clear clipboard" not in be.net["log"]
    left = pc.scan()
    assert {f.extra["kind"] for f in left} == {"files", "clipboard"}  # 只剩跳转列表和剪贴板
    restore_backup(be, r["backup"][:-4] + ".json")
    assert be.reg_get(f"{EXP}\\RunMRU", "a") == "cmd\\1"
    assert be.reg_key_exists(f"{EXP}\\RecentDocs\\.xlsx")
    assert sorted(x for x in os.listdir(rec) if x.endswith(".lnk")) == ["体检报告.pdf.lnk", "工资.xlsx.lnk"]


# ---------- 第4天：磁盘空间、大文件、空文件夹 ----------
def test_diskspace_big_empty_and_tree(env):
    from winclean.modules.diskspace import DiskScanner
    be, E, bk = env
    ds = DiskScanner(be)
    r = ds.scan("C:\\", min_big_mb=100)
    assert r["size"] > 11 * 2**30
    big = ds.big_files()
    assert len(big) == E["diskspace"]["big"] and big[0]["path"].endswith(".iso")
    assert [b for b in big if b["system"]][0]["path"].lower() == "c:\\pagefile.sys"
    assert set(ds.empty) == E["diskspace"]["empty"], ds.empty
    top = ds.children("C:\\")
    assert top[0]["name"] == "Users" and abs(sum(x["pct"] for x in top) - 100) < 1
    # 删大文件：系统文件拒绝，其余进回收站
    res = ds.recycle([b["path"] for b in big])
    assert res["done"] == 3 and len(res["errors"]) == 1 and res["freed"] > 7 * 2**30
    assert not be.exists(big[0]["path"]) and any("recycle" in x for x in be.net["log"])
    # 统计随之减少：总量、上层文件夹、大文件列表
    assert ds.total() == (r["size"] - res["freed"], r["files"] - 3)
    assert all(not b["path"].endswith(".iso") for b in ds.big_files())
    assert sum(x["size"] for x in ds.children("C:\\")) == ds.total()[0]
    # 删空文件夹并还原
    rr = ds.remove_empty(sorted(ds.empty), bk)
    assert rr["done"] == 2
    assert not be.exists(E["diskspace"]["empty"].copy().pop())
    restore_backup(be, rr["backup"][:-4] + ".json")
    assert all(be.exists(p) for p in E["diskspace"]["empty"])
    assert be.exists(be.expand("%USERPROFILE%") + "\\Documents\\新建文件夹\\新建文件夹 (2)")


def test_diskspace_skips_new_file_and_links(tmp_path):
    from winclean.modules.diskspace import DiskScanner
    be, E = build(str(tmp_path / "sim"), with_images=False)
    prof = be.expand("%USERPROFILE%")
    loop = be.host_path(prof + "\\Documents\\loop")
    os.symlink(be.host_path(prof), loop)  # 指回上层的链接不能造成死循环
    ds = DiskScanner(be)
    ds.scan(prof)
    target = prof + "\\Documents\\新建文件夹"
    with open(be.host_path(target + "\\新建文件夹 (2)\\后来.txt"), "w") as f:
        f.write("x")
    r = ds.remove_empty([target])
    assert r["done"] == 0 and be.exists(target + "\\新建文件夹 (2)\\后来.txt")


def test_api_day4_pages(env):
    from winclean.gui.api import Api
    be, E, bk = env
    api = Api(be, bk)
    for key, n in (("services", 3), ("privacy", 4)):
        items = api.scan(key)["items"]
        ids = [x["id"] for x in items if x["selected"]]
        assert len(ids) == n and api.fix(key, ids)["done"] == n
    r = api.disk_scan("C:\\", 100)
    assert len(r["big"]) == 4 and len(r["empty"]) == 2 and r["children"]
    kids = api.disk_children(r["children"][0]["path"])
    assert kids and kids[0]["size"] >= kids[-1]["size"]
    assert api.disk_remove_empty(r["empty"])["done"] == 2
    assert len(api.backups()["backups"]) == 3


def test_leftovers_scan_fix_restore(env):
    from winclean.common import restore_backup
    from winclean.modules.leftovers import LeftoverFinder
    be, E, bk = env
    L = E["leftovers"]
    fs = LeftoverFinder(be).scan()
    name = lambda f: f.title.split("（")[0]  # noqa: E731
    dirs_sel = {name(f) for f in fs if f.extra["kind"] == "dir" and f.selected}
    keys_sel = {name(f) for f in fs if f.extra["kind"] == "key" and f.selected}
    assert dirs_sel == L["dirs_selected"] and keys_sel == L["keys_selected"]
    assert {name(f) for f in fs if not f.selected} == L["unselected"]
    assert not any(name(f) in L["kept"] for f in fs)  # 还装着的软件不报
    foo_key = next(f for f in fs if f.extra["kind"] == "key" and name(f) == "FooEditor")
    assert foo_key.extra["count"] == 1
    r = LeftoverFinder(be).fix(fs, bk)
    assert r["done"] == 3 and not r["errors"] and r["freed"] > 3000
    assert not be.exists("C:\\Program Files\\FooEditor")
    assert be.exists("C:\\$Recycle.Bin\\S-1-5-21-sim\\FooEditor\\config.ini")  # 在回收站，能找回
    assert be.exists("C:\\Program Files\\PortableX\\px.exe")  # 未勾选的不动
    assert not be.reg_key_exists("HKCU\\Software\\FooEditor")
    restore_backup(be, r["backup"][:-4] + ".json")
    assert be.reg_get("HKCU\\Software\\FooEditor\\Recent", "File1") == "D:\\a.txt"
    assert not {name(f) for f in LeftoverFinder(be).scan() if f.selected} & {"PortableX"}


def test_leftovers_respects_running_and_vendor_dirs(env):
    from winclean.backend.base import REG_SZ
    from winclean.modules.leftovers import LeftoverFinder
    be, E, bk = env
    # 服务还在用的目录、厂商目录下的已装产品，都不算残留
    be.reg_set("HKLM\\SYSTEM\\CurrentControlSet\\Services\\BarSvc", "ImagePath", REG_SZ,
               '"' + be.expand("%APPDATA%") + '\\BarTool\\svc.exe"')
    be.reg_set("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Px", "InstallLocation", REG_SZ,
               "C:\\Program Files\\PortableX\\Core")
    names = {f.title.split("（")[0] for f in LeftoverFinder(be).scan()}
    assert "BarTool" not in names and "PortableX" not in names and "FooEditor" in names


def test_sysrepair_scan_fix_restore(env):
    from winclean.common import restore_backup
    from winclean.modules.sysrepair import SystemRepair, CLASSES
    be, E, bk = env
    sr = SystemRepair(be)
    fs = sr.scan()
    assert len(fs) == E["sysrepair"]["total"] and sum(f.selected for f in fs) == E["sysrepair"]["selected"]
    titles = " ".join(f.title for f in fs)
    assert "任务管理器" in titles and "注册表编辑器" in titles and "禁止运行" in titles
    assert "运行”框" not in titles  # NoRun=0 不算
    dr = next(f for f in fs if f.value == "DisallowRun")
    assert "MsMpEng.exe" in dr.detail
    hklm = next(f for f in fs if f.extra.get("hive") == "HKLM")
    assert not hklm.selected and hklm.risk == "medium"
    pol = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Policies"
    r = sr.fix(fs, bk)
    assert r["done"] == 7 and not r["errors"]
    assert be.reg_get(f"{pol}\\System", "DisableTaskMgr") is None
    assert not be.reg_key_exists(f"{pol}\\Explorer\\DisallowRun")
    assert be.reg_get(f"{CLASSES}\\.reg", "") == "regfile"
    assert be.reg_get(f"{CLASSES}\\batfile\\shell\\open\\command", "") == '"%1" %*'
    assert not be.reg_key_exists("HKCU\\Software\\Classes\\exefile")
    assert be.reg_get(f"HKLM\\{pol[5:]}\\Explorer", "NoFolderOptions") == 1  # 没勾选，不动
    left = sr.scan()
    assert len(left) == 1 and not left[0].selected
    restore_backup(be, r["backup"][:-4] + ".json")
    assert be.reg_get(f"{pol}\\System", "DisableTaskMgr") == 1
    assert be.reg_get(f"{pol}\\Explorer\\DisallowRun", "1") == "MsMpEng.exe"
    assert "svch0st" in be.reg_get(f"{CLASSES}\\batfile\\shell\\open\\command", "")
    assert len(sr.scan()) == E["sysrepair"]["total"]


def test_sysrepair_clean_system_reports_nothing(tmp_path):
    from winclean.backend.base import REG_SZ
    from winclean.backend.sim import SimBackend
    from winclean.modules.sysrepair import SystemRepair, CLASSES
    be = SimBackend(str(tmp_path))
    assert SystemRepair(be).scan() == []
    be.reg_set(f"{CLASSES}\\.exe", "", REG_SZ, "exefile")
    be.reg_set(f"{CLASSES}\\exefile\\shell\\open\\command", "", REG_SZ, '"%1"  %*')  # 多空格也算正常
    be.reg_set(f"{CLASSES}\\lnkfile", "isshortcut", REG_SZ, "")
    assert SystemRepair(be).scan() == []


def test_network_more_checks(env):
    from winclean.common import restore_backup
    from winclean.modules.network import NetworkRepair, TCPIP6
    be, E, bk = env
    nr = NetworkRepair(be)
    fs = nr.scan()
    by = {f.category: f for f in fs}
    assert by["网卡被禁用"].target == "WLAN" and not by["网卡被禁用"].selected  # 以太网能用，不乱开 WLAN
    assert by["网络服务被禁用"].extra["service"] == "Dnscache" and by["网络服务被禁用"].selected
    assert "Dhcp" not in " ".join(f.title for f in fs)
    assert not by["IPv6 被关闭"].selected
    ext = [f for f in fs if f.category == "代理扩展"]
    assert len(ext) == 1 and "Free VPN Proxy" in ext[0].title and ext[0].extra["fixable"] is False
    r = nr.fix(fs, bk)
    assert any("DNS 客户端" in s for s in r["steps"]) and not r["errors"]
    svc = "HKLM\\SYSTEM\\CurrentControlSet\\Services\\Dnscache"
    assert be.reg_get(svc, "Start") == 2
    assert be.reg_get(TCPIP6, "DisabledComponents") == 0xFF  # 没勾选不动
    assert [a["status"] for a in be.adapters()] == ["up", "disabled"]
    restore_backup(be, r["backup"][:-4] + ".json")
    assert be.reg_get(svc, "Start") == 4


def test_network_adapter_dhcp_and_ip_reset(tmp_path):
    from winclean.backend.sim import SimBackend
    from winclean.modules.network import NetworkRepair
    be = SimBackend(str(tmp_path / "s"))
    be.net["adapters"] = [{"name": "以太网", "status": "disabled", "hw": True, "desc": "", "ip": ["192.168.1.5"]}]
    from winclean.modules.network import HOSTS, DEFAULT_HOSTS
    import os
    os.makedirs(os.path.dirname(be.host_path(HOSTS)), exist_ok=True)
    open(be.host_path(HOSTS), "w").write(DEFAULT_HOSTS)
    nr = NetworkRepair(be)
    assert not be.check_connectivity()["http"]
    fs = nr.scan()
    assert [f.category for f in fs] == ["网卡被禁用"] and fs[0].selected  # 唯一的网卡被关，默认勾选
    r = nr.fix(fs, str(tmp_path / "bk"))
    assert r["connectivity"]["http"] and "启用网卡“以太网”" in r["steps"]
    # 拿不到 IP：重新获取
    be.net["dhcp_broken"] = True
    fs = nr.scan()
    assert [f.category for f in fs] == ["没拿到 IP"]
    r = nr.fix(fs, str(tmp_path / "bk"))
    assert "重新获取 IP 地址" in r["steps"] and r["connectivity"]["http"]
    # 协议栈坏了：Winsock 重置不够，再重置 TCP/IP
    be.net["ip_corrupted"] = True
    r = nr.fix(nr.scan(), str(tmp_path / "bk"))
    assert r["steps"][-2:] == ["重置 Winsock（需重启生效）", "重置 TCP/IP 协议栈（需重启生效）"]
    assert r["connectivity"]["http"] and "netsh int ip reset" in be.net["log"]


def test_bootspeed_report(env):
    from winclean.modules.bootspeed import BootAnalyzer
    be, E, _ = env
    r = BootAnalyzer(be).report()
    assert r["measured"] and r["last_s"] == 66.8 and r["rating"][0] == "慢" and r["avg_s"] == 51.9
    assert [b["s"] for b in r["boots"]] == [41.0, 47.5, 52.3, 66.8]
    top = r["items"][0]
    assert top["title"] == "WeChat" and top["impact"] == "高" and "实测" in top["how"]
    assert r["slow"][0]["name"] == "微信" and r["slow"][1]["kind"] == "服务"
    by = {i["title"]: i for i in r["items"]}
    assert by["Ghost.lnk"]["advice"].startswith("程序已不存在")
    assert by["svch0st"]["advice"].startswith("可疑")
    assert "GoodApp" not in by  # 已禁用的不算
    assert r["fast_startup"] is False and any("快速启动" in t for t in r["tips"])
    # 读不到系统日志时退回估计
    be.net["boot_events"] = {}
    r2 = BootAnalyzer(be).report()
    assert not r2["measured"] and r2["last_s"] is None and "管理员" in r2["tips"][0]
    assert all("实测" not in i["how"] for i in r2["items"])


def test_windows_boot_events_parse(monkeypatch):
    """wevtutil 的输出（多个 <Event> 拼在一起）能解析成开机记录。"""
    import sys, types
    fake = types.ModuleType("winreg")
    for n in ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER", "HKEY_CLASSES_ROOT", "HKEY_USERS", "KEY_READ",
              "KEY_WRITE", "KEY_ALL_ACCESS", "KEY_WOW64_64KEY", "REG_SZ"):
        setattr(fake, n, 0)
    monkeypatch.setitem(sys.modules, "winreg", fake)
    import importlib
    import winclean.backend.windows as W
    importlib.reload(W)
    ns = 'xmlns="http://schemas.microsoft.com/win/2004/08/events/event"'
    xml = (f'<Event {ns}><System><EventID>100</EventID><TimeCreated SystemTime="2026-12-20T08:01:02.123Z"/>'
           '</System><EventData><Data Name="BootTime">45210</Data><Data Name="MainPathBootTime">20000</Data>'
           f'</EventData></Event><Event {ns}><System><EventID>101</EventID><TimeCreated SystemTime="x"/></System>'
           '<EventData><Data Name="FileName">WeChat.exe</Data><Data Name="FriendlyName">微信</Data>'
           '<Data Name="TotalTime">5000</Data><Data Name="DegradationTime">4200</Data></EventData></Event>')
    monkeypatch.setattr(W, "_run", lambda args: xml)
    be = W.WindowsBackend.__new__(W.WindowsBackend)
    ev = be.boot_events()
    assert ev["boots"] == [{"time": "2026-12-20 08:01:02", "ms": 45210, "main_ms": 20000}]
    assert ev["slow"] == [{"name": "微信", "path": "WeChat.exe", "ms": 4200, "kind": "程序"}]
    monkeypatch.setattr(W, "_run", lambda args: (_ for _ in ()).throw(PermissionError("拒绝访问")))
    assert be.boot_events() == {}
    assert be.adapters() == []  # PowerShell 不可用时跳过网卡检查
    import base64, json
    one = {"name": "以太网", "status": "Disabled", "hw": True, "desc": "Realtek", "ip": None}
    monkeypatch.setattr(W, "_run", lambda args: base64.b64encode(json.dumps(one).encode()).decode() + "\r\n")
    assert be.adapters() == [{"name": "以太网", "status": "disabled", "hw": True, "desc": "Realtek", "ip": []}]
    sys.modules.pop("winclean.backend.windows", None)


def test_api_day5_pages(env):
    from winclean.gui.api import Api
    be, E, bk = env
    api = Api(be, bk)
    for key, n in (("sysrepair", 7), ("leftovers", 3)):
        items = api.scan(key)["items"]
        ids = [x["id"] for x in items if x["selected"]]
        assert len(ids) == n and api.fix(key, ids)["done"] == n
    rep = api.boot_report()
    assert rep["last_s"] == 66.8 and rep["items"]
    wc = next(x for x in rep["items"] if x["title"] == "WeChat")
    assert api.set_startup(wc["id"], False)["enabled"] is False  # 开机速度页里直接禁用
    assert all(x["title"] != "WeChat" for x in api.boot_report()["items"])
    r = api.disk_scan("C:\\", 100)
    x = api.disk_recycle([r["big"][0]["path"]])
    assert x["size"] == r["size"] - x["freed"] and x["files"] == r["files"] - 1


def test_tweaks_toggle_and_restore(env):
    from winclean.modules.tweaks import Tweaks, CLASSIC_MENU, CDM
    be, E, bk = env
    data = os.path.join(bk, "..", "data")
    t = Tweaks(be, data)
    items = {x["id"]: x for x in t.list()}
    assert "classic_menu" in items and not any(x["on"] for x in items.values())
    # 打开：记原值、写备份
    r = t.set_many([i for i in items if i != "show_ext"], True, bk)
    assert r["done"] == len(items) - 1 and not r["errors"]
    assert be.reg_get(CDM, "SystemPaneSuggestionsEnabled") == 0
    assert be.reg_get(CLASSIC_MENU, "") == ""
    assert all(x["on"] for x in t.list() if x["id"] != "show_ext")
    assert len(glob.glob(os.path.join(bk, "*.json"))) == 1  # 一次批量修改只留一份备份
    # 再开一次不会冲掉原值
    t.set("adid", False)
    t.set("adid", True)
    t.set("adid", True)
    # 关掉：原来是 1 的改回 1，原来没有的删掉，新建的空键删掉
    r = t.set_many([i for i in items if i != "show_ext"], False)
    assert not r["errors"]
    assert be.reg_get(CDM, "SystemPaneSuggestionsEnabled") == 1
    assert be.reg_get(CDM, "SubscribedContent-338393Enabled") is None
    assert be.reg_get("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\AdvertisingInfo", "Enabled") == 1
    assert not be.reg_key_exists(CLASSIC_MENU.rsplit("\\", 1)[0])
    assert not be.reg_key_exists("HKCU\\Software\\Policies\\Microsoft\\Windows\\Explorer")
    # 没有原值记录时按 Windows 默认改回（显示扩展名默认是隐藏）
    t.set("show_ext", True)
    os.remove(t.state_path)
    t.set("show_ext", False)
    assert be.reg_get("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced", "HideFileExt") == 1
    # Win10 不显示 Win11 专用开关
    be.reg_set("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "CurrentBuildNumber", 1, "19045")
    assert "classic_menu" not in {x["id"] for x in t.list()}


def test_tweaks_admin_only_value_is_optional(env, monkeypatch):
    from winclean.modules.tweaks import Tweaks
    be, E, bk = env
    orig = be.reg_set

    def guarded(key, name, typ, data):
        if "\\Policies\\" in key:
            raise PermissionError("denied")
        return orig(key, name, typ, data)
    monkeypatch.setattr(be, "reg_set", guarded)
    t = Tweaks(be, os.path.join(bk, "d"))
    r = t.set("bing", True)
    assert r["ok"] and r["on"] and "管理员" in r["msg"]
    r = t.set("adid", True)
    assert r["ok"]


def test_fixtools_actions(env):
    from winclean.modules.fixtools import FixTools
    be, E, bk = env
    f = FixTools(be, os.path.join(bk, "d"))
    ex = be.expand("%LOCALAPPDATA%") + "\\Microsoft\\Windows\\Explorer"
    r = f.run("icon_cache")
    assert r["ok"] and r["freed"] > 0 and f"{E['fixtools']['icon_files']} 个" in r["msg"]
    assert not be.exists(ex + "\\iconcache_32.db") and be.exists(ex + "\\thumbcache_256.db")
    assert be.net["explorer_running"] and "taskkill explorer" in be.net["log"]
    # 被占用的文件跳过，资源管理器照样重新启动
    p = be.host_path(ex + "\\thumbcache_256.db")
    if os.name == "nt":  # Windows：文件开着就删不掉（和资源管理器占着缓存一样）
        held = open(p, "rb")
    else:                # Linux：目录只读，删不掉
        os.chmod(os.path.dirname(p), 0o500)
    try:
        r = f.run("thumb_cache")
    finally:
        held.close() if os.name == "nt" else os.chmod(os.path.dirname(p), 0o700)
    assert r["ok"] and "被占用" in r["msg"] and be.net["explorer_running"]
    assert f.run("thumb_cache")["ok"] and not be.exists(ex + "\\thumbcache_256.db")
    # 重置更新：改名不删，服务停了又启动，可以改回
    r = f.run("wu_reset")
    assert r["ok"]
    win = os.listdir(be.host_path("C:\\Windows"))
    assert "SoftwareDistribution" not in win and any(n.startswith("SoftwareDistribution.bak-") for n in win)
    assert any(n.startswith("catroot2.bak-") for n in os.listdir(be.host_path("C:\\Windows\\System32")))
    assert not be.net["stopped_services"]
    assert next(a for a in f.list() if a["id"] == "wu_reset")["can_undo"]
    _touch_new = be.host_path("C:\\Windows\\SoftwareDistribution\\DataStore\\new.edb")
    os.makedirs(os.path.dirname(_touch_new))
    open(_touch_new, "w").write("new")
    r = f.undo("wu_reset")
    assert r["ok"]
    assert be.exists("C:\\Windows\\SoftwareDistribution\\Download\\abc\\update.cab")
    assert be.exists("C:\\Windows\\System32\\catroot2\\edb.log")
    assert not f.list()[2]["can_undo"] and f.undo("wu_reset")["ok"] is False
    # 商店缓存、还原点
    assert f.run("store_reset")["ok"]
    assert not os.listdir(be.host_path(be.expand("%LOCALAPPDATA%\\Packages\\Microsoft.WindowsStore_8wekyb3d8bbwe\\LocalCache")))
    assert f.run("restore_point")["ok"] and be.net["restore_points"]
    be.net["restore_point_fail"] = "系统保护没有打开"
    r = f.restore_point("x")
    assert not r["ok"] and "系统保护" in r["msg"]
    assert f.run("nope")["ok"] is False


def test_fixtools_wu_reset_rolls_back_on_failure(env, monkeypatch):
    from winclean.modules.fixtools import FixTools
    be, E, bk = env
    f = FixTools(be, os.path.join(bk, "d"))
    orig = be.rename_path
    calls = []

    def bad(p, n):
        calls.append(p)
        if "catroot2" in p and len(calls) == 2:
            raise PermissionError("in use")
        return orig(p, n)
    monkeypatch.setattr(be, "rename_path", bad)
    r = f.run("wu_reset")
    assert not r["ok"] and "管理员" in r["msg"]
    assert be.exists("C:\\Windows\\SoftwareDistribution\\Download\\abc\\update.cab")  # 已改名的改回来了
    assert not be.net["stopped_services"]


def test_api_batch3(env):
    from winclean.gui.api import Api
    be, E, bk = env
    api = Api(be, bk)
    tl = api.tweaks_list()
    assert tl["groups"][0] == "去广告" and len(tl["items"]) == 15 and tl["recall"]
    assert api.tweak_set("adid", True)["on"] and api.tweak_set("adid", False)["on"] is False
    assert api.tweak_set_many(["lockscreen", "tips"], True)["done"] == 2
    assert [a["id"] for a in api.fixtools_list()][:2] == ["icon_cache", "thumb_cache"]
    assert api.fixtool_run("wu_reset")["ok"] and api.fixtool_undo("wu_reset")["ok"]
    api.checkup()
    r = api.fix_all(restore_point=True)
    assert r["restore_point"]["ok"] and be.net["restore_points"] == ["拂尘一键修复前"]
    # 旧的更新文件夹在垃圾清理里出现（默认不勾选）
    api.fixtool_run("wu_reset")
    for p in glob.glob(be.host_path("C:\\Windows") + "/SoftwareDistribution.bak-*/**/*", recursive=True):
        os.utime(p, (1, 1))
    j = api.scan("junk")["items"]
    old = [x for x in j if x["category"] == "重置更新留下的旧文件夹"]
    assert old and not any(x["selected"] for x in old)


def test_batch4_taskbar_copilot_and_reverted(env, monkeypatch):
    from winclean.modules.tweaks import Tweaks, ADV
    from winclean.modules.checkup import run_checkup
    be, E, bk = env
    data = os.path.join(bk, "d")
    t = Tweaks(be, data)
    assert t.has_recall()
    ids = {x["id"]: x for x in t.list()}
    assert {"taskbar_widgets", "taskbar_copilot", "taskbar_left", "copilot_off"} <= set(ids)
    assert t.set("taskbar_left", True)["on"] and be.reg_get(ADV, "TaskbarAl") == 0
    assert t.set("copilot_off", True)["on"]
    # 系统保护的设置写不进去：如实提示去哪里手动关
    orig = be.reg_set
    monkeypatch.setattr(be, "reg_set", lambda k, n, ty, d: (_ for _ in ()).throw(PermissionError("x"))
                        if n == "TaskbarDa" else orig(k, n, ty, d))
    r = t.set("taskbar_widgets", True)
    assert not r["ok"] and "个性化" in r["msg"] and not r["on"]
    monkeypatch.setattr(be, "reg_set", orig)
    # 没有改动时体检不提示
    assert not any(i.key == "tweaks" for i in run_checkup(be, data_dir=data).items)
    # 模拟大更新把开关改回
    be.reg_set(ADV, "TaskbarAl", 4, 1)
    assert t.reverted() == ["任务栏图标靠左"]
    it = next(i for i in run_checkup(be, data_dir=data).items if i.key == "tweaks")
    assert it.level == "warn" and it.deduct == 0 and "任务栏图标靠左" in it.text
    # 关掉 Copilot 开关：策略值删掉，新建的空键也删掉
    assert t.set("copilot_off", False)["ok"]
    assert not be.reg_key_exists("HKCU\\Software\\Policies\\Microsoft\\Windows\\WindowsCopilot")
    # 没有 Recall 的电脑不提示
    shutil.rmtree(be.host_path("C:\\Windows\\SystemApps"))
    assert not t.has_recall()


def test_api_fix_with_restore_point(env):
    from winclean.gui.api import Api
    be, E, bk = env
    api = Api(be, bk)
    items = api.scan("sysrepair")["items"]
    r = api.fix("sysrepair", [x["id"] for x in items if x["selected"]], None, True)
    assert r["done"] == E["sysrepair"]["selected"] and r["restore_point"]["ok"]
    assert be.net["restore_points"] == ["拂尘修复前"]
    be.net["restore_point_fail"] = "系统保护没有打开"
    items = api.scan("registry")["items"]
    r = api.fix("registry", [x["id"] for x in items if x["selected"]], None, True)
    assert not r["restore_point"]["ok"] and r["done"] > 0  # 还原点建不成照样修
    items = api.scan("junk")["items"]
    assert "restore_point" not in api.fix("junk", [items[0]["id"]])


def test_slimdown_page(env):
    from winclean.modules.slimdown import SlimDown
    from winclean.gui.api import Api
    be, E, bk = env
    data = os.path.join(bk, "d")
    sd = SlimDown(be, data)
    r = sd.report()
    it = {i["id"]: i for i in r["items"]}
    assert r["total"] > r["free"] > 0
    assert it["hib"]["size"] == 12 * 1024 ** 2 and [a[0] for a in it["hib"]["actions"]] == ["hib_reduced", "hib_off"]
    assert it["comp"]["state"] == "还没有分析" and it["reserved"]["actions"] == [] and "已打开" in it["reserved"]["state"]
    # 压缩 → 关闭 → 重新打开时回到关闭前的“压缩”状态
    x = sd.act("hib_reduced")
    assert x["ok"] and x["freed"] > 0 and be.hibernate_info()["type"] == "reduced"
    x = sd.act("hib_off")
    assert x["ok"] and not be.exists("C:\\hiberfil.sys") and "快速启动" in x["msg"]
    assert [a[0] for a in {i["id"]: i for i in sd.report()["items"]}["hib"]["actions"]] == ["hib_on"]
    assert sd.act("hib_on")["ok"] and be.hibernate_info() ["type"] == "reduced"
    assert {i["id"]: i for i in sd.report()["items"]}["hib"]["actions"][0][0] == "hib_off"
    # 组件存储：先分析，再清理（不可改回）
    x = sd.act("comp_analyze")
    assert x["ok"] and "3 个" in x["msg"]
    c = {i["id"]: i for i in sd.report()["items"]}["comp"]
    assert c["irreversible"] and c["actions"][0][0] == "comp_clean" and c["size"] == 7_800_000_000
    x = sd.act("comp_clean")
    assert x["ok"] and x["freed"] > 0 and "dism /StartComponentCleanup" in be.net["log"]
    assert {i["id"]: i for i in sd.report()["items"]}["comp"]["actions"] == []
    # 没有管理员权限：DISM 读不到
    be.net["component_store"] = {}
    assert sd.act("comp_analyze")["ok"] is False
    assert sd.act("nope")["ok"] is False
    # 存储感知、传递优化开关在瘦身页，不在去广告页
    api = Api(be, bk)
    sr = api.slim_report()
    assert {s["id"] for s in sr["switches"]} == {"storage_sense", "delivery_lan"}
    assert not any(t["group"] == "存储" for t in api.tweaks_list()["items"])
    assert api.tweak_set("storage_sense", True)["on"] and api.tweak_set("delivery_lan", True)["on"]
    assert api.tweak_set("storage_sense", False)["on"] is False
    assert not be.reg_key_exists("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\StorageSense")


def test_windows_dism_parsers():
    import sys, types
    fake = types.ModuleType("winreg")
    for n in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE", "HKEY_CLASSES_ROOT", "HKEY_USERS", "HKEY_CURRENT_CONFIG",
              "KEY_READ", "KEY_WRITE", "KEY_ALL_ACCESS", "KEY_WOW64_64KEY", "KEY_SET_VALUE", "KEY_QUERY_VALUE",
              "KEY_ENUMERATE_SUB_KEYS"):
        setattr(fake, n, 1)
    had = "winreg" in sys.modules
    sys.modules.setdefault("winreg", fake)
    sys.modules.pop("winclean.backend.windows", None)
    try:
        from winclean.backend import windows as w
        en = """Component Store (WinSxS) information:

Windows Explorer Reported Size of Component Store : 9.12 GB

Actual Size of Component Store : 7.53 GB

    Shared with Windows : 5.80 GB
    Backups and Disabled Features : 1.61 GB
    Cache and Temporary Data :  120.34 MB

Date of Last Cleanup : 2026-11-02 10:12:44

Number of Reclaimable Packages : 2
Component Store Cleanup Recommended : Yes
The operation completed successfully."""
        r = w.parse_component_store(en)
        assert r == {"size": int(7.53 * 1024 ** 3), "reclaimable": 2, "recommended": True}
        zh = "组件存储的实际大小 : 6.1 GB\n可回收的程序包数 : 0\n建议使用组件存储清理 : 否\n"
        assert w.parse_component_store(zh) == {"size": int(6.1 * 1024 ** 3), "reclaimable": 0, "recommended": False}
        assert w.parse_component_store("Error: 740 Elevated permissions are required") == {}
        assert w.parse_reserved_storage("Reserved storage is enabled.\nThe operation completed successfully.") == "enabled"
        assert w.parse_reserved_storage("Reserved storage is disabled.") == "disabled"
        assert w.parse_reserved_storage("") == ""
    finally:
        sys.modules.pop("winclean.backend.windows", None)
        if not had:
            sys.modules.pop("winreg", None)


def test_real_machine_false_positives(env):
    """2026-12-28 在真 Windows 上扫出来的误报，逐条防回归。"""
    from winclean.modules.startup import _looks_random
    from winclean.common import path_exists
    from winclean.modules.sysrepair import SystemRepair
    from winclean.modules.leftovers import LeftoverFinder
    from winclean.modules.junk import JunkCleaner, RULES
    be, E, bk = env
    # 1. 启动项“随机文件名”：正常的驼峰程序名不算，乱码才算
    for ok in ("SecurityHealthSystray", "RtkAudUService64", "MicrosoftEdgeUpdateCore", "OneDriveLauncher",
               "AgentActivationRuntimeStarter", "SangforPromoteService", "ForensiTAppxService", "MpDefenderCoreService"):
        assert not _looks_random(ok), ok
    for bad in ("xkqjzvbtnp", "a8f3k2m9x1q7", "3f9a1c0e7b2d4a6f"):
        assert _looks_random(bad), bad
    # 2. 路径省略 .exe；32 位记录里的 System32 其实在 SysWOW64
    _touch_p = be.host_path("C:\\Windows\\System32\\perfmon.exe")
    os.makedirs(os.path.dirname(_touch_p), exist_ok=True)
    open(_touch_p, "wb").write(b"MZ perfmon real")
    assert path_exists(be, "C:\\Windows\\System32\\perfmon") is True
    wow = be.host_path("C:\\Windows\\SysWOW64\\CTL3D32.DLL")
    os.makedirs(os.path.dirname(wow), exist_ok=True)
    open(wow, "wb").write(b"MZ ctl3d wow")
    assert path_exists(be, "C:\\WINDOWS\\system32\\CTL3D32.DLL") is True
    assert path_exists(be, "C:\\WINDOWS\\system32\\NoSuchThing.DLL") is False
    # 3. 资源管理器自己建的 OpenWithProgids / ShellEx 键不算“打开方式被覆盖”
    titles_before = {f.title for f in SystemRepair(be).scan()}
    be.reg_set("HKCU\\Software\\Classes\\.cmd\\OpenWithProgids", "cmdfile", 0, b"")
    be.reg_set("HKCU\\Software\\Classes\\lnkfile\\ShellEx\\x", "", 1, "{00000000-0000-0000-0000-000000000000}")
    assert {f.title for f in SystemRepair(be).scan()} == titles_before
    # 4. 厂商文件夹：同厂商的软件装在别的盘，C 盘的同名文件夹不当残留；带 DLL 的文件夹当程序目录
    be.reg_set("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\WeMeetX", "DisplayName", 1, "腾讯会议")
    be.reg_set("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\WeMeetX", "UninstallString", 1,
               '"D:\\Program Files (x86)\\Tencent\\WeMeet\\uninst.exe"')
    old = time.time() - 400 * 86400
    for wp, data in (("C:\\Program Files\\Tencent\\readme.txt", b"tencent vendor dir"),
                     ("C:\\Program Files (x86)\\MailPlug\\plug.dll", b"MZ mail plug dll")):
        hp = be.host_path(wp)
        os.makedirs(os.path.dirname(hp), exist_ok=True)
        open(hp, "wb").write(data)
        os.utime(hp, (old, old))
    lf = {f.title.split("（")[0]: f for f in LeftoverFinder(be).scan() if f.extra.get("kind") == "dir"}
    assert "Tencent" not in lf
    assert "MailPlug" in lf and not lf["MailPlug"].selected and lf["MailPlug"].risk == "high"
    # 5. MEMORY.DMP 只看 C:\Windows 这一层，不能把整个 Windows 目录翻一遍
    rule = next(r for r in RULES if r.pattern == "MEMORY.DMP")
    assert rule.recursive is False
    deep = be.host_path("C:\\Windows\\Sub\\MEMORY.DMP")
    os.makedirs(os.path.dirname(deep), exist_ok=True)
    open(deep, "wb").write(b"deep dump")
    assert not any(fp.endswith(os.path.join("Sub", "MEMORY.DMP")) for fp, _ in JunkCleaner(be)._files(rule))


def test_old_data_folder_kept_after_rename(tmp_path):
    """改名为“拂尘”后，旧版“净盾数据”里的备份要接着能用，不能丢。"""
    from winclean.gui.api import data_dir_in
    old = tmp_path / "净盾数据" / "备份"
    old.mkdir(parents=True)
    (old / "a.json").write_text("{}", encoding="utf-8")
    d = data_dir_in(str(tmp_path))
    assert d.endswith("拂尘数据") and os.path.isfile(os.path.join(d, "备份", "a.json"))
    assert not (tmp_path / "净盾数据").exists()
    # 两个都在时用新的，旧的不动
    (tmp_path / "净盾数据").mkdir()
    assert data_dir_in(str(tmp_path)).endswith("拂尘数据") and (tmp_path / "净盾数据").exists()
    # 全新：直接是新名字
    assert data_dir_in(str(tmp_path / "new")).endswith("拂尘数据")


def test_brand_name_everywhere():
    """界面、窗口标题、exe 信息都用新名字，旧名字和“卫士”字样都不再出现。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("winclean/gui/web/index.html", "winclean/gui/web/app.js", "winclean/gui/app.py",
                "packaging/version_info.txt", "packaging/fuchen.spec", "winclean/i18n/zh.json", "winclean/i18n/en.json"):
        if not os.path.exists(os.path.join(root, rel)):
            continue
        txt = open(os.path.join(root, rel), encoding="utf-8").read()
        assert "净盾" not in txt and "卫士" not in txt, rel
    import json
    assert json.load(open(os.path.join(root, "winclean/i18n/zh.json"), encoding="utf-8"))["html.title"] == "拂尘"
    assert 'data-t="html.title"' in open(os.path.join(root, "winclean/gui/web/index.html"), encoding="utf-8").read()


def test_progress_reports_percent_and_detail(tmp_path):
    """每个扫描/修复都要报百分比、正在做哪一步、正在看哪一项；百分比只往前走，最后到头。"""
    import threading
    from winclean import progress as P
    from winclean.gui.api import Api
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    api = Api(be, str(tmp_path / "data"))
    for name, args in [("checkup", ()), ("scan", ("registry",)), ("scan", ("junk",)), ("scan", ("leftovers",)),
                       ("scan", ("network",)), ("scan", ("startup",)), ("fix", ("registry", list(range(5))))]:
        if name == "fix":
            api.scan("registry")
        api.progress_reset(name)  # 界面也是先清零再开始取进度
        seen, stop = [], threading.Event()

        def poll():
            while not stop.is_set():
                seen.append(api.progress())
                time.sleep(0.002)
        th = threading.Thread(target=poll)
        th.start()
        getattr(api, name)(*args)
        stop.set()
        th.join()
        snap = P.snapshot()
        pcts = [s["pct"] for s in seen]
        assert pcts == sorted(pcts), (name, args, pcts[:50])
        assert snap["pct"] >= 95, (name, args, snap)
        assert any(s["text"] for s in seen) or snap["text"], (name, args)
        assert any(s["detail"] for s in seen) or snap["detail"], (name, args)


def test_progress_nesting_and_slow_steps():
    from winclean import progress as P
    P.reset("x")
    got = []
    for a in P.track(range(4), "外层"):
        for b in P.track(range(5)):
            got.append(P.snapshot()["pct"])
    assert got == sorted(got) and got[0] == 0 and 70 <= got[-1] < 100
    assert P.snapshot()["pct"] == 99  # 到头只显示 99，“完成”由界面在真正返回后显示 100
    # 不知道进度的慢操作：按预计时间往前走，不会停住
    P.reset("y")

    class FakeBe:
        def create_restore_point(self, d):
            t0 = time.time()
            vals = []
            while time.time() - t0 < 0.3:
                vals.append(P.snapshot()["pct"])
                time.sleep(0.02)
            return vals
    vals = P.Watched(FakeBe()).create_restore_point("d")
    assert P.snapshot()["detail"].startswith("正在创建系统还原点")
    assert vals[-1] >= vals[0]


def test_dupimage_no_false_duplicates(tmp_path):
    """真机上发现的误判：同一模板换了标题、连拍里人动了一下、同款不同颜色、A 像 B 像 C 串成一组。
    这些都不能被当成“完全相同”默认删除。真正的副本（缩小、重压缩、转 PNG、加小水印）照样要认出来。"""
    from PIL import Image, ImageDraw, ImageFilter
    import numpy as np
    rng = np.random.default_rng(7)

    def scene(seed):
        r = np.random.default_rng(seed)
        a = (r.random((12, 9, 3)) * 255).astype("uint8")
        return Image.fromarray(a).resize((540, 720), Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))

    d = tmp_path
    # 1. 同一模板，不同标题（用不同的粗笔画模拟不同的字）
    bg = scene(1)
    for k in range(4):
        im = bg.copy()
        dr = ImageDraw.Draw(im)
        r = np.random.default_rng(100 + k)
        for _ in range(14):
            x, y = int(r.integers(80, 440)), int(r.integers(300, 360))
            dr.rectangle([x, y, x + int(r.integers(8, 30)), y + int(r.integers(8, 30))], fill=(250, 230, 160))
        im.save(d / f"cover{k}.jpg", quality=90)
    # 2. 连拍：人（深色块）挪了一点
    base = scene(2)
    for k, dx in enumerate((0, 25, 50)):
        im = base.copy()
        ImageDraw.Draw(im).rectangle([200 + dx, 250, 300 + dx, 600], fill=(30, 30, 40))
        im.save(d / f"burst{k}.jpg", quality=90)
    # 3. 同款不同颜色
    for k, col in enumerate(((200, 20, 20), (20, 20, 20))):
        im = Image.new("RGB", (450, 268), "white")
        ImageDraw.Draw(im).rounded_rectangle([180, 30, 270, 240], 20, fill=col)
        im.save(d / f"bottle{k}.jpg", quality=90)
    # 4. 真正的副本
    orig = scene(3)
    orig.save(d / "photo.jpg", quality=92)
    orig.resize((270, 360)).save(d / "photo_small.jpg", quality=85)
    orig.save(d / "photo_q30.jpg", quality=30)
    orig.save(d / "photo.png")
    wm = orig.copy()
    ImageDraw.Draw(wm).text((440, 690), "@weixin", fill="white")
    wm.save(d / "photo_mark.jpg", quality=90)

    groups = dupimage.find_similar([str(d)])
    same = {os.path.basename(p) for g in groups for p in g.same}
    keeps = {os.path.basename(g.keep) for g in groups}
    assert not any(n.startswith(("cover", "burst", "bottle")) for n in same), same
    assert {"photo_small.jpg", "photo_q30.jpg", "photo.png", "photo_mark.jpg"} | {"photo.jpg"} == \
        (same | keeps) & {"photo.jpg", "photo_small.jpg", "photo_q30.jpg", "photo.png", "photo_mark.jpg"}
    # 红瓶子和黑瓶子连“相似”都不算
    assert not any({"bottle0.jpg", "bottle1.jpg"} <= {os.path.basename(i.path) for i in g.images} for g in groups)
    # 不串联：同组任意两张都直接相似
    for g in groups:
        for a in g.images:
            for b in g.images:
                if a is not b:
                    assert dupimage.hamming(a.ph, b.ph) <= 10


def test_disk_size_counts_real_usage(tmp_path):
    """磁盘分析按真正占用的空间算：仅在线的云文件（OneDrive）不占本机空间；Windows 上稀疏文件按实际占用。"""
    from types import SimpleNamespace
    from winclean.modules.diskspace import on_disk_size
    from winclean.common import make_sparse
    cloud = SimpleNamespace(st_size=3 * 2**30, st_file_attributes=0x400000)
    assert on_disk_size("x", cloud) == 0
    plain = SimpleNamespace(st_size=12345, st_file_attributes=0x20)
    assert on_disk_size("x", plain) == 12345
    if os.name == "nt":
        p = tmp_path / "sparse.bin"
        with open(p, "wb") as f:
            make_sparse(f, 2 * 2**30)
        st = os.stat(p)
        assert st.st_size == 2 * 2**30 and on_disk_size(str(p), st) < 2**20


def test_gui_exits_when_window_closes():
    """窗口关掉后进程必须退出（真机上发现：关了窗口进程还在，exe 被占用）。"""
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "winclean", "gui", "app.py"), encoding="utf-8").read()
    i = src.rindex("webview.start(")
    assert "finally:" in src[i:] and "os._exit(0)" in src[i:] and "api.stop()" in src[i:]
    # 扫描还在跑时 webview.start() 不返回：必须挂在窗口“已关闭”事件上直接退出
    assert "win.events.closed += _quit" in src and "os._exit(0)" in src[src.index("def _quit"):i]



def _img_set(d, n_scenes=40, copies=3):
    """n_scenes 个不同画面，每个再存几份缩小/重压缩的副本。"""
    from PIL import Image, ImageFilter
    import numpy as np
    os.makedirs(d, exist_ok=True)
    for s in range(n_scenes):
        r = np.random.default_rng(1000 + s)
        im = Image.fromarray((r.random((12, 9, 3)) * 255).astype("uint8")).resize((360, 480), Image.BICUBIC)
        im = im.filter(ImageFilter.GaussianBlur(4))
        im.save(os.path.join(d, f"s{s}.jpg"), quality=92)
        for c in range(copies - 1):
            im.resize((180 + 30 * c, 240 + 40 * c)).save(os.path.join(d, f"s{s}_c{c}.jpg"), quality=60)


def test_img_scan_shows_groups_while_scanning_and_stops_at_once(tmp_path, monkeypatch):
    """相似图片：扫描途中就能取到已找到的组；按停止 1 秒内停下，并返回停止前找到的组。"""
    import time as _t
    from winclean.modules import dupimage
    from winclean.gui.api import Api
    from winclean.backend.sim import SimBackend
    be = SimBackend(str(tmp_path / "sim"))
    d = "C:\\测试图片"
    _img_set(be.host_path(d), 40, 3)
    real = dupimage.hash_image
    monkeypatch.setattr(dupimage, "hash_image", lambda p: (_t.sleep(0.25), real(p))[1])  # 模拟慢盘：120 张约 4 秒
    api = Api(be, data_dir=str(tmp_path / "data"))
    res, seen = {}, []
    th = threading.Thread(target=lambda: res.update(r=api.img_scan([d])))
    th.start()
    t0 = _t.time()
    while _t.time() - t0 < 20 and not seen:
        _t.sleep(0.2)
        seen += api.img_live()["groups"]
    assert seen, "扫描途中应该已经能看到找到的组"
    assert seen[0]["images"][0]["thumb"].startswith("data:image/jpeg")
    assert api.progress()["stoppable"]
    t1 = _t.time()
    api.stop()
    th.join(10)
    assert not th.is_alive() and _t.time() - t1 < 1.5, "按停止后要马上停"
    r = res["r"]
    assert r["stopped"] and 0 < len(r["groups"]) < 40
    assert all(len(g["images"]) >= 2 for g in r["groups"])


def test_img_scan_full_result_and_streaming_agree(tmp_path):
    """不停止时：边扫边出的组和最后整理好的结果一致（40 个画面，每个 3 张完全相同）。"""
    from winclean.modules import dupimage
    d = str(tmp_path / "pics")
    _img_set(d, 40, 3)
    live = dupimage.Live()
    groups = dupimage.find_similar([d], live=live)
    assert len(groups) == 40 and all(len(g.images) == 3 and g.kind == "same" for g in groups)
    assert sorted(sorted(i.path for i in g.images) for g in live.result()) == \
        sorted(sorted(i.path for i in g.images) for g in groups)


def test_scans_stop_at_once_but_fixes_do_not(tmp_path):
    """按停止：扫描（垃圾、注册表、体检……）马上停，界面不刷新；修复、删除不让半路停。"""
    from winclean import progress as _P
    from winclean.gui.api import Api
    from winclean.backend.sim import SimBackend
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    api = Api(be, data_dir=str(tmp_path / "data"))
    real_note = _P.note
    calls = {"n": 0}

    def note(t):
        calls["n"] += 1
        if calls["n"] == 5:
            api.stop()  # 扫到一半用户按了停止
        real_note(t)
    _P.note = note
    try:
        for key in ("junk", "registry", "leftovers"):
            calls["n"] = 0
            assert api.scan(key) == {"stopped": True}, key
        calls["n"] = 0
        assert api.checkup() == {"stopped": True}
        # 修复不响应停止：照样做完
        r = api.scan("junk")
        calls["n"] = 0
        fixed = api.fix("junk", [i for i, x in enumerate(r["items"])])
        assert "stopped" not in fixed and fixed["freed"] > 0
    finally:
        _P.note = real_note
    assert not api.progress()["stoppable"]


def test_dup_and_disk_scan_stop_at_once(tmp_path):
    """重复文件、磁盘分析：扫到一半按停止也要马上停。"""
    import time as _t
    from winclean.gui.api import Api
    be = SimBackend(str(tmp_path / "sim"))
    root = be.host_path("C:\\很多文件")
    for i in range(3000):
        sub = os.path.join(root, f"d{i // 100}")
        os.makedirs(sub, exist_ok=True)
        with open(os.path.join(sub, f"f{i}.txt"), "wb") as f:
            f.write(b"x" * (2000 + i % 7))
    api = Api(be, data_dir=str(tmp_path / "data"))
    from winclean import progress as _P
    real = _P.note
    for call in (lambda: api.dup_scan(["C:\\很多文件"]), lambda: api.disk_scan("C:\\很多文件", 1)):
        n = {"k": 0}

        def note(t):
            n["k"] += 1
            if n["k"] == 30:
                api.stop()
            real(t)
        _P.note = note
        try:
            t0 = _t.time()
            assert call() == {"stopped": True}
            assert _t.time() - t0 < 5
        finally:
            _P.note = real



def test_reveal_in_folder_and_open_image(tmp_path):
    """“打开所在文件夹”：文件在就打开资源管理器并选中；不在了就提示。双击看大图只允许图片。"""
    from winclean.gui.api import Api
    be, _ = build(str(tmp_path / "sim"))
    api = Api(be, data_dir=str(tmp_path / "data"))
    junk = api.scan("junk")["items"]
    assert junk and all(i["reveal"] and i["reveal"]["inside"] for i in junk)
    left = [i for i in api.scan("leftovers")["items"] if i["extra"].get("kind") == "dir"]
    assert left and all(i["reveal"]["path"] == i["target"] for i in left)
    p = junk[0]["reveal"]["path"]
    assert api.reveal(p, True) == {"ok": True} and be.net["log"][-1] == f"explorer open {p}"
    pic = "C:\\测试\\a.jpg"
    os.makedirs(os.path.dirname(be.host_path(pic)), exist_ok=True)
    from PIL import Image
    Image.new("RGB", (8, 8)).save(be.host_path(pic))
    assert api.reveal(pic) == {"ok": True} and be.net["log"][-1] == f"explorer /select, {pic}"
    assert api.open_image(pic) == {"ok": True}
    gone = api.reveal("C:\\测试\\没有了.jpg")
    assert not gone["ok"] and "不在原位置" in gone["msg"]
    exe = "C:\\测试\\x.exe"
    open(be.host_path(exe), "wb").close()
    assert not api.open_image(exe)["ok"]  # 不会误打开程序


def test_dead_proxy_repointed_to_running_proxy(tmp_path):
    """系统代理指向的端口没人了（换了代理软件、升级后端口变了），但本机 7897 有代理在跑：
    修复时改指向 7897（代理马上能用），而不是关掉代理；本机没有代理在跑才恢复直连。"""
    from winclean.backend.base import REG_SZ
    from winclean.modules.network import IS_KEY
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    be.reg_set(IS_KEY, "ProxyServer", REG_SZ, "127.0.0.1:7890")
    be.net["listening_ports"] = [7897]
    nr = NetworkRepair(be)
    f = next(x for x in nr.scan() if x.value == "ProxyEnable")
    assert f.category == "失效代理" and f.selected
    assert f.extra["alt"] == "127.0.0.1:7897" and "改指向" in f.detail
    r = nr.fix([f], str(tmp_path / "bk"))
    vals = be.reg_values(IS_KEY)
    assert vals["ProxyServer"][1] == "127.0.0.1:7897" and vals["ProxyEnable"][1] == 1
    assert any("改指向" in s for s in r["steps"])
    # 备份里有原来的 ProxyServer，能还原
    restore_backup(be, os.path.splitext(r["backup"])[0] + ".json")
    assert be.reg_values(IS_KEY)["ProxyServer"][1] == "127.0.0.1:7890"
    # 本机没有代理在跑：照旧关闭代理
    be.net["listening_ports"] = []
    f = next(x for x in nr.scan() if x.value == "ProxyEnable")
    assert "alt" not in f.extra and "恢复直连" in f.detail
    nr.fix([f], str(tmp_path / "bk2"))
    assert be.reg_values(IS_KEY)["ProxyEnable"][1] == 0


def test_http_proxy_probe_tells_proxy_from_other_programs():
    """端口开着不一定是代理：要对 CONNECT 回 200/407 才算。"""
    import socket
    from winclean.common import http_proxy_ok

    def server(reply):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(5)

        def run():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                c.recv(1024)
                c.sendall(reply)
                c.close()
        threading.Thread(target=run, daemon=True).start()
        return s, s.getsockname()[1]
    p1, proxy = server(b"HTTP/1.1 200 Connection established\r\n\r\n")
    p2, web = server(b"HTTP/1.1 400 Bad Request\r\n\r\n")
    p3, other = server(b"\x00\x01mysql")
    try:
        assert http_proxy_ok("127.0.0.1", proxy)
        assert not http_proxy_ok("127.0.0.1", web)
        assert not http_proxy_ok("127.0.0.1", other)
        free = socket.socket(); free.bind(("127.0.0.1", 0)); port = free.getsockname()[1]; free.close()
        assert not http_proxy_ok("127.0.0.1", port, timeout=0.5)
    finally:
        for s in (p1, p2, p3):
            s.close()


def test_split_uninstall_command():
    from winclean.modules.uninstaller import split_cmd, msi_fix
    assert split_cmd('"C:\\Program Files\\A B\\uninst.exe" /S') == ("C:\\Program Files\\A B\\uninst.exe", "/S")
    assert split_cmd("C:\\Program Files\\A B\\uninst.exe /S /x") == ("C:\\Program Files\\A B\\uninst.exe", "/S /x")
    assert split_cmd("MsiExec.exe /X{1-2}") == ("MsiExec.exe", "/X{1-2}")
    assert msi_fix("MsiExec.exe /I{AB-12}") == "MsiExec.exe /X{AB-12}"
    assert msi_fix("MsiExec.exe /X{AB-12}") == "MsiExec.exe /X{AB-12}"


def _soft_env(tmp_path):
    from winclean.backend.base import REG_SZ, REG_DWORD
    from winclean.gui.api import Api
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    U = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    k = f"{U}\\SuperEditor"
    for n, v in (("DisplayName", "SuperEditor 超级编辑器 (3.2.1)"), ("Publisher", "Super Soft"),
                 ("DisplayVersion", "3.2.1"), ("InstallLocation", "C:\\Program Files\\SuperEditor"),
                 ("UninstallString", '"C:\\Program Files\\SuperEditor\\uninst.exe" /S')):
        be.reg_set(k, n, REG_SZ, v)
    be.reg_set(k, "EstimatedSize", REG_DWORD, 2048)
    be.reg_set(k, "InstallDate", REG_SZ, "20260301")
    for f in ("SuperEditor\\editor.exe", "SuperEditor\\uninst.exe", "SuperEditor\\plugins\\readme.txt"):
        p = be.host_path("C:\\Program Files\\" + f)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(b"MZ")
    st = be.host_path(be.expand("%APPDATA%\\SuperEditor\\settings.ini"))
    os.makedirs(os.path.dirname(st), exist_ok=True)
    open(st, "w").write("x=1")
    be.reg_set("HKCU\\Software\\SuperEditor", "Theme", REG_SZ, "dark")
    # 一个跟它无关的孤儿文件夹：不该算到 SuperEditor 头上
    os.makedirs(be.host_path("C:\\Program Files\\RandomOldThing\\data"), exist_ok=True)
    open(be.host_path("C:\\Program Files\\RandomOldThing\\data\\a.txt"), "w").write("x")
    be.save()
    return be, Api(be, data_dir=str(tmp_path / "data")), k


def test_soft_uninstall_runs_uninstaller_and_finds_only_its_leftovers(tmp_path):
    """软件卸载：列表里有它（补丁、系统组件不显示），用它自己的卸载程序卸，卸完只列它的残留：
    程序目录默认勾选、AppData 里的设置默认不勾选、它的注册表默认勾选；无关的孤儿文件夹不算进来。"""
    be, api, k = _soft_env(tmp_path)
    items = api.soft_list()["items"]
    names = [x["name"] for x in items]
    assert "SuperEditor 超级编辑器 (3.2.1)" in names and "系统更新" not in names
    se = next(x for x in items if x["key"] == k)
    assert se["size"] == 2048 * 1024 and se["date"] == "2026-03-01" and not se["broken"]
    assert se["location"] == "C:\\Program Files\\SuperEditor"
    assert next(x for x in items if x["name"] == "OldPlayer")["broken"]
    r = api.soft_uninstall(k)
    assert r["status"] == "done" and not be.reg_key_exists(k)
    assert any(x.startswith("launch \"C:\\Program Files\\SuperEditor\\uninst.exe\"") for x in be.net["log"])
    left = {x["target"]: x for x in r["leftovers"]}
    assert set(left) == {"C:\\Program Files\\SuperEditor", be.expand("%APPDATA%") + "\\SuperEditor",
                         "HKCU\\Software\\SuperEditor"}, left.keys()
    assert left["C:\\Program Files\\SuperEditor"]["selected"]
    assert not left[be.expand("%APPDATA%") + "\\SuperEditor"]["selected"]
    assert left["HKCU\\Software\\SuperEditor"]["selected"]
    ids = [x["id"] for x in r["leftovers"] if x["selected"]]
    fx = api.fix("leftovers", ids)
    assert fx["done"] == 2 and not be.exists("C:\\Program Files\\SuperEditor")
    assert not be.reg_key_exists("HKCU\\Software\\SuperEditor") and fx["backup"]
    assert be.exists("%APPDATA%\\SuperEditor\\settings.ini")  # 没勾选的不动
    assert be.exists("C:\\Program Files\\RandomOldThing")


def test_soft_uninstall_also_cleans_dead_shortcuts_startup_tasks_services(tmp_path):
    """卸得更彻底：指向已卸掉程序的快捷方式（开始菜单文件夹、桌面）、开机启动项、计划任务、服务都找出来；
    别的软件的、程序还在的，一律不碰。删了都能找回：快捷方式进回收站，注册表先备份，任务先存设置。"""
    from winclean.backend.base import REG_SZ, REG_DWORD
    from winclean.modules.startup import make_lnk
    be, api, k = _soft_env(tmp_path)
    gone = "C:\\Program Files\\SuperEditor\\SuperEditor64.exe"          # 卸载程序删掉的主程序
    other = "C:\\Program Files\\OtherApp\\other.exe"                    # 别的软件，程序也不在了：不是它的，不报
    def put(path, data):
        hp = be.host_path(be.expand(path))
        os.makedirs(os.path.dirname(hp), exist_ok=True)
        open(hp, "wb").write(data)
    sm = "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs"
    put(sm + "\\SuperEditor\\SuperEditor.lnk", make_lnk(gone))
    put(sm + "\\SuperEditor\\官网.url", b"[InternetShortcut]\r\nURL=https://example.com\r\n")
    put("%USERPROFILE%\\Desktop\\超级编辑器.lnk", make_lnk(gone))
    put("%USERPROFILE%\\Desktop\\别的软件.lnk", make_lnk(other))
    put("%USERPROFILE%\\Desktop\\记事本.lnk", make_lnk("C:\\Windows\\notepad.exe"))
    run = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"
    be.reg_set(run, "SuperEditorTray", REG_SZ, f'"{gone}" /tray')
    be.reg_set(run, "OtherTray", REG_SZ, other)
    task = ('<?xml version="1.0" encoding="UTF-16"?><Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
            '<Triggers><TimeTrigger/></Triggers><Actions><Exec><Command>"C:\\Program Files\\SuperEditor\\updater.exe"</Command>'
            '</Exec></Actions></Task>')
    put("C:\\Windows\\System32\\Tasks\\SuperEditor Update", task.encode("utf-16"))
    svc = "HKLM\\SYSTEM\\CurrentControlSet\\Services\\SuperEditorSvc"
    be.reg_set(svc, "ImagePath", REG_SZ, '"C:\\Program Files\\SuperEditor\\svc.exe"')
    be.reg_set(svc, "DisplayName", REG_SZ, "SuperEditor 更新服务")
    be.reg_set(svc, "Start", REG_DWORD, 2)
    be.save()
    api.soft_list()
    r = api.soft_uninstall(k)
    assert r["status"] == "done"
    left = {x["target"]: x for x in r["leftovers"]}
    smx = be.expand(sm)
    want = {smx + "\\SuperEditor", be.expand("%USERPROFILE%\\Desktop\\超级编辑器.lnk"), run,
            "\\SuperEditor Update", svc}
    assert want <= set(left), set(left)
    assert not any("别的软件" in t or "记事本" in t or "OtherApp" in t for t in left)
    assert sum(1 for x in r["leftovers"] if x["target"] == run) == 1
    ids = [x["id"] for x in r["leftovers"] if x["target"] in want]
    fx = api.fix("leftovers", ids)
    assert fx["done"] == 5 and fx["backup"], fx
    assert not os.path.exists(be.host_path(smx + "\\SuperEditor"))
    assert not be.exists("%USERPROFILE%\\Desktop\\超级编辑器.lnk") and be.exists("%USERPROFILE%\\Desktop\\别的软件.lnk")
    assert "SuperEditorTray" not in be.reg_values(run) and "OtherTray" in be.reg_values(run)
    assert not os.path.exists(be.host_path("C:\\Windows\\System32\\Tasks\\SuperEditor Update"))
    assert not be.reg_key_exists(svc)
    saved = [f for dp, _, fs in os.walk(str(tmp_path / "data")) for f in fs if f.endswith(".xml")]
    assert saved, "计划任务删除前要存一份设置"


def test_soft_uninstall_cancelled_and_broken(tmp_path, monkeypatch):
    """卸载窗口里点了取消：不猜，返回 unsure；用户说卸完了但其实还在，就说还在。
    卸载程序丢了：备份后清除记录，再找残留。"""
    from winclean.backend.base import REG_SZ
    import winclean.gui.api as A
    monkeypatch.setattr(A, "UNINSTALL_GRACE", 0.3)
    be, api, k = _soft_env(tmp_path)
    be.reg_set(k, "UninstallString", REG_SZ, '"C:\\Program Files\\SuperEditor\\uninst.exe" /cancel')
    api.soft_list()
    assert api.soft_uninstall(k)["status"] == "unsure"
    assert api.soft_check(k)["status"] == "still" and be.reg_key_exists(k)
    U = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    assert api.soft_force(k)["status"] == "error"  # 卸载程序还在，不许强清
    r = api.soft_force(f"{U}\\OldPlayer")
    assert r["status"] == "done" and not be.reg_key_exists(f"{U}\\OldPlayer") and r["backup"]


def test_soft_uninstall_never_offers_system_or_big_folders(tmp_path):
    """真机上见过：招商银行的卸载程序在 C:\\WINDOWS\\SysWOW64 里。卸完绝不能把系统目录当残留；
    卸载记录里的安装目录写成 Program Files 这种公共目录也不行；很大的残留文件夹不默认勾选。"""
    from winclean.backend.base import REG_SZ
    from winclean import common
    be, api, k = _soft_env(tmp_path)
    U = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    open(be.host_path("C:\\Windows\\System32\\bankuninst.exe"), "wb").write(b"MZ")
    be.reg_set(f"{U}\\Bank", "DisplayName", REG_SZ, "某银行个人网银")
    be.reg_set(f"{U}\\Bank", "UninstallString", REG_SZ, "C:\\Windows\\System32\\bankuninst.exe")
    be.reg_set(f"{U}\\Bad", "DisplayName", REG_SZ, "乱写安装目录的软件")
    be.reg_set(f"{U}\\Bad", "InstallLocation", REG_SZ, "C:\\Program Files")
    be.reg_set(f"{U}\\Bad", "UninstallString", REG_SZ, '"C:\\Program Files\\GoodApp\\uninst.exe" /x')
    be.save()
    items = {x["name"]: x for x in api.soft_list()["items"]}
    assert items["某银行个人网银"]["location"] == "C:\\Windows\\System32" and not items["某银行个人网银"]["install_location"]
    from winclean.modules.uninstaller import Uninstaller
    u = Uninstaller(be)
    for name in ("某银行个人网银", "乱写安装目录的软件"):
        left = u.leftovers(items[name])
        assert all(not f.target.lower().startswith("c:\\windows") and f.target.lower() != "c:\\program files"
                   for f in left), [f.target for f in left]
    # 很大的残留：不默认勾选
    import winclean.modules.uninstaller as M
    old = M.BIG_LEFTOVER
    M.BIG_LEFTOVER = 1
    try:
        be.reg_delete_key(k)
        be.reg_delete_key(f"{U}\\Bad")  # 它把整个 Program Files 当安装目录，会让残留扫描把那里都当“在用”
        left = u.leftovers(items["SuperEditor 超级编辑器 (3.2.1)"])
        d = next(f for f in left if f.target == "C:\\Program Files\\SuperEditor")
        assert not d.selected and "你自己的资料" in d.detail
    finally:
        M.BIG_LEFTOVER = old


def test_power_and_screensaver_settings_and_restore(tmp_path):
    """屏幕与电源：改的是系统自己的设置；第一次改之前存下原来的值，能一键恢复。"""
    from winclean.gui.api import Api
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    open(be.host_path("C:\\Windows\\System32\\scrnsave.scr"), "wb").write(b"MZ")
    api = Api(be, data_dir=str(tmp_path / "data"))
    g = api.power_get()
    video = next(i for i in g["items"] if i["id"] == "video")
    assert video["ac"] == 10 and not g["has_backup"]
    assert api.power_set("video", 3, 2)["ok"]
    assert be.power_get()["video"] == (180, 120)
    assert api.power_preset("never")["ok"] and be.power_get()["standby"] == (0, 0)
    assert api.power_saver(True, 7, True, "scrnsave.scr")["ok"]
    from winclean.modules.power import DESK
    assert be.reg_get(DESK, "ScreenSaveTimeOut") == "420" and be.reg_get(DESK, "ScreenSaveActive") == "1"
    assert be.reg_get(DESK, "SCRNSAVE.EXE").lower().endswith("scrnsave.scr")
    s = api.power_get()
    assert s["has_backup"] and s["screensaver"]["active"] and s["screensaver"]["minutes"] == 7
    assert not api.power_saver(True, 5, False, "..\\..\\evil.exe")["ok"]  # 只能选系统自带的
    assert api.power_restore()["ok"]
    assert be.power_get()["video"] == (600, 300) and be.power_get()["standby"] == (1800, 900)
    assert be.reg_get(DESK, "ScreenSaveActive") is None and not api.power_get()["has_backup"]


def test_sound_camera_printer_problems_found_and_fixed(tmp_path):
    """声音：服务停了、麦克风静音、音量 0、隐私关了麦克风；摄像头：被禁用、隐私关了；
    打印机：脱机、队列卡住。扫出来、修好。"""
    from winclean.backend.base import REG_SZ
    from winclean.gui.api import Api
    from winclean.modules.devfix import CONSENT
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    d = be.dev
    be.stop_service("Audiosrv")
    d["audio"][1]["muted"] = True
    d["audio"][0]["volume"] = 0.0
    be.reg_set(f"HKCU\\{CONSENT}\\microphone", "Value", REG_SZ, "Deny")
    be.reg_set(f"HKCU\\{CONSENT}\\webcam\\NonPackaged", "Value", REG_SZ, "Deny")
    d["pnp"][0].update(status="disabled", code=22)
    d["printers"][0]["offline"] = True
    d["printers"][0]["jobs"] = 3
    api = Api(be, data_dir=str(tmp_path / "data"))
    cats = lambda r: sorted(i["category"] for i in r["items"])  # noqa: E731
    r = api.scan("sound")
    assert cats(r) == ["被静音", "隐私设置", "音量太低", "服务没运行"] or set(cats(r)) == {"被静音", "隐私设置", "音量太低", "服务没运行"}
    fx = api.fix("sound", [i["id"] for i in r["items"]])
    assert not fx["errors"], fx
    assert be.service_state("Audiosrv") == "running" and not d["audio"][1]["muted"] and d["audio"][0]["volume"] == 0.5
    assert be.reg_get(f"HKCU\\{CONSENT}\\microphone", "Value") == "Allow"
    assert api.scan("sound")["items"] == []
    r = api.scan("camera")
    assert set(cats(r)) == {"设备被禁用", "隐私设置"}
    api.fix("camera", [i["id"] for i in r["items"]])
    assert d["pnp"][0]["status"] == "ok" and api.scan("camera")["items"] == []
    r = api.scan("printer")
    items = {i["category"]: i for i in r["items"]}
    assert items["脱机"]["selected"] and not items["队列卡住"]["selected"]  # 清队列会取消任务：默认不勾
    api.fix("printer", [i["id"] for i in r["items"] if i["category"] in ("脱机", "队列卡住")])
    assert not d["printers"][0]["offline"] and d["printers"][0]["jobs"] == 0
    assert api.printer_default("Microsoft Print to PDF")["ok"] and d["printers"][1]["default"]
    # 摄像头/麦克风总开关、最近使用的程序
    be.reg_set(f"HKCU\\{CONSENT}\\webcam\\NonPackaged\\C:#Program Files#Tencent#WeChat.exe", "LastUsedTimeStart",
               11, 133800000000000000)
    be.reg_set(f"HKCU\\{CONSENT}\\webcam\\NonPackaged\\C:#Program Files#Tencent#WeChat.exe", "LastUsedTimeStop", 11, 0)
    u = api.camera_usage()
    assert u["webcam"][0]["name"] == "WeChat.exe" and u["webcam"][0]["in_use"]
    assert api.camera_access("webcam", "desktop", False)["ok"]
    assert be.reg_get(f"HKCU\\{CONSENT}\\webcam\\NonPackaged", "Value") == "Deny"


def test_display_switch_and_settings_whitelist(tmp_path):
    from winclean.gui.api import Api
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    api = Api(be, data_dir=str(tmp_path / "data"))
    assert api.display_info()["displays"][0]["w"] == 1920
    assert api.display_switch("extend")["ok"] and be.dev["display_mode"] == "extend"
    assert api.display_res("\\\\.\\DISPLAY1", 1280, 720)["ok"] and be.displays()[0]["w"] == 1280
    assert api.open_settings("sound")["ok"]
    from winclean.backend import win_devices
    assert "sound" in win_devices.SETTINGS and all(c[0] in ("explorer", "control", "mmc") for c in win_devices.SETTINGS.values())


def _fs_env(tmp_path):
    import zipfile
    be, _ = build(str(tmp_path / "sim"), with_images=False)

    def mk(p, data):
        h = be.host_path(p)
        os.makedirs(os.path.dirname(h), exist_ok=True)
        with open(h, "wb") as f:
            f.write(data)
        return h
    h = mk("C:\\Users\\Public\\Documents\\工作报告2026.docx", b"")
    with zipfile.ZipFile(h, "w") as z:
        z.writestr("word/document.xml", "<w:p><w:t>今年的报销流程由王经理审批</w:t></w:p>")
    mk("C:\\Users\\Public\\Documents\\会议纪要.txt", "下周讨论报销制度".encode("gb18030"))
    mk("C:\\Users\\Public\\Documents\\旧合同.doc", b"\xd0\xcf\x11\xe0" + "合同金额 报销".encode("utf-16-le") + b"\0" * 64)
    mk("D:\\微信文件\\a.jpg", b"\xff\xd8" + b"0" * 100)
    mk("D:\\照片\\IMG_20260101.jpg", b"\xff\xd8" + b"0" * 5000)
    mk("D:\\资料\\invoice.pdf", _tiny_pdf("Invoice total 2026 reimbursement"))
    return be


def _tiny_pdf(text):
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objs[3] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + (o if isinstance(o, bytes) else o.encode()) + b"\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF".encode()
    return out


def test_find_files_by_name_pinyin_folder_and_type(tmp_path):
    from winclean.gui.api import Api
    be = _fs_env(tmp_path)
    api = Api(be, data_dir=str(tmp_path / "data"))
    assert set(api.fs_drives()) >= {"C:", "D:"}
    api.fs_build()
    for _ in range(100):
        if not api.fs_status()["building"]:
            break
        time.sleep(0.05)
    st = api.fs_status()
    assert st["ready"] and st["count"] > 20 and not st["error"]
    names = lambda r: [x["name"] for x in r["items"]]  # noqa: E731
    assert names(api.fs_search("工作报告")) == ["工作报告2026.docx"]
    assert names(api.fs_search("gzbg")) == ["工作报告2026.docx"]          # 拼音首字母
    assert names(api.fs_search("微信 jpg")) == ["a.jpg"]                  # 文件夹名 + 文件名
    r = api.fs_search("", {"type": "image", "sort": "size"})
    assert r["items"][0]["name"] == "IMG_20260101.jpg" and r["items"][0]["size_text"]
    assert names(api.fs_search("jpg", {"scope": "D:\\照片"})) == ["IMG_20260101.jpg"]
    assert not api.fs_search("hosts")["items"]                           # 系统文件默认不搜
    assert names(api.fs_search("hosts", {"system": True})) == ["hosts"]
    assert api.fs_search("explorer.exe", {"system": True})["items"][0]["kind"] == "exe"
    # 下次打开直接用存下来的列表
    api2 = Api(be, data_dir=str(tmp_path / "data"))
    assert api2.fs_status()["ready"] and names(api2.fs_search("gzbg")) == ["工作报告2026.docx"]
    assert api.fs_open("C:\\Users\\Public\\Documents\\会议纪要.txt")["ok"]
    assert not api.fs_open("C:\\没有这个文件.txt")["ok"]


def test_find_text_inside_word_txt_old_doc_and_pdf(tmp_path):
    from winclean.gui.api import Api
    be = _fs_env(tmp_path)
    api = Api(be, data_dir=str(tmp_path / "data"))
    api._fsx().idx = api._fsx().build()
    r = api.fs_content("报销")
    got = {x["name"]: x for x in api.fs_content_live()["items"]}
    assert r["ok"] and r["count"] == 3, r
    assert set(got) == {"工作报告2026.docx", "会议纪要.txt", "旧合同.doc"}
    assert "王经理" in got["工作报告2026.docx"]["snippet"] and "报销" in got["旧合同.doc"]["snippet"]
    api.fs_content("报销 王经理")
    assert [x["name"] for x in api.fs_content_live()["items"]] == ["工作报告2026.docx"]  # 几个词都要有
    api.fs_content("reimbursement", {"exts": [".pdf"]})
    assert [x["name"] for x in api.fs_content_live()["items"]] == ["invoice.pdf"]


def test_find_text_stops_at_once(tmp_path):
    from winclean.gui.api import Api
    from winclean.modules import filesearch
    be = _fs_env(tmp_path)
    api = Api(be, data_dir=str(tmp_path / "data"))
    api._fsx().idx = api._fsx().build()
    real = filesearch.match_file

    def slow(p, w):
        time.sleep(0.3)
        return real(p, w)
    filesearch.match_file = slow
    try:
        threading.Timer(0.4, api.stop).start()
        t0 = time.time()
        r = api.fs_content("报销")
        assert r.get("stopped") and time.time() - t0 < 1.5
    finally:
        filesearch.match_file = real


def _cm_env(tmp_path, monkeypatch):
    from winclean.modules import cmove
    monkeypatch.setattr(cmove, "BIG_MIN", 100 << 10)
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    os.makedirs(be.host_path("D:\\"), exist_ok=True)

    def mk(p, n):
        h = be.host_path(p)
        os.makedirs(os.path.dirname(h), exist_ok=True)
        with open(h, "wb") as f:
            f.write(os.urandom(n))
    up = be.expand("%USERPROFILE%")
    mk(up + "\\Desktop\\笔记.txt", 3000)
    mk(up + "\\Desktop\\资料\\表格.xlsx", 2 << 20)
    mk(up + "\\Documents\\WeChat Files\\wxid_1\\FileStorage\\a.mp4", 60 << 20)
    mk(be.expand("%LOCALAPPDATA%") + "\\JianyingPro\\User Data\\draft.bin", 60 << 20)
    mk("C:\\Program Files\\BigApp\\bigapp.exe", 200 << 10)
    mk("C:\\Program Files\\BigApp\\data\\x.dat", 300 << 10)
    mk("C:\\Program Files\\SvcApp\\svc.exe", 300 << 10)
    be.reg_set("HKLM\\SYSTEM\\CurrentControlSet\\Services\\SvcApp", "ImagePath", 2, '"C:\\Program Files\\SvcApp\\svc.exe" -k')
    mk("C:\\Program Files\\Microsoft Office\\big.dll", 300 << 10)
    return be, up


def test_cmove_scan_offers_safe_items(tmp_path, monkeypatch):
    from winclean.gui.api import Api
    be, up = _cm_env(tmp_path, monkeypatch)
    be.net["running"] = [be.expand("%LOCALAPPDATA%") + "\\JianyingPro\\Apps\\JianyingPro.exe"]
    api = Api(be, data_dir=str(tmp_path / "data"))
    r = api.cmove_scan()
    assert r["best"] == "D:" and r["c"]["free_text"]
    it = {i["id"]: i for i in r["items"]}
    assert it["known:Desktop"]["selected"] and it["known:Desktop"]["files"] >= 2
    wx = it[f"app:{up}\\Documents\\WeChat Files"]
    assert "文档" in wx["note"] and not wx["selected"]          # 在“文档”里，跟着文档一起搬
    jy = next(i for i in r["items"] if "JianyingPro" in i["path"])
    assert "正开着" in jy["blocked"]
    assert not it["big:C:\\Program Files\\BigApp"]["selected"]   # 大软件默认不勾
    assert "服务" in it["big:C:\\Program Files\\SvcApp"]["blocked"]
    assert not any("Microsoft Office" in i["path"] for i in r["items"])  # 系统、微软的不让搬


def test_cmove_moves_and_moves_back(tmp_path, monkeypatch):
    from winclean.gui.api import Api
    from winclean.modules.cmove import USF
    be, up = _cm_env(tmp_path, monkeypatch)
    api = Api(be, data_dir=str(tmp_path / "data"))
    api.cmove_scan()
    r = api.cmove_run(["known:Desktop", "big:C:\\Program Files\\BigApp"], "D:")
    assert len(r["done"]) == 2 and not r["errors"], r
    assert be.reg_get(USF, "Desktop") == "D:\\我的文件\\桌面"
    assert os.path.exists(be.host_path("D:\\我的文件\\桌面\\资料\\表格.xlsx"))
    assert not os.path.exists(be.host_path(up + "\\Desktop"))
    assert be.is_junction("C:\\Program Files\\BigApp")
    # 软件照旧从原位置读到文件
    assert os.path.getsize(be.host_path("C:\\Program Files\\BigApp\\data\\x.dat")) == 300 << 10
    moved = api.cmove_scan()["moved"]
    assert {m["name"] for m in moved} == {"桌面", "BigApp"}
    assert not any(i["id"] == "known:Desktop" for i in api.cmove_scan()["items"])  # 已经不在 C 盘
    for m in moved:
        assert api.cmove_undo(m["id"])["ok"]
    assert be.reg_get(USF, "Desktop") == "%USERPROFILE%\\Desktop"
    assert os.path.exists(be.host_path(up + "\\Desktop\\笔记.txt"))
    assert not be.is_junction("C:\\Program Files\\BigApp") and os.path.isfile(be.host_path("C:\\Program Files\\BigApp\\bigapp.exe"))
    assert not os.path.exists(be.host_path("D:\\C盘搬家\\Program Files\\BigApp"))
    assert api.cmove_scan()["moved"] == []


def test_cmove_stop_restores_everything(tmp_path, monkeypatch):
    from winclean.gui.api import Api
    import shutil as _sh
    be, up = _cm_env(tmp_path, monkeypatch)
    api = Api(be, data_dir=str(tmp_path / "data"))
    api.cmove_scan()
    real = _sh.copy2

    def slow(s, d, **k):
        time.sleep(0.3)
        return real(s, d, **k)
    monkeypatch.setattr(_sh, "copy2", slow)
    threading.Timer(0.4, api.stop).start()
    r = api.cmove_run(["big:C:\\Program Files\\BigApp"], "D:")
    assert r.get("stopped") and not r["done"]
    assert os.path.isfile(be.host_path("C:\\Program Files\\BigApp\\bigapp.exe")) and not be.is_junction("C:\\Program Files\\BigApp")
    assert not os.path.exists(be.host_path("D:\\C盘搬家\\Program Files\\BigApp"))
    assert not os.path.exists(be.host_path("C:\\Program Files\\BigApp.拂尘搬家中"))


def test_cmove_never_follows_links_inside(tmp_path, monkeypatch):
    """“文档”里有系统自带的“My Music”指路牌指向“音乐”：搬文档时不能把音乐复制过去，更不能删掉音乐里的文件。"""
    from winclean.gui.api import Api
    be, up = _cm_env(tmp_path, monkeypatch)
    music = be.host_path(up + "\\Music")
    os.makedirs(music, exist_ok=True)
    with open(os.path.join(music, "歌.mp3"), "wb") as f:
        f.write(os.urandom(3 << 20))
    os.symlink(music, be.host_path(up + "\\Documents\\My Music"), target_is_directory=True)
    api = Api(be, data_dir=str(tmp_path / "data"))
    items = {i["id"]: i for i in api.cmove_scan()["items"]}
    assert items["known:Personal"]["size"] < (61 << 20) + (1 << 20)  # 不把音乐算进文档
    r = api.cmove_run(["known:Personal"], "D:")
    assert r["done"] and not r["errors"], r
    assert os.path.getsize(os.path.join(music, "歌.mp3")) == 3 << 20          # 音乐里的文件还在
    newlink = be.host_path("D:\\我的文件\\文档\\My Music")
    assert os.path.islink(newlink) and os.path.realpath(newlink) == os.path.realpath(music)
    m = api.cmove_scan()["moved"][0]
    assert api.cmove_undo(m["id"])["ok"]
    assert os.path.getsize(os.path.join(music, "歌.mp3")) == 3 << 20
    assert os.path.islink(be.host_path(up + "\\Documents\\My Music"))


def test_wifi_passwords_qr_forget_restore_and_hotspot(tmp_path):
    from winclean.gui.api import Api
    from winclean.modules.wifi import qr_text, NL
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    old = struct.pack("<8H", 2024, 3, 0, 5, 10, 0, 0, 0)
    be.reg_set(NL + "\\{A}", "ProfileName", 1, "公司-5G")
    be.reg_set(NL + "\\{A}", "DateLastConnected", 3, old)
    api = Api(be, data_dir=str(tmp_path / "data"))
    st = api.wifi_status()
    names = [w["name"] for w in st["wifi"]]
    assert names[0] == "家里的WiFi" and st["wifi"][0]["current"]
    w = {x["name"]: x for x in st["wifi"]}
    assert w["公司-5G"]["last"] == "2024-03-05" and w["公司-5G"]["old"]
    assert not w["Hotel-Free"]["has_pw"]
    assert api.wifi_password("公司-5G") == {"ok": True, "password": "Work@2026"}
    assert qr_text("A;B", "abc;def\\1", "WPA2PSK") == "WIFI:T:WPA;S:A\\;B;P:abc\\;def\\\\1;;"
    assert qr_text("Hotel", "", "open") == "WIFI:T:nopass;S:Hotel;;"
    assert api.wifi_qr("ChinaNet-3003")["svg"].startswith("<svg")
    r = api.wifi_forget(["公司-5G", "家里的WiFi"])
    assert r["done"] == ["公司-5G"] and "正连着" in r["errors"][0]
    st = api.wifi_status()
    assert "公司-5G" not in [x["name"] for x in st["wifi"]] and st["forgotten"][0]["name"] == "公司-5G"
    assert api.wifi_restore("公司-5G")["ok"]
    assert api.wifi_password("公司-5G")["password"] == "Work@2026" and api.wifi_status()["forgotten"] == []
    h = api.hotspot_status()
    assert h["ok"] and not h["on"] and h["svg"].startswith("<svg")
    assert api.hotspot_set(True)["ok"] and api.hotspot_status()["on"]
    assert not api.hotspot_config("x", "123")["ok"]
    assert api.hotspot_config("我的热点", "goodpass99")["ok"] and api.hotspot_status()["ssid"] == "我的热点"


def test_qr_matches_standard_examples():
    from winclean.modules import qr
    # 标准里的 “HELLO WORLD” 纠错码，和版本 1 的大小、三个定位方块
    assert qr._rs([32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17], 10) == \
        [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]
    m = qr.encode("a")
    assert len(m) == 21 and all(m[0][:7]) and all(m[0][-7:]) and all(m[-1][:7]) and m[13][8]
    assert len(qr.encode("x" * 200)) == 10 * 4 + 17  # 200 字节放进版本 10（版本 9 只能放 180）


def _qf_env(tmp_path):
    from winclean.gui.api import Api
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    return be, Api(be, data_dir=str(tmp_path / "data"))


def _opts(c):
    return [o["id"] for o in c["opts"] if o["on"]]


def test_quickfix_keyboard_ime_clip_and_undo(tmp_path):
    from winclean.modules import quickfix as q
    be, api = _qf_env(tmp_path)
    be.reg_set(q.STICKY, "Flags", 1, "511")          # 粘滞键开着
    be.reg_set(q.FILTER, "Flags", 1, "127")          # 筛选键开着
    be.reg_set(q.NOWIN_U, "NoWinKeys", 4, 1)
    be.reg_set(q.SCANCODE, "Scancode Map", 3, b"\0" * 8 + b"\x02\0\0\0\0\0\x5b\xe0\0\0\0\0")
    c = api.qf_check("kbd")
    assert c["problem"] and {"sticky", "filter", "hotkey", "nowin", "scancode"} <= set(_opts(c))
    assert "numlock" not in _opts(c)                 # 开机数字锁默认不勾
    r = api.qf_fix("kbd", _opts(c))
    assert r["ok"], r
    assert int(be.reg_get(q.STICKY, "Flags")) & 5 == 0 and int(be.reg_get(q.FILTER, "Flags")) & 5 == 0
    assert be.reg_get(q.NOWIN_U, "NoWinKeys") is None and be.reg_get(q.SCANCODE, "Scancode Map") is None
    assert not api.qf_check("kbd")["problem"] and api.qf_check("kbd")["undo"]
    assert api.qf_undo("kbd")["ok"]
    assert be.reg_get(q.STICKY, "Flags") == "511" and be.reg_get(q.NOWIN_U, "NoWinKeys") == 1
    assert be.reg_get(q.SCANCODE, "Scancode Map")[:8] == b"\0" * 8      # 二进制值也能改回
    # 快捷键：Alt+A 被占
    hk = api.qf_check("hotkeys")
    assert any("Alt+A" in l["t"] and "微信" in l["t"] for l in hk["lines"]) and not hk["can_fix"]
    # 输入法：ctfmon 没在运行
    be.fx["procs"] = [p for p in be.fx["procs"] if p["name"] != "ctfmon.exe"]
    c = api.qf_check("ime")
    assert c["problem"] and "ctfmon" in _opts(c)
    assert api.qf_fix("ime", ["ctfmon"])["ok"] and not api.qf_check("ime")["problem"]
    # 剪贴板被占
    be.fx["procs"].append({"pid": 777, "name": "badclip.exe", "exe": "C:\\x\\badclip.exe"})
    be.fx["clip_owner"] = {"pid": 777, "name": "badclip.exe", "exe": ""}
    be.reg_set(q.SNIP_POL, "DisableSnippingTool", 4, 1)
    c = api.qf_check("clip")
    assert c["problem"] and "kill:777" in _opts(c) and "snip_pol" in _opts(c)
    be.fx["clip_owner"] = None
    assert api.qf_fix("clip", _opts(c))["ok"]
    assert not any(p["pid"] == 777 for p in be.fx["procs"]) and be.reg_get(q.SNIP_POL, "DisableSnippingTool") is None


def test_quickfix_filelock_time_wake_shutdown(tmp_path):
    from winclean.modules import quickfix as q
    be, api = _qf_env(tmp_path)
    p = "C:\\Users\\gong\\Desktop\\锁住的.docx"
    os.makedirs(os.path.dirname(be.host_path(p)), exist_ok=True)
    open(be.host_path(p), "w").write("x")
    be.fx["procs"].append({"pid": 900, "name": "WINWORD.EXE", "exe": "C:\\Office\\WINWORD.EXE"})
    be.fx["locks"][p.lower()] = [900, 812]
    c = api.qf_check("filelock", p)
    assert c["problem"] and "kill:900" in _opts(c) and "kill:812" not in [o["id"] for o in c["opts"]]  # 系统进程不给结束
    assert any("svchost" in l["t"] for l in c["lines"])
    r = api.qf_fix("filelock", _opts(c), p)
    assert r["ok"] and "回收站" in r["msg"] and not os.path.exists(be.host_path(p))
    assert not any(x["pid"] == 900 for x in be.fx["procs"])
    assert api.qf_check("filelock")["can_fix"] is False          # 还没选文件
    # 时间：快了 5 分钟
    be.fx["time_offset"] = 300.0
    c = api.qf_check("time")
    assert c["problem"] and any("快 5 分钟" in l["t"] for l in c["lines"])
    assert api.qf_fix("time", ["sync"])["ok"] and be.fx["resynced"].startswith("ntp.aliyun.com")
    assert not api.qf_check("time")["problem"]
    # 睡眠自己醒：网卡默认勾，键盘鼠标不勾
    c = api.qf_check("wake")
    on = _opts(c)
    assert "dev:Realtek PCIe GbE Family Controller" in on and "timers" in on
    assert "dev:HID 键盘设备" not in on
    assert api.qf_fix("wake", on)["ok"]
    assert "Realtek PCIe GbE Family Controller" not in be.fx["wake"]["armed"] and be.fx["rtcwake"] == 0
    assert api.qf_undo("wake")["ok"]
    assert "Realtek PCIe GbE Family Controller" in be.fx["wake"]["armed"] and be.fx["rtcwake"] == 1
    # 关机慢
    be.reg_set(q.CTRL, "WaitToKillServiceTimeout", 1, "60000")
    be.reg_set(q.MEMMGMT, "ClearPageFileAtShutdown", 4, 1)
    c = api.qf_check("shutdown")
    assert {"svc", "pagefile"} <= set(_opts(c))
    assert api.qf_fix("shutdown", _opts(c))["ok"] and not api.qf_check("shutdown")["problem"]
    assert api.qf_undo("shutdown")["ok"] and be.reg_get(q.CTRL, "WaitToKillServiceTimeout") == "60000"
    assert api.qf_fix("taskbar", [])["ok"] and be.fx["shell_restarts"] == 1


def test_quickfix_lan_printer_bt_usb_onedrive_bitlocker(tmp_path):
    from winclean.modules import quickfix as q
    from winclean.modules.cmove import USF
    be, api = _qf_env(tmp_path)
    # 局域网：网络是公用、防火墙没放行、服务被禁用
    be.reg_set(q.SVC + "\\LanmanServer", "Start", 4, 4)
    be.stop_service("LanmanServer")
    c = api.qf_check("lan")
    on = _opts(c)
    assert c["problem"] and "svcs" in on and "private:WLAN" in on and f"fw:{q.FW_SHARE}" in on and "guest" not in on
    assert api.qf_fix("lan", on)["ok"]
    assert be.fx["net"][0]["cat"] == "Private" and be.fx["fw"][q.FW_SHARE] and be.reg_get(q.SVC + "\\LanmanServer", "Start") == 2
    assert not api.qf_check("lan")["problem"]
    assert api.qf_undo("lan")["ok"] and be.fx["net"][0]["cat"] == "Public" and not be.fx["fw"][q.FW_SHARE]
    # 共享打印机
    c = api.qf_check("printshare")
    assert _opts(c) == ["client"]
    assert api.qf_fix("printshare", ["client", "server"])["ok"]
    assert be.reg_get(q.PRN_RPC, "RpcUseNamedPipeProtocol") == 1 and be.reg_get(q.PRN_SRV, "RpcAuthnLevelPrivacyEnabled") == 0
    # 蓝牙：开关关着、适配器被禁用
    be.dev["pnp"].append({"name": "Intel Wireless Bluetooth", "cls": "Bluetooth", "status": "disabled", "id": "USB\\BT1", "code": 22})
    c = api.qf_check("bt")
    assert c["problem"] and {"enable:USB\\BT1", "radio"} <= set(_opts(c))
    assert api.qf_fix("bt", _opts(c))["ok"] and not api.qf_check("bt")["problem"]
    # U 盘：病毒藏文件夹、留快捷方式
    root = be.host_path("F:\\")
    os.makedirs(os.path.join(root, "工作资料"), exist_ok=True)
    open(os.path.join(root, "工作资料.lnk"), "w").write("virus")
    open(os.path.join(root, "autorun.inf"), "w").write("[autorun]")
    be.fx["attrs"] = {"f:\\工作资料": 0x16}
    c = api.qf_check("usbrepair", "F:")
    assert c["problem"] and {"unhide", "virus"} <= set(_opts(c)) and "chkdsk" not in _opts(c)
    assert api.qf_fix("usbrepair", _opts(c), "F:")["ok"]
    assert be.fx["attrs"]["f:\\工作资料"] & 0x6 == 0
    assert os.path.exists(os.path.join(root, "拂尘隔离", "工作资料.lnk.已隔离")) and not os.path.exists(os.path.join(root, "autorun.inf"))
    # U 盘弹不出：有程序从 U 盘运行
    be.fx["procs"].append({"pid": 950, "name": "player.exe", "exe": "F:\\soft\\player.exe"})
    c = api.qf_check("eject", "F:")
    assert "kill:950" in _opts(c)
    r = api.qf_fix("eject", _opts(c), "F:")
    assert r["ok"] and "F:" in be.fx["ejected"]
    assert api.qf_check("eject")["can_fix"] is False           # 拔了以后没有 U 盘了
    # OneDrive 搬回
    od = be.expand("%USERPROFILE%") + "\\OneDrive\\桌面"
    os.makedirs(be.host_path(od), exist_ok=True)
    open(be.host_path(od + "\\笔记.txt"), "w").write("hi")
    be.reg_set(USF, "Desktop", 2, od)
    c = api.qf_check("onedrive")
    assert c["problem"] and _opts(c) == ["kf:Desktop"]
    assert api.qf_fix("onedrive", ["kf:Desktop"])["ok"]
    assert be.reg_get(USF, "Desktop") == "%USERPROFILE%\\Desktop"
    assert os.path.exists(be.host_path(be.expand("%USERPROFILE%") + "\\Desktop\\笔记.txt"))
    assert os.path.exists(be.host_path(od + "\\笔记.txt"))              # OneDrive 里那份不删
    assert api.qf_undo("onedrive")["ok"] and be.reg_get(USF, "Desktop") == od
    # BitLocker
    c = api.qf_check("bitlocker")
    assert c["problem"] and _opts(c) == ["save:C:"]
    r = api.qf_fix("bitlocker", ["save:C:"])
    assert r["ok"] and "111111-222222" in r["msg"]
    assert not api.qf_check("bitlocker")["problem"]                     # 存过了就不再提醒
    pages = {pid: [c["id"] for c in api.qf_page(pid)] for pid in q.PAGES}
    assert pages["pcfix"] == ["taskbar", "filelock", "time", "wake", "shutdown"]


def test_quickfix_settings_info_and_tools(tmp_path):
    from winclean.modules import quickfix as q
    be, api = _qf_env(tmp_path)
    # 更新：暂停 5 周、不自动重启，改回
    c = api.qf_check("winupd")
    assert "noreboot" in _opts(c) and "pause" not in _opts(c)
    assert api.qf_fix("winupd", ["pause", "noreboot", "hours"])["ok"]
    assert be.reg_get(q.UX, "PauseUpdatesExpiryTime") > time.strftime("%Y-%m-%d") and be.reg_get(q.AU_POL, "NoAutoRebootWithLoggedOnUsers") == 1
    assert "暂停到" in api.qf_check("winupd")["lines"][0]["t"]
    assert api.qf_undo("winupd")["ok"] and be.reg_get(q.UX, "PauseUpdatesExpiryTime") is None
    # 性能模式：没有高性能就加上，改回到平衡
    c = api.qf_check("perf")
    assert any(o["id"] == "add_high" and o["radio"] for o in c["opts"])
    assert api.qf_fix("perf", ["add_high"])["ok"]
    assert next(x for x in be.power_schemes() if x["active"])["name"] == "高性能"
    assert api.qf_undo("perf")["ok"] and next(x for x in be.power_schemes() if x["active"])["name"] == "平衡"
    # 护眼、字体
    assert api.qf_fix("eyecare", ["dark"])["ok"] and be.reg_get(q.PERS, "AppsUseLightTheme") == 0
    be.reg_set(q.DESKTOP, "FontSmoothing", 1, "0")
    c = api.qf_check("fontblur")
    assert c["problem"] and "cleartype" in _opts(c)
    assert api.qf_fix("fontblur", _opts(c))["ok"] and not api.qf_check("fontblur")["problem"]
    # 打开方式
    be.reg_set(q.FEXT + "\\.pdf\\UserChoice", "ProgId", 1, "WPS.PDF.1")
    c = api.qf_check("openwith")
    assert any("WPS" in l["t"] for l in c["lines"]) and "reset:.pdf" in [o["id"] for o in c["opts"]]
    assert api.qf_fix("openwith", ["reset:.pdf"])["ok"] and not be.reg_key_exists(q.FEXT + "\\.pdf\\UserChoice")
    # 配置、电池、驱动
    c = api.qf_check("pcinfo")
    assert c["copy"] and "i5-10500" in c["copy"] and any("有警告" in l["t"] for l in c["lines"])
    b = api.qf_check("battery")
    assert any("72%" in l["t"] for l in b["lines"])
    d = api.qf_check("drivers")
    assert any("没装驱动" in l["t"] for l in d["lines"]) and _opts(d) == ["enable:USB\\BT9"]
    assert api.qf_fix("drivers", ["enable:USB\\BT9"])["ok"] and len(be.problem_devices()) == 1
    # 谁在拖慢：没响应的默认勾，系统程序不给结束
    c = api.qf_check("slowdown")
    assert "kill:5100" in _opts(c) and "kill:5000" in [o["id"] for o in c["opts"]] and "kill:812" not in [o["id"] for o in c["opts"]]
    assert api.qf_fix("slowdown", ["kill:5100"])["ok"] and not any(w["pid"] == 5100 for w in be.top_windows())
    # 定时关机
    c = api.qf_check("shuttimer")
    assert all(o["radio"] for o in c["opts"])
    assert api.qf_fix("shuttimer", ["m:60"])["ok"] and 3500 < be.fx["shutdown_at"] <= 3600
    assert any(o["id"] == "cancel" for o in api.qf_check("shuttimer")["opts"])
    assert api.qf_fix("shuttimer", ["cancel"])["ok"] and be.fx["shutdown_at"] is None
    # 网速
    r = api.qf_fix("speedtest", [])
    assert r["ok"] and "125.8 Mbps" in r["msg"] and "\n" in r["msg"]
    # 弹窗：能禁止 minipopup.exe，禁止后能改回
    c = api.qf_check("popup")
    assert "block:minipopup.exe" in [o["id"] for o in c["opts"]] and not any("notepad" in o["id"] for o in c["opts"])
    assert api.qf_fix("popup", ["block:minipopup.exe"])["ok"]
    assert be.reg_get(q.IFEO + "\\minipopup.exe", "Debugger") == q.BLOCK_MARK
    assert not api.qf_fix("popup", ["block:explorer.exe"])["ok"]
    assert api.qf_undo("popup")["ok"] and be.reg_get(q.IFEO + "\\minipopup.exe", "Debugger") is None


def test_quickfix_desktop_and_im_clean(tmp_path):
    from winclean.modules import quickfix as q
    be, api = _qf_env(tmp_path)
    desk = be.expand("%USERPROFILE%") + "\\Desktop"
    for n in ("合同.docx", "照片.jpg", "照片 (2).jpg", "setup.exe", "某软件.lnk", "杂项.xyz"):
        h = be.host_path(desk + "\\" + n)
        os.makedirs(os.path.dirname(h), exist_ok=True)
        open(h, "w").write(n)
    os.makedirs(be.host_path(desk + "\\桌面整理\\图片"), exist_ok=True)
    open(be.host_path(desk + "\\桌面整理\\图片\\照片.jpg"), "w").write("old")
    c = api.qf_check("desktop")
    on = _opts(c)
    assert "cat:文档" in on and "cat:图片" in on and "cat:安装包" not in on
    assert api.qf_fix("desktop", on)["ok"]
    assert os.path.exists(be.host_path(desk + "\\桌面整理\\图片\\照片 (2).jpg"))        # 同名不覆盖
    assert open(be.host_path(desk + "\\桌面整理\\图片\\照片.jpg")).read() == "old"
    assert os.path.exists(be.host_path(desk + "\\某软件.lnk")) and os.path.exists(be.host_path(desk + "\\setup.exe"))
    assert api.qf_undo("desktop")["ok"]
    assert open(be.host_path(desk + "\\照片.jpg")).read() == "照片.jpg" and os.path.exists(be.host_path(desk + "\\合同.docx"))
    # 微信：缓存和半年前的图片
    wx = be.expand("%USERPROFILE%") + "\\Documents\\WeChat Files\\wxid_abc\\FileStorage"
    for rel, size in (("\\Cache\\2025-01\\a.dat", 3000), ("\\Image\\2020-01\\x.dat", 5000), ("\\Image\\" + time.strftime("%Y-%m") + "\\y.dat", 700),
                      ("\\File\\2020-01\\合同.pdf", 900)):
        h = be.host_path(wx + rel)
        os.makedirs(os.path.dirname(h), exist_ok=True)
        open(h, "wb").write(b"x" * size)
    c = api.qf_check("imclean")
    assert _opts(c) == ["cache"] and any("缓存 2.9 KB" in l["t"] for l in c["lines"])
    be.fx["procs"].append({"pid": 4321, "name": "WeChat.exe", "exe": "C:\\Program Files\\Tencent\\WeChat\\WeChat.exe"})
    c = api.qf_check("imclean")
    assert not c["can_fix"] and "微信正开着" in c["blocked"] and "退出" in c["blocked"] and "重新查" in c["blocked"]
    be.fx["procs"] = [p for p in be.fx["procs"] if p["pid"] != 4321]
    r = api.qf_fix("imclean", ["cache", "old"])
    assert r["ok"], r
    assert not os.path.exists(be.host_path(wx + "\\Cache\\2025-01\\a.dat")) and os.path.isdir(be.host_path(wx + "\\Cache"))
    assert not os.path.exists(be.host_path(wx + "\\Image\\2020-01")) and os.path.exists(be.host_path(wx + "\\Image\\" + time.strftime("%Y-%m")))
    assert os.path.exists(be.host_path(wx + "\\File\\2020-01\\合同.pdf"))                 # 收发的文件不动


def test_ntfs_parser_finds_deleted_files_and_judges_overwrite():
    from winclean.backend.sim_ntfs import NtfsImage
    from winclean.modules.ntfs import Volume, decode_runs
    assert decode_runs(b"\x21\x10\x00\x01\x11\x05\xF0\x01\x03\x00", 0) == [(256, 16), (240, 5), (None, 3)]
    im = NtfsImage(clusters=600)
    d = im.add_dir("资料")
    big = os.urandom(40000)
    im.add_file("大文件.bin", big, d, deleted=True, fragmented=True)
    im.add_file("小.txt", b"hello", d, deleted=True)
    im.add_file("被盖了.jpg", b"j" * 9000, d, deleted=True, overwritten=True)
    im.add_file("在用.txt", b"z" * 5000, d)
    raw = im.build()
    vol = Volume(lambda off, n: raw[off:off + n])
    assert vol.cluster == 4096 and vol.rec_size == 1024 and vol.count() == 64
    seen = {}
    from winclean.modules.ntfs import best_name, parse_record
    for n, rec in vol.records():
        r = parse_record(rec)
        if r and r["names"]:
            seen[best_name(r["names"])[1]] = (n, r)
    n, r = seen["大文件.bin"]
    assert not r["flags"] & 1 and len(r["runs"]) == 2 and vol.read_data(r) == big
    assert b"".join(vol.iter_data(r, chunk=4096)) == big and vol.overwritten(r) == 0
    assert vol.read_data(seen["小.txt"][1]) == b"hello"
    assert vol.overwritten(seen["被盖了.jpg"][1]) == 1.0
    assert seen["在用.txt"][1]["flags"] & 1
    rec = bytearray(raw[4 * 4096 + n * 1024:4 * 4096 + (n + 1) * 1024])
    rec[510] ^= 0xFF                                       # 扇区尾巴对不上 -> 当坏记录
    assert parse_record(bytes(rec)) is None


def test_undelete_scan_filter_and_recover(tmp_path):
    from winclean.backend.sim import SimBackend
    from winclean.backend.sim_ntfs import NtfsImage
    from winclean.gui.api import Api
    root = str(tmp_path / "m")
    from winclean.simdirty import build
    build(root, with_images=False)
    be = SimBackend(root)
    api = Api(be, str(tmp_path / "data"))
    ds = {x["drive"]: x for x in api.undel_drives()["drives"]}
    assert ds["D:"]["ok"] and ds["C:"]["system"]
    r = api.undel_scan("D:")
    assert r["ok"] and r["count"] == 7, r
    it = api.undel_items()["items"]
    by = {x["name"]: x for x in it}
    assert by["全家福.jpg"]["state"] == "good" and by["海边.jpg"]["state"] == "lost"
    assert by["报价单.xlsx"]["folder"] == "D:\\工作资料\\旧项目" and by["录音.mp3"]["folder"] == "D:"
    assert "还在的文件.txt" not in by
    assert by["旅行视频.mp4"]["state"] == "lost" and by["旅行视频.mp4"]["wiped"]     # 固态硬盘清掉了：开头对不上
    assert {x["name"] for x in it[-2:]} == {"海边.jpg", "旅行视频.mp4"}               # 恢复不了的排最后
    from winclean.modules.undelete import content_ok
    assert content_ok("a.jpg", b"\xFF\xD8\xFF\xE0..") and content_ok("a.jpg", b"\x12\x34") is False
    assert content_ok("a.txt", "你好，世界\r\n".encode("gbk")) and content_ok("a.txt", bytes(range(256)) * 4) is False
    assert content_ok("a.mp4", b"\0\0\0\x18ftypmp42") and content_ok("a.xyz", b"abc") is None and content_ok("a.xyz", b"\0" * 100) is False
    assert [x["name"] for x in api.undel_items(kind="图片", only_good=True)["items"]] == ["全家福.jpg"]
    assert [x["name"] for x in api.undel_items(q="年终")["items"]] == ["年终总结.docx"]
    bad = api.undel_recover([by["全家福.jpg"]["id"]], "D:\\恢复")
    assert not bad["ok"] and "不能恢复到 D: 盘本身" in bad["msg"]
    ok = api.undel_recover([by[n]["id"] for n in ("全家福.jpg", "年终总结.docx", "备忘.txt")], "E:\\拂尘恢复的文件")
    assert ok["ok"] and len(ok["done"]) == 3 and not ok["fail"]
    got = open(be.host_path("E:\\拂尘恢复的文件\\年终总结.docx"), "rb").read()
    assert got == b"PK\x03\x04" + b"docx" * 5000
    assert open(be.host_path("E:\\拂尘恢复的文件\\备忘.txt"), encoding="utf-8").read() == "明天上午十点开会"
    again = api.undel_recover([by["全家福.jpg"]["id"]], "E:\\拂尘恢复的文件")
    assert again["done"][0].endswith("全家福 (2).jpg")
    # 回收站清空后的 $R 文件：用 $I 里记的原名和原位置
    im = NtfsImage()
    rb = im.add_dir("S-1-5-21-1", im.add_dir("$Recycle.Bin"))
    p = "C:\\Users\\gong\\Desktop\\合同扫描.pdf"
    info = struct.pack("<qqqI", 2, 7000, 0, len(p) + 1) + (p + "\0").encode("utf-16-le")
    im.add_file("$IAB12CD.pdf", info, rb, deleted=True)
    im.add_file("$RAB12CD.pdf", b"%PDF" + b"p" * 7000, rb, deleted=True)
    open(os.path.join(root, ".ntfs", "F.img"), "wb").write(im.build())
    assert api.undel_scan("F:")["count"] == 1
    x = api.undel_items()["items"][0]
    assert x["name"] == "合同扫描.pdf" and x["folder"] == "C:\\Users\\gong\\Desktop" and x["bin"]


def test_undelete_usb_fat32_exfat_and_deep_carve(tmp_path):
    from winclean.backend.sim import SimBackend
    from winclean.backend.sim_fat import ROOT, FatImage, fake_jpeg, fake_pdf
    from winclean.gui.api import Api
    root = str(tmp_path / "m")
    from winclean.simdirty import build
    build(root, with_images=False)
    be = SimBackend(root)
    api = Api(be, str(tmp_path / "data"))
    ds = {x["drive"]: x for x in api.undel_drives()["drives"]}
    assert ds["F:"]["ok"] and ds["F:"]["fs"] == "FAT32" and ds["F:"]["usb"] and ds["F:"]["mode"] == "fat"
    r = api.undel_scan("F:")
    assert r["ok"] and r["count"] == 7, r
    by = {x["name"]: x for x in api.undel_items()["items"]}
    assert set(by) == {"宝宝满月.jpg", "毕业照.jpg", "论文定稿.docx", "_EADME.TXT", "演唱会.mp4", "通讯录.csv", "海边日落.jpg"}
    assert by["海边日落.jpg"]["folder"] == "F:\\旅行" and by["海边日落.jpg"]["check"] is True
    assert by["宝宝满月.jpg"]["folder"] == "F:\\照片" and by["通讯录.csv"]["folder"] == "F:\\旧手机备份"
    assert by["_EADME.TXT"]["guess"] and by["演唱会.mp4"]["state"] == "lost"
    assert by["_EADME.TXT"]["check"] is True and by["通讯录.csv"]["check"] is True
    # 毕业照放在 65535 簇以后，删的时候高位被清零了：靠开头的记号找回真正的位置
    assert by["毕业照.jpg"]["state"] == "good" and by["毕业照.jpg"]["check"] is True
    ok = api.undel_recover([by[n]["id"] for n in ("宝宝满月.jpg", "毕业照.jpg", "通讯录.csv", "演唱会.mp4")], "E:\\U盘恢复")
    assert ok["ok"] and len(ok["done"]) == 3 and len(ok["fail"]) == 1 and "演唱会" in ok["fail"][0]
    assert open(be.host_path("E:\\U盘恢复\\毕业照.jpg"), "rb").read() == fake_jpeg(3, 7000)
    assert open(be.host_path("E:\\U盘恢复\\宝宝满月.jpg"), "rb").read() == fake_jpeg(2, 9000)
    assert open(be.host_path("E:\\U盘恢复\\通讯录.csv"), "rb").read().decode("gbk").startswith("姓名,电话")
    # 深度找回：格式化前留下的照片（用拍摄时间起名）和 PDF；已经找到的不重复列
    c = api.undel_carve("F:")
    assert c["ok"] and c["count"] == 2, c
    carved = [x for x in api.undel_items()["items"] if x.get("carved")]
    names = sorted(x["name"] for x in carved)
    assert names[0].startswith("文档_0001.pdf") and names[1] == "照片_20250801_143205.jpg", names
    ok = api.undel_recover([x["id"] for x in carved], "E:\\U盘恢复")
    assert ok["ok"] and len(ok["done"]) == 2
    assert open(be.host_path("E:\\U盘恢复\\文档_0001.pdf"), "rb").read() == fake_pdf("合同")
    assert open(be.host_path("E:\\U盘恢复\\照片_20250801_143205.jpg"), "rb").read() == fake_jpeg(4, 8000, "2025:08:01 14:32:05")
    # exFAT：名字很长、删掉的文件夹、FAT 链还在的不连续文件
    im = FatImage("exFAT", ncl=3000, cs=4096)
    cam = im.add_dir("相机")
    im.add_file("活着的.jpg", fake_jpeg(1), cam)
    long = "很长很长的名字超过十五个字的照片文件呀呀呀.jpg"
    im.add_file(long, fake_jpeg(5, 30000), cam, deleted=True)
    mp4 = b"\0\0\0\x18ftypmp42" + b"\0" * 4 + b"isommp42" + struct.pack(">I", 108) + b"moov" + b"m" * 100 + \
        struct.pack(">I", 20008) + b"mdat" + b"x" * 20000
    im.add_file("片段.mp4", mp4, ROOT, deleted=True, fat_chain=True)
    gone = im.add_dir("删掉的", deleted=True)
    im.add_file("里面.txt", "内容".encode() * 100, gone, deleted=True)
    open(os.path.join(root, ".ntfs", "H.img"), "wb").write(im.build())
    os.makedirs(os.path.join(root, "H"), exist_ok=True)
    assert {x["drive"]: x for x in api.undel_drives()["drives"]}["H:"]["fs"] == "exFAT"
    assert api.undel_scan("H:")["count"] == 3
    by = {x["name"]: x for x in api.undel_items()["items"]}
    assert by[long]["folder"] == "H:\\相机" and by["里面.txt"]["folder"] == "H:\\删掉的" and by[long]["check"] is True
    ok = api.undel_recover([by[long]["id"], by["里面.txt"]["id"]], "E:\\U盘恢复")
    assert ok["ok"] and len(ok["done"]) == 2
    assert open(be.host_path("E:\\U盘恢复\\" + long), "rb").read() == fake_jpeg(5, 30000)
    # 格式坏了的盘：扫描不了，只能深度找回整个盘
    bad = bytearray(im.build())
    bad[:512] = bytes(512)
    open(os.path.join(root, ".ntfs", "H.img"), "wb").write(bad)
    d = {x["drive"]: x for x in api.undel_drives()["drives"]}["H:"]
    assert d["mode"] == "raw" and d["ok"]
    s = api.undel_scan("H:")
    assert not s["ok"] and "深度找回" in s["msg"]
    c = api.undel_carve("H:")
    assert c["ok"] and c["count"] == 3, c       # 活着的.jpg、长名字的照片、片段.mp4
    got = sorted(x["name"].rsplit(".", 1)[1] for x in api.undel_items()["items"] if x.get("carved"))
    assert got == ["jpg", "jpg", "mp4"]
    v = [x for x in api.undel_items()["items"] if x["name"].endswith(".mp4")][0]
    assert api.undel_recover([v["id"]], "E:\\U盘恢复")["ok"]
    assert open(be.host_path("E:\\U盘恢复\\" + v["name"]), "rb").read() == mp4


def test_imclean_finds_wechat4_custom_location(tmp_path):
    be, api = _qf_env(tmp_path)
    cfg = be.host_path(be.expand("%APPDATA%") + "\\Tencent\\xwechat\\config\\abc.ini")
    os.makedirs(os.path.dirname(cfg), exist_ok=True)
    open(cfg, "wb").write(b"D:\\wechat_files")
    h = be.host_path("D:\\wechat_files\\xwechat_files\\wxid_1\\cache\\x.dat")
    os.makedirs(os.path.dirname(h), exist_ok=True)
    open(h, "wb").write(b"c" * 4096)
    c = api.qf_check("imclean")
    assert any("D:\\wechat_files\\xwechat_files" in l["t"] for l in c["lines"]) and _opts(c) == ["cache"]


def test_close_question_warns_when_busy(env):
    from winclean.gui.api import Api
    from winclean.gui.app import close_question
    be, E, bk = env
    api = Api(be, bk)
    assert close_question(api) == ("确定要退出拂尘吗？", False)
    api._busy(True, "正在扫描 E 盘", stoppable=True)
    t, no = close_question(api)
    assert no and "正在扫描 E 盘" in t and "中断" in t
    api._busy(False)


def test_i18n_zh_en_resources_match_and_cover_all_code():
    """中英文资源一一对应：条目相同、占位符相同；代码、界面里用到的名字都在资源里；没漏下给人看的中文。"""
    import json
    import re
    import string
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    zh = json.load(open(os.path.join(root, "winclean/i18n/zh.json"), encoding="utf-8"))
    en = json.load(open(os.path.join(root, "winclean/i18n/en.json"), encoding="utf-8"))
    assert set(zh) == set(en)
    fmt = string.Formatter()

    def fields(s):
        return sorted((f or "", spec or "") for _, f, spec, _ in fmt.parse(s) if f is not None)
    for k in zh:
        assert fields(zh[k]) == fields(en[k]), k
        assert zh[k].count("\n") == en[k].count("\n"), k
        # 同样的参数两种语言都能填进去
        args = [1.5 if spec and spec[-1] in "fdX%" else "x" for f, spec in fields(zh[k])]
        n = max([int(f) for f, _ in fields(zh[k]) if f.isdigit()] + [-1]) + 1
        args = (args + ["x"] * n)[:n] if n else []
        if all(spec[-1:] not in "dX" for _, spec in fields(zh[k])):
            assert zh[k].format(*args) is not None and en[k].format(*args) is not None, k
    # 代码里用到的名字
    used = set()
    for dp, _, fs in os.walk(os.path.join(root, "winclean")):
        for f in fs:
            if f.endswith(".py"):
                used |= set(re.findall(r'\btr\("([\w.]+)"', open(os.path.join(dp, f), encoding="utf-8").read()))
    js = open(os.path.join(root, "winclean/gui/web/app.js"), encoding="utf-8").read()
    used |= set(re.findall(r'\bT\("([\w.]+)"', js))
    used |= set(re.findall(r'data-t="([\w.]+)"', open(os.path.join(root, "winclean/gui/web/index.html"), encoding="utf-8").read()))
    assert not used - set(zh), sorted(used - set(zh))[:10]
    # 界面文件里不再有写死的中文（注释除外）
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)
    assert not re.findall(r"[\u4e00-\u9fff]+", code)
    html = open(os.path.join(root, "winclean/gui/web/index.html"), encoding="utf-8").read()
    assert not re.findall(r"[\u4e00-\u9fff]+", re.sub(r"<!--.*?-->", "", html, flags=re.S))
    # 英文资源里只留下故意保留的中文（数据文件夹名、拼音示例）
    for k, v in en.items():
        for w in re.findall(r"[\u4e00-\u9fff]+", v):
            assert w in ("拂尘数据", "拂尘隔离", "工作报告"), (k, w)


def test_i18n_follows_system_language_and_english_ui_runs(tmp_path):
    """中文系统用中文，其他都用英文；FUCHEN_LANG 可以指定。英文下整套扫描能跑通，消息是英文。"""
    import re
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sim = str(tmp_path / "sim")
    code = (
        "import json, re\n"
        "from winclean.i18n import LANG, tr, js\n"
        "from winclean.simdirty import build\n"
        "from winclean.gui.api import Api\n"
        f"be, _ = build({sim!r}, with_images=False)\n"
        f"api = Api(be, {str(tmp_path / 'data')!r})\n"
        "r = api.checkup()\n"
        "out = {'lang': LANG, 'name': tr('gui.app.5'), 'js': js()[:40], 'grade': r['grade'],\n"
        "       'msgs': [x['text'] for x in r['items']]}\n"
        "for kind in ('junk', 'registry', 'network', 'startup'):\n"
        "    s = api.scan(kind); assert s.get('ok', True) is not False, s\n"
        "print(json.dumps(out, ensure_ascii=False))\n")
    res = {}
    for lang in ("en", "zh"):
        env = dict(os.environ, FUCHEN_LANG=lang, PYTHONPATH=root)
        p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, encoding="utf-8", cwd=root, timeout=300)
        assert p.returncode == 0, p.stderr[-2000:]
        import json
        res[lang] = json.loads(p.stdout.strip().splitlines()[-1])
    assert res["en"]["lang"] == "en" and res["en"]["name"] == "Fuvo" and res["en"]["js"].startswith('window.LANG="en"')
    assert res["zh"]["lang"] == "zh" and res["zh"]["name"] == "拂尘"
    # 英文下体检结论和问题说明都是英文（文件名、软件名这类数据本身除外）
    assert res["en"]["msgs"] and len(res["en"]["msgs"]) == len(res["zh"]["msgs"])
    assert not re.search(r"[\u4e00-\u9fff]", res["en"]["grade"]) and re.search(r"[\u4e00-\u9fff]", res["zh"]["grade"])
    assert sum(bool(re.search(r"[\u4e00-\u9fff]", m)) for m in res["en"]["msgs"]) <= len(res["en"]["msgs"]) // 2
    # 识别规则：中文界面语言（主语言 0x04，含繁体）→ 中文，其余英文
    from winclean import i18n
    assert i18n._from_langid(0x0804) == "zh" and i18n._from_langid(0x0404) == "zh" and i18n._from_langid(0x0C04) == "zh"
    assert i18n._from_langid(0x0409) == "en" and i18n._from_langid(0x0411) == "en" and i18n._from_langid(0x0407) == "en"


def test_settings_language_saved_and_used_next_time(tmp_path):
    """设置页选语言：默认跟随系统；选了就存进“拂尘数据\\设置.json”，下次打开用选的；坏文件、不认识的项都不出错。"""
    import json
    import subprocess
    import sys
    from winclean import settings
    from winclean.gui.api import Api
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data = tmp_path / "拂尘数据"
    assert settings.load(str(data)) == {"language": "auto"}
    be, _ = build(str(tmp_path / "sim"), with_images=False)
    api = Api(be, str(data))
    g = api.settings_get()
    assert g["settings"]["language"] == "auto" and [x["code"] for x in g["languages"]][:2] == ["zh", "en"]
    assert {x["code"]: x["name"] for x in g["languages"]}["en"] == "English"
    # 现在是中文，选英文要重新打开；选回“跟随系统”（Linux 上是中文）就不用
    assert api.settings_set({"language": "en"})["restart"] is True
    assert json.load(open(data / "设置.json", encoding="utf-8"))["language"] == "en"
    assert api.settings_set({"language": "auto"})["restart"] is False
    # 不认识的项、类型不对的值不存
    api.settings_set({"language": "en", "hack": 1})
    api.settings_set({"language": 5})
    assert json.load(open(data / "设置.json", encoding="utf-8")) == {"language": "en"}
    # 模拟环境没有“重新打开”的办法时，说清楚
    assert api.restart()["ok"] is False

    def lang_with(extra_env):
        env = {k: v for k, v in os.environ.items() if k not in ("FUCHEN_LANG", "FUCHEN_DATA_DIR")}
        env.update(extra_env, PYTHONPATH=root)
        p = subprocess.run([sys.executable, "-c", "from winclean.i18n import LANG, tr; print(LANG, tr('gui.app.5'))"],
                           env=env, capture_output=True, text=True, encoding="utf-8", cwd=str(tmp_path))
        assert p.returncode == 0, p.stderr
        return p.stdout.split()
    # 下次打开：用设置里选的英文；数据文件夹按 exe（这里是当前目录）旁边找
    assert lang_with({}) == ["en", "Fuvo"]
    assert lang_with({"FUCHEN_DATA_DIR": str(data)}) == ["en", "Fuvo"]
    # 测试用的环境变量优先
    assert lang_with({"FUCHEN_LANG": "zh"}) == ["zh", "拂尘"]
    # 选回跟随系统 → 系统语言（Linux 模拟环境是中文）
    settings.save(str(data), {"language": "auto"})
    assert lang_with({}) == ["zh", "拂尘"]
    # 选的语种资源没了（比如以后删掉某个语种）→ 跟随系统；文件写坏了也一样
    (data / "设置.json").write_text('{"language": "xx"}', encoding="utf-8")
    assert lang_with({}) == ["zh", "拂尘"]
    (data / "设置.json").write_text("{坏了", encoding="utf-8")
    assert lang_with({}) == ["zh", "拂尘"] and settings.load(str(data)) == {"language": "auto"}
