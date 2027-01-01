"""占用排行：把磁盘分析的结果翻译成人话——谁占了多少、能不能动、哪里不正常。

- 只根据 DiskScanner 已经统计好的大小来算，不再读磁盘；只看不删；
- 各项互不重叠：每个文件夹只算给一个“主人”。同一个软件散在几处的合并成一项；
- 认得的软件和系统文件夹写在 CATALOG 里；不认得的照实显示文件夹名，标“未识别”，不猜；
- 剩下的零碎归到“其他”，所以各项加起来等于总数。
"""
from __future__ import annotations

import re

from ..common import human_size
from ..i18n import tr

CLEAN, LOOK, KEEP = "clean", "look", "keep"   # 可清理 / 先看看 / 别动

# 路径写法：~ 是用户文件夹，开头的 \ 是盘符根目录，* 代表一层里的任意名字；一律小写。
# （路径, 名称, 级别, 建议, 跳到哪个功能）。名称以 @ 开头的在语言资源里（modules.usage.app.xxx）。
_L, _R, _P = "~\\appdata\\local\\", "~\\appdata\\roaming\\", "\\programdata\\"
CATALOG = [
    # ---- 系统 ----
    ("\\windows", "@windows", KEEP, "system", ""),
    ("\\windows\\winsxs", "@winsxs", KEEP, "winsxs", "slim"),
    ("\\windows\\temp", "@temp", CLEAN, "junk", "junk"),
    ("\\windows\\softwaredistribution\\download", "@wupdate", CLEAN, "junk", "junk"),
    ("\\windows\\installer", "@msi", KEEP, "msi", ""),
    ("\\windows\\system32\\driverstore", "@drivers", KEEP, "system", ""),
    ("\\windows\\system32\\winevt", "@eventlog", LOOK, "eventlog", ""),
    ("\\windows\\memory.dmp", "@dump", CLEAN, "junk", "junk"),
    ("\\windows.old", "@winold", LOOK, "winold", ""),
    ("\\$windows.~bt", "@winold", LOOK, "winold", ""),
    ("\\$recycle.bin", "@recycle", CLEAN, "recycle", "junk"),
    ("\\recovery", "@recovery", KEEP, "recovery", ""),
    ("\\system volume information", "@restore", KEEP, "restore", ""),
    ("\\pagefile.sys", "@pagefile", KEEP, "pagefile", ""),
    ("\\swapfile.sys", "@pagefile", KEEP, "pagefile", ""),
    ("\\hiberfil.sys", "@hiber", LOOK, "hiber", "slim"),
    (_P + "microsoft\\windows defender", "Windows Defender", LOOK, "defender", "settings:defender_history"),
    (_P + "microsoft\\search", "@search", LOOK, "search", ""),
    (_P + "microsoft\\windows\\wer", "@wer", CLEAN, "junk", "junk"),
    (_P + "package cache", "@pkgcache", KEEP, "msi", ""),
    (_L + "temp", "@temp", CLEAN, "junk", "junk"),
    (_L + "crashdumps", "@dump", CLEAN, "junk", "junk"),
    (_L + "packages", "@storedata", LOOK, "appdata", "uninst"),
    (_L + "microsoft\\windows", "@shellcache", LOOK, "junk", "junk"),
    (_L + "microsoft\\onedrive", "OneDrive", LOOK, "app", "uninst"),
    (_L + "microsoft\\edge", "Microsoft Edge", LOOK, "browser", "junk"),
    ("\\program files\\windowsapps", "@storeapps", LOOK, "app", "uninst"),
    ("\\program files (x86)\\microsoft\\edge*", "Microsoft Edge", KEEP, "edge", ""),
    ("\\program files\\microsoft office*", "Microsoft Office", LOOK, "app", "uninst"),
    ("\\program files (x86)\\microsoft office*", "Microsoft Office", LOOK, "app", "uninst"),
    (_L + "microsoft\\teams", "Microsoft Teams", LOOK, "app", "uninst"),
    # ---- 用户自己的文件 ----
    ("~\\downloads", "@downloads", LOOK, "mine", "cmove"),
    ("~\\desktop", "@desktop", LOOK, "mine", "cmove"),
    ("~\\documents", "@documents", LOOK, "mine", "cmove"),
    ("~\\pictures", "@pictures", LOOK, "mine", "cmove"),
    ("~\\videos", "@videos", LOOK, "mine", "cmove"),
    ("~\\music", "@music", LOOK, "mine", "cmove"),
    ("\\users\\public", "@public", LOOK, "mine", ""),
    ("~\\onedrive*", "OneDrive", LOOK, "mine", ""),
    # ---- 聊天和办公 ----
    ("~\\documents\\wechat files", "@wechat", LOOK, "chat", "imclean"),
    ("~\\documents\\xwechat_files", "@wechat", LOOK, "chat", "imclean"),
    ("~\\documents\\wxwork", "@wxwork", LOOK, "chat", "imclean"),
    ("~\\documents\\tencent files", "QQ", LOOK, "chat", "imclean"),
    (_R + "tencent\\wechat", "@wechat", LOOK, "chat", "imclean"),
    (_R + "tencent\\xwechat", "@wechat", LOOK, "chat", "imclean"),
    (_R + "tencent\\wxwork", "@wxwork", LOOK, "chat", "imclean"),
    (_R + "tencent\\qq", "QQ", LOOK, "chat", "imclean"),
    (_R + "tencent\\wemeet", "@wemeet", LOOK, "appdata", ""),
    (_R + "tencent", "@tencent", LOOK, "appdata", ""),
    (_L + "tencent", "@tencent", LOOK, "appdata", ""),
    (_R + "dingtalk", "@dingtalk", LOOK, "chat", "imclean"),
    (_L + "dingtalk*", "@dingtalk", LOOK, "chat", "imclean"),
    (_R + "larkshell", "@feishu", LOOK, "chat", "imclean"),
    (_L + "feishu", "@feishu", LOOK, "app", "uninst"),
    (_R + "telegram desktop", "Telegram", LOOK, "chat", ""),
    (_R + "discord", "Discord", LOOK, "appdata", ""),
    (_R + "slack", "Slack", LOOK, "appdata", ""),
    (_R + "zoom", "Zoom", LOOK, "appdata", ""),
    (_R + "kingsoft", "@wps", LOOK, "appdata", ""),
    (_L + "kingsoft", "@wps", LOOK, "app", "uninst"),
    (_R + "baidu", "@baidu", LOOK, "appdata", ""),
    # ---- 浏览器 ----
    (_L + "google\\chrome", "Google Chrome", LOOK, "browser", "junk"),
    ("\\program files\\google\\chrome", "Google Chrome", LOOK, "app", "uninst"),
    (_R + "mozilla", "Firefox", LOOK, "browser", "junk"),
    (_L + "mozilla", "Firefox", LOOK, "browser", "junk"),
    (_L + "360chrome*", "@b360", LOOK, "browser", "junk"),
    # ---- 影音和游戏 ----
    (_L + "jianyingpro", "@jianying", LOOK, "media", ""),
    (_L + "capcut", "CapCut", LOOK, "media", ""),
    (_R + "adobe", "Adobe", LOOK, "media", ""),
    (_L + "adobe", "Adobe", LOOK, "media", ""),
    (_P + "adobe", "Adobe", LOOK, "media", ""),
    (_L + "netease", "@netease", LOOK, "media", ""),
    (_L + "spotify", "Spotify", LOOK, "media", ""),
    ("\\program files (x86)\\steam", "Steam", LOOK, "game", ""),
    ("\\program files\\epic games", "Epic Games", LOOK, "game", ""),
    ("\\xboxgames", "Xbox", LOOK, "game", ""),
    # ---- 开发和 AI 工具 ----
    (_L + "npm-cache", "@npm", CLEAN, "devcache", ""),
    (_R + "npm", "npm", LOOK, "dev", ""),
    (_L + "yarn\\cache", "@yarn", CLEAN, "devcache", ""),
    (_L + "pnpm*", "pnpm", LOOK, "dev", ""),
    (_L + "pip\\cache", "@pip", CLEAN, "devcache", ""),
    (_L + "uv\\cache", "@uv", CLEAN, "devcache", ""),
    (_L + "electron\\cache", "@electron", CLEAN, "devcache", ""),
    (_L + "ms-playwright", "Playwright", LOOK, "dev", ""),
    (_L + "android", "Android SDK", LOOK, "dev", ""),
    (_L + "programs\\python", "Python", LOOK, "dev", "uninst"),
    (_L + "programs\\cursor", "Cursor", LOOK, "app", "uninst"),
    (_L + "programs\\microsoft vs code", "VS Code", LOOK, "app", "uninst"),
    (_R + "cursor", "Cursor", LOOK, "dev", ""),
    (_R + "code", "VS Code", LOOK, "dev", ""),
    (_L + "cursor", "Cursor", LOOK, "dev", ""),
    (_L + "*-updater", "@updater", LOOK, "updater", ""),
    ("\\program files\\dotnet", ".NET", LOOK, "app", "uninst"),
    ("~\\.grok", "Grok", LOOK, "dev", ""),
    (_R + "claude", "Claude", LOOK, "dev", ""),
    (_R + "com.qodercn.app.stable", "Qoder", LOOK, "dev", ""),
    (_L + "docker", "Docker", LOOK, "vm", ""),
    (_P + "docker*", "Docker", LOOK, "vm", ""),
    (_L + "wsl", "WSL", LOOK, "vm", ""),
    ("~\\.cursor", "Cursor", LOOK, "dev", ""),
    ("~\\.vscode", "VS Code", LOOK, "dev", ""),
    ("~\\.qoder*", "Qoder", LOOK, "dev", ""),
    ("~\\.claude", "Claude", LOOK, "dev", ""),
    ("~\\.codex", "Codex", LOOK, "dev", ""),
    ("~\\.gradle", "Gradle", LOOK, "dev", ""),
    ("~\\.m2", "Maven", LOOK, "dev", ""),
    ("~\\.nuget", "NuGet", LOOK, "dev", ""),
    ("~\\.cargo", "Rust", LOOK, "dev", ""),
    ("~\\.rustup", "Rust", LOOK, "dev", ""),
    ("~\\.conda", "Conda", LOOK, "dev", ""),
    ("~\\anaconda3", "Conda", LOOK, "dev", "uninst"),
    ("~\\miniconda3", "Conda", LOOK, "dev", "uninst"),
    ("~\\.cache\\huggingface", "@hf", LOOK, "model", ""),
    ("~\\.ollama", "@ollama", LOOK, "model", ""),
    ("~\\.lmstudio", "@lmstudio", LOOK, "model", ""),
    ("~\\.bun", "Bun", LOOK, "dev", ""),
]
# 本身说明不了什么、要拆开看里面是谁的文件夹
SPLIT = ["\\", "\\users", "~", "~\\appdata", "~\\appdata\\*", _L + "programs", _L + "microsoft", _R + "microsoft", _L + "google",
         "\\program files", "\\program files (x86)", "\\program files (x86)\\microsoft", "\\programdata", _P + "microsoft", "~\\.cache"]
