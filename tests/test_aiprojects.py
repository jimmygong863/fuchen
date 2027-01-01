"""AI 工具按项目看：记录能连回项目；能重新生成的认得准；用户自己的文件怎样都不删。"""
import json
import os
import time

import pytest

from winclean import rules as R
from winclean.backend.sim import SimBackend
from winclean.modules.aiprojects import AiProjects
from tests.test_aitools import U, has, put

ID1, ID2 = "e953e344-f394-4a50-b40c-d6cb37d6ee19", "8ab63969-648c-4e55-8952-34dc1b14e8cc"
Q, WB = U + "\\.qoder-cn", U + "\\.workbuddy"


def text(be, path, s, days=40):
    put(be, path, 1, days)
    p = be.host_path(path)
    with open(p, "w", encoding="utf-8") as f:
        f.write(s)
    t = time.time() - days * 86400
    os.utime(p, (t, t))


def chat(be, path, cwd, days=40):
    text(be, path, json.dumps({"type": "x"}) + "\n" + json.dumps({"cwd": cwd, "content": "SECRET TALK"}) + "\n", days)


def scan(be):
    a = AiProjects(be)
    v = a.scan()
    return a, {p["name"]: p for p in v["projects"]}, v


def part(p, kind):
    return [x for x in p["parts"] if x["kind"] == kind]


@pytest.fixture
def be(tmp_path):
    b = SimBackend(str(tmp_path / "sim"))
    # Qoder：对话 + 文件历史
    chat(b, f"{Q}\\projects\\E--Work-demo\\{ID1}.jsonl", "E:\\Work\\demo")
    put(b, f"{Q}\\file-history\\{ID1}\\v1", 100, 40)
    put(b, f"{Q}\\file-history\\{ID2}\\v1", 100, 40)                   # 别的任务的
    put(b, "E:\\Work\\demo\\main.py", 10, 40)
    put(b, "E:\\Work\\demo\\package.json", 10, 40)
    put(b, "E:\\Work\\demo\\node_modules\\a\\i.js", 500, 40)
    put(b, "E:\\Work\\demo\\env\\pyvenv.cfg", 10, 40)
    put(b, "E:\\Work\\demo\\env\\Lib\\x.py", 300, 40)
    put(b, "E:\\Work\\demo\\data\\node_modules\\mine.txt", 50, 40)      # 旁边没有 package.json：可能是用户自己的
    put(b, "E:\\Work\\demo\\out\\movie.mp4", 9000, 40)
    return b


def test_records_are_linked_to_their_project(be):
    _a, ps, v = scan(be)
    p = ps["demo"]
    assert p["folder"] == "E:\\Work\\demo" and p["tools"] == ["Qoder CN"] and p["state"] == "ok"
    rec = part(p, "records")[0]
    assert sorted(x.rsplit("\\", 2)[-2] for x in rec["paths"]) == ["file-history", "projects"]
    assert not any(ID2 in x for x in rec["paths"]) and not rec["checked"]
    assert "SECRET TALK" not in json.dumps(v)


def test_rebuildable_folders_need_proof(be):
    r = part(scan(be)[1]["demo"], "rebuild")[0]
    assert sorted(r["paths"]) == ["E:\\Work\\demo\\env", "E:\\Work\\demo\\node_modules"] and not r["checked"]


def test_own_files_are_listed_but_cannot_be_cleaned(be, monkeypatch):
    monkeypatch.setattr("winclean.modules.aiprojects.BIG", 1000)
    a, ps, _v = scan(be)
    p = ps["demo"]
    assert [b["path"] for b in p["big"]] == ["E:\\Work\\demo\\out\\movie.mp4"]
    r = a.clean([x["id"] for x in p["parts"]] + ["E:\\Work\\demo", "E:\\Work\\demo\\out"])
    assert r["done"] == 4 and not r["errors"]
    for keep in ("main.py", "package.json", "out\\movie.mp4", "data\\node_modules\\mine.txt"):
        assert has(be, "E:\\Work\\demo\\" + keep)
    assert not has(be, "E:\\Work\\demo\\node_modules") and not has(be, f"{Q}\\file-history\\{ID1}") and has(be, f"{Q}\\file-history\\{ID2}")


