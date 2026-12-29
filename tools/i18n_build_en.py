"""把 .tmp/en/*.tsv（每行：名字<TAB>英文，\n 表示换行）合成 winclean/i18n/en.json。
同一句中文只翻一次：zh.json 里中文相同的条目用同一句英文。"""
import glob, json, os, re, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
zh = json.load(open(os.path.join(ROOT, "winclean/i18n/zh.json"), encoding="utf-8"))
tr = {}
for f in sorted(glob.glob(os.path.join(ROOT, ".tmp/en/*.tsv"))):
    for ln in open(f, encoding="utf-8").read().split("\n"):
        if not ln.strip():
            continue
        k, _, v = ln.partition("\t")
        tr[k] = v.replace("\\n", "\n")
by_text = {}
for k, v in tr.items():
    if k in zh:
        by_text.setdefault(zh[k], v)
en, miss = {}, []
for k, v in zh.items():
    e = tr.get(k, by_text.get(v))
    if e is None:
        miss.append(k)
    else:
        en[k] = e
ph = re.compile(r"\{\d*(?:![rsa])?(?::[^{}]*)?\}")
bad = [k for k in en if sorted(ph.findall(zh[k].replace("{{", "").replace("}}", ""))) != sorted(ph.findall(en[k].replace("{{", "").replace("}}", "")))
       or zh[k].count("\n") != en[k].count("\n")]
print("en", len(en), "missing", len(miss), miss[:30])
print("placeholder/newline mismatch", len(bad), bad[:30])
json.dump(en, open(os.path.join(ROOT, "winclean/i18n/en.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
