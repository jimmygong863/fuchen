"""AI 工具瘦身：规则库能读能打包；该找的找得到；对话、凭据、系统目录无论规则怎么写都不删。"""
import copy
import os
import time

import pytest

from winclean import rules as R
from winclean.backend.base import REG_SZ
from winclean.backend.sim import SimBackend
from winclean.modules.aitools import AiTools

U = "C:\\Users\\gong"
MEM = U + "\\.qoder-cn\\plugins\\data\\qoder-memory\\internal-agent-config"


def put(be, path, size=10, days=30):
    p = be.host_path(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"x" * size)
    t = time.time() - days * 86400
    os.utime(p, (t, t))


def has(be, path):
    return os.path.exists(be.host_path(path))


def book(*tool_rules, **tool):
    t = {"id": "t", "name": "T", "vendor": "", "verified": "2027-01-01", "homes": ["~\\.t"], "rules": list(tool_rules), **tool}
    return {"schema": R.SCHEMA, "version": "1", "tools": [t], "hints": []}


def rows(be, b=None):
    a = AiTools(be, b)
    v = a.scan()
    return a, {r["id"]: r for t in v["tools"] for r in t["rows"]}, v


@pytest.fixture
def be(tmp_path):
    return SimBackend(str(tmp_path / "sim"))


@pytest.fixture
def qoder(be):
    put(be, U + "\\.qoder-cn\\bin\\git\\mingw64\\git.exe", 50)
    for n, d in (("a", 40), ("b", 20), ("c", 1)):
        put(be, f"{MEM}\\{n}\\bin\\git\\mingw64\\git.exe", 50, 90)
        put(be, f"{MEM}\\{n}\\projects\\p\\chat.jsonl", 5, d)
        put(be, f"{MEM}\\{n}\\.auth\\machine_id", 5, d)
    return be


# ---------- 规则库本身 ----------
def test_builtin_rules_are_valid_and_pack_round_trip():
    b = R.load()
    assert R.problems(b) == []
    assert R.unpack(R.pack(b)) == b
    assert len(R.pack(b)) < 60_000
    assert len(b["tools"]) >= 20


def test_packed_module_is_used_in_exe(tmp_path, monkeypatch):
    p = tmp_path / "_packed.py"
    R.write_packed(str(p))
    ns = {}
    exec(p.read_text(encoding="utf-8"), ns)
    assert R.unpack(ns["DATA"]) == R.load()


@pytest.mark.parametrize("change,word", [
    (lambda r: r.update(kind="chat", level="clean"), "level"),
    (lambda r: r.update(kind="nope"), "kind"),
    (lambda r: r.update(path="C:\\Windows\\*"), "path"),
    (lambda r: r.update(path="~\\*"), "path"),
    (lambda r: r.update(path="~\\.t\\..\\x"), "path"),
    (lambda r: r.update(agee=3), "agee"),
])
def test_bad_rules_stop_the_build(change, word):
    b = book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"})
    assert R.problems(b) == []
    change(b["tools"][0]["rules"][0])
    assert any(word in x for x in R.problems(b))


# ---------- 找得到 ----------
def test_qoder_copies_only_git_is_taken(qoder):
    a, rs, _v = rows(qoder)
    r = rs["qoder-cn.git-copies"]
    assert r["level"] == "review" and not r["checked"] and r["count"] == 2      # c 昨天还在用
    res = a.clean([r["id"]])
    assert res["done"] == 2 and not res["errors"]
    for n in "ab":
        assert not has(qoder, f"{MEM}\\{n}\\bin\\git") and has(qoder, f"{MEM}\\{n}\\projects\\p\\chat.jsonl") and has(qoder, f"{MEM}\\{n}\\.auth\\machine_id")
    assert has(qoder, f"{MEM}\\c\\bin\\git\\mingw64\\git.exe") and has(qoder, U + "\\.qoder-cn\\bin\\git\\mingw64\\git.exe")


