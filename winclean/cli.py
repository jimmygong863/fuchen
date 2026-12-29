"""命令行入口：python -m winclean <命令> [选项]

  scan  [registry|network|startup|junk|all]     只扫描，不改动
  fix   [registry|network|startup|junk]  [--yes] 清理默认勾选的项（先备份）
  net-check                                      联网检测
  dup   目录...  [--delete]                      重复文件（CRC32+逐字节确认）
  dupimg 目录... [--threshold N]                 重复图片（按内容）
  restore 备份.json                              还原注册表备份
  make-dirty 目录                                造一台脏的模拟 Windows（测试用）
通用：--sim 目录  使用模拟 Windows；--json 输出 JSON
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .backend import get_backend
from .common import default_data_dir, human_size, restore_backup

MODULES = ("registry", "network", "startup", "junk")


def _mod(name, be):
    from .modules.junk import JunkCleaner
    from .modules.network import NetworkRepair
    from .modules.registry import RegistryCleaner
    from .modules.startup import StartupManager
    return {"registry": RegistryCleaner, "network": NetworkRepair,
            "startup": StartupManager, "junk": JunkCleaner}[name](be)


def _print_findings(name, fs):
    print(f"\n== {name}：{len(fs)} 项 ==")
    for f in fs:
        mark = "[x]" if f.selected else "[ ]"
        warn = f.extra.get("warnings")
        extra = f"  ⚠ {'、'.join(warn)}" if warn else ""
        if "enabled" in f.extra and f.module == "startup":
            extra += "  (已启用)" if f.extra["enabled"] else "  (已禁用)"
        print(f"  {mark} [{f.category}] {f.title}{extra}")
        if f.detail:
            print(f"        {f.detail}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="winclean", description="拂尘 Windows 清理修复工具")
    ap.add_argument("--sim", help="模拟 Windows 根目录")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("what", nargs="?", default="all")
    f = sub.add_parser("fix"); f.add_argument("what", choices=MODULES); f.add_argument("--yes", action="store_true")
    sub.add_parser("net-check")
    d = sub.add_parser("dup"); d.add_argument("dirs", nargs="+"); d.add_argument("--delete", action="store_true")
    d.add_argument("--min-size", type=int, default=1); d.add_argument("--keep", default="oldest",
                                                                      choices=("oldest", "newest", "shortest"))
    di = sub.add_parser("dupimg"); di.add_argument("dirs", nargs="+"); di.add_argument("--threshold", type=int, default=10)
    r = sub.add_parser("restore"); r.add_argument("file")
    m = sub.add_parser("make-dirty"); m.add_argument("dir")
    a = ap.parse_args(argv)

    if a.cmd == "make-dirty":
        from .simdirty import build
        build(a.dir)
        print(f"已在 {a.dir} 生成模拟 Windows。之后加 --sim {a.dir} 使用。")
        return 0

    be = get_backend(a.sim)
    data = default_data_dir()
    backup_dir = os.path.join(data, "备份")

    if a.cmd == "scan":
        names = MODULES if a.what == "all" else (a.what,)
        result = {}
        for n in names:
            fs = _mod(n, be).scan()
            result[n] = [x.to_dict() for x in fs]
            if not a.json:
                _print_findings(n, fs)
        if a.json:
            print(json.dumps(result, ensure_ascii=False, indent=1))
    elif a.cmd == "fix":
        mod = _mod(a.what, be)
        fs = mod.scan()
        _print_findings(a.what, fs)
        if not a.yes and input("\n清理上面打 [x] 的项？(y/N) ").strip().lower() != "y":
            return 1
        res = mod.fix(fs) if a.what == "junk" else mod.fix(fs, backup_dir)
        if hasattr(be, "save"):
            be.save()
        print(json.dumps(res, ensure_ascii=False, indent=1))
    elif a.cmd == "net-check":
        print(json.dumps(be.check_connectivity(), ensure_ascii=False))
    elif a.cmd == "dup":
        from .modules import dupfile
        dirs = [be.host_path(x) for x in a.dirs]
        groups = dupfile.find_duplicates(dirs, a.min_size, keep=a.keep,
                                         progress=lambda s: print(s, file=sys.stderr))
        total = sum(g.wasted for g in groups)
        for g in groups:
            print(f"\n{human_size(g.size)} × {len(g.files)}  CRC32={g.crc:08X}")
            for x in g.files:
                print(("  保留 " if x["path"] == g.keep else "  重复 ") + x["path"])
        print(f"\n共 {len(groups)} 组，可释放 {human_size(total)}")
        if a.delete and groups:
            q = dupfile.Quarantine(os.path.join(data, "隔离区"))
            print(dupfile.remove_duplicates(groups, q))
    elif a.cmd == "dupimg":
        from .modules import dupimage
        dirs = [be.host_path(x) for x in a.dirs]
        groups = dupimage.find_similar(dirs, p_thresh=a.threshold,
                                       progress=lambda s: print(s, file=sys.stderr))
        for g in groups:
            print(f"\n{'完全相同' if g.kind == 'same' else '相似（默认不删）'} {len(g.images)} 张：")
            for i in g.images:
                tag = "  保留 " if i.path == g.keep else ("  副本 " if i.path in g.same else "  相似 ")
                print(tag + f"{i.width}x{i.height} {human_size(i.size)}  {i.path}")
        print(f"\n共 {len(groups)} 组，删掉完全相同的副本可释放 {human_size(sum(g.wasted for g in groups))}")
    elif a.cmd == "restore":
        n = restore_backup(be, a.file)
        if hasattr(be, "save"):
            be.save()
        print(f"已还原 {n} 项")
    return 0


if __name__ == "__main__":
    sys.exit(main())
