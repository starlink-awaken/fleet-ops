#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""调度清单对账: config/schedule.toml(真源) vs 实机 launchd plist, 漂移即告警。

  schedule_check.py [--notify] [--json]     本机视角对账(每台机器只核对自己 host 的条目)
  schedule_check.py --remote <host>         经 ssh 核对远端机器的 plist

设计: 只读不改 —— 对账器绝不落 plist(生成/修复是 inventory_gen 域的事, 避免一个工具两张皮)。
挂进 cycle.sh 每小时分支, 与 drift_check/v6_exposure 同节拍。
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from xml.parsers.expat import ExpatError

sys.path.insert(0, str(Path(__file__).parent))
from fleetlib import REPO, load_toml, local_host_id  # noqa: E402

import notify  # noqa: E402

AGENT_DIR = Path.home() / "Library/LaunchAgents"
DAEMON_DIR = Path("/Library/LaunchDaemons")
RECOVERABLE_FILE_FINDINGS = ("schedule-missing", "schedule-unreadable")
# ⚠ 用户域里这几份脚本可以只靠 crontab 活着。别的任务（含 sqlite-backup）不走这条短路。
# ⚠ **真源 = config/hub-crontab.toml**(台账 §0.54)⇒ ⇒ 不再硬编码第二份名单。
#   ⇒ ⇒ 两份名单必然分叉(改了脚本名, 硬编码那份就悄悄失效 ⇒ ⇒ 条目被删时不报)。
#   ⇒ ⇒ 现在只有一份: 清单里每条 command 指向的脚本 = 「靠 cron 活着」的脚本。
# ⚠ station-gateway-observer.sh 是第三层 24h 判据窗口的**唯一数据源**(台账 §0.52)
#   ⇒ ⇒ 它必须在短名单里 ⇒ ⇒ 这样 crontab 条目被删时, 本对账器会报 schedule-missing
#   ⇒ ⇒ 而不是「没产出 ⇒ ⇒ 不产生告警 ⇒ ⇒ 盲区自己不会喊」(§0.37 同族)。
CRON_BACKED_MANIFEST = REPO / "config" / "hub-crontab.toml"

try:
    from hub_crontab import script_names as _script_names
except ImportError as _exc:  # ⚠ fail-closed: 抽不出脚本名 ⇒ ⇒ 名单为空且带错误
    _script_names = None
    _SCRIPT_NAMES_IMPORT_ERROR = str(_exc)
else:
    _SCRIPT_NAMES_IMPORT_ERROR = None


def cron_backed_scripts(manifest: Path = CRON_BACKED_MANIFEST) -> tuple[tuple[str, ...], str | None]:
    """从声明清单派生「靠 cron 活着」的脚本名单。返回 (名单, 错误描述)。

    ⚠ 清单读不到 ⇒ ⇒ 名单为空 **且** 带错误描述 ⇒ ⇒ 调用方必须据此改口径:
      报「不可判定」(schedule-unreadable)而不是「缺失」(schedule-missing)
      ⇒ ⇒ 读不到 ≠ 没有(§0.31 口径)。
    """
    if _script_names is None:
        return (), f"hub_crontab 模块导入失败: {_SCRIPT_NAMES_IMPORT_ERROR}"
    try:
        raw = load_toml(manifest)
    except (OSError, ValueError) as exc:
        return (), f"{exc.__class__.__name__}: {exc}"
    names: set[str] = set()
    for entry in raw.get("entry") or []:
        command = entry.get("command")
        if not isinstance(command, str):
            continue
        names.update(_script_names(command))
    if not names:
        return (), "清单里解不出任何脚本名"
    return tuple(sorted(names)), None


def parse_kind(kind: str) -> dict:
    """interval:300 / daily:8:00 / minutes:0,30(每小时这些分钟) → plist 期望字段。"""
    typ, _, val = kind.partition(":")
    if typ == "interval":
        return {"StartInterval": int(val)}
    if typ == "minutes":
        return {"StartCalendarInterval": [{"Minute": int(m)} for m in val.split(",")]}
    h, _, m = val.partition(":")
    return {"StartCalendarInterval": {"Hour": int(h), "Minute": int(m)}}


def expected_label(name: str) -> str:
    return f"com.fleetops.{name}"


def _finding(kind: str, name: str, message: str) -> dict:
    return {"kind": kind, "key": name, "severity": "warn", "msg": message}


