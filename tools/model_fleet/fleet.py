#!/usr/bin/env python3
"""model-fleet: 模型舰队管理服务（SSOT 清单 + 四层存储 + 同步 + 校验）。

设计见 world-genesis specs/model-fleet/SPEC-MODEL-FLEET-20261216.md。
只读命令默认安全；写操作（sync/cold-backup）需 --apply，否则 dry-run。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

_SSOT_LOCAL = Path(__file__).parent / "ssot" / "models-inventory.yaml"
_SSOT_WG = (Path.home() / "Documents/@WorldGenesis/world-genesis-v1.0/"
            "genesis-collaboration/agx-exec/specs/model-fleet/models-inventory.yaml")
# 优先本地副本（各机独立可用），回退 world-genesis 权威路径
_DEFAULT = _SSOT_LOCAL if _SSOT_LOCAL.is_file() else _SSOT_WG
DEFAULT_INVENTORY = Path(os.environ.get("MODEL_FLEET_INVENTORY", str(_DEFAULT)))
COLD_ROOT = os.environ.get("MODEL_FLEET_COLD_ROOT", "/mnt/@usb/sdb/model-fleet-cold")
NAS_HOST = os.environ.get("MODEL_FLEET_NAS_HOST", "unit-nas-01")

# 节点 SSH 目标（tailnet 别名优先；192.168.77.203 为 unit-mac-03 LAN 快路）
NODES = {
    "unit-mac-04": "unit-mac-04",
    "unit-mac-03": "xiamingxing@192.168.77.203",
    "unit-mac-01": "unit-mac-01",
    "unit-mac-02": "unit-mac-02",
    "mbp": "localhost",
}


_LOCAL_HOST = socket.gethostname().split(".")[0].lower()


def ssh_cmd(target: str, remote: str) -> list[str]:
    # 本机目标直接本地执行：避免依赖 SSH 自连/host 别名（别名不随机器可移植）
    host = target.split("@")[-1].split(".")[0].lower()
    if target == "localhost" or host == _LOCAL_HOST:
        return ["bash", "-lc", remote]
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
            "-o", "ControlPath=none", target, remote]


def run(cmd: list[str], timeout: int = 90) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "TIMEOUT"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def parse_inventory(path: Path) -> list[dict]:
    """极简 YAML 解析：只取 models: 下每项的 path/bytes/files/hosts/primary。"""
    models: list[dict] = []
    cur: dict | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("- path:"):
            if cur:
                models.append(cur)
            cur = {"path": s[len("- path:"):].strip()}
        elif cur is not None and s.startswith("bytes:"):
            cur["bytes"] = int(s[len("bytes:"):].split("#")[0].strip())
        elif cur is not None and s.startswith("files:"):
            cur["files"] = int(s[len("files:"):].strip())
        elif cur is not None and s.startswith("hosts:"):
            cur["hosts"] = [h.strip() for h in s[len("hosts:"):].strip().strip("[]").split(",")]
        elif cur is not None and s.startswith("primary:"):
            cur["primary"] = s[len("primary:"):].strip()
    if cur:
        models.append(cur)
    return models


def ssot_drift(local: Path = _SSOT_LOCAL, wg: Path = _SSOT_WG) -> tuple[str, list[str]]:
    """比对两份 SSOT 副本，返回 (status, diffs)。

    阶段2曾出现「登记只落运行副本、权威副本漏回写」的 51 条漂移（2026-12-17），
    此函数让漂移可被命令与 health 主动发现，而非靠人工对账。

    status:
      OK    —— 两份都在且逐模型各字段一致
      DRIFT —— 两份都在但有差异
      SKIP  —— 只有一份（单机部署无比对对象，非故障）
    """
    if not (local.is_file() and wg.is_file()):
        return "SKIP", [f"仅一份副本（local={local.is_file()}, wg={wg.is_file()}），无比对对象"]
    a = {m["path"]: m for m in parse_inventory(local)}
    b = {m["path"]: m for m in parse_inventory(wg)}
    diffs: list[str] = []
    for p in sorted(set(a) - set(b)):
        diffs.append(f"仅本地副本: {p}")
    for p in sorted(set(b) - set(a)):
        diffs.append(f"仅权威副本: {p}")
    for p in sorted(set(a) & set(b)):
        for f in ("bytes", "files", "primary", "hosts"):
            va, vb = a[p].get(f), b[p].get(f)
            if f == "hosts":
                va, vb = sorted(va or []), sorted(vb or [])
            if va != vb:
                diffs.append(f"{p} | {f}: 本地={va} 权威={vb}")
    return ("DRIFT" if diffs else "OK"), diffs


def cmd_ssot_check(args) -> int:
    """SSOT 双副本一致性检查；DRIFT 返回码 2 供 CI/cron 捕获。"""
    local = Path(args.local) if args.local else _SSOT_LOCAL
    wg = Path(args.wg) if args.wg else _SSOT_WG
    status, diffs = ssot_drift(local, wg)
    print(f"SSOT 副本比对: {status}")
    print(f"  运行副本: {local}")
    print(f"  权威副本: {wg}")
    for d in diffs:
        print(f"  DRIFT {d}")
    if status == "DRIFT":
        print(f"  共 {len(diffs)} 处差异 —— 请以权威副本为准回写运行副本或反向核对")
    return 2 if status == "DRIFT" else 0


def cmd_inventory(args) -> int:
    models = parse_inventory(Path(args.inventory))
    print(f"SSOT: {args.inventory}")
    print(f"唯一模型: {len(models)}  总量: {sum(m['bytes'] for m in models)/1024**3:.1f} GB")
    if args.json:
        print(json.dumps(models, ensure_ascii=False, indent=1))
    else:
        for m in models:
            print(f"  {m['path']:<58} {m['bytes']/1024**3:>7.2f}G "
                  f"[{','.join(m.get('hosts', []))}]")
    return 0


def cmd_status(args) -> int:
    """只读探测各节点 LM Studio 版本、端口、模型数。"""
    probe = r"""
