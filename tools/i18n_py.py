"""把 Python 代码里给人看的中文抽到 winclean/i18n/zh.json，代码换成 tr("名字", 参数…)。

一次性的整理工具，以后新写的代码直接用 tr()。用法：python tools/i18n_py.py [--write]
不动的：文档字符串、正则（用来匹配软件名、网卡名的）、Windows 后台里和系统输出比对的文字、模拟环境和测试数据。
"""
from __future__ import annotations

import ast
import glob
import json
import os
import re
import sys

CJK = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_FILES = {"winclean/simdirty.py", "winclean/cli.py", "winclean/gui/devserver.py", "winclean/i18n/__init__.py"}
EXTERNAL = re.compile(r"winclean/backend/(windows|win_\w+)\.py$")   # 这些文件里“比对”的文字是 Windows 输出，不能翻
RE_FUNCS = {"re.compile", "re.search", "re.match", "re.fullmatch", "re.findall", "re.finditer", "re.sub", "re.split"}


def has_cjk(n):
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return bool(CJK.search(n.value))
    if isinstance(n, ast.JoinedStr):
        return any(isinstance(v, ast.Constant) and CJK.search(v.value) for v in n.values)
    return False


class File:
    def __init__(self, rel, zh, prefix):
        self.rel, self.zh, self.prefix = rel, zh, prefix
        self.src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        self.b = self.src.encode("utf-8")
        self.tree = ast.parse(self.src)
        self.lines = [0]
        for ln in self.b.split(b"\n"):
            self.lines.append(self.lines[-1] + len(ln) + 1)
        self.parents = {}
        for p in ast.walk(self.tree):
            for c in ast.iter_child_nodes(p):
                self.parents[c] = p
        self.keys = {}
        self.skipped = []

    def off(self, n):
        return self.lines[n.lineno - 1] + n.col_offset, self.lines[n.end_lineno - 1] + n.end_col_offset

    def docstrings(self):
        out = set()
        for n in ast.walk(self.tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body \
                    and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
                out.add(n.body[0].value)
        return out

    def candidates(self):
        docs = self.docstrings()
        ext = bool(EXTERNAL.search(self.rel))
        out = []
        for n in ast.walk(self.tree):
            if not has_cjk(n) or n in docs or isinstance(self.parents.get(n), ast.JoinedStr):
                continue
            p, child = self.parents.get(n), n
            bad = False
            while p is not None:                     # 往上看：正则参数、已经是 tr()、外部比对
                if isinstance(p, ast.Call):
                    fn = ast.get_source_segment(self.src, p.func) or ""
                    if fn in RE_FUNCS or fn == "tr":
                        bad = True
                        break
                if ext and isinstance(p, ast.Compare):
                    bad = True
                    break
                if isinstance(p, (ast.stmt,)):
                    break
                child, p = p, self.parents.get(p)
            if bad:
                self.skipped.append((n.lineno, ast.get_source_segment(self.src, n)[:60]))
                continue
            out.append(n)
        return out

    def key(self, text):
        if text not in self.keys:
            k = f"{self.prefix}.{len(self.keys) + 1}"
            self.keys[text] = k
            self.zh[k] = text
        return self.keys[text]

    def rewrite(self):
        cands = self.candidates()
        if not cands:
            return None
        spans = sorted(((*self.off(n), n) for n in cands), key=lambda x: (x[0], -x[1]))
        self.cands = spans
        new = self.emit(0, len(self.b))
        return new.decode("utf-8")

    def emit(self, a, z):
        out, pos = bytearray(), a
        for s, e, n in self.cands:
            if s < pos or s < a or e > z:
                continue
            out += self.b[pos:s] + self.repl(n, s, e).encode("utf-8")
            pos = e
        out += self.b[pos:z]
        return bytes(out)

    def repl(self, n, s, e):
        if isinstance(n, ast.Constant):
            return f'tr("{self.key(n.value)}")'
        tpl, args = "", []
        for v in n.values:
            if isinstance(v, ast.Constant):
                tpl += v.value.replace("{", "{{").replace("}", "}}")
                continue
            vs, ve = self.off(v.value)
            spec = ""
            if v.format_spec is not None:
                if not all(isinstance(x, ast.Constant) for x in v.format_spec.values):
                    raise ValueError(f"{self.rel}:{n.lineno} 动态格式")
                spec = ":" + "".join(x.value for x in v.format_spec.values)
            conv = {-1: "", 115: "!s", 114: "!r", 97: "!a"}[v.conversion]
            tpl += "{" + str(len(args)) + conv + spec + "}"
            args.append(self.emit(vs, ve).decode("utf-8"))
        return f'tr("{self.key(tpl)}"' + "".join(", " + x for x in args) + ")"


def add_import(rel, src):
    depth = rel.count("/") - 1                      # winclean/x.py -> 0
    imp = ("from " + "." * (depth + 1) + "i18n import tr") if depth >= 0 else "from winclean.i18n import tr"
    if imp in src:
        return src
    lines = src.split("\n")
    tree = ast.parse(src)
    after = 0
    for st in tree.body:
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and st is tree.body[0]:
            after = st.end_lineno
        elif isinstance(st, ast.ImportFrom) and st.module == "__future__":
            after = st.end_lineno
        else:
            break
    lines.insert(after, ("\n" if after else "") + imp)
    return "\n".join(lines)


def main(write):
    zh = {}
    total = 0
    for path in sorted(glob.glob(os.path.join(ROOT, "winclean/**/*.py"), recursive=True)):
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        if rel in SKIP_FILES or "/backend/sim" in rel:
            continue
        prefix = os.path.splitext(rel)[0].replace("winclean/", "").replace("/", ".")
        f = File(rel, zh, prefix)
        new = f.rewrite()
        if f.skipped:
            print(f"-- {rel} 保留不翻：", "; ".join(f"{a}:{b}" for a, b in f.skipped))
        if new is None:
            continue
        new = add_import(rel, new)
        ast.parse(new)
        total += len(f.keys)
        print(f"{rel}: {len(f.keys)} 条")
        if write:
            open(path, "w", encoding="utf-8").write(new)
    print("共", total, "条")
    if write:
        out = os.path.join(ROOT, "winclean/i18n/zh.json")
        old = json.load(open(out, encoding="utf-8")) if os.path.exists(out) else {}
        old.update(zh)
        json.dump(old, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=False)


if __name__ == "__main__":
    main("--write" in sys.argv)
