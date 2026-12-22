#!/usr/bin/env python3
"""macOS 用户域 LaunchAgent -> 系统域 LaunchDaemon 迁移安装器（默认只读 dry-run，清单驱动）。

在目标 Mac 上使用（--manifest 必填；主机名必须与清单 host 一致）：
  # 只读预检（默认模式，不写盘、不调用任何修改性 launchctl）
  /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/<host>-launchd-migration.json --dry-run

  # 实际安装（需要 root；远端 Mac 的 sudo 需用户终端输入密码）
  sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/<host>-launchd-migration.json --apply

  # 回滚到最近一次备份（需要 root）
  sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/<host>-launchd-migration.json --rollback

  # 回滚到指定备份目录
  sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/<host>-launchd-migration.json --rollback /path/to/backup
  #
  # 回滚预演（只读；**不需要 root**；不写任何文件、不执行任何 launchctl）
  /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/<host>-launchd-migration.json --rollback --dry-run

清单字段（schema 1）：
  - daemons：迁移为系统域 LaunchDaemon 的条目；
  - retire_duplicates：与既有系统域服务重复、迁移时退役用户域 plist 的条目
    （conflicts_with；可选 allow_idle_replacement 允许替代服务为 scheduled/空闲态）；
  - retire_obsolete：已废弃/空壳、无替代服务、退役清理的条目；
  - skip_disabled：disabled 不迁移不启用；
  - leave_user_domain：有意留在用户域（GUI/密钥/应用托管等）的条目，仅记录不动；
  - expect_absent：已被别的轨退役/迁走的条目——预检禁止其 plist 存在，
    回滚不得把它复活回用户域，监控确认它确实不在线。
  - daemons 条目可选 kill_port_holders: true——显式授权 apply 清理"占着声明端口、
    但不属于本 label 任何 launchd 作业"的孤儿进程（退出登录后遗留的 ppid=1 进程）。
模板：<template_dir>/<label>.plist.tmpl（占位符 __USER__ / __HOME__）
"""
from __future__ import annotations

import argparse
import grp
import hashlib
import http.client
import json
import os
import plistlib
import pwd
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = None
DEFAULT_DAEMONS_DIR = Path("/Library/LaunchDaemons")
LAUNCHCTL = "/bin/launchctl"
LSOF_CANDIDATES = ("/usr/sbin/lsof", "/usr/bin/lsof")
RETIRED_SUFFIX = ".retired-launchd-daemon-"
PLACEHOLDERS = ("__USER__", "__HOME__")


class Runner:
    """命令执行器（契约测试可注入假实现）。"""

    def run(self, argv, timeout=20):
        cmd = [str(a) for a in argv]
        try:
            return subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(cmd, 127, "", f"{type(exc).__name__}: {exc}")


@dataclass
class Paths:
    home: Path
    user: str
    group: str
    uid: int
    gid: int
    agents_dir: Path
    daemons_dir: Path
    state_dir: Path


@dataclass
class Preflight:
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    rendered: dict = field(default_factory=dict)
    plists: dict = field(default_factory=dict)


def default_paths(manifest):
    home = Path(manifest["home"])
    try:
        uid = pwd.getpwnam(manifest["user"]).pw_uid
    except KeyError:
        uid = int(os.environ.get("FLEETOPS_UID", "501"))
    try:
        gid = grp.getgrnam(manifest["group"]).gr_gid
    except KeyError:
        gid = int(os.environ.get("FLEETOPS_GID", "20"))
    return Paths(
        home=home,
        user=manifest["user"],
        group=manifest["group"],
        uid=uid,
        gid=gid,
        agents_dir=home / "Library" / "LaunchAgents",
        daemons_dir=DEFAULT_DAEMONS_DIR,
        state_dir=home / manifest["state_subdir"],
    )