def test_copies_kept_when_original_is_gone(qoder):
    os.remove(qoder.host_path(U + "\\.qoder-cn\\bin\\git\\mingw64\\git.exe"))
    os.rmdir(qoder.host_path(U + "\\.qoder-cn\\bin\\git\\mingw64"))
    assert "qoder-cn.git-copies" not in rows(qoder)[1]


def test_old_versions_keep_newest_in_registered_install_folder(be):
    k = "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\q"
    be.reg_set(k, "DisplayName", REG_SZ, "Qoder CN 0.6.14")
    be.reg_set(k, "DisplayIcon", REG_SZ, "E:\\Qoder CN\\uninstallerIcon.ico")      # 真机上就是这样，没写安装位置
    for v, d in (("0.6.12", 9), ("0.6.13", 5), ("0.6.14", 1)):
        put(be, f"E:\\Qoder CN\\.qoder-versions\\{v}\\app.js", 50, d)
    put(be, "E:\\Qoder CN\\.qoder-versions\\0.6.9\\app.js", 50, 0)              # 刚被碰过的老版本：按版本号比，不看时间
    put(be, "E:\\Qoder CN\\.qoder-versions\\current.json", 5, 0)                # 状态文件不是版本，不能算进来
    r = rows(be)[1]["qoder-cn.old-versions"]
    assert sorted(p.rsplit("\\", 1)[-1] for p in r["paths"]) == ["0.6.12", "0.6.9"]


def test_sizes_are_not_counted_twice_through_links(be):
    put(be, "D:\\WorkBuddyData\\logs\\old.log", 100, 30)
    put(be, "D:\\WorkBuddyData\\projects\\a.jsonl", 100, 30)
    os.makedirs(be.host_path(U), exist_ok=True)
    os.symlink(be.host_path("D:\\WorkBuddyData"), be.host_path(U + "\\.workbuddy"))
    b = book({"id": "log", "path": "~\\.workbuddy\\logs\\*", "kind": "log"}, homes=["~\\.workbuddy", "*:\\WorkBuddyData"])
    a, rs, v = rows(be, b)
    assert v["tools"][0]["size"] == 200
    assert rs["t.log"]["paths"] == ["D:\\WorkBuddyData\\logs\\old.log"]       # 搬到别的盘：按真实位置
    assert a.clean(["t.log"])["done"] == 1 and has(be, "D:\\WorkBuddyData\\projects\\a.jsonl")


def test_moved_task_folder_is_still_shown(be):
    put(be, "D:\\WB\\tasks\\a", 70)
    os.makedirs(be.host_path(U), exist_ok=True)
    os.symlink(be.host_path("D:\\WB\\tasks"), be.host_path(U + "\\WorkBuddy"))
    rs = rows(be, book({"id": "w", "path": "~\\WorkBuddy", "kind": "work"}, homes=["~\\WorkBuddy"]))[1]
    assert rs["t.w"]["size"] == 70 and rs["t.w"]["level"] == "show"


def test_update_downloads_are_not_the_users_downloads_folder(be):
    put(be, "E:\\App\\.upd\\downloads\\a.zip")
    put(be, U + "\\Downloads\\x\\a.zip")
    b = book({"id": "a", "path": "*:\\App\\.upd\\downloads\\*", "kind": "installer"}, {"id": "b", "path": "~\\Downloads\\x\\*", "kind": "installer"},
             homes=["*:\\App", "~\\Downloads\\x"])
    rs = rows(be, b)[1]
    assert rs["t.a"]["level"] == "review" and rs["t.b"]["level"] == "show"


def test_unknown_ai_folders_are_listed_only(be):
    put(be, U + "\\.superagent\\x", 300)
    put(be, U + "\\.ssh\\id", 300)
    b = book()
    b["hints"] = ["agent"]
    _a, rs, v = rows(be, b)
    assert [x["path"] for x in v["unknown"]] == [U + "\\.superagent"] and not rs


