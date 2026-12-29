"""C 盘垃圾清理：先扫描各类垃圾的大小，勾选后清理；被占用的文件跳过。"""
from __future__ import annotations

from ..i18n import tr

import fnmatch
import glob
import os
import re
import time
from dataclasses import dataclass

from ..backend.base import Backend
from ..common import Finding, human_size
from .. import progress

DAY = 86400


@dataclass
class JunkRule:
    category: str
    paths: tuple[str, ...]      # 可含 * 通配；指向目录则清目录内全部内容
    pattern: str = "*"          # 目录内文件名匹配
    min_age_days: float = 0     # 只删比这更旧的文件
    selected: bool = True
    risk: str = "low"
    note: str = ""
    recursive: bool = True       # False：只看这一层（例如 C:\Windows\MEMORY.DMP，不能把整个 Windows 目录翻一遍）


RULES = [
    JunkRule(tr("modules.junk.1"), ("%TEMP%",), min_age_days=1, note=tr("modules.junk.2")),
    JunkRule(tr("modules.junk.3"), ("C:\\Windows\\Temp",), min_age_days=1),
    JunkRule(tr("modules.junk.4"), ("C:\\Windows\\SoftwareDistribution\\Download",), min_age_days=3,
             note=tr("modules.junk.5")),
    JunkRule(tr("modules.junk.6"), ("C:\\Windows\\ServiceProfiles\\NetworkService\\AppData\\Local\\Microsoft\\Windows\\DeliveryOptimization\\Cache",)),
    JunkRule(tr("modules.junk.7"), ("%LOCALAPPDATA%\\Microsoft\\Windows\\Explorer",), pattern="thumbcache_*.db",
             note=tr("modules.junk.8")),
    JunkRule(tr("modules.junk.9"), ("C:\\ProgramData\\Microsoft\\Windows\\WER\\ReportArchive",
                      "C:\\ProgramData\\Microsoft\\Windows\\WER\\ReportQueue",
                      "%LOCALAPPDATA%\\Microsoft\\Windows\\WER")),
    JunkRule(tr("modules.junk.10"), ("C:\\Windows\\Minidump", "%LOCALAPPDATA%\\CrashDumps"), pattern="*.dmp"),
    JunkRule(tr("modules.junk.11"), ("C:\\Windows",), pattern="MEMORY.DMP", note=tr("modules.junk.12"),
             recursive=False),
    JunkRule(tr("modules.junk.13"), ("C:\\Windows\\Logs", "C:\\Windows\\Panther"), pattern="*.log", min_age_days=7),
    JunkRule(tr("modules.junk.14"), ("%LOCALAPPDATA%\\Microsoft\\Windows\\INetCache",)),
    JunkRule(tr("modules.junk.15"), ("%LOCALAPPDATA%\\Google\\Chrome\\User Data\\*\\Cache",
                           "%LOCALAPPDATA%\\Google\\Chrome\\User Data\\*\\Code Cache",
                           "%LOCALAPPDATA%\\Google\\Chrome\\User Data\\*\\GPUCache")),
    JunkRule(tr("modules.junk.16"), ("%LOCALAPPDATA%\\Microsoft\\Edge\\User Data\\*\\Cache",
                         "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data\\*\\Code Cache",
                         "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data\\*\\GPUCache")),
    JunkRule(tr("modules.junk.17"), ("%LOCALAPPDATA%\\Mozilla\\Firefox\\Profiles\\*\\cache2",)),
    JunkRule(tr("modules.junk.18"), ("C:\\$Recycle.Bin\\*",), pattern="*", note=tr("modules.junk.19"),
             risk="medium"),
    JunkRule(tr("modules.junk.20"), ("C:\\Windows\\Prefetch",), pattern="*.pf", selected=False, risk="medium",
             note=tr("modules.junk.21")),
    JunkRule(tr("modules.junk.22"), ("C:\\Windows\\SoftwareDistribution.bak-*",
                                    "C:\\Windows\\System32\\catroot2.bak-*"), min_age_days=7, selected=False,
             risk="medium", note=tr("modules.junk.23")),
    JunkRule(tr("modules.junk.24"), ("C:\\Windows.old",), selected=False, risk="high",
             note=tr("modules.junk.25")),
]