def load_manifest(path=None):
    selected = path or DEFAULT_MANIFEST
    if not selected:
        raise ValueError("load_manifest 需要显式清单路径")
    path = Path(selected)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError(f"清单 schema 必须为 1: {path}")
    for key in ("host", "user", "home", "group", "template_dir", "state_subdir"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise ValueError(f"清单缺少有效字段 {key}: {path}")
    daemons = data.get("daemons")
    if not isinstance(daemons, list) or not daemons:
        raise ValueError("清单 daemons 不能为空")
    labels = []
    for entry in daemons:
        if not isinstance(entry, dict):
            raise TypeError("清单 daemons 条目必须是对象")
        label = entry.get("label")
        if not isinstance(label, str) or not label:
            raise ValueError("清单 daemons 条目缺少 label")
        if entry.get("template") != f"{label}.plist.tmpl":
            raise ValueError(f"{label}: template 必须为 {label}.plist.tmpl")
        if entry.get("lifecycle") not in ("keepalive", "scheduled"):
            raise ValueError(f"{label}: lifecycle 只能是 keepalive 或 scheduled")
        if "kill_port_holders" in entry and not isinstance(entry["kill_port_holders"], bool):
            raise ValueError(f"{label}: kill_port_holders 必须是 bool")
        labels.append(label)
    if len(set(labels)) != len(labels):
        raise ValueError("清单 daemons 存在重复 label")
    retired = []
    for entry in data.get("retire_duplicates", []) or []:
        if not isinstance(entry, dict) or not entry.get("label") or not entry.get("conflicts_with"):
            raise ValueError("retire_duplicates 条目必须含 label 与 conflicts_with")
        if "allow_idle_replacement" in entry and not isinstance(entry["allow_idle_replacement"], bool):
            raise ValueError(f"{entry['label']}: allow_idle_replacement 必须是 bool")
        retired.append(entry["label"])
    obsolete = []
    for entry in data.get("retire_obsolete", []) or []:
        if not isinstance(entry, dict) or not entry.get("label"):
            raise ValueError("retire_obsolete 条目必须含 label")
        obsolete.append(entry["label"])
    skipped = []
    for entry in data.get("skip_disabled", []) or []:
        if not isinstance(entry, dict) or not entry.get("label"):
            raise ValueError("skip_disabled 条目必须含 label")
        skipped.append(entry["label"])
    leave = []
    for entry in data.get("leave_user_domain", []) or []:
        if not isinstance(entry, dict) or not entry.get("label") or not entry.get("reason"):
            raise ValueError("leave_user_domain 条目必须含 label 与 reason")
        template = entry.get("template")
        if template is not None and template != f"{entry['label']}.plist.tmpl":
            raise ValueError(
                f"{entry['label']}: leave_user_domain.template 必须为 {entry['label']}.plist.tmpl")
        leave.append(entry["label"])
    absent = []
    for entry in data.get("expect_absent", []) or []:
        if not isinstance(entry, dict) or not entry.get("label") or not entry.get("reason"):
            raise ValueError("expect_absent 条目必须含 label 与 reason")
        template = entry.get("template")
        if template is not None and template != f"{entry['label']}.plist.tmpl":
            raise ValueError(
                f"{entry['label']}: expect_absent.template 必须为 {entry['label']}.plist.tmpl")
        absent.append(entry["label"])
    all_labels = labels + retired + obsolete + skipped + leave + absent
    if len(set(all_labels)) != len(all_labels):
        raise ValueError(
            "daemons / retire_duplicates / retire_obsolete / skip_disabled / leave_user_domain / "
            "expect_absent 之间存在重复 label")
    return data


def render_template(text, user, home):
    return text.replace("__USER__", user).replace("__HOME__", home)


def render_entry(manifest, entry, repo):
    tmpl = Path(repo) / manifest["template_dir"] / entry["template"]
    if not tmpl.is_file():
        raise FileNotFoundError(f"缺少模板 {tmpl}")
    text = tmpl.read_text(encoding="utf-8")
    return render_template(text, manifest["user"], manifest["home"]).encode("utf-8")


def validate_rendered(manifest, entry, rendered_bytes):
    text = rendered_bytes.decode("utf-8")
    for placeholder in PLACEHOLDERS:
        if placeholder in text:
            raise ValueError(f"仍有未替换占位符 {placeholder}")
    plist = plistlib.loads(rendered_bytes)
    if not isinstance(plist, dict):
        raise TypeError("plist 顶层必须是 dict")
    label = entry["label"]
    if plist.get("Label") != label:
        raise ValueError(f"Label 不一致: {plist.get('Label')!r} != {label!r}")
    if plist.get("UserName") != manifest["user"]:
        raise ValueError(f"UserName 必须为 {manifest['user']}")
    if "LimitLoadToSessionType" in plist:
        raise ValueError("系统域 LaunchDaemon 不应保留 LimitLoadToSessionType")
    if "Disabled" in plist:
        raise ValueError("模板不应写死 Disabled 键")
    args = plist.get("ProgramArguments")
    if (not isinstance(args, list) or not args
            or not all(isinstance(arg, str) and arg for arg in args)):
        raise ValueError("ProgramArguments 必须是非空字符串数组")
    env = plist.get("EnvironmentVariables")
    if not isinstance(env, dict) or env.get("HOME") != manifest["home"]:
        raise ValueError("EnvironmentVariables.HOME 必须显式设为用户 home（LaunchDaemon 无登录会话环境）")
    for key in ("StandardOutPath", "StandardErrorPath"):
        value = plist.get(key)
        if value is not None and (not isinstance(value, str) or not value.startswith("/")):
            raise ValueError(f"{key} 必须是绝对路径")
    lifecycle = entry.get("lifecycle")
    if lifecycle == "keepalive":
        if "KeepAlive" not in plist:
            raise ValueError("keepalive 服务必须声明 KeepAlive")
    elif (lifecycle == "scheduled"
          and "StartCalendarInterval" not in plist and "StartInterval" not in plist):
        raise ValueError("scheduled 服务必须声明 StartCalendarInterval 或 StartInterval")
    return plist


def parse_launchctl_fields(stdout):
    # launchctl print 的子段会重复 state/path 等字段，只取顶层（单 tab 缩进）字段。
    return dict(re.findall(r"^\t([^\s][^=\n]*?) = ([^\n]+)$", stdout or "", re.MULTILINE))


def print_service(runner, domain, label):
    res = runner.run([LAUNCHCTL, "print", f"{domain}/{label}"])
    if res.returncode != 0:
        return None, res
    fields = parse_launchctl_fields(res.stdout)
    if not fields:
        return None, res
    return fields, res


def print_system_service(runner, label):
    return print_service(runner, "system", label)


BOOTSTRAP_EIO_RC = 5   # launchd 的 EIO（Input/output error）


def bootstrap_with_retry(runner, domain, path, *, retries=3, delay=10.0, sleep=time.sleep):
    """launchctl bootstrap + 针对 launchd EIO(5) 的**有限重试**。

    实测（control-01 2026-12-19 06:21，唯一一次真实现场）：回滚把用户域 agent
    装回 gui/502、紧接着又要装回系统域时，launchd 对同名 label 报
    `Bootstrap failed: 5: Input/output error`。原始统一日志给出的机制：
      ① `system/<label>` 被 bootout 后 launchd **5 秒后才清理**该作业
         （`scheduling cleanup in 5 sec after sending Terminated: 15`）；
      ② 同名作业在 `gui/502` 里因端口被系统域实例占用而 **43ms 就 exit(1)**，
         被 launchd **throttle 30 秒**（`Pushing respawn out by 30 seconds`）；
      ③ 在这两个窗口叠加时给同名 label 做 system 域 bootstrap ⇒ EIO 5。
    ⇒ 默认重试 3 次、每次间隔 10s ⇒ **覆盖 0→10→20→30s**，足以跨过 5 秒
      cleanup 窗口与 30 秒 throttle 窗口（06:21 的现场也是 60 秒后重试即成功）。
    ⚠ 只对 EIO(5) 重试：gui 域不可达是 125（Domain does not support specified
    action），那是真前置缺失，重试没有意义（由 gui 会话域硬闸兜住）。
    ⚠ 受控复现（两次：造出 BTM 同名双登记 + 零间隔时序）都**未触发** ⇒
    上述三条件是**充分条件尚未被证明**，本函数按「罕见瞬态」处理：
    记录重试事实、不静默吞掉。
    """
    attempts = []
    res = runner.run([LAUNCHCTL, "bootstrap", domain, str(path)])
    attempts.append(res.returncode)
    while res.returncode == BOOTSTRAP_EIO_RC and retries > 0:
        retries -= 1
        sleep(delay)
        res = runner.run([LAUNCHCTL, "bootstrap", domain, str(path)])
        attempts.append(res.returncode)
    return res, attempts


def gui_domain_available(runner, paths) -> bool:
    """GUI 登录会话域 gui/<uid> 是否可达（**只读**探测：launchctl print）。

    为什么它是回滚的硬前置：用户域作业（含本清单「留用户域」的那些钥匙串/托盘/
    应用托管服务）必须依附在 Aqua 登录会话上；没有会话 ⇒ launchctl bootstrap
    gui/<uid> 直接报 125（Domain does not support specified action）⇒ 回滚已经把
    系统域服务卸下、用户域副本却拉不起来 ⇒ 中枢服务集体下线。
    """
    res = runner.run([LAUNCHCTL, "print", f"gui/{paths.uid}"])
    return res.returncode == 0


def job_pids(runner, paths, label):
    """该 label 在 system / gui / user 三个域里已登记作业的 pid 集合。"""
    pids = set()
    for domain in ("system", f"gui/{paths.uid}", f"user/{paths.uid}"):
        fields, _res = print_service(runner, domain, label)
        if not fields:
            continue
        pid = fields.get("pid")
        if pid and pid.isdigit():
            pids.add(int(pid))
    return pids


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _kill_pid(pid, sig):
    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False


def foreign_port_holders(entry, paths, runner):
    """占着声明端口、但不属于本 label 任何 launchd 作业的进程 pid。

    典型场景：用户域 LaunchAgent 退出登录后留下 ppid=1 的孤儿进程继续占端口，
    迁移后的系统域 daemon 绑不上端口 -> 启动即 EADDRINUSE 崩溃循环。
    """
    port = entry.get("port")
    if port is None:
        return []
    pids = listener_pids(runner, port)
    if not pids:
        return []
    own = job_pids(runner, paths, entry["label"])
    return [pid for pid in pids if pid not in own]


def kill_port_holders(entry, paths, runner, *, sleep=time.sleep, grace=3.0, kill=None):
    """按清单显式授权（kill_port_holders: true）清理占端口的孤儿进程。

    只杀"非本 label 任何 launchd 作业"的监听者；先 SIGTERM，宽限后仍存活再 SIGKILL，
    最后等端口释放。返回被杀掉的 pid 列表（留证）。
    """
    if not entry.get("kill_port_holders"):
        return []
    foreign = foreign_port_holders(entry, paths, runner)
    if not foreign:
        return []
    kill = kill or _kill_pid
    for pid in foreign:
        kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + max(0.0, grace)
    while time.monotonic() < deadline and any(_pid_alive(pid) for pid in foreign):
        sleep(0.2)
    for pid in foreign:
        if _pid_alive(pid):
            kill(pid, signal.SIGKILL)
    port = entry["port"]
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and listener_pids(runner, port):
        sleep(0.2)
    return list(foreign)


def lsof_path():
    for candidate in LSOF_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return shutil.which("lsof") or "/usr/sbin/lsof"


def listener_pids(runner, port):
    res = runner.run([lsof_path(), "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"])
    if res.returncode not in (0, 1):
        return None
    return sorted({int(token) for token in res.stdout.split() if token.strip().isdigit()})


def http_status(url, accept=(200,), timeout=8.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if code not in accept:
        return code, f"HTTP {code} not in {list(accept)}"
    return code, ""


def replacement_idle_ok(fields):
    """替代系统服务处于 scheduled/空闲态是否可接受（注册过、跑过、上次退出干净）。"""
    if fields.get("state") not in ("not running", "exited", "spawn scheduled"):
        return False
    exit_match = re.fullmatch(r"(-?\d+)(?:[: ].*)?", fields.get("last exit code", ""))
    exit_code = int(exit_match.group(1)) if exit_match else None
    if exit_code not in (None, 0):
        return False
    return fields.get("runs") not in (None, "0")


def preflight(manifest, repo, paths, runner, *, force=False, hostname=None, check_fs=True):
    result = Preflight()
    repo = Path(repo)
    host = hostname if hostname is not None else socket.gethostname().split(".")[0]
    if host.lower() != manifest["host"].lower():
        result.errors.append(
            f"主机名不匹配：当前 {host!r}，清单要求 {manifest['host']!r}（在 {manifest['host']} 上运行）")

    for entry in manifest["daemons"]:
        label = entry["label"]
        try:
            rendered = render_entry(manifest, entry, repo)
            plist = validate_rendered(manifest, entry, rendered)
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            result.errors.append(f"{label}: 模板渲染/校验失败: {exc}")
            continue
        result.rendered[label] = rendered
        result.plists[label] = plist

        if check_fs:
            args = plist.get("ProgramArguments", [])
            for idx, arg in enumerate(args):
                if not isinstance(arg, str) or not arg.startswith("/"):
                    continue
                if (idx == 0 or arg.endswith((".py", ".sh"))) and not Path(arg).exists():
                    result.errors.append(f"{label}: ProgramArguments 路径不存在: {arg}")
            workdir = plist.get("WorkingDirectory")
            if isinstance(workdir, str) and not Path(workdir).is_dir():
                result.errors.append(f"{label}: WorkingDirectory 不存在: {workdir}")
            for key in ("StandardOutPath", "StandardErrorPath"):
                log_path = plist.get(key)
                if not isinstance(log_path, str):
                    continue
                parent = Path(log_path).parent
                try:
                    info = parent.stat()
                except OSError:
                    result.errors.append(f"{label}: 日志目录不存在: {parent}")
                    continue
                if info.st_uid != paths.uid:
                    world_writable = bool(info.st_mode & 0o002)
                    log_file_owner_ok = True
                    log_file = Path(log_path)
                    if log_file.exists():
                        try:
                            log_file_owner_ok = log_file.stat().st_uid == paths.uid
                        except OSError:
                            log_file_owner_ok = False
                    if not (world_writable and log_file_owner_ok):
                        result.errors.append(
                            f"{label}: 日志目录 {parent} 属主 uid={info.st_uid} 不是目标用户 uid={paths.uid}"
                            "（launchd 降权后打不开日志会 EX_CONFIG；仅当目录世界可写且目标日志文件属主匹配时放行）")

        if entry.get("kill_port_holders"):
            holders = foreign_port_holders(entry, paths, runner)
            if holders:
                result.warnings.append(
                    f"{label}: 端口 {entry.get('port')} 被非本作业的进程 pid={holders} 占用"
                    "（孤儿进程遗留；清单授权 apply 时清理——SIGTERM→SIGKILL 后再启动 daemon）")

        dst = paths.daemons_dir / f"{label}.plist"
        if dst.exists():
            existing = dst.read_bytes()
            if existing == rendered:
                result.warnings.append(f"{label}: 系统域 plist 已存在且内容一致，apply 将重新 bootstrap")
            elif force:
                result.warnings.append(f"{label}: 系统域 plist 已存在但内容不同，--force 将覆盖")
            else:
                result.errors.append(f"{label}: {dst} 已存在且内容不同；确认无误后加 --force 覆盖")
        agent = paths.agents_dir / f"{label}.plist"
        if agent.exists():
            result.actions.append(f"retire-user-agent: {agent}")

    for entry in manifest.get("retire_duplicates", []) or []:
        label = entry["label"]
        conflicts = entry["conflicts_with"]
        stale_daemon = paths.daemons_dir / f"{label}.plist"
        if conflicts == label:
            if stale_daemon.exists():
                result.actions.append(f"keep-system-daemon: {stale_daemon}（替代服务同 label，不重写）")
        elif stale_daemon.exists():
            result.errors.append(f"{label}: 退役项存在同名系统域 plist {stale_daemon}，需人工确认后处理")
        fields, _res = print_system_service(runner, conflicts)
        if fields is None:
            result.errors.append(
                f"退役 {label} 前未找到替代系统服务 system/{conflicts}（拒绝移除仍承担功能的用户任务）")
        else:
            running = fields.get("state") == "running" and bool(fields.get("pid"))
            if not running:
                if entry.get("allow_idle_replacement") and replacement_idle_ok(fields):
                    pass
                else:
                    result.errors.append(
                        f"退役 {label} 前替代系统服务 system/{conflicts} 未在运行"
                        f"（state={fields.get('state')!r}, pid={fields.get('pid')!r}, "
                        f"runs={fields.get('runs')!r}, last exit={fields.get('last exit code')!r}）")
            port = entry.get("port")
            if port is not None:
                if not running:
                    result.errors.append(
                        f"退役 {label} 前替代系统服务 system/{conflicts} 未在运行，无法校验端口 {port} 归属")
                else:
                    pids = listener_pids(runner, port)
                    conflict_pid = fields.get("pid")
                    if pids is None:
                        result.errors.append(f"退役 {label} 前无法查询端口 {port} 监听者")
                    elif not pids:
                        result.errors.append(
                            f"退役 {label} 前端口 {port} 无监听，无法确认由 system/{conflicts} 接管")
                    elif conflict_pid is None or not conflict_pid.isdigit() or int(conflict_pid) not in pids:
                        result.errors.append(
                            f"退役 {label} 前端口 {port} 监听 pid={pids} 与 system/{conflicts} "
                            f"pid={conflict_pid} 不一致")
        agent = paths.agents_dir / f"{label}.plist"
        if agent.exists():
            result.actions.append(f"retire-duplicate-agent: {agent}（替代服务 system/{conflicts}）")

    for entry in manifest.get("retire_obsolete", []) or []:
        label = entry["label"]
        stale_daemon = paths.daemons_dir / f"{label}.plist"
        if stale_daemon.exists():
            result.errors.append(
                f"{label}: retire_obsolete 项却存在同名系统域 plist {stale_daemon}，需人工确认后处理")
        agent = paths.agents_dir / f"{label}.plist"
        if agent.exists():
            result.actions.append(f"retire-obsolete-agent: {agent}（{entry.get('reason', '')}）")
        else:
            result.actions.append(f"obsolete-already-retired: {label}")

    for entry in manifest.get("leave_user_domain", []) or []:
        result.actions.append(f"leave-user-domain: {entry['label']}（{entry['reason']}）")

    for entry in manifest.get("expect_absent", []) or []:
        label = entry["label"]
        daemon_plist = paths.daemons_dir / f"{label}.plist"
        agent_plist = paths.agents_dir / f"{label}.plist"
        if daemon_plist.exists():
            result.errors.append(
                f"{label}: expect_absent 项却存在系统域 plist {daemon_plist}"
                "（该服务已由别的轨退役/迁走，安装器不得复活它）")
        if agent_plist.exists():
            result.errors.append(
                f"{label}: expect_absent 项的用户域 plist 仍在 {agent_plist}"
                "（登录后会被重新拉起，与退役决策冲突）")
        result.actions.append(f"expect-absent: {label}（{entry['reason']}）")

    for entry in manifest.get("skip_disabled", []) or []:
        label = entry["label"]
        if (paths.daemons_dir / f"{label}.plist").exists():
            result.warnings.append(f"{label}: skip_disabled 项却存在系统域 plist，请人工确认")
        result.actions.append(f"skip-disabled: {label}")

    return result


def verify_entry(manifest, entry, paths, runner, *, http_get=http_status, check_http=True):
    label = entry["label"]
    finding = {"label": label, "ok": False, "state": None, "pid": None, "http": None, "detail": ""}
    fields, res = print_system_service(runner, label)
    if fields is None:
        finding["detail"] = f"system/{label} 未注册或无法读取 (rc={res.returncode})"
        return finding
    finding["state"] = fields.get("state")
    pid = fields.get("pid")
    if pid and pid.isdigit():
        finding["pid"] = int(pid)
    expected_path = str(paths.daemons_dir / f"{label}.plist")
    if fields.get("path") != expected_path:
        finding["detail"] = f"注册路径不一致: {fields.get('path')!r} != {expected_path!r}"
        return finding
    lifecycle = entry.get("lifecycle", "keepalive")
    state = fields.get("state")
    running = state == "running"
    exit_match = re.fullmatch(r"(-?\d+)(?:[: ].*)?", fields.get("last exit code", ""))
    exit_code = int(exit_match.group(1)) if exit_match else None
    if lifecycle == "keepalive":
        if running:
            if finding["pid"] is None:
                finding["detail"] = "state=running 但缺少 pid"
                return finding
        elif state == "spawn scheduled" and exit_code in (None, 0):
            # 短周期 KeepAlive 作业（如 kos.cycle）两次运行之间会短暂处于 spawn scheduled。
            if fields.get("runs") == "0":
                finding["detail"] = "state=spawn scheduled 且尚未运行（runs=0）"
                return finding
        elif entry.get("clean_exit_ok") and state == "not running" and exit_code == 0:
            # 清单显式允许“任务成功后自然结束”（如 t01-watchdog 观察窗结束）。
            finding["ok"] = True
            finding["detail"] = "clean-exit ok"
            return finding
        else:
            finding["detail"] = (
                f"未在运行: state={state!r} pid={pid!r} last_exit={exit_code!r}")
            return finding
    elif exit_code not in (None, 0) and not running:
        finding["detail"] = f"上次退出码 {exit_code}"
        return finding
    port = entry.get("port")
    if port is not None and lifecycle == "keepalive" and running:
        pids = listener_pids(runner, port)
        if pids is None:
            finding["detail"] = f"无法查询端口 {port} 监听者"
            return finding
        if finding["pid"] not in pids:
            finding["detail"] = f"端口 {port} 监听 pid={pids} 不含 launchd pid={finding['pid']}"
            return finding
    http_meta = entry.get("http")
    if http_meta and check_http and running:
        code, err = http_get(http_meta["url"], tuple(http_meta.get("accept", [200])))
        finding["http"] = code
        if err:
            finding["detail"] = f"HTTP 检查失败 {http_meta['url']}: {err}"
            return finding
    finding["ok"] = True
    finding["detail"] = "ok"
    return finding


def _stamp():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _chown_if_root(path, uid, gid):
    if os.geteuid() == 0:
        os.chown(path, uid, gid)


def _mkdir_owned(path, uid, gid, mode=0o700):
    missing = []
    current = Path(path)
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=mode)
        _chown_if_root(directory, uid, gid)


def _atomic_write(dst, data, *, uid=None, gid=None, mode=0o644):
    dst = Path(dst)
    tmp = dst.with_name(f".{dst.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    if uid is not None and os.geteuid() == 0:
        os.chown(tmp, uid, gid if gid is not None else uid)
    os.replace(tmp, dst)
    if uid is not None:
        os.chmod(dst, mode)


def _write_owned(path, data, paths):
    _atomic_write(path, data, uid=paths.uid, gid=paths.gid, mode=0o600)


def _retire_agent(agent, stamp):
    dest = agent.with_name(f"{agent.name}{RETIRED_SUFFIX}{stamp}")
    if dest.exists():
        dest = agent.with_name(f"{agent.name}{RETIRED_SUFFIX}{stamp}-{os.getpid()}")
    os.replace(agent, dest)
    return dest


def apply(manifest, repo, paths, runner, *, force=False, verify_wait=20.0, hostname=None,
          check_fs=True, http_get=http_status, check_http=True, sleep=time.sleep, kill=None):
    if os.geteuid() != 0:
        raise PermissionError("--apply 必须以 root 运行（mac-04 上用 sudo）")
    pf = preflight(manifest, repo, paths, runner, force=force, hostname=hostname, check_fs=check_fs)
    if pf.errors:
        return {"ok": False, "backup_dir": None, "installed": [], "retired": [],
                "errors": list(pf.errors), "warnings": list(pf.warnings), "verify": []}

    stamp = _stamp()
    backup_dir = paths.state_dir / stamp
    _mkdir_owned(paths.state_dir, paths.uid, paths.gid, mode=0o700)
    _mkdir_owned(backup_dir, paths.uid, paths.gid, mode=0o700)

    retired_labels = [entry["label"] for entry in manifest.get("retire_duplicates", []) or []]
    obsolete_labels = [entry["label"] for entry in manifest.get("retire_obsolete", []) or []]
    daemon_labels = [entry["label"] for entry in manifest["daemons"]]
    record = {
        "schema": 1,
        "created": stamp,
        "host": manifest["host"],
        "user": manifest["user"],
        "uid": paths.uid,
        "home": str(paths.home),
        "repo": str(repo),
        "manifest": str(manifest.get("source", "")),
        "daemons": daemon_labels,
        "retired_duplicates": retired_labels,
        "retired_obsolete": obsolete_labels,
        "expect_absent": [entry["label"] for entry in manifest.get("expect_absent", []) or []],
        "user_agent_backups": {},
        "daemon_backups": {},
        "installed_sha256": {},
        "retired_renames": {},
    }
    for label in daemon_labels + retired_labels + obsolete_labels:
        agent = paths.agents_dir / f"{label}.plist"
        if agent.is_file():
            name = f"{label}.agent.plist"
            shutil.copy2(agent, backup_dir / name)
            _chown_if_root(backup_dir / name, paths.uid, paths.gid)
            record["user_agent_backups"][label] = name
        daemon = paths.daemons_dir / f"{label}.plist"
        if label in daemon_labels and daemon.is_file():
            name = f"{label}.daemon.plist"
            shutil.copy2(daemon, backup_dir / name)
            _chown_if_root(backup_dir / name, paths.uid, paths.gid)
            record["daemon_backups"][label] = name
    for label, rendered in pf.rendered.items():
        record["installed_sha256"][label] = hashlib.sha256(rendered).hexdigest()

    def write_record():
        payload = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
        _write_owned(backup_dir / "backup.json", payload, paths)

    write_record()
    _write_owned(paths.state_dir / "LATEST", (stamp + "\n").encode("utf-8"), paths)

    errors = []
    retired = []
    retired_renames = {}
    for entry in manifest.get("retire_duplicates", []) or []:
        label = entry["label"]
        for domain in (f"gui/{paths.uid}", f"user/{paths.uid}"):
            runner.run([LAUNCHCTL, "bootout", f"{domain}/{label}"])
        agent = paths.agents_dir / f"{label}.plist"
        if agent.exists():
            dest = _retire_agent(agent, stamp)
            retired_renames[label] = str(dest)
            retired.append(label)

    for entry in manifest.get("retire_obsolete", []) or []:
        label = entry["label"]
        for domain in (f"gui/{paths.uid}", f"user/{paths.uid}"):
            runner.run([LAUNCHCTL, "bootout", f"{domain}/{label}"])
        agent = paths.agents_dir / f"{label}.plist"
        if agent.exists():
            dest = _retire_agent(agent, stamp)
            retired_renames[label] = str(dest)
            retired.append(label)

    installed = []
    retried = []          # launchd EIO(5) 重试后才成功的项（BTM 登记未收敛）
    killed_holders = {}
    for entry in manifest["daemons"]:
        label = entry["label"]
        dst = paths.daemons_dir / f"{label}.plist"
        for domain in (f"gui/{paths.uid}", f"user/{paths.uid}"):
            runner.run([LAUNCHCTL, "bootout", f"{domain}/{label}"])
        agent = paths.agents_dir / f"{label}.plist"
        if agent.exists():
            dest = _retire_agent(agent, stamp)
            retired_renames[label] = str(dest)
        bootout = runner.run([LAUNCHCTL, "bootout", f"system/{label}"])
        if bootout.returncode == 0:
            sleep(0.5)
        # 清单显式授权时，先清掉占着声明端口的孤儿进程，避免新 daemon 绑不上端口。
        killed = kill_port_holders(entry, paths, runner, sleep=sleep, kill=kill)
        if killed:
            killed_holders[label] = killed
        _atomic_write(dst, pf.rendered[label], uid=0, gid=0, mode=0o644)
        runner.run([LAUNCHCTL, "enable", f"system/{label}"])
        res, attempts = bootstrap_with_retry(runner, "system", dst, sleep=sleep)
        if res.returncode != 0:
            errors.append(
                f"bootstrap 失败 {label}: rc={res.returncode} {res.stderr.strip()[:200]}"
                f"（已尝试 {len(attempts)} 次）")
        else:
            installed.append(label)
            if len(attempts) > 1:
                retried.append({"label": label, "domain": "system", "attempts": attempts,
                                "note": "launchd EIO(5) 重试后成功（BTM 登记未收敛）"})

    record["retired_renames"] = retired_renames
    record["installed"] = installed
    record["killed_port_holders"] = killed_holders
    record["bootstrap_retried"] = retried
    write_record()

    deadline = time.monotonic() + max(0.0, verify_wait)
    while True:
        verify = [verify_entry(manifest, entry, paths, runner,
                               http_get=http_get, check_http=check_http)
                  for entry in manifest["daemons"]]
        if all(item["ok"] for item in verify) or time.monotonic() >= deadline:
            break
        sleep(min(1.0, max(0.1, deadline - time.monotonic())))
    ok = not errors and all(item["ok"] for item in verify)
    return {"ok": ok, "backup_dir": str(backup_dir), "installed": installed, "retired": retired,
            "errors": errors, "warnings": list(pf.warnings), "verify": verify,
            "killed_port_holders": killed_holders, "bootstrap_retried": retried}


def rollback(manifest, repo, paths, runner, *, backup_dir=None, sleep=time.sleep,
             allow_missing_gui_domain=False):
    if os.geteuid() != 0:
        raise PermissionError("--rollback 必须以 root 运行（mac-04 上用 sudo）")
    if backup_dir is None:
        latest = paths.state_dir / "LATEST"
        if not latest.is_file():
            raise FileNotFoundError(f"缺少 LATEST 指针: {latest}")
        backup_dir = paths.state_dir / latest.read_text(encoding="utf-8").strip()
    backup_dir = Path(backup_dir)
    record_path = backup_dir / "backup.json"
    if not record_path.is_file():
        raise FileNotFoundError(f"缺少备份清单: {record_path}")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if record.get("user") != manifest["user"]:
        raise ValueError(
            f"备份属于用户 {record.get('user')!r}，与清单用户 {manifest['user']!r} 不一致")

    # 硬前置：GUI 登录会话域。无会话 ⇒ 还原回用户域的作业拉不起来（125），
    # 而回滚已经把系统域服务卸了 ⇒ 中枢服务集体下线 ⇒ 默认拒绝执行。
    gui_domain_ok = gui_domain_available(runner, paths)
    if not gui_domain_ok and not allow_missing_gui_domain:
        raise ValueError(
            f"GUI 域 gui/{paths.uid} 不可达（无登录会话）⇒ 拒绝回滚："
            f"回滚会卸下 {len(record.get('daemons', []))} 个系统域服务，"
            f"而还原回用户域的作业在无会话时无法自举（launchctl bootstrap gui/… 报 125）"
            f"⇒ 服务会集体下线且拉不起来。先在该机完成一次 GUI 登录"
            f"（Screen Sharing / vnc://<ip> 亦可），或加 --allow-missing-gui-domain "
            f"强制执行（用户域作业将在下次 GUI 登录时自举）")

    errors = []
    restored_daemons = []
    removed_daemons = []
    restored_agents = []
    retried = []          # launchd EIO(5) 重试后才成功的项（BTM 登记未收敛）

    # expect_absent：别的轨已把该服务退役/迁走，回滚不得把它复活回用户域或系统域。
    absent_labels = {entry["label"] for entry in manifest.get("expect_absent", []) or []}
    skipped_decommissioned = []
    for key in ("daemons", "retired_duplicates", "retired_obsolete"):
        for label in record.get(key, []):
            if label in absent_labels and label not in skipped_decommissioned:
                skipped_decommissioned.append(label)

    def restore_agent(saved, label):
        data = saved.read_bytes()
        _atomic_write(paths.agents_dir / f"{label}.plist", data, uid=paths.uid, gid=paths.gid, mode=0o644)
        restored_agents.append(label)

    for label in record.get("daemons", []):
        if label in absent_labels:
            continue
        runner.run([LAUNCHCTL, "bootout", f"system/{label}"])
        dst = paths.daemons_dir / f"{label}.plist"
        saved_daemon = backup_dir / f"{label}.daemon.plist"
        if saved_daemon.is_file():
            _atomic_write(dst, saved_daemon.read_bytes(), uid=0, gid=0, mode=0o644)
            restored_daemons.append(label)
            res, attempts = bootstrap_with_retry(runner, "system", dst, sleep=sleep)
            if res.returncode != 0:
                errors.append(
                    f"恢复既有 daemon bootstrap 失败 {label}: "
                    f"rc={res.returncode} {res.stderr.strip()[:200]}"
                    f"（已尝试 {len(attempts)} 次）")
            elif len(attempts) > 1:
                retried.append({"label": label, "domain": "system", "attempts": attempts,
                                "note": "launchd EIO(5) 重试后成功（BTM 登记未收敛）"})
        elif dst.exists():
            dst.unlink()
            removed_daemons.append(label)
        saved_agent = backup_dir / f"{label}.agent.plist"
        if saved_agent.is_file():
            restore_agent(saved_agent, label)

    for label in record.get("retired_duplicates", []):
        if label in absent_labels:
            continue
        saved_agent = backup_dir / f"{label}.agent.plist"
        if saved_agent.is_file():
            restore_agent(saved_agent, label)

    for label in record.get("retired_obsolete", []):
        if label in absent_labels:
            continue
        saved_agent = backup_dir / f"{label}.agent.plist"
        if saved_agent.is_file():
            restore_agent(saved_agent, label)

    gui_reload = []
    gui_pending = []
    for label in restored_agents:
        agent = paths.agents_dir / f"{label}.plist"
        if not agent.exists():
            continue
        res, attempts = bootstrap_with_retry(runner, f"gui/{paths.uid}", agent, sleep=sleep)
        ok = res.returncode == 0
        gui_reload.append({"label": label, "ok": ok, "rc": res.returncode,
                           "attempts": attempts,
                           "error": res.stderr.strip()[:200]})
        if not ok:
            gui_pending.append(label)
        elif len(attempts) > 1:
            retried.append({"label": label, "domain": f"gui/{paths.uid}", "attempts": attempts,
                            "note": "launchd EIO(5) 重试后成功（BTM 登记未收敛）"})

    stamp = _stamp()
    rollback_record = {
        "schema": 1,
        "rolled_back_at": stamp,
        "backup_dir": str(backup_dir),
        "ok": not errors,
        "complete": not errors and not gui_pending,
        "errors": errors,
        "restored_daemons": restored_daemons,
        "removed_daemons": removed_daemons,
        "restored_agents": restored_agents,
        "skipped_decommissioned": sorted(skipped_decommissioned),
        "gui_domain_available": gui_domain_ok,
        "gui_pending": gui_pending,
        "bootstrap_retried": retried,
        "gui_reload": gui_reload,
    }
    _write_owned(backup_dir / f"rollback-{stamp}.json",
                 json.dumps(rollback_record, ensure_ascii=False, indent=2).encode("utf-8"), paths)
    return {"ok": not errors, "complete": not errors and not gui_pending,
            "backup_dir": str(backup_dir), "errors": errors,
            "restored_daemons": restored_daemons, "removed_daemons": removed_daemons,
            "restored_agents": restored_agents,
            "skipped_decommissioned": sorted(skipped_decommissioned),
            "gui_domain_available": gui_domain_ok,
            "gui_pending": gui_pending,
            "bootstrap_retried": retried,
            "gui_reload": gui_reload}


def preview_rollback(manifest, paths, backup_dir=None, runner=None):
    """回滚预演（**只读**）：算出回滚将会做什么，不写任何文件、不执行任何 launchctl。

    为什么需要它:
      · 回滚是**不可逆动作**（删系统域 plist、还原用户域 plist、bootout 系统域服务）;
      · 而回滚路径在本仓**零测试覆盖**，且**至今没在任何真机上真实跑过**;
      · ⇒ 必须能「先看到将要发生什么」再动手。
    ⚠ 本函数**不需要 root**（只读备份清单与当前文件系统状态）⇒ 远端可由 agent 直接跑，
      把确切计划交给用户，再由用户用 sudo 执行真正的回滚。
    """
    if backup_dir is None:
        latest = paths.state_dir / "LATEST"
        if not latest.is_file():
            raise FileNotFoundError(f"缺少 LATEST 指针: {latest}")
        backup_dir = paths.state_dir / latest.read_text(encoding="utf-8").strip()
    backup_dir = Path(backup_dir)
    record_path = backup_dir / "backup.json"
    if not record_path.is_file():
        raise FileNotFoundError(f"缺少备份清单: {record_path}")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if record.get("user") != manifest["user"]:
        raise ValueError(
            f"备份属于用户 {record.get('user')!r}，与清单用户 {manifest['user']!r} 不一致")

    absent_labels = {entry["label"] for entry in manifest.get("expect_absent", []) or []}
    daemons_removed = []    # 系统域 plist 会被删除（备份里没有同名 .daemon.plist）
    daemons_restored = []   # 系统域 plist 会被恢复并重新 bootstrap
    agents_restored = []    # 用户域 plist 会被还原（随后尝试 bootstrap gui/<uid>）
    skipped = []            # expect_absent：别的轨已退役，回滚不得复活

    for label in record.get("daemons", []):
        if label in absent_labels:
            skipped.append(label)
            continue
        if (backup_dir / f"{label}.daemon.plist").is_file():
            daemons_restored.append(label)
        else:
            daemons_removed.append(label)
        if (backup_dir / f"{label}.agent.plist").is_file():
            agents_restored.append(label)

    for key in ("retired_duplicates", "retired_obsolete"):
        for label in record.get(key, []):
            if label in absent_labels:
                skipped.append(label)
                continue
            if (backup_dir / f"{label}.agent.plist").is_file():
                agents_restored.append(label)

    # 当前文件系统实况（只读）：回滚真正会动到哪些真实文件
    record_daemons = set(record.get("daemons", []))
    system_plists_present = sorted(
        p.name for p in paths.daemons_dir.glob("*.plist") if p.stem in record_daemons)
    retired_agents_present = sorted(
        p.name for p in paths.agents_dir.glob("*.plist.retired-launchd-daemon-*"))

    # 回滚后的终态：清单里的迁移项会先被回滚拆掉，再由随后的 --apply 重装
    manifest_daemons = [entry["label"] for entry in manifest.get("daemons", [])]
    reinstall = sorted(set(manifest_daemons) & set(daemons_removed))
    fresh = sorted(set(manifest_daemons) - record_daemons)

    # GUI 会话域可达性（只读）：真实回滚会 bootstrap gui/<uid> ⇒ 这里先探一次，
    # 让操作者知道「这次回滚能不能一次把用户域作业拉起来」。
    gui_ok = gui_domain_available(runner, paths) if runner is not None else None

    return {
        "ok": True,
        "mode": "rollback-dry-run",
        "backup_dir": str(backup_dir),
        "daemons_removed": sorted(daemons_removed),
        "daemons_restored": sorted(daemons_restored),
        "agents_restored": sorted(agents_restored),
        "skipped_decommissioned": sorted(set(skipped)),
        "system_plists_present": system_plists_present,
        "retired_agents_present": retired_agents_present,
        "gui_bootstrap_targets": sorted(agents_restored),
        "gui_domain": f"gui/{paths.uid}",
        "gui_domain_available": gui_ok,
        "reinstall_on_next_apply": reinstall,
        "fresh_on_next_apply": fresh,
        "notes": [
            "本预演零写入：未创建/修改/删除任何文件，也未执行任何 launchctl 命令",
            "gui_bootstrap_targets 里的每一项在回滚后都要 bootstrap 进 gui/<uid>；该域可达与否取决于本机是否有 GUI 登录会话 ⇒ 本机实测见 gui_domain_available 字段（false ⇒ 真实回滚会被安装器拒绝：先在该机完成一次 GUI 登录，或显式加 --allow-missing-gui-domain，作业将在下次登录时自举）",
            "reinstall_on_next_apply = 回滚拆掉、随后的 --apply 会重新装成系统域 daemon 的项",
            "fresh_on_next_apply = 本清单新增、回滚动不到的项（--apply 直接新装）",
        ],
    }


def _print_rollback_hint(plan):
    """回滚预演后的可执行性提示（GUI 会话域决定「能不能一次拉起来」）。"""
    gui_ok = plan.get("gui_domain_available")
    targets = len(plan.get("gui_bootstrap_targets") or [])
    if gui_ok is False:
        print(f"[WARN] GUI 域 {plan.get('gui_domain')} 当前不可达（无登录会话）"
              f"⇒ 真实回滚会被安装器拒绝：{targets} 项用户域作业拉不起来，"
              f"而系统域服务已卸下 ⇒ 服务集体下线。先在该机完成一次 GUI 登录"
              f"（Screen Sharing 亦可），或显式加 --allow-missing-gui-domain"
              f"（作业将在下次 GUI 登录时自举）", file=sys.stderr)
    elif gui_ok is True:
        print(f"[OK] GUI 域 {plan.get('gui_domain')} 可达 ⇒ 真实回滚可把 "
              f"{targets} 项用户域作业一次自举")


def _print_rollback_result(result):
    """回滚终态打印：**不许把「只还原了文件、没拉起来」说成完成**。"""
    pending = result.get("gui_pending") or []
    errors = result.get("errors") or []
    if errors:
        print(f"RESULT: FAILED —— {len(errors)} 项硬错误，详见 errors", file=sys.stderr)
    elif pending:
        why = "GUI 域不可达" if not result.get("gui_domain_available") else "bootstrap 失败"
        print(f"RESULT: PARTIAL —— 系统域服务已回滚，"
              f"但 {len(pending)} 项用户域作业未能 bootstrap 进 gui/<uid>（{why}）"
              f"⇒ 需在该机完成一次 GUI 登录后自举", file=sys.stderr)
    else:
        print("RESULT: OK —— 回滚完整完成（用户域作业已自举）")


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true", help="执行迁移到系统域（需要 root）")
    group.add_argument("--rollback", nargs="?", const="LATEST", metavar="BACKUP_DIR",
                       help="回滚到最近一次备份或指定备份目录（需要 root；加 --dry-run 为只读预演）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只读预检（默认）；与 --rollback 同用时为**回滚预演**（不需要 root）")
    parser.add_argument("--manifest", default=None, help="迁移清单路径（必填）")
    parser.add_argument("--repo", default=str(REPO))
    parser.add_argument("--force", action="store_true", help="允许覆盖内容不同的既有系统域 plist")
    parser.add_argument("--verify-wait", type=float, default=20.0,
                        help="验收最长等待秒数（轮询，默认 20）")
    parser.add_argument("--skip-http", action="store_true", help="跳过 HTTP 健康检查")
    parser.add_argument("--allow-missing-gui-domain", action="store_true",
                        help="允许在 GUI 登录会话域不可达时仍然回滚"
                             "（用户域作业将在下次 GUI 登录时自举；默认拒绝）")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if not args.manifest:
            raise ValueError("必须用 --manifest 指定迁移清单（例如 config/unit-mac04-launchd-migration.json）")
        manifest = load_manifest(args.manifest)
        manifest["source"] = str(args.manifest)
        repo = Path(args.repo)
        paths = default_paths(manifest)
        runner = Runner()
        if args.apply:
            if args.dry_run:
                raise ValueError("--dry-run 与 --apply 不能同时使用（--apply 本身就是写操作）")
            result = apply(manifest, repo, paths, runner, force=args.force,
                           verify_wait=args.verify_wait, check_http=not args.skip_http)
        elif args.rollback is not None:
            backup_dir = None if args.rollback == "LATEST" else args.rollback
            if args.dry_run:
                # 回滚预演：只读，不需要 root，不写任何文件
                plan = preview_rollback(manifest, paths, backup_dir=backup_dir, runner=runner)
                print(json.dumps(plan, ensure_ascii=False, indent=2))
                _print_rollback_hint(plan)
                return 0
            result = rollback(manifest, repo, paths, runner, backup_dir=backup_dir,
                              allow_missing_gui_domain=args.allow_missing_gui_domain)
        else:
            pf = preflight(manifest, repo, paths, runner, force=args.force)
            for line in pf.errors:
                print(f"[ERROR] {line}")
            for line in pf.warnings:
                print(f"[WARN] {line}")
            for line in pf.actions:
                print(f"[PLAN] {line}")
            state = "OK" if not pf.errors else "FAILED"
            print(f"DRY-RUN {state}: 迁移 {len(manifest['daemons'])} / "
                  f"退役去重 {len(manifest.get('retire_duplicates', []))} / "
                  f"退役废弃 {len(manifest.get('retire_obsolete', []))} / "
                  f"跳过 disabled {len(manifest.get('skip_disabled', []))} / "
                  f"留用户域 {len(manifest.get('leave_user_domain', []))} / "
                  f"应缺席 {len(manifest.get('expect_absent', []))}；未写入任何文件")
            return 0 if not pf.errors else 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.rollback is not None:
            _print_rollback_result(result)
            return 0 if result.get("complete") else 1
        return 0 if result.get("ok") else 1
    except (PermissionError, FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