def test_moved_workbuddy_task_folder(be):
    put(be, "D:\\WBD\\x", 1)
    put(be, "D:\\WB\\2026-10-10\\a.txt", 70, 90)
    os.symlink(be.host_path("D:\\WBD"), be.host_path(WB))
    os.symlink(be.host_path("D:\\WB"), be.host_path(U + "\\WorkBuddy"))
    chat(be, f"{WB}\\projects\\D-WB-2026-10-10\\{ID2}.jsonl", "c:\\Users\\gong\\WorkBuddy\\2026-10-10", 95)
    put(be, f"{WB}\\workspace\\sessions\\{ID2}\\modify_backup\\1", 5000, 1)   # 备份的时间会被整体改掉，不算“最近用过”
    put(be, "D:\\WB\\no-record\\b.txt", 30, 10)
    ps = scan(be)[1]
    p = ps["2026-10-10"]
    assert p["folder"] == "D:\\WB\\2026-10-10" and 88 < p["days"] < 92
    assert part(p, "records")[0]["size"] > 5000
    assert ps["no-record"]["folder"] == "D:\\WB\\no-record"


def test_missing_folder_is_not_confused_with_unplugged_drive(be):
    chat(be, f"{Q}\\projects\\E--Work-gone\\{ID2}.jsonl", "E:\\Work\\gone")
    chat(be, f"{Q}\\projects\\X--usb-p\\{ID2}.jsonl", "X:\\usb\\p")
    ps = scan(be)[1]
    assert ps["gone"]["state"] == "gone" and ps["p"]["state"] == "offline"


def test_cwd_must_match_record_name(be):
    """对话里提到过别的文件夹，不能张冠李戴。"""
    chat(be, f"{Q}\\projects\\E--Other-thing\\{ID2}.jsonl", "E:\\Work\\demo")
    ps = scan(be)[1]
    assert ps["E--Other-thing"]["state"] == "unknown" and ID2 not in json.dumps(ps["demo"])


def test_cursor_by_name_remote_and_database(be):
    ws = U + "\\AppData\\Roaming\\Cursor\\User\\workspaceStorage"
    text(be, ws + "\\aa\\workspace.json", json.dumps({"folder": "file:///e%3A/Work/demo"}))
    put(be, ws + "\\aa\\state.vscdb", 900, 40)
    text(be, ws + "\\bb\\workspace.json", json.dumps({"folder": "vscode-remote://ssh-remote%2Bhost/data/app"}))
    put(be, U + "\\.cursor\\projects\\e-Work-demo\\agent-transcripts\\t.txt", 80, 40)
    _a, ps, _v = scan(be)
    assert ps["demo"]["tools"] == ["Cursor", "Qoder CN"] and ps["app"]["state"] == "remote"
    assert any(x.endswith("e-Work-demo") for x in part(ps["demo"], "records")[0]["paths"])
    assert not any("workspaceStorage" in q for x in ps["demo"]["parts"] if x["id"] for q in x["paths"])    # 带数据库：只显示
    assert any("workspaceStorage" in q for x in part(ps["demo"], "locked") for q in x["paths"])


def test_home_folder_as_project_is_not_walked(be):
    chat(be, f"{Q}\\projects\\C--Users-gong\\{ID2}.jsonl", U)
    p = scan(be)[1]["gong"]
    assert p["size"] == 0 and part(p, "records") and not part(p, "rebuild")


