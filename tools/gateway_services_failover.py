#!/usr/bin/env python3
"""生产 /services 主备切换验证（一键、可复现、**没有凭据就拒绝运行**）。

## 为什么需要这个工具
2026-12-22：网关 upstream 扩到 3 条带 backup。切换 / 回切 / 负控都取到了证，
但**受保护路径（/services）取不到** —— 网关口令只以 APR1 哈希存在，
体系内（家侧 ~/.config、网关 ~/gateway、中枢 /home/ops、仓内脚本）**没有明文来源**
=> 当时只能用「隔离副本 nginx」+「免认证路径 /console-health」取证，
受保护路径的切换仍属 **UNKNOWN**。

本工具补的就是这一段：**凭据一到位，一条命令跑完整循环**，逐项 PASS/FAIL。

## 安全边界
- **没有凭据就拒绝运行**（退出码 2）=> 不静默跳过、不假装通过；
- 停主用 `sudo -n systemctl stop`（实测中枢 ops 用户有免密 sudo）；
- **主一定被拉起**：try/finally 保证异常路径也复位；
- 负控默认关（要 `--negative-control` 才做），因为它会同时停主与备用；
- 凭据用 `curl -K -`（配置从 stdin 读）=> **不进 argv、不落盘**。

## 用法
    export GATEWAY_AUTH=user:pass      # 或写 ~/.config/fleet-ops/gateway.auth
    python3 tools/gateway_services_failover.py \
        --ops-host ops@unit-ops-01 --gw-host ops@100.127.82.84

退出码：0=全部 PASS；1=有 FAIL；2=缺凭据（未执行）。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

# 网关 upstream services_api_be 的主后端（与 tools/gateway_failover.py 的 HUB 一致）
HUB_IP = "100.111.221.105"
HUB_PORT = 18636
PRIMARY_UNIT = "fleet-services-api.service"
STB_HOST = "xiamingxing@100.106.3.109"
STB_PORT = 18636


class Step:
    """一条检查的结果（证据一起带走，别只留结论）。"""

    def __init__(self, name: str):
        self.name = name
        self.ok = False
        self.evidence: list[str] = []

    def ok_with(self, msg: str) -> "Step":
        self.ok = True
        self.evidence.append(msg)
        return self

    def fail_with(self, msg: str) -> "Step":
        self.evidence.append(msg)
        return self

    def render(self) -> str:
        tag = "PASS" if self.ok else "FAIL"
        body = " | ".join(self.evidence) if self.evidence else "(无证据)"
        return f"[{tag}] {self.name} —— {body}"


def credential() -> str:
    """网关 basic auth 凭据（口径与 tools/ops_selfcheck.py 一致）。"""
    v = os.environ.get("GATEWAY_AUTH")
    if v:
        return v.strip()
    f = pathlib.Path.home() / ".config" / "fleet-ops" / "gateway.auth"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    return ""


def _run(cmd: list[str], stdin_data: str = "", timeout: int = 30) -> tuple[int, str, str]:
    """跑一条命令；stdin_data 非空时从 stdin 喂（凭据走这条路，不进 argv）。"""
    try:
        p = subprocess.run(cmd, input=stdin_data or None, capture_output=True,
                           text=True, timeout=timeout,
                           stdin=None if stdin_data else subprocess.DEVNULL)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as exc:  # pragma: no cover - 防御
        return 1, "", str(exc)


def ssh_cmd(host: str, cmd: str, timeout: int = 30) -> tuple[int, str]:
    rc, out, _err = _run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, cmd],
                         timeout=timeout)
    return rc, out


def fetch_services(gw_url: str, cred: str, timeout: int = 20) -> tuple[int, str, str]:
    """GET {gw_url}/services（带凭据）=> (http_code, body, 错误说明)。"""
    cmd = ["curl", "--noproxy", "*", "-sk", "--max-time", str(timeout),
           "-K", "-", "-w", "\n__CODE__%{http_code}", gw_url.rstrip("/") + "/services"]
    rc, out, err = _run(cmd, stdin_data='user = "%s"\n' % cred, timeout=timeout + 10)
    body, _sep, code = out.rpartition("\n__CODE__")
    if rc != 0:
        return 0, body, err or ("curl rc=%d" % rc)
    return int(code.strip() or 0), body, ""


def gateway_error_log(gw_host: str, primary_ip: str) -> list[str]:
    """取生产 nginx error log 里与该后端相关的行（切换的**生产侧**证据）。"""
    rc, out = ssh_cmd(gw_host, "tail -n 60 /var/log/nginx/fleet-gateway.error.log 2>/dev/null")
    if rc != 0:
        return []
    return [ln for ln in out.splitlines() if primary_ip in ln and "upstream" in ln]


def unit_state(ops_host: str, unit: str) -> str:
    rc, out = ssh_cmd(ops_host, "systemctl is-active %s 2>/dev/null" % unit)
    return out or ("rc=%d" % rc)


def stop_primary(ops_host: str, unit: str) -> tuple[bool, str]:
    rc, out = ssh_cmd(ops_host, "sudo -n systemctl stop %s 2>&1 | tail -2" % unit, timeout=45)
    return rc == 0, out


def start_primary(ops_host: str, unit: str) -> tuple[bool, str]:
    rc, out = ssh_cmd(ops_host, "sudo -n systemctl start %s 2>&1 | tail -2" % unit, timeout=45)
    return rc == 0, out


def stop_standby(stb_host: str) -> tuple[bool, str]:
    """停掉备用机上的备用实例（负控用）。cron 监督会把它拉回来 => 窗口要短。"""
    cmd = ("pid=$(cat ~/.local/state/fleet-ops/services-api-standby.pid 2>/dev/null); "
           'if [ -n "$pid" ]; then kill -9 "$pid" && echo "killed $pid"; '
           'else echo "no pidfile"; fi')
    rc, out = ssh_cmd(stb_host, cmd)
    return rc == 0, out


def start_standby(stb_host: str) -> tuple[bool, str]:
    rc, out = ssh_cmd(stb_host,
                      "bash ~/Project/fleet-ops/scripts/standby_supervisor.sh 2>&1 | tail -2")
    return rc == 0, out


def main() -> int:
    ap = argparse.ArgumentParser(description="生产 /services 主备切换验证")
    ap.add_argument("--ops-host", default="ops@unit-ops-01", help="中枢 SSH 目标（主实例所在）")
    ap.add_argument("--gw-host", default="ops@100.127.82.84", help="网关 SSH 目标（取生产 error log）")
    ap.add_argument("--gw-url", default="https://100.127.82.84:8443",
                    help="家侧可达的网关入口（受保护路径从这里打）")
    ap.add_argument("--stb-host", default=STB_HOST, help="备用机 SSH 目标（负控用）")
    ap.add_argument("--unit", default=PRIMARY_UNIT, help="主实例的 systemd 单元")
    ap.add_argument("--failback-wait", type=int, default=35,
                    help="回切前等待秒数（>= nginx fail_timeout=30s）")
    ap.add_argument("--negative-control", action="store_true",
                    help="额外做负控（主备同挂 => 必须非 200）")
    args = ap.parse_args()

    cred = credential()
    if not cred:
        print("[SKIP] 缺网关凭据 => 本次**未执行**（不是通过）")
        print("       来源优先级：环境变量 GATEWAY_AUTH > ~/.config/fleet-ops/gateway.auth")
        return 2

    steps: list[Step] = []
    gw = args.gw_url.rstrip("/")

    # 1) 基线
    s = Step("基线：主在位时 %s/services 可达" % gw)
    code, body, err = fetch_services(gw, cred)
    try:
        doc = json.loads(body)
        n = len(doc.get("services") or [])
    except Exception:
        doc, n = None, -1
    if code == 200 and isinstance(doc, dict) and isinstance(doc.get("services"), list):
        s.ok_with("http=%s 服务清单 %d 项" % (code, n))
    else:
        s.fail_with("http=%s body解析=%s %s" % (code, "OK" if doc is not None else "失败", err))
    steps.append(s)
    if not s.ok:
        for st in steps:
            print(st.render())
        print("基线就不通 => 后续切换无意义，终止")
        return 1

    # 2) 停主（finally 一定拉回）
    stopped = False
    try:
        s = Step("停主：%s" % args.unit)
        ok, out = stop_primary(args.ops_host, args.unit)
        time.sleep(2)
        state = unit_state(args.ops_host, args.unit)
        if ok and state != "active":
            stopped = True
            s.ok_with("已停（is-active=%s）" % state)
        else:
            s.fail_with("停主失败：rc_ok=%s is-active=%s %s" % (ok, state, out))
        steps.append(s)
        if not s.ok:
            return 1

        # 3) 切换：主已停 => /services 仍 200 => 只可能来自备用
        s = Step("切换：主已停时 %s/services 仍可达" % gw)
        code, body, err = fetch_services(gw, cred)
        try:
            doc = json.loads(body)
            n = len(doc.get("services") or [])
        except Exception:
            doc, n = None, -1
        if code == 200 and isinstance(doc, dict) and isinstance(doc.get("services"), list):
            s.ok_with("http=%s 服务清单 %d 项（主已停 => 响应只可能来自备用）" % (code, n))
        else:
            s.fail_with("http=%s body解析=%s %s" % (code, "OK" if doc is not None else "失败", err))
        steps.append(s)

        ev = gateway_error_log(args.gw_host, HUB_IP)
        s = Step("生产侧证据：nginx error log 记录主被摘除")
        if ev:
            s.ok_with("命中 %d 行，例如：%s" % (len(ev), ev[-1][:160]))
        else:
            s.fail_with("error log 里没有 %s 的 upstream 记录" % HUB_IP)
        steps.append(s)

    finally:
        if stopped:
            ok, out = start_primary(args.ops_host, args.unit)
            time.sleep(2)
            state = unit_state(args.ops_host, args.unit)
            s = Step("复位：主已拉回")
            if ok and state == "active":
                s.ok_with("is-active=%s" % state)
            else:
                s.fail_with("拉回失败：is-active=%s %s" % (state, out))
            steps.append(s)

    # 4) 回切：备用是 backup 语义 => 主恢复后流量自动回主
    if args.failback_wait > 0:
        print("... 等待 %ds 让 nginx 过了 fail_timeout（期间不打扰）" % args.failback_wait)
        time.sleep(args.failback_wait)
    s = Step("回切：主恢复后 %s/services 仍可达" % gw)
    code, body, err = fetch_services(gw, cred)
    try:
        doc = json.loads(body)
        n = len(doc.get("services") or [])
    except Exception:
        doc, n = None, -1
    if code == 200 and isinstance(doc, dict) and isinstance(doc.get("services"), list):
        s.ok_with("http=%s 服务清单 %d 项（主已恢复 => 流量应回主）" % (code, n))
    else:
        s.fail_with("http=%s body解析=%s %s" % (code, "OK" if doc is not None else "失败", err))
    steps.append(s)

    # 5) 负控（可选）：主备同挂 => 必须非 200
    if args.negative_control:
        print("... 负控：同时停主与备用")
        ok_p, out_p = stop_primary(args.ops_host, args.unit)
        ok_s, out_s = stop_standby(args.stb_host)
        time.sleep(2)
        s = Step("负控：主备同挂时 %s/services 必须**不是** 200" % gw)
        code, _body, _err = fetch_services(gw, cred)
        if code in (502, 503, 504) or code == 0:
            s.ok_with("http=%s（符合预期：没有活着的后端）" % code)
        else:
            s.fail_with("http=%s（不应为 200 => 备用还在？）" % code)
        steps.append(s)
        ok_s2, out_s2 = start_standby(args.stb_host)
        ok_p2, out_p2 = start_primary(args.ops_host, args.unit)
        s = Step("负控复位：主与备用都已拉回")
        if ok_s2 and ok_p2:
            s.ok_with("已复位")
        else:
            s.fail_with("复位异常：备用=%s 主=%s" % (out_s2, out_p2))
        steps.append(s)

    print("")
    for st in steps:
        print(st.render())
    failed = [st for st in steps if not st.ok]
    print("")
    print("结论：%d 项检查，PASS %d，FAIL %d" % (len(steps), len(steps) - len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
