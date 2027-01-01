"""进程体检：藏起来的、冒充系统的、被注入的要能挑出来；正常软件不乱报。"""
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from winclean.backend.base import REG_SZ
from winclean.backend.sim import SimBackend
from winclean.modules.proccheck import ProcCheck

RUN = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run"
S32 = "C:\\Windows\\System32\\"
TMP = "C:\\Users\\gong\\AppData\\Local\\Temp\\"


def add(be, pid, exe, ppid=600, mods=(), on_disk=True, sig="ok", signer="某公司", **kw):
    if on_disk:
        hp = be.host_path(exe)
        os.makedirs(os.path.dirname(hp), exist_ok=True)
        open(hp, "wb").write(b"x")
    be.fx["procs"].append({"pid": pid, "name": exe.rsplit("\\", 1)[-1], "exe": exe, "ppid": ppid, "start": pid,
                           "modules": list(mods), **kw})
    be.fx["sigs"][exe.lower()] = {"state": sig, "signer": signer}


@pytest.fixture
def be(tmp_path):
    b = SimBackend(str(tmp_path / "sim"))
    b.fx["procs"], b.fx["sigs"], b.fx["file_info"], b.fx["hidden"] = [], {}, {}, []
    add(b, 600, S32 + "services.exe", ppid=500, signer="Microsoft Windows", denied=True)
    add(b, 700, S32 + "svchost.exe", signer="Microsoft Windows")
    add(b, 800, "C:\\Program Files\\Good\\good.exe", mods=["C:\\Program Files\\Good\\lib\\a.dll"])
    return b


def run(be, sign=True):
    c = ProcCheck(be)
    c.scan()
    if sign:
        c.sign()
    return c, c.view()


def test_clean_pc_reports_nothing(be):
    add(be, 900, "D:\\tools\\green\\green.exe", sig="none", signer="")                      # 只是没签名
    add(be, 901, TMP + "setup.exe")                                                          # 在临时目录，但签名有效
    _c, v = run(be)
    assert v["check"] == [] and v["parts"] == []
    assert v["total"] == 5 and v["denied"] == 1
    g = next(x for x in v["rest"] if x["name"] == "green.exe")
    assert g["why"] and g["can_end"]                                                         # 说明没签名，但不进“建议检查”
    assert not next(x for x in v["rest"] if x["name"] == "svchost.exe")["can_end"]


def test_strong_signs_show_before_signature_check(be):
    add(be, 901, TMP + "svchost.exe")                                                        # 冒充
    add(be, 902, S32 + "svchost.exe", ppid=800)                                              # 不是 services 启动的
    add(be, 903, "C:\\Program Files\\Host\\host.exe", inmem=1)                               # 内存里藏着程序
    be.fx["hidden"] = [{"pid": 4444, "exe": ""}]
    _c, v = run(be, sign=False)
    assert not v["signed"]
    names = [x["name"] for x in v["check"]]
    assert sorted(x["id"] for x in v["check"]) == sorted(
        [(TMP + "svchost.exe").lower(), (S32 + "svchost.exe").lower(), "c:\\program files\\host\\host.exe", "pid:4444"]), names
    assert all(x["why"] for x in v["check"])
    json.dumps(v)


def test_weak_signs_must_add_up(be):
    x = TMP + "a\\updater.exe"
    add(be, 901, x, sig="none", signer="")
    _c, v = run(be)
    assert v["check"] == []
    be.reg_set(RUN, "upd", REG_SZ, f'"{x}"')
    _c, v = run(be)
    assert [r["id"] for r in v["check"]] == [x.lower()] and len(v["check"][0]["why"]) == 3
    assert v["check"][0]["can_boot_off"]


def test_deleted_program_still_running(be):
    add(be, 901, TMP + "ghost.exe", on_disk=False, sig="missing", signer="")
    add(be, 902, "C:\\Program Files\\Upd\\upd.exe", on_disk=False, sig="missing", signer="")  # 刚升级完的正常软件
    _c, v = run(be)
    assert [x["name"] for x in v["check"]] == ["ghost.exe"]


def test_reused_parent_id_is_not_trusted(be):
    add(be, 650, S32 + "svchost.exe", ppid=800)           # 父编号 800 比它启动得还晚：编号被别的程序接手了
    assert run(be)[1]["check"] == []