# ---------- 底线 ----------
def test_unverified_rules_only_show(be):
    put(be, U + "\\.t\\cache\\x")
    a, rs, _v = rows(be, book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"}, verified=""))
    assert rs["t.r"]["level"] == "show"
    assert a.clean(["t.r"])["done"] == 0 and has(be, U + "\\.t\\cache\\x")


@pytest.mark.parametrize("path,rule", [
    (U + "\\.t\\sessions\\a.jsonl", "~\\.t\\sessions"),            # 对话
    (U + "\\.t\\cache\\sub\\.credentials.yaml", "~\\.t\\cache"),    # 里面藏着凭据
    (U + "\\.t\\cache\\state.vscdb", "~\\.t\\cache"),               # 里面有数据库
    ("C:\\Program Files\\T\\cache\\x", "*:\\Program Files\\T\\cache"),
    ("D:\\T\\x", "*:\\T"),                                          # 太靠近盘符
])
def test_floor_cannot_be_lowered_by_rules(be, path, rule):
    put(be, path)
    a, rs, _v = rows(be, book({"id": "r", "path": rule, "kind": "cache"}, homes=[rule]))
    assert rs["t.r"]["level"] == "show", rs
    assert a.clean(["t.r"])["done"] == 0 and has(be, path)


def test_link_target_is_never_removed(be):
    put(be, "D:\\mine\\keep\\x")
    os.makedirs(be.host_path(U + "\\.t"), exist_ok=True)
    os.symlink(be.host_path("D:\\mine\\keep"), be.host_path(U + "\\.t\\cache"))
    a, rs, _v = rows(be, book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"}))
    assert "t.r" not in rs and a.clean(["t.r"])["done"] == 0 and has(be, "D:\\mine\\keep\\x")


def test_running_tool_is_not_touched(be):
    put(be, U + "\\.t\\cache\\x")
    b = book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"}, exe=["t.exe"])
    a, rs, v = rows(be, b)
    assert rs["t.r"]["checked"] and not v["tools"][0]["running"]
    be.net["running"] = ["D:\\app\\T.exe"]
    res = a.clean(["t.r"])
    assert res["done"] == 0 and res["busy"] == ["T"] and has(be, U + "\\.t\\cache\\x")
    assert rows(be, b)[2]["tools"][0]["running"]


def test_rechecked_right_before_cleaning(be):
    put(be, U + "\\.t\\cache\\x")
    a, _rs, _v = rows(be, book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"}))
    put(be, U + "\\.t\\cache\\auth.json")                          # 扫描之后才出现的凭据
    assert a.clean(["t.r"])["done"] == 0 and has(be, U + "\\.t\\cache\\x")


def test_paths_too_long_for_recycle_bin_are_left_alone(be):
    """超长路径进不了回收站，Windows 会改问“永久删除吗”：不能走到那一步。"""
    long = U + "\\.t\\cache\\" + "\\".join(["d" * 60] * 4) + "\\x"
    put(be, long)
    a, rs, _v = rows(be, book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"}))
    assert rs["t.r"]["level"] == "show" and rs["t.r"]["why"] == "long"
    assert a.clean(["t.r"])["done"] == 0 and has(be, long)


def test_goes_to_recycle_bin(be):
    put(be, U + "\\.t\\cache\\x", 1000)
    a, _rs, v = rows(be, book({"id": "r", "path": "~\\.t\\cache", "kind": "cache"}))
    assert v["clean"] == 1000
    assert a.clean(["t.r"])["freed"] == 1000
    assert has(be, "C:\\$Recycle.Bin\\S-1-5-21-sim\\cache\\x")


def test_api_round_trip(qoder, tmp_path):
    from winclean.gui.api import Api
    api = Api(qoder, str(tmp_path / "d"))
    v = api.ai_scan()
    t = next(t for t in v["tools"] if t["id"] == "qoder-cn")
    assert t["size_text"] and v["version"]
    r = api.ai_clean(["qoder-cn.git-copies"])
    assert r["ok"] and r["msg"]
    assert api.ai_clean(["nope"])["ok"] is False