def _scan_tree(root: str, recursive: bool = True):
    """(路径, 文件名, 大小, 修改时间)；不跟随符号链接和目录联接，读不了的目录跳过。"""
    stack = [root]
    while stack:
        d = stack.pop()
        progress.note(d)
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if recursive and not e.is_symlink() and not getattr(e, "is_junction", lambda: False)():
                            stack.append(e.path)
                        continue
                    if not e.is_file(follow_symlinks=False):
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                yield e.path, e.name, st.st_size, st.st_mtime


# 无论规则怎么写，这些文件绝不删
NEVER_DELETE = re.compile(r"(desktop\.ini|ntuser\.dat|\.sys$|pagefile|hiberfil|swapfile)", re.I)


class JunkCleaner:
    name = "junk"

    def __init__(self, be: Backend, rules: list[JunkRule] | None = None):
        self.be = be
        self.rules = rules or RULES

    def _roots(self, rule: JunkRule) -> list[str]:
        out = []
        for p in rule.paths:
            p = self.be.expand(p)
            if "*" in p:
                head, _, tail = p.partition("*")
                head_dir = head.rsplit("\\", 1)[0]
                rest = p[len(head_dir) + 1:]
                hp = self.be.host_path(head_dir)
                out += [x for x in glob.glob(os.path.join(hp, *rest.split("\\")))]
            else:
                out.append(self.be.host_path(p))
        return [r for r in out if os.path.exists(r)]

    def _files(self, rule: JunkRule):
        """逐个给出 (文件路径, 大小)。用 os.scandir：Windows 上列目录时已经带回了大小和时间，
        不用再对每个文件单独查一次（更新缓存几十万个文件时能快好几倍）。"""
        now = time.time()
        pat = rule.pattern.lower()
        for root in self._roots(rule):
            if os.path.isfile(root):
                try:
                    st = os.lstat(root)
                except OSError:
                    continue
                entries = [(root, os.path.basename(root), st.st_size, st.st_mtime)]
            else:
                entries = _scan_tree(root, rule.recursive)
            for fp, name, size, mtime in entries:
                if not fnmatch.fnmatch(name.lower(), pat):
                    continue
                if NEVER_DELETE.search(name):
                    continue
                if rule.min_age_days and now - mtime < rule.min_age_days * DAY:
                    continue
                yield fp, size

    def scan(self) -> list[Finding]:
        out = []
        for r in progress.track(self.rules, tr("modules.junk.26")):
            progress.set_text(tr("modules.junk.27", r.category))
            files = list(self._files(r))
            if not files:
                continue
            total = sum(s for _, s in files)
            to_win = getattr(self.be, "win_path", lambda p: p)
            places = [to_win(x) for x in self._roots(r)][:5]  # 界面上“打开所在文件夹”用
            out.append(Finding("junk", r.category, tr("modules.junk.28", r.category, len(files), human_size(total)),
                               r.note, "; ".join(r.paths), size=total, risk=r.risk, selected=r.selected,
                               extra={"count": len(files), "places": places}))
        return out

    def fix(self, findings: list[Finding]) -> dict:
        want = {f.category for f in findings if f.selected and f.module == "junk"}
        freed = deleted = skipped = 0
        errors = []
        for r in progress.track([r for r in self.rules if r.category in want], tr("modules.junk.29")):
            progress.set_text(tr("modules.junk.30", r.category))
            roots = [os.path.normcase(os.path.abspath(x)) for x in self._roots(r)]
            touched = set()
            for fp, size in progress.track(list(self._files(r)), detail=lambda x: x[0]):
                wp = self.be.win_path(fp) if hasattr(self.be, "win_path") else fp
                if self.be.is_file_locked(wp):
                    skipped += 1
                    continue
                try:
                    os.chmod(fp, 0o666)
                    os.remove(fp)
                    freed += size
                    deleted += 1
                    touched.add(os.path.dirname(fp))
                except PermissionError:
                    skipped += 1
                except OSError as e:
                    errors.append(tr("modules.junk.31", fp, e))
            # 只对“整目录清理”的规则删空目录，且只删我们删过文件的目录，向上到规则根目录为止（根本身保留）
            if r.pattern == "*":
                for d in sorted(touched, key=len, reverse=True):
                    d = os.path.normcase(os.path.abspath(d))
                    while d not in roots and any(d.startswith(rt + os.sep) for rt in roots):
                        try:
                            os.rmdir(d)
                        except OSError:
                            break
                        d = os.path.dirname(d)
        return {"freed": freed, "deleted": deleted, "skipped": skipped, "errors": errors[:50]}
