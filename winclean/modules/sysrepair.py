"""系统修复：恢复被病毒或流氓软件禁用的系统工具，修复被改掉的关键文件关联。

检查项：
- 组策略禁用：任务管理器、注册表编辑器、命令提示符、运行框、文件夹选项、控制面板、
  右键菜单、隐藏磁盘、禁止运行指定程序（DisallowRun，常被用来拦杀毒软件）等；
- “显示隐藏文件”被锁死（病毒藏身常用）；
- 关键文件关联：.exe/.bat/.cmd/.com/.lnk/.reg 的打开方式被改，
  或者当前用户下多了覆盖 exe 关联的键（常见的“运行任何程序都先启动病毒”）。
（Winlogon 和映像劫持在“启动管理”里处理，这里不重复。）

修改前备份原值，可在“备份还原”里恢复。单位电脑上由管理员设置的策略（HKLM）默认不勾选。
"""
from __future__ import annotations

from ..i18n import tr

from ..backend.base import Backend, REG_DWORD, REG_SZ
from ..common import Finding, RegBackup
from .. import progress

POL_SYS = "Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\System"
POL_EXP = "Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\Explorer"
POL_CMD = "Software\\Policies\\Microsoft\\Windows\\System"

# (相对键, 值名, 标题, 影响)
POLICIES = [
    (POL_SYS, "DisableTaskMgr", tr("modules.sysrepair.1"), tr("modules.sysrepair.2")),
    (POL_SYS, "DisableRegistryTools", tr("modules.sysrepair.3"), tr("modules.sysrepair.4")),
    (POL_CMD, "DisableCMD", tr("modules.sysrepair.5"), tr("modules.sysrepair.6")),
    (POL_EXP, "NoRun", tr("modules.sysrepair.7"), tr("modules.sysrepair.8")),
    (POL_EXP, "NoFolderOptions", tr("modules.sysrepair.9"), tr("modules.sysrepair.10")),
    (POL_EXP, "NoControlPanel", tr("modules.sysrepair.11"), tr("modules.sysrepair.12")),
    (POL_EXP, "NoViewContextMenu", tr("modules.sysrepair.13"), tr("modules.sysrepair.14")),
    (POL_EXP, "NoTrayContextMenu", tr("modules.sysrepair.15"), tr("modules.sysrepair.16")),
    (POL_EXP, "NoFind", tr("modules.sysrepair.17"), tr("modules.sysrepair.18")),
    (POL_EXP, "NoDrives", tr("modules.sysrepair.19"), tr("modules.sysrepair.20")),
    (POL_EXP, "NoViewOnDrive", tr("modules.sysrepair.21"), tr("modules.sysrepair.22")),
    (POL_EXP, "NoDesktop", tr("modules.sysrepair.23"), tr("modules.sysrepair.24")),
    (POL_EXP, "NoClose", tr("modules.sysrepair.25"), tr("modules.sysrepair.26")),
    (POL_EXP, "DisallowRun", tr("modules.sysrepair.27"), tr("modules.sysrepair.28")),
]
HIVES = ("HKCU", "HKLM")

HIDDEN_KEY = ("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced"
              "\\Folder\\Hidden\\SHOWALL")

CLASSES = "HKLM\\SOFTWARE\\Classes"
USER_CLASSES = "HKCU\\Software\\Classes"
FILEEXTS = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts"
EXT_DEFAULT = {".exe": "exefile", ".bat": "batfile", ".cmd": "cmdfile", ".com": "comfile",
               ".lnk": "lnkfile", ".reg": "regfile"}
CMD_DEFAULT = {"exefile": '"%1" %*', "batfile": '"%1" %*', "cmdfile": '"%1" %*', "comfile": '"%1" %*',
               "regfile": 'regedit.exe "%1"'}
EXT_NAME = {".exe": tr("modules.sysrepair.29"), ".bat": tr("modules.sysrepair.30"), ".cmd": tr("modules.sysrepair.31"), ".com": tr("modules.sysrepair.32"),
            ".lnk": tr("modules.sysrepair.33"), ".reg": tr("modules.sysrepair.34")}


def _same_cmd(a, b) -> bool:
    return " ".join(str(a or "").lower().split()) == " ".join(str(b).lower().split())