PROGRAMS = re.compile(r"^\\program files( \(x86\))?\\|^~\\appdata\\local\\programs\\")
SYSTEM = re.compile(r"^\\(windows|program files( \(x86\))?|recovery|system volume information)(\\|$)")
# 名字一看就是“会越积越多”的文件夹
PILES = re.compile(r"^(logs?|.*cache.*|temp|tmp|backups?|history|crash(es|dumps?|pad)?|dumps?|.*recordings?)$")
MIN_ITEM, MIN_PART, MIN_ODD = 200 * 2**20, 100 * 2**20, 2**30
MANY_FILES, SMALL_AVG = 50_000, 200 * 1024


def _rx(pattern: str) -> re.Pattern:
    return re.compile("^" + re.escape(pattern).replace("\\*", "[^\\\\]*") + "$")


def _parents(pattern: str):
    parts = pattern.split("\\")
    for i in range(1, len(parts)):
        yield "\\".join(parts[:i]) or "\\"


_EXACT = {p: e for e in CATALOG for p in [e[0]] if "*" not in p}
_WILD = [(_rx(e[0]), e) for e in CATALOG if "*" in e[0]]
_SPLIT_EXACT = {p for p in SPLIT if "*" not in p}
_SPLIT_WILD = [_rx(p) for p in SPLIT if "*" in p]
_ON_THE_WAY = {p for e in CATALOG for p in _parents(e[0])}   # 里面还有认得的，要继续往下看


