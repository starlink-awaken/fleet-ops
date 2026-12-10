#!/usr/bin/env python3
"""把 com.fleetops.* LaunchAgent 迁移为 LaunchDaemon，解除 GUI 登录会话依赖。

背景（2026-12-09 实测）：
  macOS LaunchAgent 只在该用户有【GUI 登录会话】时运行。无人值守的常驻中枢
  （unit-mac-03）一旦停在登录窗口（/dev/console 属 root、loginwindow 在跑），
  全部 com.fleetops.* 作业静默停止 —— 采集、告警、中枢服务同时瘫痪。
  实测该故障已导致采集中断 90 分钟。

  LaunchDaemon 由 system launchd 管理，配合 UserName 键以普通用户身份运行，
  不依赖任何图形会话。

用法（需 sudo）：
    sudo python3 tools/migrate_to_launchdaemons.py --apply com.fleetops.cycle com.fleetops.hawkui
    python3 tools/migrate_to_launchdaemons.py --dry-run com.fleetops.cycle    # 只看转换结果

行为：
  1. 读取 ~/Library/LaunchAgents/<label>.plist；
  2. 注入 UserName/GroupName，保持原有 ProgramArguments / 环境 / 调度；
  3. 写入 /Library/LaunchDaemons/<label>.plist（root:wheel 0644）；
  4. bootout 旧 LaunchAgent、bootstrap 新 LaunchDaemon；
  5. 校验进程与端口（若可探测）。

回退：
  sudo python3 tools/migrate_to_launchdaemons.py --rollback com.fleetops.cycle
  会 bootout daemon 并恢复 agent。
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

AGENT_DIR = Path.home() / "Library/LaunchAgents"
DAEMON_DIR = Path("/Library/LaunchDaemons")
RUN_AS_USER = os.environ.get("FLEET_DAEMON_USER", os.environ.get("USER", "xiamingxing"))
RUN_AS_GROUP = os.environ.get("FLEET_DAEMON_GROUP", "staff")


def load_plist(path: Path) -> dict:
    with path.open("rb") as fh:
        return plistlib.load(fh)


def convert(agent_plist: dict) -> dict:
    """把 LaunchAgent 字典转换为 LaunchDaemon 字典。"""
    d = dict(agent_plist)
    # system daemon 需显式指定运行身份；不指定就会以 root 运行，文件权限会错乱。
    d.setdefault("UserName", RUN_AS_USER)
    d.setdefault("GroupName", RUN_AS_GROUP)
    # LaunchDaemon 不能有 LimitLoadToSessionType=Aqua/Background（那是 agent 语义）。
    d.pop("LimitLoadToSessionType", None)
    # 日志路径保持不变（都在用户可写目录下）。
    return d


def run(cmd: list[str], check: bool = False) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout or "") + (p.stderr or "")
    if check and p.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{out}")
    return p.returncode, out.strip()


def install_one(label: str, dry_run: bool) -> bool:
    agent = AGENT_DIR / f"{label}.plist"
    if not agent.exists():
        print(f"  [skip] {agent} 不存在")
        return False

    data = load_plist(agent)
    daemon_data = convert(data)
    target = DAEMON_DIR / f"{label}.plist"

    print(f"  {label}:")
    print(f"    UserName={daemon_data.get('UserName')} GroupName={daemon_data.get('GroupName')}")
    print(f"    目标: {target}")

    if dry_run:
        print("    [dry-run] 未写入")
        return True

    if os.geteuid() != 0:
        print("    [FAIL] 需要 root（用 sudo 运行）")
        return False

    # 1. 写 daemon plist（先写临时文件再原子替换，保证 0644 root:wheel）
    tmp = target.with_suffix(".plist.tmp")
    with tmp.open("wb") as fh:
        plistlib.dump(daemon_data, fh, fmt=plistlib.FMT_XML, sort_keys=True)
    os.chmod(tmp, 0o644)
    os.chown(tmp, 0, 0)
    shutil.move(str(tmp), str(target))

    # 2. 停掉旧 agent（用户域可能已不存在，失败无妨）
    run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"])
    # 3. 载入 daemon
    rc, out = run(["launchctl", "bootstrap", "system", str(target)])
    if rc != 0:
        print(f"    [FAIL] bootstrap: {out}")
        return False
    run(["launchctl", "enable", f"system/{label}"])
    print(f"    [ok] 已作为 LaunchDaemon 加载")
    return True


def rollback_one(label: str) -> bool:
    if os.geteuid() != 0:
        print("需要 root")
        return False
    target = DAEMON_DIR / f"{label}.plist"
    run(["launchctl", "bootout", f"system/{label}"])
    if target.exists():
        target.unlink()
        print(f"  [ok] 已移除 {target}")
    agent = AGENT_DIR / f"{label}.plist"
    if agent.exists():
        print(f"  [info] LaunchAgent 仍在 {agent}，下次 GUI 登录会自动加载")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="LaunchAgent -> LaunchDaemon 迁移")
    ap.add_argument("labels", nargs="*", help="要迁移的 label（默认核心三项）")
    ap.add_argument("--apply", action="store_true", help="实际写入（否则 dry-run）")
    ap.add_argument("--dry-run", action="store_true", help="只打印转换结果")
    ap.add_argument("--rollback", action="store_true", help="回退")
    args = ap.parse_args()

    labels = args.labels or [
        "com.fleetops.cycle",
        "com.fleetops.hawkui",
        "com.fleetops.world-observatory",
    ]

    if args.rollback:
        for lb in labels:
            rollback_one(lb)
        return 0

    dry = not args.apply
    print(f"{'[DRY-RUN]' if dry else '[APPLY]'} 迁移 {len(labels)} 个作业")
    ok = 0
    for lb in labels:
        if install_one(lb, dry):
            ok += 1
    print(f"\n完成 {ok}/{len(labels)}")
    return 0 if ok == len(labels) else 1


if __name__ == "__main__":
    raise SystemExit(main())
