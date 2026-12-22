#!/usr/bin/env python3
"""macOS 迁移后系统域 LaunchDaemon 监控器（只读，清单驱动，--manifest 必填）。

检查迁移清单声明的系统域服务：
  - launchctl print system/<label> 已注册、plist 路径一致；keepalive 正在运行且有 pid；
  - 声明端口由该 pid 监听（lsof）；声明 HTTP 健康端点返回接受的状态码；
  - scheduled 类已注册且上次退出码非失败；
  - 用户域残留 ~/Library/LaunchAgents/<label>.plist（会导致登录后双跑）；
  - 退役重复项已清理，且替代系统服务仍在运行 / 占住端口（清单 allow_idle_replacement 允许 scheduled/空闲态）；
  - 退役废弃项用户域 plist 已清理且未在用户域加载；
  - expect_absent 项（已被别的轨退役/迁走）确认不在线：未注册、无系统域 plist、
    无用户域 plist、端口无监听。

只读：不修改任何 launchd 状态或文件。
退出码：0 全部健康；1 有失败；2 用法/清单错误。

  /usr/bin/python3 tools/unit_mac04_daemon_monitor.py
  /usr/bin/python3 tools/unit_mac04_daemon_monitor.py --json
  /usr/bin/python3 tools/unit_mac04_daemon_monitor.py --no-http
  /usr/bin/python3 tools/unit_mac04_daemon_monitor.py --notify   # 可选：经 tools/notify.py 告警/恢复
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_DAEMONS_DIR = Path("/Library/LaunchDaemons")
CHECK_NAME = "launchd-daemons"
LAUNCHCTL = "/bin/launchctl"
LSOF_CANDIDATES = ("/usr/sbin/lsof", "/usr/bin/lsof")
PYTHON_CANDIDATES = ("/opt/homebrew/bin/python3", "/Users/xiamingxing/.local/bin/python3.13")


class Runner:
    """命令执行器（契约测试可注入 FakeRunner）。"""

    def run(self, argv, timeout=20):
        cmd = [str(a) for a in argv]
        try:
            return subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(cmd, 127, "", f"{type(exc).__name__}: {exc}")


def resolve_manifest(explicit=None):
    if explicit is None:
        raise FileNotFoundError("必须用 --manifest 指定迁移清单")
    path = Path(explicit)
    if not path.is_file():
        raise FileNotFoundError(f"清单不存在: {path}")
    return path


def load_manifest(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError(f"清单 schema 必须为 1: {path}")
    if not isinstance(data.get("daemons"), list) or not data["daemons"]:
        raise ValueError("清单 daemons 不能为空")
    for key in ("host", "user", "home"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise ValueError(f"清单缺少有效字段 {key}: {path}")
    for entry in data.get("retire_duplicates", []) or []:
        if not isinstance(entry, dict) or not entry.get("label") or not entry.get("conflicts_with"):
            raise ValueError(f"retire_duplicates 条目必须含 label 与 conflicts_with: {path}")
    for entry in data.get("retire_obsolete", []) or []:
        if not isinstance(entry, dict) or not entry.get("label"):
            raise ValueError(f"retire_obsolete 条目必须含 label: {path}")
    for entry in data.get("expect_absent", []) or []:
        if not isinstance(entry, dict) or not entry.get("label") or not entry.get("reason"):
            raise ValueError(f"expect_absent 条目必须含 label 与 reason: {path}")
    for entry in data.get("leave_user_domain", []) or []:
        if not isinstance(entry, dict) or not entry.get("label") or not entry.get("reason"):
            raise ValueError(f"leave_user_domain 条目必须含 label 与 reason: {path}")
    known = ([entry["label"] for entry in data["daemons"]]
             + [entry["label"] for entry in data.get("retire_duplicates", []) or []]
             + [entry["label"] for entry in data.get("retire_obsolete", []) or []]
             + [entry["label"] for entry in data.get("skip_disabled", []) or []]
             + [entry["label"] for entry in data.get("leave_user_domain", []) or []]
             + [entry["label"] for entry in data.get("expect_absent", []) or []])
    if len(set(known)) != len(known):
        raise ValueError(f"清单各节之间存在重复 label: {path}")
    return data


def _finding(code, message):
    return {"code": code, "message": message}


def _parse_launchctl_fields(stdout):
    return dict(re.findall(r"^\t([^\s][^=\n]*?) = ([^\n]+)$", stdout or "", re.MULTILINE))


def _print_system_service(runner, label):
    res = runner.run([LAUNCHCTL, "print", f"system/{label}"])
    if res.returncode != 0:
        return None, res
    return _parse_launchctl_fields(res.stdout) or None, res


def _lsof_path():
    for candidate in LSOF_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return shutil.which("lsof") or "/usr/sbin/lsof"


def listener_pids(runner, port):
    res = runner.run([_lsof_path(), "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"])
    if res.returncode not in (0, 1):
        return None
    return sorted({int(token) for token in res.stdout.split() if token.strip().isdigit()})


def fetch_status(url, accept=(200,), timeout=8.0):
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


def check_daemon(manifest, entry, runner, *, agents_dir, daemons_dir, http_get, check_http):
    label = entry["label"]
    lifecycle = entry.get("lifecycle", "keepalive")
    findings = []
    state = None
    pid = None
    http_code = None
    fields, res = _print_system_service(runner, label)
    if fields is None:
        lines = (res.stderr or res.stdout or "").strip().splitlines()
        detail = lines[0] if lines else f"rc={res.returncode}"
        findings.append(_finding("not-registered", f"system/{label} 未注册或无法读取: {detail}"))
    else:
        state = fields.get("state")
        raw_pid = fields.get("pid")
        if raw_pid and raw_pid.isdigit():
            pid = int(raw_pid)
        expected_path = str(daemons_dir / f"{label}.plist")
        if fields.get("path") != expected_path:
            findings.append(_finding(
                "path-drift",
                f"注册 plist 路径 {fields.get('path')!r} 与期望 {expected_path!r} 不一致"))
        state = fields.get("state")
        running = state == "running"
        exit_match = re.fullmatch(r"(-?\d+)(?:[: ].*)?", fields.get("last exit code", ""))
        exit_code = int(exit_match.group(1)) if exit_match else None
        if lifecycle == "keepalive":
            if running:
                if pid is None:
                    findings.append(_finding("pid-missing", "state=running 但缺少 pid"))
            elif state == "spawn scheduled" and exit_code in (None, 0):
                if fields.get("runs") == "0":
                    findings.append(_finding(
                        "not-running", "state='spawn scheduled' 且尚未运行（runs=0）"))
            elif entry.get("clean_exit_ok") and state == "not running" and exit_code == 0:
                pass
            else:
                findings.append(_finding(
                    "not-running",
                    f"state={state!r}（last_exit={exit_code!r}），期望 running"))
        elif exit_code not in (None, 0) and not running:
            findings.append(_finding(
                "scheduled-failed", f"上次退出码 {exit_code}（state={state!r}）"))
        port = entry.get("port")
        if port is not None and lifecycle == "keepalive" and running:
            pids = listener_pids(runner, port)
            if pids is None:
                findings.append(_finding("port-unknown", f"无法查询端口 {port} 监听者"))
            elif not pids:
                findings.append(_finding("port-not-listening", f"端口 {port} 无监听进程"))
            elif pid is None or pid not in pids:
                findings.append(_finding(
                    "port-pid-mismatch", f"端口 {port} 监听 pid={pids}，launchd pid={pid}"))
        http_meta = entry.get("http")
        if http_meta and check_http and running:
            accept = tuple(http_meta.get("accept", [200]))
            code, err = http_get(http_meta["url"], accept)
            http_code = code
            if err:
                findings.append(_finding("http-failed", f"{http_meta['url']}: {err}"))
            elif code not in accept:
                findings.append(_finding("http-status", f"{http_meta['url']}: HTTP {code}"))
    agent = agents_dir / f"{label}.plist"
    if agent.exists():
        findings.append(_finding("leftover-agent", f"用户域残留 plist 仍在: {agent}"))
    return {"label": label, "lifecycle": lifecycle, "ok": not findings, "state": state,
            "pid": pid, "port": entry.get("port"), "http": http_code, "findings": findings}


def replacement_idle_ok(fields):
    """替代系统服务处于 scheduled/空闲态是否可接受（注册过、跑过、上次退出干净）。"""
    if fields.get("state") not in ("not running", "exited", "spawn scheduled"):
        return False
    exit_match = re.fullmatch(r"(-?\d+)(?:[: ].*)?", fields.get("last exit code", ""))
    exit_code = int(exit_match.group(1)) if exit_match else None
    if exit_code not in (None, 0):
        return False
    return fields.get("runs") not in (None, "0")


def _uid_for(manifest):
    try:
        return pwd.getpwnam(manifest["user"]).pw_uid
    except KeyError:
        return None


def check_retired(manifest, entry, runner, *, agents_dir):
    label = entry["label"]
    conflicts = entry["conflicts_with"]
    findings = []
    conflict_state = None
    conflict_pid = None
    fields, _res = _print_system_service(runner, conflicts)
    if fields is None:
        findings.append(_finding(
            "duplicate-conflict-missing", f"替代系统服务 system/{conflicts} 未注册"))
    else:
        conflict_state = fields.get("state")
        raw_pid = fields.get("pid")
        if raw_pid and raw_pid.isdigit():
            conflict_pid = int(raw_pid)
        running = conflict_state == "running" and conflict_pid is not None
        if not running:
            if entry.get("allow_idle_replacement") and replacement_idle_ok(fields):
                pass
            else:
                findings.append(_finding(
                    "duplicate-conflict-not-running",
                    f"替代系统服务 system/{conflicts} 未在运行"
                    f"（state={conflict_state!r} pid={raw_pid!r}）"))
        port = entry.get("port")
        if port is not None:
            pids = listener_pids(runner, port)
            if pids is None:
                findings.append(_finding("duplicate-port-unknown", f"无法查询端口 {port}"))
            elif conflict_pid is None or conflict_pid not in pids:
                findings.append(_finding(
                    "duplicate-port-mismatch",
                    f"端口 {port} 监听 pid={pids} 未由 system/{conflicts}（pid={conflict_pid}）占用"))
    agent = agents_dir / f"{label}.plist"
    if agent.exists():
        findings.append(_finding("leftover-agent", f"退役项用户域 plist 仍在: {agent}"))
    return {"label": label, "kind": "duplicate", "conflicts_with": conflicts, "ok": not findings,
            "state": conflict_state, "pid": conflict_pid, "findings": findings}


def check_obsolete(manifest, entry, runner, *, agents_dir, uid=None):
    label = entry["label"]
    findings = []
    agent = agents_dir / f"{label}.plist"
    if agent.exists():
        findings.append(_finding("leftover-agent", f"退役废弃项用户域 plist 仍在: {agent}"))
    if uid is not None:
        res = runner.run([LAUNCHCTL, "print", f"gui/{uid}/{label}"])
        if res.returncode == 0:
            findings.append(_finding("still-loaded", f"用户域仍加载: gui/{uid}/{label}"))
    return {"label": label, "kind": "obsolete", "conflicts_with": None, "ok": not findings,
            "state": None, "pid": None, "findings": findings}


def check_absent(manifest, entry, runner, *, agents_dir, daemons_dir, uid=None):
    """expect_absent 项：确认该服务确实不在本机（已被别的轨退役/迁走）。

    正常态 = 未注册、无系统域 plist、无用户域 plist、端口无监听。
    任何一项命中即视为失败（服务被意外复活）。
    """
    label = entry["label"]
    findings = []
    fields, _res = _print_system_service(runner, label)
    if fields is not None:
        findings.append(_finding(
            "unexpected-system-service",
            f"system/{label} 仍已注册（state={fields.get('state')!r} pid={fields.get('pid')!r}）"))
    daemon_plist = daemons_dir / f"{label}.plist"
    if daemon_plist.exists():
        findings.append(_finding("unexpected-system-plist", f"系统域 plist 仍在: {daemon_plist}"))
    agent = agents_dir / f"{label}.plist"
    if agent.exists():
        findings.append(_finding(
            "unexpected-agent-plist", f"用户域 plist 仍在: {agent}（登录后会被重新拉起）"))
    if uid is not None:
        for domain in (f"gui/{uid}", f"user/{uid}"):
            res = runner.run([LAUNCHCTL, "print", f"{domain}/{label}"])
            if res.returncode == 0:
                findings.append(_finding("unexpected-user-loaded", f"用户域仍加载: {domain}/{label}"))
    port = entry.get("port")
    if port is not None:
        pids = listener_pids(runner, port)
        if pids is None:
            findings.append(_finding("port-unknown", f"无法查询端口 {port} 监听者"))
        elif pids:
            findings.append(_finding("port-still-listening", f"端口 {port} 仍有监听 pid={pids}"))
    return {"label": label, "kind": "expect_absent", "ok": not findings, "state": None,
            "pid": None, "port": port, "findings": findings}


def check_leave(manifest, entry, runner, *, agents_dir, daemons_dir):
    """leave_user_domain 条目：确认它真的"只在用户域"。

    三项检查（都不依赖登录会话）：
      - 系统域不得有同名服务/plist（声明留用户域却仍装着系统域 daemon = 迁移没退干净）；
      - 清单显式声明 require_user_agent 时，用户域 plist 必须在（该服务必须回到用户域）。
    """
    label = entry["label"]
    findings = []
    fields, _res = _print_system_service(runner, label)
    if fields is not None:
        findings.append(_finding(
            "unexpected-system-service",
            f"system/{label} 仍已注册（本清单声明它留在用户域）"))
    daemon_plist = daemons_dir / f"{label}.plist"
    if daemon_plist.exists():
        findings.append(_finding("unexpected-system-plist", f"系统域 plist 仍在: {daemon_plist}"))
    agent = agents_dir / f"{label}.plist"
    if entry.get("require_user_agent") and not agent.exists():
        findings.append(_finding("missing-user-agent", f"用户域 plist 不在: {agent}"))
    return {"label": label, "kind": "leave_user_domain", "ok": not findings, "state": None,
            "pid": None, "findings": findings}


def collect(manifest, *, runner=None, http_get=None, home=None, agents_dir=None,
            daemons_dir=None, check_http=True):
    runner = runner or Runner()
    http_get = http_get or fetch_status
    home = Path(home or manifest["home"])
    agents_dir = Path(agents_dir) if agents_dir is not None else home / "Library" / "LaunchAgents"
    daemons_dir = Path(daemons_dir) if daemons_dir is not None else DEFAULT_DAEMONS_DIR

    daemons = [
        check_daemon(manifest, entry, runner, agents_dir=agents_dir, daemons_dir=daemons_dir,
                     http_get=http_get, check_http=check_http)
        for entry in manifest["daemons"]
    ]
    retired_entries = manifest.get("retire_duplicates", []) or []
    obsolete_entries = manifest.get("retire_obsolete", []) or []
    retired = [
        check_retired(manifest, entry, runner, agents_dir=agents_dir)
        for entry in retired_entries
    ]
    uid = _uid_for(manifest)
    retired += [
        check_obsolete(manifest, entry, runner, agents_dir=agents_dir, uid=uid)
        for entry in obsolete_entries
    ]
    absent_entries = manifest.get("expect_absent", []) or []
    absent = [
        check_absent(manifest, entry, runner, agents_dir=agents_dir,
                     daemons_dir=daemons_dir, uid=uid)
        for entry in absent_entries
    ]
    leave_entries = manifest.get("leave_user_domain", []) or []
    left = [
        check_leave(manifest, entry, runner, agents_dir=agents_dir, daemons_dir=daemons_dir)
        for entry in leave_entries
    ]
    leftover = []
    labels = ([entry["label"] for entry in manifest["daemons"]]
              + [entry["label"] for entry in retired_entries]
              + [entry["label"] for entry in obsolete_entries]
              + [entry["label"] for entry in absent_entries])
    for label in labels:
        agent = agents_dir / f"{label}.plist"
        if agent.exists():
            leftover.append(str(agent))

    failed = sum(1 for item in daemons if not item["ok"])
    retired_failed = sum(1 for item in retired if not item["ok"])
    absent_failed = sum(1 for item in absent if not item["ok"])
    leave_failed = sum(1 for item in left if not item["ok"])
    ok = (failed == 0 and retired_failed == 0 and absent_failed == 0
          and leave_failed == 0 and not leftover)
    return {
        "host": manifest["host"],
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ok": ok,
        "summary": {
            "total": len(daemons),
            "healthy": len(daemons) - failed,
            "failed": failed,
            "retired_total": len(retired),
            "retired_failed": retired_failed,
            "expect_absent_total": len(absent),
            "expect_absent_failed": absent_failed,
            "leave_total": len(left),
            "leave_failed": leave_failed,
            "leftover_agents": len(leftover),
        },
        "daemons": daemons,
        "retired": retired,
        "expect_absent": absent,
        "leave_user_domain": left,
        "leftover_agents": leftover,
        "skip_disabled": [entry["label"] for entry in manifest.get("skip_disabled", []) or []],
    }


def render_text(report):
    summary = report["summary"]
    retired_ok = summary["retired_total"] - summary["retired_failed"]
    absent_total = summary.get("expect_absent_total", 0)
    absent_failed = summary.get("expect_absent_failed", 0)
    leave_total = summary.get("leave_total", 0)
    leave_failed = summary.get("leave_failed", 0)
    lines = [
        (f"== {report['host']} 系统域 LaunchDaemon 监控 @ {report['checked_at']} "
         f"({summary['healthy']}/{summary['total']} healthy, "
         f"retired {retired_ok}/{summary['retired_total']}, "
         f"absent {absent_total - absent_failed}/{absent_total}, "
         f"leave {leave_total - leave_failed}/{leave_total})")
    ]
    for item in report["daemons"]:
        mark = "OK  " if item["ok"] else "FAIL"
        parts = [f"state={item['state']}", f"pid={item['pid']}"]
        if item["port"] is not None:
            parts.append(f"port={item['port']}")
        if item.get("http") is not None:
            parts.append(f"http={item['http']}")
        detail = ""
        if item["findings"]:
            detail = " | " + "; ".join(
                f"{f['code']}: {f['message']}" for f in item["findings"])
        lines.append(f"[{mark}] {item['label']}  {' '.join(parts)}{detail}")
    for item in report["retired"]:
        mark = "OK  " if item["ok"] else "FAIL"
        detail = ""
        if item["findings"]:
            detail = " | " + "; ".join(
                f"{f['code']}: {f['message']}" for f in item["findings"])
        if item.get("conflicts_with"):
            target = f" -> {item['conflicts_with']}"
        else:
            target = " (obsolete)"
        lines.append(f"[{mark}] retire {item['label']}{target}{detail}")
    for item in report.get("expect_absent", []):
        mark = "OK  " if item["ok"] else "FAIL"
        detail = ""
        if item["findings"]:
            detail = " | " + "; ".join(
                f"{f['code']}: {f['message']}" for f in item["findings"])
        lines.append(f"[{mark}] absent {item['label']}{detail}")
    for item in report.get("leave_user_domain", []):
        mark = "OK  " if item["ok"] else "FAIL"
        detail = ""
        if item["findings"]:
            detail = " | " + "; ".join(
                f"{f['code']}: {f['message']}" for f in item["findings"])
        lines.append(f"[{mark}] leave {item['label']}{detail}")
    if report["leftover_agents"]:
        lines.append("leftover user agents: " + ", ".join(report["leftover_agents"]))
    lines.append("RESULT: " + ("OK" if report["ok"] else "FAILED"))
    return "\n".join(lines)


def _notify_python(manifest):
    env = os.environ.get("FLEETOPS_NOTIFY_PYTHON")
    if env:
        return env
    candidates = [str(Path(manifest["home"]) / ".local/bin/python3.13"), *PYTHON_CANDIDATES]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return sys.executable


def notify(report, manifest, *, repo=None, runner=None, python_exe=None):
    repo = Path(repo) if repo is not None else REPO
    script = repo / "tools" / "notify.py"
    if not script.is_file():
        return False, f"notify.py 不存在: {script}"
    runner = runner or Runner()
    python = python_exe or _notify_python(manifest)
    host = manifest["host"]
    if report["ok"]:
        argv = [python, str(script), "resolve", "--host", host, "--check", CHECK_NAME]
    else:
        failures = []
        for item in report["daemons"]:
            if not item["ok"]:
                codes = ",".join(sorted({f["code"] for f in item["findings"]}))
                failures.append(f"{item['label']}[{codes}]")
        for item in report["retired"]:
            if not item["ok"]:
                codes = ",".join(sorted({f["code"] for f in item["findings"]}))
                failures.append(f"retired:{item['label']}[{codes}]")
        for item in report.get("expect_absent", []):
            if not item["ok"]:
                codes = ",".join(sorted({f["code"] for f in item["findings"]}))
                failures.append(f"absent:{item['label']}[{codes}]")
        for item in report.get("leave_user_domain", []):
            if not item["ok"]:
                codes = ",".join(sorted({f["code"] for f in item["findings"]}))
                failures.append(f"leave:{item['label']}[{codes}]")
        if not failures and report["leftover_agents"]:
            failures.append(f"leftover-agents[{len(report['leftover_agents'])}]")
        severity = "crit" if (any(not item["ok"] for item in report["daemons"])
                              or any(not item["ok"] for item in report.get("expect_absent", []))) else "warn"
        msg = f"{host} 系统域 LaunchDaemon 异常: " + "; ".join(failures)
        argv = [python, str(script), "send", "--host", host, "--check", CHECK_NAME,
                "--severity", severity, "--msg", msg[:900]]
    res = runner.run(argv, timeout=30)
    return res.returncode == 0, (res.stdout or res.stderr or "").strip()


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", default=None, help="迁移清单路径（必填）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--no-http", action="store_true", help="跳过 HTTP 健康检查")
    parser.add_argument("--notify", action="store_true", help="经 tools/notify.py 发送/恢复告警")
    parser.add_argument("--notify-repo", default=None, help="notify.py 所在仓库根（默认本脚本仓库）")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        manifest_path = resolve_manifest(args.manifest)
        manifest = load_manifest(manifest_path)
        report = collect(manifest, check_http=not args.no_http)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(render_text(report))
        if args.notify:
            repo = Path(args.notify_repo) if args.notify_repo else None
            ok, detail = notify(report, manifest, repo=repo)
            if not ok:
                print(f"[WARN] notify 失败: {detail}", file=sys.stderr)
        return 0 if report["ok"] else 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