echo -n "VER="; if [ -x ~/.lmstudio/bin/lms ]; then ~/.lmstudio/bin/lms --version 2>/dev/null | head -1; elif [ -x ~/.local/bin/lms ]; then ~/.local/bin/lms --version 2>/dev/null | head -1; else echo NONE; fi
echo -n "PORT="; lsof -nP -iTCP:1234 -sTCP:LISTEN 2>/dev/null | grep -c LISTEN || echo 0
echo -n "MODELS="; find -L ~/.lmstudio/models -mindepth 2 -maxdepth 2 -type d 2>/dev/null | wc -l | tr -d ' '
echo -n "GB="; du -shL ~/.lmstudio/models 2>/dev/null | cut -f1
"""
    print(f"{'NODE':<14}{'VER':<20}{'PORT':<6}{'MODELS':<8}{'SIZE':<8}")
    for name, target in NODES.items():
        rc, out, err = run(ssh_cmd(target, "bash -s <<'SH'\n" + probe + "\nSH"), timeout=40)
        kv = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
        print(f"{name:<14}{kv.get('VER','?'):<20}{kv.get('PORT','?'):<6}"
              f"{kv.get('MODELS','?'):<8}{kv.get('GB','?'):<8}"
              + (f" ERR:{err[:40]}" if rc != 0 and rc != 124 else ""))
    return 0


def cmd_health(args) -> int:
    """健康检查：各机 LM Studio 端口/版本/模型数 + 冷备盘容量。"""
    print("=== 节点健康 ===")
    probe = r"""