def test_foreign_parts_grouped_by_owner(be):
    vpn = "C:\\Program Files (x86)\\Vpn\\x\\"
    for n in ("a.dll", "b.dll"):
        be.fx["sigs"][(vpn + n).lower()] = {"state": "ok", "signer": "VPN 公司"}
    bad = TMP + "hook.dll"
    be.fx["sigs"][bad.lower()] = {"state": "none", "signer": ""}
    ms = "C:\\Program Files\\Common Files\\microsoft shared\\ink\\tip.dll"
    be.fx["sigs"][ms.lower()] = {"state": "ok", "signer": "Microsoft Windows"}
    same = "D:\\Office\\cfg.dll"
    be.fx["sigs"][same.lower()] = {"state": "ok", "signer": "K"}
    be.fx["file_info"][same.lower()] = {"product": "P", "company": "K"}
    be.fx["file_info"]["c:\\program files\\kapp\\k.exe"] = {"product": "P", "company": "K"}
    store = "C:\\Program Files\\WindowsApps\\X_1\\x.dll"
    add(be, 901, "C:\\Program Files\\A\\a.exe", mods=[vpn + "a.dll", vpn + "b.dll", bad, ms, store, S32 + "n.dll"])
    add(be, 902, "C:\\Program Files\\B\\b.exe", mods=[vpn + "a.dll"])
    add(be, 903, "C:\\Program Files\\KApp\\k.exe", mods=[same])
    _c, v = run(be)
    assert [(x["path"], x["into"], x["company"]) for x in v["parts"]] == [(vpn[:-1], ["a.exe", "b.exe"], "VPN 公司")]
    assert [(x["kind"], x["path"], x["into"]) for x in v["check"]] == [("part", bad, ["a.exe"])]
    assert not v["check"][0]["can_end"]


def test_own_pieces_are_not_foreign(be):
    """真机上碰到的误报：自带 Java 释放的临时组件、没签名的程序带没签名的组件、Python 加载自己的库、同一签名者。"""
    add(be, 901, "D:\\tools\\Shell 4.5\\jre\\bin\\jhost.exe", mods=["D:\\tools\\Shell 4.5\\temp\\jna\\j1\\jna.dll"])
    add(be, 902, "D:\\other\\stub.exe", sig="none", signer="", mods=[TMP + "ns.tmp\\nsExec.dll"])
    add(be, 903, "D:\\Python\\python.exe", mods=["E:\\proj\\.venv\\Lib\\cv2.pyd"])
    add(be, 904, "C:\\Program Files\\Q\\q.exe", signer="Q 公司", mods=["C:\\Users\\gong\\.q\\p\\q.dll"])
    for m, s in (("d:\\tools\\shell 4.5\\temp\\jna\\j1\\jna.dll", "none"), (TMP.lower() + "ns.tmp\\nsexec.dll", "none"),
                 ("e:\\proj\\.venv\\lib\\cv2.pyd", "none"), ("c:\\users\\gong\\.q\\p\\q.dll", "ok")):
        be.fx["sigs"][m] = {"state": s, "signer": "Q 公司" if s == "ok" else ""}
    _c, v = run(be)
    assert v["check"] == [] and v["parts"] == [], v


def test_actions(be, tmp_path):
    x = TMP + "up.exe"
    add(be, 901, x, sig="none", signer="")
    add(be, 902, x, sig="none", signer="")
    be.reg_set(RUN, "upd", REG_SZ, f'"{x}"')
    c, _v = run(be)
    with pytest.raises(ValueError):
        c.end((S32 + "svchost.exe").lower())
    with pytest.raises(ValueError):
        c.end("c:\\没有的.exe")
    assert not c.boot_off(x.lower(), str(tmp_path / "bk")).get("errors")
    assert c.end(x.lower()) == {"done": 2, "errors": []}
    assert {p["pid"] for p in be.processes()} == {600, 700, 800}
    from winclean.modules.startup import StartupManager
    assert not next(f for f in StartupManager(be).scan() if f.title == "upd").extra["enabled"]


def test_api(be, tmp_path):
    from winclean.gui.api import Api
    api = Api(be, data_dir=str(tmp_path / "d"))
    assert api.proc_sign()["ok"] is False                                                     # 还没查过
    add(be, 901, TMP + "svchost.exe")
    r = api.proc_check()
    assert not r["signed"] and len(r["check"]) == 1
    r = api.proc_sign()
    assert r["ok"] and r["signed"]
    json.dumps(r)
    rid = r["check"][0]["id"]
    assert api.proc_defender(rid)["ok"]
    assert api.proc_end(rid)["ok"] and not api.proc_end("x")["ok"]
    assert not api.proc_check()["check"]


# ---------- 真 Windows：用无害的样本验证真能识别 ----------
win = pytest.mark.skipif(sys.platform != "win32", reason="只在 Windows 上")
CHILD = r'''
import ctypes as C, sys, time
k = C.WinDLL("kernel32"); k.VirtualAlloc.restype = C.c_void_p; k.VirtualAlloc.argtypes = [C.c_void_p, C.c_size_t, C.c_uint32, C.c_uint32]
if sys.argv[1] == "mem":                       # 在自己的内存里放一份程序文件，只放着，不运行
    d = open(C.WinDLL("version")._name if False else r"C:\Windows\System32\version.dll", "rb").read()
    p = k.VirtualAlloc(None, len(d), 0x3000, 0x40); C.memmove(p, d, len(d))
elif sys.argv[1] == "jit":                     # 浏览器那种正常的可执行内存：不能报
    p = k.VirtualAlloc(None, 65536, 0x3000, 0x40); C.memmove(p, b"\x90" * 65536, 65536)
print("ready", flush=True); time.sleep(60)
'''


