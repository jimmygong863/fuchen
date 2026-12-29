"""文件粉碎：用随机数据覆盖文件内容、改成随机文件名、截断为 0 后再删除，普通恢复软件找不回来。

局限（界面上要如实告诉用户）：固态硬盘(SSD)有磨损均衡，覆盖不一定写到原来的物理位置；
系统还原点、云同步、卷影副本里的旧版本也不会被粉碎。
"""
from __future__ import annotations

from ..i18n import tr

import os
import re
import secrets

from ..backend.base import Backend
from .. import progress

# 这些目录（及其下所有内容）拒绝粉碎
PROTECTED = [r"^[a-z]:\\?$", r"^[a-z]:\\windows(\\|$)", r"^[a-z]:\\program files( \(x86\))?(\\|$)",
             r"^[a-z]:\\programdata(\\|$)", r"^[a-z]:\\users\\[^\\]+\\?$", r"^[a-z]:\\users\\?$",
             r"^[a-z]:\\\$recycle\.bin\\?$", r"^[a-z]:\\system volume information"]
CHUNK = 1024 * 1024


def is_protected(winpath: str) -> bool:
    p = winpath.replace("/", "\\").rstrip("\\").lower() or "\\"
    if re.match(r"^[a-z]:$", p):
        return True
    return any(re.match(rx, p) for rx in PROTECTED)


def _overwrite(path: str, passes: int):
    size = os.path.getsize(path)
    with open(path, "r+b", buffering=0) as f:
        for i in range(passes):
            f.seek(0)
            left = size
            while left > 0:
                n = min(CHUNK, left)
                # 最后一遍写 0，前面写随机数
                f.write(bytes(n) if (i == passes - 1 and passes > 1) else secrets.token_bytes(n))
                left -= n
            f.flush()
            os.fsync(f.fileno())
        f.truncate(0)


def _rename_random(path: str) -> str:
    d = os.path.dirname(path)
    for _ in range(5):
        new = os.path.join(d, secrets.token_hex(8))
        if not os.path.exists(new):
            os.rename(path, new)
            return new
    return path


def shred_file(path: str, passes: int = 1) -> None:
    os.chmod(path, 0o666)
    _overwrite(path, passes)
    path = _rename_random(path)
    os.remove(path)


def shred(be: Backend, winpaths: list[str], passes: int = 1) -> dict:
    done = bytes_ = 0
    errors, refused = [], []
    for wp in progress.track(winpaths, tr("modules.shred.1"), lambda w: w):
        if is_protected(wp):
            refused.append(wp)
            continue
        hp = be.host_path(wp)
        if os.path.islink(hp):
            os.remove(hp)  # 符号链接只删链接本身，不粉碎指向的文件
            done += 1
            continue
        targets = []
        if os.path.isdir(hp):
            for dp, _, fns in os.walk(hp):
                targets += [os.path.join(dp, f) for f in fns]
        elif os.path.isfile(hp):
            targets = [hp]
        else:
            errors.append(tr("modules.shred.2", wp))
            continue
        for t in progress.track(targets, detail=lambda t: t):
            try:
                if os.path.islink(t):
                    os.remove(t)
                    continue
                sz = os.path.getsize(t)
                shred_file(t, passes)
                done += 1
                bytes_ += sz
            except OSError as e:
                errors.append(tr("modules.shred.3", t, e))
        if os.path.isdir(hp):
            for dp, _, _ in sorted(os.walk(hp), key=lambda x: -len(x[0])):
                try:
                    os.rmdir(_rename_random(dp) if dp != hp else dp)
                except OSError:
                    pass
            if os.path.isdir(hp):
                try:
                    os.rmdir(hp)
                except OSError:
                    pass
    return {"files": done, "bytes": bytes_, "errors": errors, "refused": refused}