def normal(path: str) -> str:
    """C:\\Users\\张三\\Downloads → ~\\downloads；C:\\Windows → \\windows。"""
    p = re.sub(r"^[a-z]:", "", path.rstrip("\\").lower()) or "\\"
    m = re.match(r"^\\users\\(?!public(?:\\|$)|default(?:\\|$)|all users(?:\\|$))[^\\]+", p)
    return "~" + p[m.end():] if m else p


def lookup(n: str):
    return _EXACT.get(n) or next((e for rx, e in _WILD if rx.match(n)), None)


def _above(n: str):
    """往上找最近的认得的文件夹（包括自己）。"""
    while "\\" in n.lstrip("\\") or n.startswith("\\") and len(n) > 1:
        e = lookup(n)
        if e:
            return e
        n = n.rsplit("\\", 1)[0]
    return None


def _t(kind: str, key: str, *args) -> str:
    return tr(f"modules.usage.{kind}.{key}", *args)


def _name(raw: str) -> str:
    return _t("app", raw[1:]) if raw.startswith("@") else raw


def _is_split(n: str) -> bool:
    return n in _SPLIT_EXACT or any(rx.match(n) for rx in _SPLIT_WILD)


class UsageReport:
    def __init__(self, scanner, used: int = 0, admin: bool = True):
        """scanner：已经扫描完的 DiskScanner；used：整个盘实际已用多少（扫整个盘时才给）；admin：是不是管理员身份。"""
        self.ds, self.used, self.admin = scanner, used, admin
        self.items: dict[str, dict] = {}
        self.other: list = []          # 零碎部分：(大小, 名字)

    # ---------- 分给谁 ----------
    def _add(self, key: str, size: int, files: int, path: str, **info) -> None:
        it = self.items.setdefault(key, {"key": key, "size": 0, "files": 0, "pieces": [], **info})
        if it["pieces"] and it["level"] != info["level"]:
            it["level"] = LOOK         # 同一个软件几处级别不同，按“先看看”算
        if size > max((p[0] for p in it["pieces"]), default=-1):
            it.update(advice=info["advice"], go=info["go"])   # 建议跟着最大的那一处
        it["size"] += size
        it["files"] += files
        it["pieces"].append((size, path))

    def _visit(self, key: str, owner) -> tuple[int, int]:
        """处理一个文件夹，返回其中已经单独列出去的（大小, 文件数），上层要减掉。"""
        ds = self.ds
        size, files = ds.sizes[key]
        path = ds.names[key]
        n = normal(path)
        root = key == ds.root.lower()
        entry = None if root else lookup(n)   # 单独分析某个文件夹时，总是拆开看它里面
        mine = entry or owner
        split = not mine and (root or _is_split(n) or n in _ON_THE_WAY)
        gone = [0, 0]
        if split or n in _ON_THE_WAY:
            for k in ds.kids.get(key, []):
                s, f = self._visit(k, mine)
                gone[0] += s
                gone[1] += f
            for s, p in ds.big:        # 直接放在这里的大文件（pagefile.sys 之类）
                if p.rsplit("\\", 1)[0].lower() == key:
                    e = lookup(normal(p))
                    if e and s >= MIN_ITEM:
                        self._add(e[1], s, 1, p, name=_name(e[1]), level=e[2], advice=e[3], go=e[4], known=True)
                        gone[0] += s
                        gone[1] += 1
        rest, nfiles = max(0, size - gone[0]), max(0, files - gone[1])
        if split:
            if rest:
                self.other.append((rest, tr("modules.usage.loose", path)))
            return size, files
        if owner and not entry:        # 归上层的主人，由上层来记
            return gone[0], gone[1]
        if rest < MIN_ITEM and owner:  # 太小，不单独列，还给上层
            return gone[0], gone[1]
        if rest < MIN_ITEM and not (entry and entry[1] in self._scattered):
            self.other.append((rest, _name(entry[1]) if entry else path.rsplit("\\", 1)[-1]))
        elif entry:
            self._add(entry[1], rest, nfiles, path, name=_name(entry[1]), level=entry[2], advice=entry[3], go=entry[4], known=True)
        else:
            prog, up = bool(PROGRAMS.match(n)), _above(n)
            level, advice, go = (up[2], up[3], up[4]) if up else (LOOK, "app", "uninst") if prog else (LOOK, "unknown", "")
            self._add(n, rest, nfiles, path, name=path.rsplit("\\", 1)[-1], level=level, advice=advice, go=go, known=bool(prog or up))
        return size, files

    # ---------- 里面主要是什么 ----------
    def _parts(self, it: dict) -> list[dict]:
        ds, out = self.ds, []
        listed = {p.lower() for x in self.items.values() for _s, p in x["pieces"]}
        for _size, path in it["pieces"]:
            k = path.lower()
            for c in ds.kids.get(k, []):
                e = None if c in listed else lookup(normal(ds.names[c]))
                if c not in listed:
                    out.append((ds.sizes[c][0], _name(e[1]) if e else ds.names[c].rsplit("\\", 1)[-1]))
            out += [(s, p.rsplit("\\", 1)[-1]) for s, p in ds.big if p.rsplit("\\", 1)[0].lower() == k]
        merged: dict[str, int] = {}
        for s, n in out:
            merged[n] = merged.get(n, 0) + s
        out = [x for x in sorted(((s, n) for n, s in merged.items()), reverse=True) if x[0] >= MIN_PART and x[0] >= 0.05 * it["size"]]
        return [{"name": n, "size": s, "size_text": human_size(s)} for s, n in out[:3]]

    # ---------- 哪里不正常 ----------
    def _odd(self) -> list[dict]:
        """小文件堆成山的、日志缓存之类异常大的文件夹。互不重叠，最多报 3 处。"""
        ds, found = self.ds, []
        for k, (size, files) in ds.sizes.items():
            if size < MIN_ODD:
                continue
            n = normal(ds.names[k])
            if SYSTEM.match(n) or _is_split(n) or k == ds.root.lower():
                continue
            up = _above(n)
            if up and up[2] == KEEP:
                continue
            many = files >= MANY_FILES and size / files < SMALL_AVG
            pile = bool(PILES.match(n.rsplit("\\", 1)[-1])) and not (up and up[3] == "mine")   # 用户自己的备份不算异常
            if many and any(ds.sizes[c][0] >= 0.8 * size for c in ds.kids.get(k, [])):
                many = False           # 主要在某个子文件夹里，报那个更准
            if many or pile:
                found.append((size, files, ds.names[k], "many" if many else "pile"))
        out = []
        for size, files, path, why in sorted(found, reverse=True):
            p = path.lower()
            if any(p.startswith(o["path"].lower() + "\\") or o["path"].lower().startswith(p + "\\") for o in out):
                continue
            out.append({"path": path, "name": self._owner_name(path), "size": size, "size_text": human_size(size), "files": files,
                        "why": _t("why", why, f"{files:,}")})
            if len(out) == 3:
                break
        return out

    def _owner_name(self, path: str) -> str:
        e = _above(normal(path))
        return _name(e[1]) if e else path.rsplit("\\", 1)[-1]

    def build(self, top: int = 30) -> dict:
        ds = self.ds
        root = ds.root.lower()
        if root not in ds.sizes:
            return {"items": [], "odd": [], "size": 0, "size_text": human_size(0), "clean": 0, "clean_text": human_size(0), "odd_text": "", "blocked": ""}
        # 同一个软件散在几处、每处都不大，合起来可能不小：先看合计，够大的才逐处记下来
        sums: dict[str, int] = {}
        for k, (s, _f) in ds.sizes.items():
            e = lookup(normal(ds.names[k])) if s >= 2**20 and k.count("\\") <= 8 else None
            if e:
                sums[e[1]] = sums.get(e[1], 0) + s
        self._scattered = {n for n, s in sums.items() if s >= MIN_ITEM}
        self._visit(root, None)
        total = ds.sizes[root][0]
        ranked = sorted(self.items.values(), key=lambda x: -x["size"])
        for it in ranked[top:]:
            self.other.append((it["size"], it["name"]))
        ranked = ranked[:top]
        rows = []
        hidden = self.used - total
        whole = max(total, self.used) or 1
        for i, it in enumerate(ranked, 1):
            pieces = sorted(it["pieces"], reverse=True)
            rows.append({"rank": i, "name": it["name"], "size": it["size"], "files": it["files"], "level": it["level"], "known": it["known"],
                         "advice": _t("tip", it["advice"]), "go": it["go"], "path": pieces[0][1],
                         "paths": [p for _s, p in pieces], "parts": self._parts(it), "kind": "item"})
        self.other.sort(reverse=True)
        rest = sum(s for s, _n in self.other)
        if rest:
            rows.append({"rank": 0, "name": tr("modules.usage.other"), "size": rest, "files": None, "level": "", "known": True,
                         "advice": tr("modules.usage.tip.other", len(self.other)), "go": "", "path": "", "paths": [],
                         "parts": [{"name": n, "size": s, "size_text": human_size(s)} for s, n in self.other[:5]], "kind": "other"})
        # 有不少空间是因为没权限才看不到。已经是管理员还读不到的，是 Windows 自己锁着的，不用提醒
        blocked = not self.admin and ds.errors > 0 and hidden >= MIN_ODD
        if hidden >= MIN_ITEM:         # 扫不到的：没权限的系统文件夹、还原点等
            rows.append({"rank": 0, "name": tr("modules.usage.hidden"), "size": hidden, "files": None, "level": KEEP, "known": True,
                         "advice": tr("modules.usage.tip.blocked", ds.errors) if blocked else tr("modules.usage.tip.hidden"), "go": "", "path": "", "paths": [], "parts": [], "kind": "hidden"})
        for r in rows:
            r["size_text"], r["pct"] = human_size(r["size"]), round(100 * r["size"] / whole, 1)
        odd = self._odd()
        clean = sum(r["size"] for r in rows if r["level"] == CLEAN)
        return {"items": rows, "odd": odd, "blocked": human_size(hidden) if blocked else "", "odd_text": human_size(sum(o["size"] for o in odd)), "size": total, "size_text": human_size(total),
                "clean": clean, "clean_text": human_size(clean)}