def read_user_crontab() -> str:
    """用户 crontab 原文。没有 crontab 时 crontab -l 退出 1，按空串处理。"""
    try:
        result = subprocess.run(
            ["/usr/bin/crontab", "-l"],
            capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout or ""


def crontab_covers(command: str, crontab_text: str, backed: tuple[str, ...]) -> bool:
    """这条作业是不是「已经由本机 crontab 在跑」。

    ⚠ backed 来自 config/hub-crontab.toml(§0.54)⇒ ⇒ 只认清单里声明过的脚本。
    """
    script = next((name for name in backed if name in command), None)
    if script is None:
        return False
    for line in crontab_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if script in stripped:
            return True
    return False


def load_plist(path: Path) -> dict | None:
    try:
        value = plistlib.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise plistlib.InvalidFileException
    return value


def system_job_finding(label: str, expected_path: Path, *, runner=None) -> tuple[dict | None, bool]:
    """返回注册/运行发现和明确成功退出证据，二者各自用于告警恢复。"""
    name = label.removeprefix("com.fleetops.")
    target = f"system/{label}"
    unreadable = _finding("schedule-unreadable", name, f"无法读取 {target} 的运行状态")
    runner = runner or subprocess.run
    try:
        result = runner(["/bin/launchctl", "print", target], capture_output=True, text=True,
                        timeout=3, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return unreadable, False

    if result.returncode:
        missing = f'Could not find service "{label}" in domain for system'
        if missing in result.stderr.splitlines():
            return _finding("schedule-unregistered", name, f"{target} 未注册"), False
        return unreadable, False
    if not result.stdout.startswith(f"{target} = {{\n"):
        return unreadable, False

    # launchctl print 的子段会重复 state/path 等字段。只接受顶层服务字段。
    fields = dict(re.findall(r"^\t([^\s][^=\n]*?) = ([^\n]+)$", result.stdout, re.MULTILINE))
    reported_path = fields.get("path")
    if reported_path is None:
        return unreadable, False
    if Path(reported_path) != expected_path:
        return _finding("schedule-drift", name, f"{target} 注册的 plist 路径与声明不一致"), False

    exit_code = re.fullmatch(r"(-?\d+)(?:[: ].*)?", fields.get("last exit code", ""))
    if exit_code is not None:
        code = int(exit_code.group(1))
        if code != 0:
            return _finding("schedule-exit", name, f"{target} 上次退出码为 {code}"), False
        return None, True
    if fields.get("state") == "running" or fields.get("runs") == "0":
        return None, False
    return unreadable, False


def _script_index(tokens: list[str]) -> int | None:
    return next((i for i, token in enumerate(tokens)
                 if not token.startswith("-") and Path(token).suffix in {".py", ".sh"}), None)


def tool_matches(command: str, plist: dict, *, system: bool) -> bool:
    tokens = shlex.split(command)
    args = plist.get("ProgramArguments", [])
    if not tokens or not isinstance(args, list) or not all(isinstance(token, str) for token in args):
        return False
    declared = _script_index(tokens)
    if not system:
        # sqlite-backup 的旧用户任务声明只写了参数标记。
        tool = Path(tokens[declared if declared is not None else -1]).name
        return any(isinstance(token, str) and Path(token).name == tool
                   for token in [plist.get("Program"), *args])

    actual = _script_index(args)
    if declared is None or actual is None:
        return False
    declared_parts = Path(tokens[declared]).parts
    actual_parts = Path(args[actual]).parts
    return (actual_parts[-len(declared_parts):] == declared_parts
            and args[actual + 1:] == tokens[declared + 1:])


def evaluate_host(jobs: list[dict], host_id: str, agent_dir: Path = AGENT_DIR, plist_loader=None,
                  *, daemon_dir: Path = DAEMON_DIR, runtime_checker=None,
                  crontab_reader=None, cron_backed=None,
                  cron_backed_error=None) -> tuple[list[dict], dict[str, tuple[str, bool]]]:
    """返回调度发现和已实际核验的本机任务，供告警精准恢复。"""
    findings = []
    healthy = {}
    plist_loader = plist_loader or load_plist
    runtime_checker = runtime_checker or system_job_finding
    crontab_reader = crontab_reader or read_user_crontab
    if cron_backed is None:
        cron_backed, cron_backed_error = cron_backed_scripts()
    crontab_text: str | None = None

    def user_crontab() -> str:
        nonlocal crontab_text
        if crontab_text is None:
            crontab_text = crontab_reader() or ""
        return crontab_text

    for job in jobs:
        if job["host"] != host_id:
            continue
        name = job["name"]
        domain = job.get("domain", "user")
        if domain not in ("system", "user"):
            findings.append(_finding("schedule-unreadable", name, f"{name} 的 launchd 域声明无效"))
            continue
        # 用户域：crontab 已经在跑这两份脚本时，Disabled 或缺 plist 都算健康。
        # 短路放在读 plist 之前，避免把「cron 在跑、agent 故意停着」报成缺失。
        if domain == "user":
            if cron_backed_error:
                # ⚠ 声明清单读不到 ⇒ ⇒ 判不了「它是不是由 cron 兜着」⇒ ⇒
                #   报「不可判定」, **不报「缺失」**(读不到 ≠ 没有, §0.31 口径)。
                findings.append(_finding(
                    "schedule-unreadable", name,
                    f"{name} 是用户域作业, 但中枢 crontab 声明清单读不到 ⇒ ⇒ "
                    f"判不了它是不是由 cron 兜着 ⇒ ⇒ 不能报缺失: {cron_backed_error}"))
                continue
            if crontab_covers(job["cmd"], user_crontab(), cron_backed):
                healthy[name] = (domain, False)
                continue
        label = expected_label(name)
        directory = daemon_dir if domain == "system" else agent_dir
        path = directory / f"{label}.plist"
        try:
            plist = plist_loader(path)
        except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
            findings.append(_finding("schedule-unreadable", name, f"无法读取 {path}"))
            continue
        if plist is None:
            # sqlite-backup 是可选的 release 沙盒 runner，只在装有 plist 时核对。
            if name != "sqlite-backup":
                findings.append(_finding("schedule-missing", name, f"{name} 已声明但 {path} 不存在"))
            continue
        if domain == "user" and plist.get("Disabled") is True:
            findings.append(_finding(
                "schedule-disabled", name,
                f"{name} 的用户 LaunchAgent 已 Disabled，且 crontab 没有对应脚本",
            ))
            continue

        expected = parse_kind(job["kind"])
        same_schedule = all(plist.get(key) == value for key, value in expected.items())
        default_label = label if domain == "user" else None
        same_tool = tool_matches(job["cmd"], plist, system=domain == "system")
        if plist.get("Label", default_label) != label or not same_schedule or not same_tool:
            findings.append(_finding("schedule-drift", name, f"{path} 的标签、调度或命令与 schedule.toml 不一致"))
            continue
        successful_exit = False
        if domain == "system":
            finding, successful_exit = runtime_checker(label, path)
            if finding is not None:
                findings.append(finding)
                continue
        healthy[name] = (domain, successful_exit)
    for finding in findings:
        healthy.pop(finding["key"], None)
    return findings, healthy


def check_host(jobs: list[dict], host_id: str, agent_dir: Path = AGENT_DIR, plist_loader=None,
               *, daemon_dir: Path = DAEMON_DIR, runtime_checker=None,
               crontab_reader=None, cron_backed=None,
               cron_backed_error=None) -> list[dict]:
    """保留只读对账接口，测试可注入 plist、launchctl 和 crontab 读法。"""
    findings, _ = evaluate_host(jobs, host_id, agent_dir, plist_loader,
                                daemon_dir=daemon_dir, runtime_checker=runtime_checker,
                                crontab_reader=crontab_reader, cron_backed=cron_backed,
                                cron_backed_error=cron_backed_error)
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--remote", metavar="SSH_ALIAS")
    a = ap.parse_args()

    jobs = load_toml(REPO / "config" / "schedule.toml").get("job", [])
    if a.remote:
        print(f"远端核对 {a.remote} 未实装(本版只对账本机), 用 ssh 手查", file=sys.stderr)
        return 2
    host_id = local_host_id()
    if host_id is None:
        print("本机身份未知(FLEET_OPS_HOST / ~/.config/fleet-ops/host)", file=sys.stderr)
        return 2
    findings, healthy = evaluate_host(jobs, host_id)
    out = {"ts": time.time(), "host": host_id, "findings": findings}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            print(f"{'⚠️ ' if f['severity'] == 'warn' else 'ℹ️ '} {f['msg']}")
        if not findings:
            print(f"✅ {host_id} 调度与 schedule.toml 一致 ({len(jobs)} 条声明)")
    if a.notify:
        for f in findings:
            notify.send("fleet", f"schedule-{f['kind']}-{f['key']}", f["severity"], f["msg"])
        for name, (domain, successful_exit) in healthy.items():
            kinds = RECOVERABLE_FILE_FINDINGS
            if domain == "user":
                kinds += ("schedule-disabled",)
            if domain == "system":
                kinds += ("schedule-unregistered",)
            if successful_exit:
                kinds += ("schedule-exit",)
            for kind in kinds:
                notify.resolve("fleet", f"schedule-{kind}-{name}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
