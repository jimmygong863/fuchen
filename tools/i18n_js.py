"""把 app.js 里给人看的中文抽到 winclean/i18n/zh.json，代码换成 T("名字", 参数…)。

一次性的整理工具。认得：注释、'…' "…" 字符串、`…${…}…` 模板（可以套好几层）、正则。
模板里有中文的整段换成 T("web.n", 表达式1, 表达式2…)，资源里用 {0} {1} 占位（HTML 标签照样留在资源里）。
用法：python tools/i18n_js.py [--write]
"""
from __future__ import annotations

import json
import os
import re
import sys

CJK = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "winclean/gui/web/app.js")
REGEX_PREV = set("(,=:[!&|?{};+-*%<>~^")


def unescape(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n == "u" and re.match(r"[0-9a-fA-F]{4}", s[i + 2:i + 6]):
                out.append(chr(int(s[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r", "0": "\0"}.get(n, n))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


class Conv:
    def __init__(self, src, zh):
        self.s, self.zh, self.keys = src, zh, {}

    def key(self, text):
        if text not in self.keys:
            k = f"web.{len(self.keys) + 1}"
            self.keys[text] = k
            self.zh[k] = text
        return self.keys[text]

    def prev_sig(self, out):
        j = len(out) - 1
        while j >= 0 and out[j] in " \t\r\n":
            j -= 1
        if j < 0:
            return "", ""
        m = re.search(r"[A-Za-z_$][\w$]*$", out[:j + 1])
        return out[j], (m.group(0) if m else "")

    def next_sig(self, i):
        while i < len(self.s) and self.s[i] in " \t\r\n":
            i += 1
        return self.s[i] if i < len(self.s) else ""

    def code(self, i, stop=None):
        """处理一段代码直到 stop（模板表达式的结尾 }），返回 (新代码, 结束位置)。"""
        s, out, depth = self.s, [], 0
        while i < len(s):
            c = s[i]
            if stop and c == "}" and depth == 0:
                return "".join(out), i
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            if s.startswith("//", i):
                j = s.find("\n", i)
                j = len(s) if j < 0 else j
                out.append(s[i:j])
                i = j
                continue
            if s.startswith("/*", i):
                j = s.find("*/", i) + 2
                out.append(s[i:j])
                i = j
                continue
            if c in "'\"":
                j = i + 1
                while s[j] != c:
                    j += 2 if s[j] == "\\" else 1
                raw = s[i + 1:j]
                val = unescape(raw)
                if CJK.search(val):
                    pc, _ = self.prev_sig("".join(out))
                    rep = f'T("{self.key(val)}")'
                    if pc in "{," and self.next_sig(j + 1) == ":":
                        rep = "[" + rep + "]"          # 对象的键
                    out.append(rep)
                else:
                    out.append(s[i:j + 1])
                i = j + 1
                continue
            if c == "`":
                rep, i = self.template(i)
                out.append(rep)
                continue
            if c == "/":
                pc, word = self.prev_sig("".join(out))
                if pc == "" or pc in REGEX_PREV or word in ("return", "typeof", "case", "of", "in"):
                    j, cls = i + 1, False
                    while True:
                        ch = s[j]
                        if ch == "\\":
                            j += 2
                            continue
                        if ch == "[":
                            cls = True
                        elif ch == "]":
                            cls = False
                        elif ch == "/" and not cls:
                            break
                        j += 1
                    j += 1
                    while j < len(s) and s[j].isalpha():
                        j += 1
                    out.append(s[i:j])
                    i = j
                    continue
            out.append(c)
            i += 1
        return "".join(out), i

    def template(self, i):
        """i 指向开头的反引号。返回 (替换后的代码, 结尾反引号之后的位置)。"""
        s = self.s
        parts, exprs, buf = [], [], []
        j = i + 1
        while True:
            c = s[j]
            if c == "\\":
                buf.append(s[j:j + 2])
                j += 2
                continue
            if c == "`":
                parts.append("".join(buf))
                j += 1
                break
            if s.startswith("${", j):
                parts.append("".join(buf))
                buf = []
                e, k = self.code(j + 2, stop="}")
                exprs.append(e)
                j = k + 1
                continue
            buf.append(c)
            j += 1
        cooked = [unescape(p) for p in parts]
        if not any(CJK.search(p) for p in cooked):
            out = "`" + parts[0]
            for e, p in zip(exprs, parts[1:]):
                out += "${" + e + "}" + p
            return out + "`", j
        if not exprs:
            return f'T("{self.key(cooked[0])}")', j
        tpl = cooked[0].replace("{", "{{").replace("}", "}}")
        for n, p in enumerate(cooked[1:]):
            tpl += "{" + str(n) + "}" + p.replace("{", "{{").replace("}", "}}")
        return f'T("{self.key(tpl)}", ' + ", ".join(exprs) + ")", j


def main(write):
    src = open(JS, encoding="utf-8").read()
    zh = {}
    c = Conv(src, zh)
    new, _ = c.code(0)
    left = [ln for ln in new.splitlines() if CJK.search(re.sub(r"//.*$|/\*.*?\*/", "", ln)) and not ln.strip().startswith(("*", "/*", "//"))]
    print("抽出", len(zh), "条；代码里还剩中文的行：", len(left))
    for ln in left[:20]:
        print("   ", ln.strip()[:120])
    if write:
        open(JS, "w", encoding="utf-8").write(new)
        out = os.path.join(ROOT, "winclean/i18n/zh.json")
        old = json.load(open(out, encoding="utf-8"))
        old.update(zh)
        json.dump(old, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    else:
        open(os.path.join(ROOT, ".tmp/app_i18n_preview.js"), "w", encoding="utf-8").write(new)


if __name__ == "__main__":
    main("--write" in sys.argv)
