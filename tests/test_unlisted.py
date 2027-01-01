"""没在 Windows 里登记卸载信息的软件：从进程、开机启动、图标、输入法、程序文件夹里找出来，并且不乱报。"""
import os

import pytest

from winclean.backend.base import REG_DWORD, REG_SZ
from winclean.backend.sim import SimBackend
from winclean.common import restore_backup
from winclean.modules.startup import make_lnk
from winclean.modules.unlisted import KBD, PRELOAD, SUBST, TIP, UnlistedApps

UN = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
RUN = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run"
SVC = "HKLM\\SYSTEM\\CurrentControlSet\\Services"
MENU = "C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs"
WB = "D:\\Program Files (x86)\\WanNengWBInput"


def touch(be, path, data=b"x"):
    p = be.host_path(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def proc(be, pid, exe):
    be.fx["procs"].append({"pid": pid, "name": exe.rsplit("\\", 1)[-1], "exe": exe})


@pytest.fixture
def be(tmp_path):
    b = SimBackend(str(tmp_path / "sim"))
    info = b.fx["file_info"] = {}
    # 万能五笔：没登记；有服务、在运行、有图标、是输入法
    for n in ("WnService.exe", "wnwb.exe", "core.dll"):
        touch(b, f"{WB}\\{n}")
    proc(b, 9001, f"{WB}\\WnService.exe")
    b.reg_set(f"{SVC}\\WnSvc", "ImagePath", REG_SZ, f'"{WB}\\WnService.exe"')
    b.reg_set(f"{SVC}\\WnSvc", "Start", REG_DWORD, 2)
    b.reg_set(f"{SVC}\\WnSvc", "Type", REG_DWORD, 0x10)
    touch(b, f"{MENU}\\万能五笔输入法\\万能五笔输入法.lnk", make_lnk(f"{WB}\\wnwb.exe"))
    info[f"{WB}\\wnwb.exe".lower()] = {"product": "万能五笔", "company": "某公司"}
    touch(b, "C:\\Windows\\System32\\wnTSF.ime")
    b.reg_set(f"{KBD}\\E0200804", "Layout File", REG_SZ, "wnTSF.ime")
    b.reg_set(f"{KBD}\\E0200804", "Layout Text", REG_SZ, "万能五笔输入法")
    b.reg_set(f"{KBD}\\00000409", "Layout File", REG_SZ, "KBDUS.DLL")
    b.reg_set(f"{KBD}\\00000409", "Layout Text", REG_SZ, "US")
    b.reg_set(PRELOAD, "1", REG_SZ, "00000409")
    b.reg_set(PRELOAD, "2", REG_SZ, "d0010804")
    b.reg_set(SUBST, "d0010804", REG_SZ, "E0200804")
    # 正常登记的：不能出现
    touch(b, "C:\\Program Files\\Tailscale\\tailscale-ipn.exe")
    b.reg_set(f"{UN}\\{{AAA}}", "DisplayName", REG_SZ, "Tailscale")              # 没写安装目录，靠名字对上
    proc(b, 9002, "C:\\Program Files\\Tailscale\\tailscale-ipn.exe")
    touch(b, "D:\\WPS\\12.1\\office6\\wps.exe")
    b.reg_set(f"{UN}\\Kingsoft", "DisplayName", REG_SZ, "WPS Office (12.1)")
    b.reg_set(f"{UN}\\Kingsoft", "InstallLocation", REG_SZ, "D:\\WPS\\12.1\\")
    proc(b, 9003, "D:\\WPS\\12.1\\office6\\wps.exe")
    # 微软的、系统的、应用商店的：不能出现
    touch(b, "C:\\Program Files\\Windows NT\\Accessories\\wordpad.exe")
    touch(b, f"{MENU}\\写字板.lnk", make_lnk("C:\\Program Files\\Windows NT\\Accessories\\wordpad.exe"))
    touch(b, "C:\\Program Files\\Foo Host\\host.exe")
    info["c:\\program files\\foo host\\host.exe"] = {"product": "Host", "company": "Microsoft Corporation"}
    proc(b, 9004, "C:\\Program Files\\Foo Host\\host.exe")
    proc(b, 9005, "C:\\Program Files\\WindowsApps\\X_1.0\\x.exe")
    return b


def by_name(be):
    return {x["name"]: x for x in UnlistedApps(be).list()}


def test_finds_wubi_once_with_reasons(be):
    r = by_name(be)
    assert set(r) == {"万能五笔输入法"}, set(r)                       # 五处线索合成一项，登记过的和系统的都不报
    x = r["万能五笔输入法"]
    assert x["root"] == WB and {"ime", "run", "boot", "menu"} <= set(x["why"])
    assert x["procs"] == ["WnService.exe"]
    assert not x["uninstaller"] and x["can_remove"]


def test_own_uninstaller_is_offered(be):
    touch(be, WB + "\\unins000.exe")
    x = by_name(be)["万能五笔输入法"]
    assert x["uninstaller"] == f'"{WB}\\unins000.exe"'
    u = UnlistedApps(be)
    u.uninstall(x)
    assert be.net["log"][-1] == f'launch "{WB}\\unins000.exe"'


def test_remove_stops_disables_and_recycles(be, tmp_path):
    u = UnlistedApps(be)
    x = next(iter(u.list()))
    r = u.remove(x, str(tmp_path / "bk"))
    assert not r["errors"], r
    assert not be.exists(WB) and not be.exists(f"{MENU}\\万能五笔输入法\\万能五笔输入法.lnk")
    assert all(p["pid"] != 9001 for p in be.processes())
    assert be.reg_get(f"{SVC}\\WnSvc", "Start") == 3
    assert not be.reg_key_exists(f"{KBD}\\E0200804")
    assert [d for _t, d in be.reg_values(PRELOAD).values()] == ["00000409"]   # 系统输入法还在
    assert be.reg_key_exists(f"{KBD}\\00000409") and not by_name(be)
    for b in r["backups"]:
        restore_backup(be, b[:-4] + ".json")
    assert be.reg_get(f"{KBD}\\E0200804", "Layout File") == "wnTSF.ime"
    assert be.reg_get(PRELOAD, "2") == "d0010804" and be.reg_get(SUBST, "d0010804") == "E0200804"


def test_never_leaves_user_without_an_input_method(be, tmp_path):
    be.reg_delete_value(PRELOAD, "1")
    u = UnlistedApps(be)
    r = u.remove(next(iter(u.list())), str(tmp_path / "bk"))
    assert r["errors"] and be.reg_key_exists(f"{KBD}\\E0200804") and be.exists(WB)   # 什么都没动
    assert any(p["pid"] == 9001 for p in be.processes())


def test_portable_app_elsewhere_is_listed_but_not_deletable(be, tmp_path):
    """放在自己文件夹里的绿色软件：列出来，但不提供删除（文件夹里可能还有用户自己的东西）。"""
    touch(be, "D:\\我的工具\\小工具\\bin\\tool.exe")
    proc(be, 9010, "D:\\我的工具\\小工具\\bin\\tool.exe")
    touch(be, "C:\\Users\\gong\\Downloads\\green.exe")
    proc(be, 9011, "C:\\Users\\gong\\Downloads\\green.exe")
    proc(be, 9012, "E:\\项目\\.venv\\Scripts\\python.exe")           # 开发环境里的：不报
    r = by_name(be)
    assert r["小工具"]["root"] == "D:\\我的工具\\小工具" and not r["小工具"]["can_remove"]
    assert r["green"]["root"] == "" and not r["green"]["can_remove"]
    assert len(r) == 3
    with pytest.raises(ValueError):
        UnlistedApps(be).remove(r["小工具"], str(tmp_path / "bk"))
    assert be.exists("D:\\我的工具\\小工具\\bin\\tool.exe")


def test_folder_only_and_modern_input_method(be):
    touch(be, "C:\\Program Files\\老软件\\old.exe")                    # 没运行、没图标，只有文件夹
    touch(be, "C:\\Program Files (x86)\\PinyinX\\3.1\\px.dll")
    c = "{12345678-0000-0000-0000-000000000001}"
    be.reg_set(f"{TIP}\\{c}\\LanguageProfile\\0x00000804\\{{1}}", "Description", REG_SZ, "某某拼音")
    be.reg_set(f"HKLM\\SOFTWARE\\Classes\\CLSID\\{c}\\InprocServer32", "", REG_SZ, "C:\\Program Files (x86)\\PinyinX\\3.1\\px.dll")
    m = "{12345678-0000-0000-0000-000000000002}"
    be.reg_set(f"{TIP}\\{m}\\LanguageProfile\\0x00000804\\{{1}}", "Description", REG_SZ, "微软拼音")
    be.reg_set(f"HKLM\\SOFTWARE\\Classes\\CLSID\\{m}\\InprocServer32", "", REG_SZ, "%SystemRoot%\\System32\\InputMethod\\x.dll")
    r = by_name(be)
    assert r["老软件"]["why"] == ["folder"]
    assert "ime" in r["某某拼音"]["why"] and r["某某拼音"]["root"] == "C:\\Program Files (x86)\\PinyinX"
    assert not r["某某拼音"]["can_remove"]                            # 新式输入法：先到 Windows 设置里移除，不硬删
    assert "微软拼音" not in r


def test_api_roundtrip(be, tmp_path):
    import json
    from winclean.gui.api import Api
    api = Api(be, data_dir=str(tmp_path / "data"))
    r = api.unlisted_list()
    json.dumps(r)
    x = r["items"][0]
    assert x["name"] == "万能五笔输入法" and "WnService.exe" in x["reason"] and "正在运行" in x["reason"]
    assert api.unlisted_uninstall(x["id"])["ok"] is False              # 没有自带卸载程序
    assert api.unlisted_remove("不存在的")["ok"] is False
    assert api.unlisted_remove(x["id"])["ok"] and not api.unlisted_list()["items"]


def test_helper_programs_and_data_folders(be):
    """真机上碰到的：微信小程序的数据文件夹、自带的 Java、共用文件夹、套壳软件的名字。"""
    R = "C:\\Users\\gong\\AppData\\Roaming\\"
    touch(be, "C:\\Program Files\\Tencent\\Weixin\\Weixin.exe")
    be.reg_set(f"{UN}\\Weixin", "DisplayName", REG_SZ, "微信")
    be.reg_set(f"{UN}\\Weixin", "InstallLocation", REG_SZ, "C:\\Program Files\\Tencent\\Weixin")
    proc(be, 9100, "C:\\Program Files\\Tencent\\Weixin\\Weixin.exe")
    for pid, up, exe in ((9101, 9100, "Tencent\\xwechat\\XPlugin\\WeChatAppEx.exe"), (9102, 9101, "Tencent\\xwechat\\XPlugin\\WeChatAppEx.exe"),
                         (9103, 1, "Lone\\lone.exe")):
        touch(be, R + exe)
        proc(be, pid, R + exe)
        be.fx["procs"][-1]["ppid"] = up
    touch(be, "D:\\tools\\Shell 4.5\\shell.exe")
    touch(be, "D:\\tools\\Shell 4.5\\jre\\bin\\java.exe")
    touch(be, f"{MENU}\\shell.exe - 快捷方式.lnk", make_lnk("D:\\tools\\Shell 4.5\\shell.exe"))
    proc(be, 9104, "D:\\tools\\Shell 4.5\\jre\\bin\\java.exe")
    touch(be, "C:\\Program Files\\Common Files\\Borland Shared\\bde.exe")
    touch(be, f"{MENU}\\BDE.lnk", make_lnk("C:\\Program Files\\Common Files\\Borland Shared\\bde.exe"))
    r = by_name(be)
    assert set(r) == {"万能五笔输入法", "shell", "Lone", "BDE"}, set(r)
    assert r["shell"]["procs"] == ["java.exe"] and set(r["shell"]["why"]) == {"run", "menu"}
    assert not r["Lone"]["can_remove"] and not r["BDE"]["can_remove"]      # 数据文件夹、共用文件夹都不给删
