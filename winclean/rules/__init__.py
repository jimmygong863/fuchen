"""AI 工具规则库：ai_tools.json 是源文件；打包时检查、压缩成 _packed.py 放进 EXE，运行时直接解压到内存。

规则只随 EXE 升级。写法见同目录 README.md。规则写错了宁可停止打包，也不发布出去。
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import zlib

SCHEMA = 1
HERE = os.path.dirname(os.path.abspath(__file__))
LEVELS = ("clean", "review", "show")             # 越往后越严
KINDS = {**dict.fromkeys(("pkg", "cache", "log", "temp"), "clean"),
         **dict.fromkeys(("dup", "oldver", "installer", "runtime", "model"), "review"),
         **dict.fromkeys(("chat", "work", "config"), "show")}
TOOL_KEYS = {"id", "name", "vendor", "exe", "homes", "electron", "updater", "verified", "rules", "projects"}
PROJECT_KEYS = {"records", "read", "linked", "folders", "verified"}
REBUILD_KEYS = {"id", "dir", "beside", "inside", "only"}
RULE_KEYS = {"id", "path", "kind", "level", "age", "age_up", "keep", "needs", "has", "verified", "note"}
START = re.compile(r"^(~|%[A-Z_]+%|\*:|\{install:[^}]+\})(\\|$)")


def many(x) -> list:
    return [] if x is None else list(x) if isinstance(x, (list, tuple)) else [x]


def stricter(a: str, b: str) -> str:
    return max(a, b, key=LEVELS.index)


def _path_ok(p, homes=False) -> bool:
    if not isinstance(p, str) or not START.match(p) or "/" in p:
        return False
    parts = p.split("\\")
    if any(x in ("", ".", "..") for x in parts):
        return False
    if homes and p.startswith("{install:"):
        return True
    return any(x.strip("*?. ") for x in parts[1:])      # 至少有一层写明名字；“~\\*”这种等于整个用户文件夹


def problems(book: dict) -> list[str]:
    """规则库哪里写错了；空列表表示没问题。"""
    out, seen = [], set()
    if book.get("schema") != SCHEMA or not book.get("version"):
        out.append("schema/version")
    for h in book.get("hints", []) + book.get("rebuild_skip", []):
        try:
            re.compile(h)
        except re.error:
            out.append(f"hints: {h}")
    for r in book.get("rebuild", []):             # 只看名字不够，必须有证据：旁边或里面有什么；两边都没写的只能是公认的缓存
        if set(r) - REBUILD_KEYS or bool(r.get("inside")) != bool(r.get("only")) or not r.get("id") or bool(r.get("dir")) == bool(r.get("inside")) or (r.get("dir") and not r.get("beside") and not r["dir"].startswith(("__", "."))):
            out.append(f"rebuild: {r}")
    for t in book.get("tools", []):
        tid = t.get("id", "?")
        out += [f"{tid}: {k}" for k in set(t) - TOOL_KEYS]
        if not t.get("id") or not t.get("name") or tid in seen:
            out.append(f"{tid}: id/name")
        seen.add(tid)
        out += [f"{tid}: path {p}" for p in many(t.get("homes")) if not _path_ok(p, True)]
        out += [f"{tid}: path {p}" for p in many(t.get("electron")) + many(t.get("updater")) if not _path_ok(p)]
        for w in t.get("projects", []):
            out += [f"{tid}: projects {k}" for k in set(w) - PROJECT_KEYS]
            if w.get("read") not in (None, "cwd", "workspace") or not (w.get("records") or w.get("folders")):
                out.append(f"{tid}: projects read/records")
            out += [f"{tid}: path {p}" for p in many(w.get("records")) + many(w.get("linked")) + many(w.get("folders")) if not _path_ok(p)]
            out += [f"{tid}: linked {p}" for p in many(w.get("linked")) if "{id}" not in p and "{name}" not in p]
        ids = set()
        for r in t.get("rules", []):
            n = f"{tid}.{r.get('id')}"
            out += [f"{n}: {k}" for k in set(r) - RULE_KEYS]
            if not r.get("id") or r["id"] in ids:
                out.append(f"{n}: id")
            ids.add(r.get("id"))
            if r.get("kind") not in KINDS:
                out.append(f"{n}: kind")
            elif r.get("level") and (r["level"] not in LEVELS or stricter(r["level"], KINDS[r["kind"]]) != r["level"]):
                out.append(f"{n}: level")
            if not r.get("path"):
                out.append(f"{n}: path")
            out += [f"{n}: path {p}" for p in many(r.get("path")) + many(r.get("needs")) if not _path_ok(p)]
    return out


def pack(book: dict) -> bytes:
    return zlib.compress(json.dumps(book, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)


def unpack(data: bytes) -> dict:
    return json.loads(zlib.decompress(data).decode("utf-8"))


def _source() -> dict:
    with open(os.path.join(HERE, "ai_tools.json"), encoding="utf-8") as f:
        return json.load(f)


def write_packed(path: str | None = None) -> str:
    """打包脚本用：检查规则，写出压缩后的模块。"""
    book = _source()
    bad = problems(book)
    if bad:
        raise SystemExit("AI 规则库有错，停止打包：" + "; ".join(bad))
    path = path or os.path.join(HERE, "_packed.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# 打包时自动生成\nimport base64\nDATA = base64.b64decode(%r)\n" % base64.b64encode(pack(book)).decode())
    return path


def load() -> dict:
    if getattr(sys, "frozen", False):
        from ._packed import DATA       # type: ignore[import-not-found]
        return unpack(DATA)
    return _source()
