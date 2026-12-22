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

## 链路抖动时的取证视角（2026-12-22 补充）
站点 tailnet 到家侧的链路会分钟级剧烈抖动：实测家侧→网关 22/8443 **全 CLOSED**、
`tailscale ping` 无回包，而**中枢→网关 8443 恒 200**。
这时「打不通」是**我家到网关的路断了**，不是「网关挂了」——两者必须分开记。
故本工具加了两个可选项：

- `--ssh-jump HOST`：所有 SSH 目标经该跳板（目标与跳板相同时自动不再套跳板）；
- `--gw-curl-via HOST`：受保护路径的请求改由该 vantage 代发（凭据仍走 stdin）。

vantage 与跳板都会打印在结果头部，不混淆「网关挂了」与「这条路断了」。

## 用法
    export GATEWAY_AUTH=user:pass      # 或写 ~/.config/fleet-ops/gateway.auth
    python3 tools/gateway_services_failover.py \
        --ops-host ops@unit-ops-01 --gw-host ops@100.127.82.84

    # 家侧链路抖动时（经中枢跳板 + 中枢 vantage）：
    python3 tools/gateway_services_failover.py \
        --ssh-jump ops@unit-ops-01 --gw-curl-via ops@unit-ops-01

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


def _ssh_argv(host: str, cmd: str, jump: str = "") -> list[str]:
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    if jump and host != jump:
        argv += ["-J", jump]
    argv += [host, cmd]
    return argv


def _ssh_run(argv: list[str], host: str, timeout: int, retries: int = 3,
                stdin_data: str = "") -> tuple[int, str, str]:
    """跑一条 ssh，**链路级失败才重试**（255=连不上, 124=超时）。

    为什么：站点 tailnet 到家侧分钟级抖动（2026-12-22 实测中断 3 次）。
    但**命令自身的非零码不重试**（如 `systemctl is-active` 对 inactive 返回 3，
    那是正常的判据，不是故障）——重试它只会把一次状态查询拖成 9 秒。

    ⚠ 重试时**必须重喂 stdin_data**：凭据只经 stdin 传给远端 `curl -K -`，
    少了它，重试就会变成「没带凭据的 401」。
    """
    last: tuple[int, str, str] = (255, "", "no attempt")
    for attempt in range(1, max(1, retries) + 1):
        rc, out, err = _run(argv, stdin_data=stdin_data, timeout=timeout)
        if rc == 0:
            return rc, out, err
        last = (rc, out, err)
        if rc in (255, 124) and attempt < max(1, retries):
            print("[ssh] %s 第 %d 次失败(rc=%d) => 重试" % (host, attempt, rc))
            time.sleep(3 * attempt)
    return last


def ssh_cmd(host: str, cmd: str, timeout: int = 30, jump: str = "",
            retries: int = 3) -> tuple[int, str]:
    """ssh 到 host（可经跳板）。

    jump 非空 => 加 -J <jump>；**目标与跳板相同时不再套跳板**（别自己跳自己）。
    """
    rc, out, _err = _ssh_run(_ssh_argv(host, cmd, jump), host, timeout, retries)
    return rc, out


SEP = "__CODE__"


def fetch_services(gw_url: str, cred: str, timeout: int = 20, via: str = "") -> tuple[int, str, str]:
    """GET {gw_url}/services（带凭据）=> (http_code, body, 错误说明)。

    via 非空 => 由该 vantage 主机代发（ssh 通道把 curl 配置喂进远端 stdin，
    凭据**不进 argv、不落盘**）。用于家侧链路抖动时换一条稳定的 vantage。
    """
    url = gw_url.rstrip("/") + "/services"
    stdin_data = 'user = "%s"\n' % cred
    if via:
        remote = ('curl --noproxy "*" -sk --max-time %d -K - -w "__CODE__%%{http_code}" %s'
                  % (timeout, url))
        argv = _ssh_argv(via, remote)
        rc, out, err = _ssh_run(argv, via, timeout + 25, retries=3, stdin_data=stdin_data)
        if rc != 0:
            # ssh 失败时 stdin 已被消费/丢弃，凭据需重新喂 => 重试一次完整的
            return 0, "", err or ("ssh rc=%d" % rc)
    else:
        cmd = ["curl", "--noproxy", "*", "-sk", "--max-time", str(timeout),
               "-K", "-", "-w", SEP + "%{http_code}", url]
        rc, out, err = _run(cmd, stdin_data=stdin_data, timeout=timeout + 10)
    body, _sep, code = out.rpartition(SEP)
    if rc != 0:
        return 0, body, err or ("curl rc=%d" % rc)
    return int(code.strip() or 0), body, ""


