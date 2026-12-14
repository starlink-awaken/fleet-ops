#!/usr/bin/env python3
"""第二时间窗演练 —— 满足 SERVICE-OPS §8.1 的「跨 ≥2 自然日」判据。

## 背景
2026-12-12 创造者裁定采纳加严判据：L3 从「存在性」（有演练）改为
「复现性」（跨 ≥2 个自然日各成功一次）。`decisions/035` 已签收的四项按旧判据
成立且不追溯，但**下次变更时必须补第二时间窗**，否则降回 L2。

## 本脚本做什么
对四项逐一执行「可零中断完成」的演练，并**记录自然日**：

| 项 | 演练 | 中断风险 |
|---|---|---|
| 网关 | 推一份坏配置 → 应被拒 + 自动回滚 | 零（坏配置进不了线上） |
| 自愈 | kill 一个中枢进程 → 看门狗拉起 | 零（看门狗 3~63s 内恢复） |
| 轮转 | 造 6MB 文件 → 触发轮转 | 零 |
| 发现 | 临时改一台为不可达 → 覆盖率下降可见 → 恢复 | 零 |

## 为什么它不自己判定「达标」
它只记录**每次演练的自然日**。是否满足「跨 ≥2 自然日」由
`--status` 汇总判断，且**必须人工确认**——避免脚本自己给自己发证书。

## 用法
    python3 tools/second_window_drill.py --run          # 跑一轮（记录今天）
    python3 tools/second_window_drill.py --status       # 看四项各自的窗口覆盖
    python3 tools/second_window_drill.py --run --only gateway   # 只跑一项
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STATE = Path.home() / ".local/state/fleet-ops"
HISTORY = STATE / "second-window-history.json"
NET = "ops@100.127.82.84"
HUB = "unit-mac-03"
STAGED = "/home/ops/gateway/fleet-gateway.conf"
GOOD_CONF = REPO / "config" / "fleet-gateway.conf"


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def load_history() -> dict:
    if HISTORY.exists():
        try:
            return json.loads(HISTORY.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_history(h: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(h, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sh(cmd: list[str] | str, timeout: int = 120, **kw) -> subprocess.CompletedProcess:
    if isinstance(cmd, str):
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=timeout, errors="replace", **kw)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          errors="replace", **kw)


def code(url: str, timeout: int = 15) -> str:
    p = sh(["curl", "--noproxy", "*", "-s", "--max-time", str(timeout),
            "-o", "/dev/null", "-w", "%{http_code}", url])
    v = (p.stdout or "").strip()
    return v if v and v != "000" else "ERR"


# ── 四项演练 ─────────────────────────────────────────────────────────

def drill_gateway() -> dict:
    """推坏配置，期望被 nginx -t 拒绝并自动回滚；站点全程 200。"""
    before = code("http://100.127.82.84:80/healthz")
    bad = "server {\n  listen 80;\n  second_window_drill_bad_directive;\n}\n"
    tmp = Path("/tmp/sw-bad.conf")
    tmp.write_text(bad, encoding="utf-8")
    up = sh(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
             "-q", str(tmp), f"{NET}:{STAGED}"])
    if up.returncode != 0:
        return {"result": "FAIL", "reason": f"上传失败: {(up.stderr or '')[:80]}"}

    log = ""
    for _ in range(30):
        r = sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", NET,
                "tail -3 /var/log/fleet-gateway-reload.log 2>/dev/null"])
        log = r.stdout or ""
        if "REJECT" in log and "second_window_drill_bad_directive" in log:
            break
        time.sleep(4)

    # 恢复正确配置
    sh(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
        "-q", str(GOOD_CONF), f"{NET}:{STAGED}"])
    for _ in range(30):
        r = sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", NET,
                "sha256sum /etc/nginx/conf.d/fleet-gateway.conf 2>/dev/null | cut -d' ' -f1"])
        want = sh(["shasum", "-a", "256", str(GOOD_CONF)]).stdout.split()[0]
        if (r.stdout or "").strip() == want:
            break
        time.sleep(4)

    after = code("http://100.127.82.84:80/healthz")
    rejected = "REJECT" in log and "second_window_drill_bad_directive" in log
    return {
        "result": "PASS" if (rejected and before == "200" and after == "200") else "FAIL",
        "rejected": rejected,
        "http_before": before,
        "http_after": after,
        "log_tail": log.strip().splitlines()[-1][:200] if log.strip() else "",
    }


def drill_selfheal() -> dict:
    """kill hawkui，期望看门狗 ≤120s 拉起。"""
    p = sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HUB,
            "lsof -nP -iTCP:3000 -sTCP:LISTEN -t 2>/dev/null | head -1"])
    pid = (p.stdout or "").strip()
    if not pid.isdigit():
        return {"result": "SKIP", "reason": "3000 端口无监听，无法演练"}
    sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HUB, f"kill -TERM {pid}"])
    t0 = time.time()
    recovered = None
    for _ in range(30):
        c = code(f"http://{HUB}.starling-lungfish.ts.net:3000/api/overview")
        if c == "200":
            recovered = round(time.time() - t0, 1)
            break
        time.sleep(3)
    return {
        "result": "PASS" if recovered is not None and recovered <= 120 else "FAIL",
        "killed_pid": pid,
        "recovery_s": recovered,
        "target_s": 120,
    }


def drill_logrotate() -> dict:
    """造 6MB 文件，期望被 copytruncate 成 0B + .1.gz。"""
    runner = "~/Project/fleet-ops-logrotate/tools/run-rotate-logs.sh"
    p = sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
            "xiamingxing@100.124.50.75",
            f'D=~/Library/Logs/fleet-ops; F="$D/sw-drill.log"; '
            f'dd if=/dev/zero of="$F" bs=1m count=6 2>/dev/null; '
            f'{runner} >/dev/null 2>&1; '
            f'printf "%s %s" "$(stat -f %z "$F" 2>/dev/null)" "$(stat -f %z "$F.1.gz" 2>/dev/null)"; '
            f'rm -f "$F"*'])
    parts = (p.stdout or "").strip().split()
    if len(parts) != 2 or not all(x.isdigit() for x in parts):
        return {"result": "FAIL", "raw": (p.stdout or p.stderr or "")[:120]}
    size, gz = int(parts[0]), int(parts[1])
    return {"result": "PASS" if size == 0 and gz > 0 else "FAIL",
            "truncated_bytes": size, "gz_bytes": gz}


def drill_discovery() -> dict:
    """临时把 control-01 改成不可达，期望覆盖率下降可见，恢复后回升。"""
    hosts = REPO / "inventory" / "hosts.toml"
    backup = hosts.read_text(encoding="utf-8")
    try:
        import re
        m = re.search(r'(id = "control-01"[\s\S]{0,500}?tailnet_ip = ")([^"]+)(")', backup)
        if not m:
            return {"result": "SKIP", "reason": "inventory 里找不到 control-01"}
        hosts.write_text(backup.replace(m.group(0), m.group(1) + "100.99.99.97" + m.group(3), 1),
                         encoding="utf-8")
        p = sh([sys.executable, str(REPO / "tools" / "service_inventory.py"),
                "--node", "control-01", "--json"], timeout=180)
        try:
            down = json.loads(p.stdout or "{}")
        except Exception:
            down = {}
        down_n = down.get("nodes_scanned")
        has_err = bool(down.get("scan_errors"))
    finally:
        hosts.write_text(backup, encoding="utf-8")

    p2 = sh([sys.executable, str(REPO / "tools" / "service_inventory.py"),
             "--node", "control-01", "--json"], timeout=180)
    try:
        up = json.loads(p2.stdout or "{}")
    except Exception:
        up = {}
    up_n = up.get("nodes_scanned")

    ok = (down_n == 0 and has_err and up_n == 1)
    return {"result": "PASS" if ok else "FAIL",
            "down_scanned": down_n, "down_had_error": has_err, "recovered_scanned": up_n}


DRILLS = {
    "gateway": ("网关坏配置被拒 + 回滚", drill_gateway),
    "selfheal": ("自愈看门狗 kill→恢复", drill_selfheal),
    "logrotate": ("日志轮转 copytruncate", drill_logrotate),
    "discovery": ("服务发现覆盖率下降可见", drill_discovery),
}


def cmd_run(only: str | None) -> int:
    hist = load_history()
    d = today()
    day_rec = hist.setdefault(d, {})
    print(f"=== 第二时间窗演练 {d} ===")
    rc = 0
    for key, (label, fn) in DRILLS.items():
        if only and key != only:
            continue
        print(f"  {label} ...", end=" ", flush=True)
        try:
            res = fn()
        except Exception as exc:
            res = {"result": "ERROR", "reason": str(exc)[:120]}
        print(res["result"])
        if res.get("recovery_s") is not None:
            print(f"      恢复 {res['recovery_s']}s（目标 ≤{res.get('target_s')}s）")
        if res["result"] != "PASS":
            rc = 1
        day_rec[key] = {"result": res["result"], "at": datetime.now(timezone.utc)
                        .strftime("%Y-%m-%dT%H:%M:%SZ"), "detail": res}
    save_history(hist)
    print(f"\n已记录到 {HISTORY}")
    return rc


def cmd_status() -> int:
    hist = load_history()
    print("=== 第二时间窗覆盖（§8.1 要求跨 ≥2 个自然日）===")
    if not hist:
        print("  还没有记录。先跑 --run。")
        return 0
    rc = 0
    for key, (label, _) in DRILLS.items():
        days = sorted(d for d, rec in hist.items()
                      if (rec.get(key) or {}).get("result") == "PASS")
        ok = len(days) >= 2
        mark = "达标" if ok else "未达标"
        print(f"  {label:<28} {mark}  通过日: {', '.join(days) or '无'}")
        if not ok:
            rc = 1
    print()
    print("  说明：本脚本只记录事实；是否满足判据由你核对上面的日期。")
    print("  「跨 ≥2 自然日」不能靠同日多次凑数——那会让加严判据形同虚设。")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description="第二时间窗演练")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--only", choices=list(DRILLS))
    args = ap.parse_args()
    if args.status:
        return cmd_status()
    if args.run:
        return cmd_run(args.only)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