class SystemRepair:
    name = "sysrepair"

    def __init__(self, be: Backend):
        self.be = be

    def scan(self) -> list[Finding]:
        return progress.phases([(tr("modules.sysrepair.35"), self._policies), (tr("modules.sysrepair.36"), self._hidden),
                                (tr("modules.sysrepair.37"), self._assoc)])

    def _policies(self):
        out, be = [], self.be
        for hive in HIVES:
            for rel, val, title, why in POLICIES:
                key = f"{hive}\\{rel}"
                v = be.reg_get(key, val)
                if not v:
                    continue
                extra = {"kind": "policy", "hive": hive}
                detail = why
                if val == "DisallowRun":
                    progs = [str(d) for _, (_, d) in be.reg_values(f"{key}\\DisallowRun").items()]
                    extra["list"] = f"{key}\\DisallowRun"
                    detail += tr("modules.sysrepair.38") + tr("modules.sysrepair.39").join(progs[:6]) if progs else ""
                machine = hive == "HKLM"
                if machine:
                    detail += tr("modules.sysrepair.40")
                out.append(Finding("sysrepair", tr("modules.sysrepair.41"), title, detail, key, value=val,
                                   risk="medium" if machine else "low", selected=not machine, extra=extra))
        return out

    def _hidden(self):
        be = self.be
        if not be.reg_key_exists(HIDDEN_KEY):
            return []
        v = be.reg_get(HIDDEN_KEY, "CheckedValue")
        if v == 1:
            return []
        return [Finding("sysrepair", tr("modules.sysrepair.42"), tr("modules.sysrepair.43"),
                        tr("modules.sysrepair.44", v), HIDDEN_KEY, value="CheckedValue",
                        risk="low", selected=True, extra={"kind": "set", "type": REG_DWORD, "data": 1})]

    def _assoc(self):
        out, be = [], self.be
        for ext, prog in EXT_DEFAULT.items():
            # 当前用户下的覆盖：系统默认没有这些键，有就是被改了
            for k in (f"{USER_CLASSES}\\{ext}", f"{USER_CLASSES}\\{prog}"):
                # 资源管理器自己会在这里建 OpenWithProgids、ShellEx 等键，那是正常的；
                # 只有设了默认值或打开命令，才真的把系统的打开方式覆盖掉了
                if be.reg_key_exists(k) and (be.reg_get(k, "") or be.reg_key_exists(f"{k}\\shell\\open\\command")):
                    cmd = be.reg_get(f"{k}\\shell\\open\\command", "") or be.reg_get(k, "")
                    out.append(Finding("sysrepair", tr("modules.sysrepair.45"), tr("modules.sysrepair.46", EXT_NAME[ext]),
                                       f"{k} = {cmd or tr("modules.sysrepair.47")}", k, risk="low", selected=True,
                                       extra={"kind": "delkey"}))
            uc = f"{FILEEXTS}\\{ext}\\UserChoice"
            if be.reg_key_exists(uc):
                out.append(Finding("sysrepair", tr("modules.sysrepair.45"), tr("modules.sysrepair.48", EXT_NAME[ext]),
                                   f"ProgId = {be.reg_get(uc, 'ProgId', '')}", uc, risk="low", selected=True,
                                   extra={"kind": "delkey"}))
            ek = f"{CLASSES}\\{ext}"
            cur = be.reg_get(ek, "")
            if be.reg_key_exists(ek) and str(cur or "").lower() != prog:
                out.append(Finding("sysrepair", tr("modules.sysrepair.45"), tr("modules.sysrepair.50", EXT_NAME[ext], cur or tr("modules.sysrepair.49")),
                                   tr("modules.sysrepair.51", prog), ek, value="", risk="low", selected=True,
                                   extra={"kind": "set", "type": REG_SZ, "data": prog}))
            if prog in CMD_DEFAULT:
                ck = f"{CLASSES}\\{prog}\\shell\\open\\command"
                if be.reg_key_exists(f"{CLASSES}\\{prog}"):
                    cmd = be.reg_get(ck, "")
                    if not _same_cmd(cmd, CMD_DEFAULT[prog]):
                        out.append(Finding("sysrepair", tr("modules.sysrepair.45"), tr("modules.sysrepair.52", EXT_NAME[ext]),
                                           tr("modules.sysrepair.53", cmd or tr("modules.sysrepair.49"), CMD_DEFAULT[prog]), ck, value="",
                                           risk="low", selected=True,
                                           extra={"kind": "set", "type": REG_SZ, "data": CMD_DEFAULT[prog]}))
            if prog == "lnkfile" and be.reg_key_exists(f"{CLASSES}\\lnkfile") and \
                    "isshortcut" not in {n.lower() for n in be.reg_values(f"{CLASSES}\\lnkfile")}:
                out.append(Finding("sysrepair", tr("modules.sysrepair.45"), tr("modules.sysrepair.54"),
                                   tr("modules.sysrepair.55"), f"{CLASSES}\\lnkfile", value="IsShortcut",
                                   risk="low", selected=True, extra={"kind": "set", "type": REG_SZ, "data": ""}))
        return out

    def fix(self, findings, backup_dir=None) -> dict:
        sel = [f for f in findings if f.selected and f.module == "sysrepair"]
        bk = RegBackup(self.be, backup_dir) if backup_dir and sel else None
        done, errors, be = 0, [], self.be
        for f in progress.track(sel, tr("modules.sysrepair.56"), lambda f: f.title):
            k = f.extra.get("kind")
            try:
                if k == "policy":
                    if bk:
                        bk.add_value(f.target, f.value)
                    be.reg_delete_value(f.target, f.value)
                    if f.extra.get("list"):
                        if bk:
                            bk.add_key(f.extra["list"])
                        be.reg_delete_key(f.extra["list"])
                elif k == "delkey":
                    if bk:
                        bk.add_key(f.target)
                    be.reg_delete_key(f.target)
                elif k == "set":
                    if bk:
                        bk.add_value(f.target, f.value)
                    be.reg_set(f.target, f.value, f.extra["type"], f.extra["data"])
                done += 1
            except PermissionError:
                errors.append(tr("modules.sysrepair.57", f.title))
            except Exception as e:  # noqa: BLE001
                errors.append(tr("modules.sysrepair.58", f.title, e))
        return {"done": done, "errors": errors, "backup": bk.write() if bk else None,
                "note": tr("modules.sysrepair.59") if done else ""}