def gateway_error_log(gw_host: str, primary_ip: str, jump: str = "") -> list[str]:
    """取生产 nginx error log 里与该后端相关的行（切换的**生产侧**证据）。"""
    rc, out = ssh_cmd(gw_host, "tail -n 60 /var/log/nginx/fleet-gateway.error.log 2>/dev/null",
                      jump=jump)
    if rc != 0:
        return []
    return [ln for ln in out.splitlines() if primary_ip in ln and "upstream" in ln]


def unit_state(ops_host: str, unit: str, jump: str = "") -> str:
    rc, out = ssh_cmd(ops_host, "systemctl is-active %s 2>/dev/null" % unit, jump=jump)
    return out or ("rc=%d" % rc)


def stop_primary(ops_host: str, unit: str, jump: str = "") -> tuple[bool, str]:
    rc, out = ssh_cmd(ops_host, "sudo -n systemctl stop %s 2>&1 | tail -2" % unit,
                      timeout=45, jump=jump)
    return rc == 0, out


def start_primary(ops_host: str, unit: str, jump: str = "") -> tuple[bool, str]:
    rc, out = ssh_cmd(ops_host, "sudo -n systemctl start %s 2>&1 | tail -2" % unit,
                      timeout=45, jump=jump)
    return rc == 0, out


def stop_standby(stb_host: str, jump: str = "") -> tuple[bool, str]:
    """停掉备用机上的备用实例（负控用）。cron 监督会把它拉回来 => 窗口要短。"""
    cmd = ("pid=$(cat ~/.local/state/fleet-ops/services-api-standby.pid 2>/dev/null); "
           'if [ -n "$pid" ]; then kill -9 "$pid" && echo "killed $pid"; '
           'else echo "no pidfile"; fi')
    rc, out = ssh_cmd(stb_host, cmd, jump=jump)
    return rc == 0, out


def standby_listening(stb_host: str, port: int = 18636, jump: str = "") -> tuple[bool, str]:
    """备用机上该端口是否还在监听。

    判据用 **lsof** 而不是 ss：macOS 自带的 ss（OpenBSD 版）对 `-t` 的过滤
    不可靠，实测把「三个实例都在监听」误报成「无监听」。
    """
    cmd = ("if lsof -nP -iTCP -sTCP:LISTEN 2>/dev/null | grep -q ':%d'; "
           "then echo LISTENING; else echo DOWN; fi" % port)
    rc, out = ssh_cmd(stb_host, cmd, jump=jump)
    return ("LISTENING" in (out or "")), (out or "rc=%d" % rc).strip()


def wait_standby_down(stb_host: str, port: int = 18636, jump: str = "",
                      timeout: int = 20) -> tuple[bool, str]:
    """等备用端口**真的**停下来（cron 监督每 2 分钟可能把它复活 ⇒ 必须确认，不能假定）。"""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        up, last = standby_listening(stb_host, port, jump=jump)
        if not up:
            return True, last
        time.sleep(1)
    return False, last