def test_running_tool_changed_or_linked_targets_are_skipped(be):
    a, ps, _v = scan(be)
    ids = [x["id"] for x in ps["demo"]["parts"]]
    be.net["running"] = ["E:\\Qoder CN\\Qoder CN.exe"]
    r = a.clean(ids)
    assert r["done"] == 0 and r["busy"] == ["Qoder CN"]
    be.net["running"] = []
    put(be, f"{Q}\\projects\\E--Work-demo\\{ID1}.jsonl", 99, 0)          # 扫描后又聊了
    os.remove(be.host_path("E:\\Work\\demo\\package.json"))               # 证据没了
    r = a.clean(ids)
    assert has(be, f"{Q}\\projects\\E--Work-demo") and has(be, "E:\\Work\\demo\\node_modules") and len(r["errors"]) == 2


def test_nested_projects_count_things_once(be):
    chat(be, f"{Q}\\projects\\E--Work\\{ID2}.jsonl", "E:\\Work")
    ps = scan(be)[1]
    assert part(ps["demo"], "rebuild") and not part(ps["Work"], "rebuild")


def test_rules_and_api(be, tmp_path):
    from winclean.gui.api import Api
    b = R.load()
    assert R.problems(b) == [] and b["rebuild"]
    b["tools"][0]["projects"][0]["records"] = "C:\\x"
    assert R.problems(b)
    api = Api(be, str(tmp_path / "d"))
    assert api.ai_project_clean(["x"])["ok"] is False                    # 没扫描过
    p = next(p for p in api.ai_projects()["projects"] if p["name"] == "demo")
    assert api.ai_project_clean([part(p, "rebuild")[0]["id"]])["ok"] and has(be, f"{Q}\\projects\\E--Work-demo")


def test_venv_made_inside_the_project_itself_is_not_rebuildable(be):
    """有人直接在项目文件夹里建虚拟环境：里面有自己的文件，绝不能整个删。"""
    put(be, "E:\\Work\\demo\\tool\\pyvenv.cfg", 10, 40)
    put(be, "E:\\Work\\demo\\tool\\Lib\\x.py", 10, 40)
    put(be, "E:\\Work\\demo\\tool\\my_code.py", 10, 40)
    chat(be, f"{Q}\\projects\\E--Work-demo-env\\{ID2}.jsonl", "E:\\Work\\demo\\env")      # 项目文件夹自己就是
    ps = scan(be)[1]
    paths = [x for p in ps.values() for r in part(p, "rebuild") for x in r["paths"]]
    assert "E:\\Work\\demo\\tool" not in paths and "E:\\Work\\demo\\env" not in paths and "E:\\Work\\demo\\node_modules" in paths


def test_bundled_runtime_in_released_product_is_not_rebuildable(be):
    """发布出去的绿色包自带虚拟环境：删了成品就坏了。备份文件夹同理。"""
    for d in ("releases\\app_green_1", "release", "dist\\x", "app_backup_20261102"):
        put(be, f"E:\\Work\\demo\\{d}\\venv\\pyvenv.cfg", 10, 40)
        put(be, f"E:\\Work\\demo\\{d}\\venv\\Lib\\x.py", 10, 40)
    assert sorted(part(scan(be)[1]["demo"], "rebuild")[0]["paths"]) == ["E:\\Work\\demo\\env", "E:\\Work\\demo\\node_modules"]


def test_project_inside_another_says_so(be):
    chat(be, f"{Q}\\projects\\E--Work\\{ID2}.jsonl", "E:\\Work")
    put(be, f"{Q}\\projects\\who-knows\\memory\\m", 9, 40)           # 认不出文件夹的，不能被当成别人的上级
    ps = scan(be)[1]
    assert ps["demo"]["inside"] == "Work" and ps["Work"]["inside"] == ""


def test_tiny_caches_are_not_listed(be, monkeypatch):
    monkeypatch.setattr("winclean.modules.aiprojects.TINY", 400)
    assert part(scan(be)[1]["demo"], "rebuild")[0]["paths"] == ["E:\\Work\\demo\\node_modules"]