echo -n "VER="; ~/.lmstudio/bin/lms --version 2>/dev/null | head -1
echo -n "PORT="; lsof -nP -iTCP:1234 -sTCP:LISTEN 2>/dev/null | grep -c LISTEN || echo 0
echo -n "MODELS="; find -L ~/.lmstudio/models -mindepth 2 -maxdepth 2 -type d 2>/dev/null | wc -l | tr -d ' '
echo -n "APP="; defaults read '/Applications/LM Studio.app/Contents/Info' CFBundleShortVersionString 2>/dev/null || echo NONE
echo -n "LLMSTER="; find -L ~/.lmstudio/llmster -maxdepth 3 -name llmster -type f 2>/dev/null | head -1 | xargs -n1 basename 2>/dev/null || echo NONE
"""
    unhealthy = 0
    for name, target in NODES.items():
        rc, out, err = run(ssh_cmd(target, "bash -s <<'SH'\n" + probe + "\nSH"), timeout=40)
        kv = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
        app = kv.get("APP", "NONE")
        port = kv.get("PORT", "0")
        llmster = kv.get("LLMSTER", "NONE")
        # 健康判据：app 0.4.31 或 llmster headless daemon 存在且 API 端口在听，二者任一即 OK。
        # 新版 CLI(f2451dc) 依赖 llmster；官方 DMG 新装 app 首次需 GUI 初始化，但 llmster 可 headless 服务。
        headless_ok = llmster != "NONE" and port != "0"
        status = "OK" if (app.startswith("0.4.31") or headless_ok) else "CHECK"
        if status != "OK":
            unhealthy += 1
        print(f"  {name:<14} app={app:<10} llmster={llmster:<10} port={port:<3} models={kv.get('MODELS','?'):<4} {status}")
    print("=== NAS 冷备盘 ===")
    rc, out, _ = run(ssh_cmd(NAS_HOST, "df -h /mnt/@usb/sdb | tail -1"), timeout=30)
    print("  ", out.strip() if rc == 0 else "UNREACHABLE")
    # SSOT 双副本漂移（2026-12-17 阶段2漏回写 51 条后加防）：运行副本与权威副本不一致即告警。
    drift_status, drift_diffs = ssot_drift()
    print(f"  SSOT 副本: {drift_status}" + (f" ({len(drift_diffs)} 处差异)" if drift_diffs else ""))
    if drift_status == "DRIFT":
        unhealthy += 1
        for d in drift_diffs[:5]:
            print(f"    DRIFT {d}")
        if len(drift_diffs) > 5:
            print(f"    ... 另 {len(drift_diffs)-5} 处，详见 ssot-check")
    # 冷备完成度（呈报件阶段2第3项，2026-12-17）：SSOT 模型数 vs NAS 实际落盘目录数。
    #   SSOT 中 hosts 含 unit-nas-01 的模型应全部在 NAS 冷备目录；按目录数比对，缺失即告警。
    try:
        inv = parse_inventory(Path(args.inventory))
        expect = sum(1 for m in inv if "unit-nas-01" in (m.get("hosts") or []))
    except Exception:
        expect = -1
    rc, out, _ = run(
        ssh_cmd(NAS_HOST, f"find {COLD_ROOT} -mindepth 2 -maxdepth 2 -type d ! -name '._*' 2>/dev/null | wc -l | tr -d ' '"),
        timeout=30,
    )
    actual = out.strip() if rc == 0 else "UNREACHABLE"
    if expect >= 0 and actual.isdigit():
        covered = int(actual) >= expect
        print(f"  冷备完成度: SSOT应备={expect} / NAS实有={actual} / {'OK' if covered else 'INCOMPLETE'}")
        if not covered:
            unhealthy += 1
    else:
        print(f"  冷备完成度: UNKNOWN (SSOT={expect}, NAS={actual})")
    print(f"\n健康节点: {len(NODES)-unhealthy}/{len(NODES)}")
    return 0 if unhealthy == 0 else 1


def _remote_model_stat(target: str, rel: str) -> tuple[int, int]:
    """返回 (bytes, files)；不存在返回 (0,0)。"""
    remote = (
        f"p=$HOME/.lmstudio/models/{rel}; "
        "if [ -d \"$p\" ]; then find -L \"$p\" -type f -print0 2>/dev/null | "
        "xargs -0 stat -f%z 2>/dev/null | awk '{s+=$1;n++}END{print s+0,n+0}'; "
        "else echo 0 0; fi"
    )
    rc, out, _ = run(ssh_cmd(target, remote), timeout=60)
    parts = out.split()
    if len(parts) >= 2 and parts[0].isdigit():
        return int(parts[0]), int(parts[1])
    return 0, 0


def cmd_verify(args) -> int:
    """按 SSOT 校验某机模型是否与清单一致（大小/文件数）。"""
    models = parse_inventory(Path(args.inventory))
    node = args.node
    target = NODES.get(node, node)
    print(f"校验 {node}  against SSOT ({len(models)} 模型)")
    ok = mismatch = missing = 0
    for m in models:
        if node not in m.get("hosts", []):
            continue
        b, n = _remote_model_stat(target, m["path"])
        if b == 0 and n == 0:
            print(f"  MISSING  {m['path']}")
            missing += 1
        elif b == m["bytes"] and n == m["files"]:
            ok += 1
        else:
            print(f"  MISMATCH {m['path']}  got {b}/{n} want {m['bytes']}/{m['files']}")
            mismatch += 1
    print(f"结果: OK={ok} MISMATCH={mismatch} MISSING={missing}")
    return 0 if mismatch == 0 and missing == 0 else 2


def cmd_gaps(args) -> int:
    """只读：对账 SSOT 四层备份缺口（不做任何写入/传输）。"""
    models = parse_inventory(Path(args.inventory))
    missing_cold = []   # no unit-nas-01
    missing_warm = []   # no unit-mac-02
    missing_primary = []
    no_hosts = []
    for m in models:
        hosts = [h.strip() for h in m.get("hosts", []) if h and str(h).strip()]
        path = m.get("path", "?")
        if not hosts:
            no_hosts.append(path)
        if "unit-nas-01" not in hosts:
            missing_cold.append({"path": path, "hosts": hosts, "bytes": m.get("bytes", 0)})
        if "unit-mac-02" not in hosts:
            missing_warm.append({"path": path, "hosts": hosts, "bytes": m.get("bytes", 0)})
        if not m.get("primary"):
            missing_primary.append(path)
    report = {
        "total": len(models),
        "missing_cold_unit_nas_01": missing_cold,
        "missing_warm_unit_mac_02": missing_warm,
        "missing_primary": missing_primary,
        "no_hosts": no_hosts,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"SSOT: {args.inventory}")
    print(f"模型总数: {len(models)}")
    print(f"缺冷备(unit-nas-01): {len(missing_cold)}")
    for x in missing_cold:
        print(f"  - {x['path']}  ({x['bytes']/1024**3:.2f}G) hosts={x['hosts']}")
    print(f"缺温备(unit-mac-02): {len(missing_warm)}")
    for x in missing_warm:
        print(f"  - {x['path']}  ({x['bytes']/1024**3:.2f}G) hosts={x['hosts']}")
    print(f"缺primary: {len(missing_primary)}")
    for x in missing_primary:
        print(f"  - {x}")
    print(f"无hosts: {len(no_hosts)}")
    for x in no_hosts:
        print(f"  - {x}")
    # exit nonzero only when there are gaps? keep 0 for read-only report; caller can parse.
    return 0


def cmd_cold_backup(args) -> int:
    """把 SSOT 中各 primary 节点的模型增量同步到 NAS 冷备盘。dry-run 默认。"""
    models = parse_inventory(Path(args.inventory))
    only = args.node
    todo = [m for m in models if not only or m.get("primary") == only]
    print(f"冷备目标: {NAS_HOST}:{COLD_ROOT}")
    print(f"待同步模型: {len(todo)}  {sum(m['bytes'] for m in todo)/1024**3:.1f} GB")
    print("模式:", "APPLY" if args.apply else "DRY-RUN（加 --apply 才真实写入）")
    for m in todo:
        primary = m.get("primary", "")
        src_node = NODES.get(primary, primary)
        rel = m["path"]
        pub = rel.split("/", 1)[0]
        dst = f"{COLD_ROOT}/{pub}/"
        # 从源机直接 rsync 到 NAS：源机需能访问 NAS（tailnet），这里在源机执行
        # tar-over-ssh：绕开 rsync/scp 与 NAS oldsftp 的协议不兼容（实测可靠）
        pub, model = rel.split("/", 1)
        remote = (
            f"ssh -o BatchMode=yes -o ConnectTimeout=12 {NAS_HOST} 'mkdir -p {dst}' && "
            f"( cd \"$HOME/.lmstudio/models/{pub}\" && tar cf - {model} ) | "
            f"ssh -o BatchMode=yes -o ConnectTimeout=12 {NAS_HOST} "
            f"'cd {dst} && tar xf - && echo BACKUP_OK'"
        )
        if args.apply:
            rc, out, err = run(ssh_cmd(src_node, remote), timeout=args.timeout)
            print(f"  [{'OK' if rc==0 else 'FAIL'}] {rel} rc={rc} {err[:80]}")
        else:
            print(f"  [plan] {primary}:{rel} -> {NAS_HOST}:{dst}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="model-fleet", description=__doc__)
    p.add_argument("--inventory", default=str(DEFAULT_INVENTORY))
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("inventory", help="列出 SSOT 清单")
    pi.add_argument("--json", action="store_true")
    pi.set_defaults(func=cmd_inventory)

    pc = sub.add_parser("ssot-check", help="比对运行副本与 world-genesis 权威副本是否漂移")
    pc.add_argument("--local", help="运行副本路径（默认 tools/model_fleet/ssot/models-inventory.yaml）")
    pc.add_argument("--wg", help="权威副本路径（默认 world-genesis 内路径）")
    pc.set_defaults(func=cmd_ssot_check)

    ps = sub.add_parser("status", help="探测各节点 LM Studio 状态")
    ps.set_defaults(func=cmd_status)

    ph = sub.add_parser("health", help="健康检查（版本/端口/模型数/NAS容量）")
    ph.set_defaults(func=cmd_health)

    pv = sub.add_parser("verify", help="按 SSOT 校验某机模型")
    pv.add_argument("--node", required=True)
    pv.set_defaults(func=cmd_verify)

    pb = sub.add_parser("cold-backup", help="增量同步模型到 NAS 冷备盘")
    pb.add_argument("--node", help="只同步指定 primary 节点")
    pb.add_argument("--apply", action="store_true", help="真实写入（默认 dry-run）")
    pb.add_argument("--timeout", type=int, default=3600)
    pb.set_defaults(func=cmd_cold_backup)

    pg = sub.add_parser("gaps", help="只读对账：SSOT 四层备份缺口（不做写入）")
    pg.add_argument("--json", action="store_true")
    pg.set_defaults(func=cmd_gaps)
    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