def start_standby(stb_host: str, jump: str = "") -> tuple[bool, str]:
    rc, out = ssh_cmd(stb_host,
                      "bash ~/Project/fleet-ops/scripts/standby_supervisor.sh 2>&1 | tail -2",
                      jump=jump)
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
    ap.add_argument("--ssh-jump", default="",
                    help="SSH 跳板（如 ops@unit-ops-01）：所有 SSH 目标经它；"
                         "目标与跳板相同时自动不套跳板")
    ap.add_argument("--neg-attempts", type=int, default=3,
                    help="负控最大尝试次数（监督器会复活备用 ⇒ 需要重试窗口）")
    ap.add_argument("--neg-down-timeout", type=int, default=20,
                    help="负控时等待备用端口真的停下的秒数")
    ap.add_argument("--gw-curl-via", default="",
                    help="受保护路径的请求 vantage 主机（如 ops@unit-ops-01）："
                         "由它代发 /services 请求（凭据仍走 stdin）")
    args = ap.parse_args()

    cred = credential()
    if not cred:
        print("[SKIP] 缺网关凭据 => 本次**未执行**（不是通过）")
        print("       来源优先级：环境变量 GATEWAY_AUTH > ~/.config/fleet-ops/gateway.auth")
        return 2

    steps: list[Step] = []
    gw = args.gw_url.rstrip("/")
    jump = args.ssh_jump.strip()
    via = args.gw_curl_via.strip()
    via_note = "vantage=%s" % via if via else "vantage=本机"
    print("取证视角：受保护路径请求方 = %s；SSH 跳板 = %s"
          % (via or "本机", jump or "无"))

    # 1) 基线
    s = Step("基线：主在位时 %s/services 可达" % gw)
    code, body, err = fetch_services(gw, cred, via=via)
    try:
        doc = json.loads(body)
        n = len(doc.get("services") or [])
    except Exception:
        doc, n = None, -1
    if code == 200 and isinstance(doc, dict) and isinstance(doc.get("services"), list):
        s.ok_with("http=%s 服务清单 %d 项（%s）" % (code, n, via_note))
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
        ok, out = stop_primary(args.ops_host, args.unit, jump=jump)
        time.sleep(2)
        state = unit_state(args.ops_host, args.unit, jump=jump)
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
        code, body, err = fetch_services(gw, cred, via=via)
        try:
            doc = json.loads(body)
            n = len(doc.get("services") or [])
        except Exception:
            doc, n = None, -1
        if code == 200 and isinstance(doc, dict) and isinstance(doc.get("services"), list):
            s.ok_with("http=%s 服务清单 %d 项（主已停 => 响应只可能来自备用；%s）"
                       % (code, n, via_note))
        else:
            s.fail_with("http=%s body解析=%s %s" % (code, "OK" if doc is not None else "失败", err))
        steps.append(s)

        ev = gateway_error_log(args.gw_host, HUB_IP, jump=jump)
        s = Step("生产侧证据：nginx error log 记录主被摘除")
        if ev:
            s.ok_with("命中 %d 行，例如：%s" % (len(ev), ev[-1][:160]))
        else:
            s.fail_with("error log 里没有 %s 的 upstream 记录" % HUB_IP)
        steps.append(s)

    finally:
        if stopped:
            ok, out = start_primary(args.ops_host, args.unit, jump=jump)
            time.sleep(2)
            state = unit_state(args.ops_host, args.unit, jump=jump)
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
    code, body, err = fetch_services(gw, cred, via=via)
    try:
        doc = json.loads(body)
        n = len(doc.get("services") or [])
    except Exception:
        doc, n = None, -1
    if code == 200 and isinstance(doc, dict) and isinstance(doc.get("services"), list):
        s.ok_with("http=%s 服务清单 %d 项（主已恢复 => 流量应回主；%s）"
                   % (code, n, via_note))
    else:
        s.fail_with("http=%s body解析=%s %s" % (code, "OK" if doc is not None else "失败", err))
    steps.append(s)

    # 5) 负控（可选）：主备同挂 => 必须非 200
    if args.negative_control:
        print("... 负控：同时停主与备用")
        neg_ok = False
        detail = "未执行"
        for attempt in range(1, max(1, args.neg_attempts) + 1):
            stop_primary(args.ops_host, args.unit, jump=jump)
            stop_standby(args.stb_host, jump=jump)
            down, st_out = wait_standby_down(args.stb_host, jump=jump,
                                             timeout=args.neg_down_timeout)
            time.sleep(1)
            code, _body, _err = fetch_services(gw, cred, via=via)
            if code != 200:
                neg_ok = True
                detail = ("第 %d 次尝试：http=%s（备用监听判定=%s，符合预期：没有活着的后端；%s）"
                          % (attempt, code, st_out, via_note))
                break
            detail = ("第 %d 次尝试：http=200（备用监听判定=%s ⇒ 备用仍活着，"
                      "监督器可能刚把它复活）" % (attempt, st_out))
            time.sleep(3)
        s = Step("负控：主备同挂时 %s/services 必须**不是** 200" % gw)
        if neg_ok:
            s.ok_with(detail)
        else:
            s.fail_with(detail)
        steps.append(s)
        ok_s2, out_s2 = start_standby(args.stb_host, jump=jump)
        ok_p2, out_p2 = start_primary(args.ops_host, args.unit, jump=jump)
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