@win
def test_real_windows_samples(tmp_path):
    from winclean.backend.windows import WindowsBackend
    be = WindowsBackend()
    dll = str(tmp_path / "hook_sample.dll")
    d = bytearray(open("C:\\Windows\\System32\\version.dll", "rb").read())
    d[0x50] ^= 1                                # 改一个不影响运行的字节，签名目录里就查不到它了
    open(dll, "wb").write(d)
    fake = str(tmp_path / "svchost.exe")
    shutil.copy("C:\\Windows\\System32\\PING.EXE", fake)
    ps = [subprocess.Popen([sys.executable, "-c", CHILD, *a], stdout=subprocess.PIPE) for a in (["mem"], ["jit"])]
    # 让一个签名有效的程序（PowerShell）加载那个没签名的组件
    ps.append(subprocess.Popen(["powershell", "-NoProfile", "-Command", "$k=Add-Type -PassThru -Name K -Namespace N -MemberDefinition "
                                "'[DllImport(\"kernel32\",CharSet=CharSet.Unicode)]public static extern IntPtr LoadLibrary(string p);';"
                                f"[void]$k::LoadLibrary('{dll}');'ready';Start-Sleep 60"], stdout=subprocess.PIPE))
    f = subprocess.Popen([fake, "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        for p in ps:
            assert p.stdout.readline().strip() == b"ready"
        time.sleep(0.3)
        t = time.time()
        raw = be.proc_scan()
        print("扫描秒数", round(time.time() - t, 1), "进程", len(raw["procs"]))
        by = {x["pid"]: x for x in raw["procs"]}

        def kid(p):                             # 虚拟环境的 python.exe 会再开一个真正的 python
            return [x for x in raw["procs"] if x["pid"] == p.pid or x["ppid"] == p.pid]
        assert sum(x["inmem"] for x in kid(ps[0])) == 1
        assert sum(x["inmem"] for x in kid(ps[1])) == 0
        assert any(m.lower().endswith("hook_sample.dll") for x in kid(ps[2]) for m in x["modules"])
        assert raw["hidden"] == []
        assert by[f.pid]["exe"].lower() == fake.lower() and by[f.pid]["ppid"] == os.getpid()
        assert be.signature(dll)["state"] in ("none", "changed", "bad")
        assert be.signature("C:\\Windows\\System32\\cmd.exe")["state"] == "ok"                   # 在签名目录里
        e = be.signature("C:\\Windows\\explorer.exe")
        assert e["state"] == "ok" and e["signer"].startswith("Microsoft")
        c = ProcCheck(be)
        c.raw = raw
        c.raw["procs"] = [x for p in ps + [f] for x in kid(p)]
        c.sign()
        v = c.view()
        why = {x["path"].lower(): x for x in v["check"]}
        assert fake.lower() in why and dll.lower() in why, why.keys()
    finally:
        for p in ps + [f]:
            subprocess.run(["taskkill", "/f", "/t", "/pid", str(p.pid)], capture_output=True)
            p.wait()


def test_checkup_includes_processes(be, tmp_path):
    """电脑体检：没事报平安；小迹象凑起来的只提醒；冒充、隐藏才扣分；一键修复不碰进程。"""
    from winclean.gui.api import Api
    api = Api(be, data_dir=str(tmp_path / "d"))
    assert api.proc_last() == {"ok": False}

    def item():
        r = api.checkup()
        xs = [i for i in r["items"] if i["key"] == "proccheck"]
        assert len(xs) == 1
        return xs[0]
    i = item()
    assert (i["level"], i["deduct"]) == ("ok", 0)
    x = TMP + "a\\updater.exe"
    add(be, 901, x, sig="none", signer="")
    be.reg_set(RUN, "upd", REG_SZ, f'"{x}"')
    add(be, 902, "C:\\Program Files\\Host\\host.exe", inmem=1)                                # 加壳的正规软件也会这样
    i = item()
    assert (i["level"], i["deduct"]) == ("warn", 0) and "2" in i["text"]
    add(be, 903, TMP + "svchost.exe")
    i = item()
    assert (i["level"], i["deduct"]) == ("danger", 10) and "svchost.exe" in i["text"]
    for n in range(4):
        be.fx["hidden"].append({"pid": 4000 + n, "exe": ""})
    assert item()["deduct"] == 20                                                             # 封顶
    last = api.proc_last()                                                                     # 点进去直接看刚才的结果
    assert last["ok"] and last["signed"] and len(last["check"]) == 7 and last["at"]
    json.dumps(last)
    before = {p["pid"] for p in be.processes()}
    api.fix_all()
    assert {p["pid"] for p in be.processes()} == before


def test_checkup_survives_process_failure(be, tmp_path, monkeypatch):
    from winclean.modules.checkup import run_checkup

    def boom(tick=None):
        raise OSError("x")
    monkeypatch.setattr(be, "proc_scan", boom)
    i = [i for i in run_checkup(be).items if i.key == "proccheck"]
    assert len(i) == 1 and i[0].level == "warn" and not i[0].deduct
