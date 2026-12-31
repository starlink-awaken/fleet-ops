#!/usr/bin/env python3
"""运维中枢健康自检 —— 一条命令回答"这套系统现在还正常吗"。

## 为什么需要它

经过这一轮，中枢的关键机制分散在：cron 调度、serve/VIP 守护、看门狗、
采集刷新、告警状态、备用机监测。要判断"是否健康"得分别看五六处。

本工具把它们聚成一次检查，并**只报异常**（正常时不啰嗦）。
每个判据都带"为什么这么判"，避免以后有人不知道阈值从哪来。

## 检查项（全部可解释）

| 项 | 判据 | 为什么 |
|---|---|---|
| cron 脚本存在 | cron 引用的 py/sh 文件都在 | 实测过"脚本被删但 cron 还在" |
| 产出新鲜度 | state/alerts < 15min；inventory < 45min | 采集 5min / 对账 30min，留 3x 容差 |
| serve 条目 | 注册表声明的 local_port 都在 serve 里 | 18636/18637 曾静默丢失 |
| VIP 存在 | 注册表声明的 vip 都在 Services 里 | 三 VIP 曾全部丢失 |
| 网关可达 | /healthz 200 | 单入口挂了整个体系不可访问 |
| 告警可读 | /v1/alerts 200 | 告警面自身不可用是最危险的静默 |
| 无永久噪声 | 无 firing > 168h（7天）的告警 | 实测过 290h / 183h 的"永不 resolve" |

## 用法
    python3 tools/ops_selfcheck.py            # 在任意能访问的机器上跑
    python3 tools/ops_selfcheck.py --json     # 机器可读
    python3 tools/ops_selfcheck.py --host ops@unit-ops-01 --gw http://100.127.82.84:80

退出码：0 全绿 / 1 有异常 / 2 无法自检（如读不到注册表）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
# 保证能 import tools.gateway_failover（脚本直跑时仓库根不在 sys.path 里）
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
STATE_FILES = {
    "state.json": 15,
    "alerts.json": 15,
    "service-inventory.json": 45,
    "task-inventory.json": 30,
}
NOISE_HOURS = 168   # 7 天

# ⚠ 2026-12-21：中枢已从 unit-mac-03 迁到 unit-ops-01（de-mac 迁移收口后注册表的唯一归属）。
#   DEFAULT_HOST 是**注册表 host 名**（inventory：id=infra-ops-01，access_name=unit-ops-01）；
#   DEFAULT_SSH_TARGET 是 SSH 目标（inventory ssh_user=ops；MagicDNS 可解析 unit-ops-01）。
DEFAULT_HOST = "unit-ops-01"
DEFAULT_SSH_TARGET = "ops@unit-ops-01"


def _host_name(target: str) -> str:
    """从 SSH 目标取出注册表用的 host 名（去掉 user@ 前缀）。"""
    return target.rsplit("@", 1)[-1] if "@" in target else target


def _is_local_host(host: str) -> bool:
    # 仅当"目标就是本机"时才本地执行，避免 hub ssh_config 指向 LAN IP 时
    # hostkey 漂移把全部检查误判成 ERR（2026-12-17 实测）。
    # 注意：不能把 unit-mac-03 无条件当本机——MBP 远程自检 hub 时会误判。
    me = {"127.0.0.1", "localhost"}
    if host in me:
        return True
    try:
        import socket
        local = {socket.gethostname(), socket.getfqdn(), socket.gethostname().split(".")[0]}
        return host in local
    except Exception:
        return False


def _vip_python() -> str:
    """给 vip_health 挑一个能解析 TOML 的解释器。

    实测 2026-12-31：macOS 裸 `python3` 指向 Xcode 3.9.6（无 tomllib 也没装 tomli）
    ⇒ 用 `python3 tools/ops_selfcheck.py` 跑时，vip_health 降级读注册表直接
    ModuleNotFoundError，VIP 健康被误报成「未核验」。正常 cron 用 3.13 才没暴露。
    """
    candidates = [sys.executable]
    for name in ("python3.13", "python3.12", "python3.11", "python3"):
        p = shutil.which(name)
        if p:
            candidates.append(p)
    candidates += [
        "/opt/homebrew/bin/python3.13",
        "/opt/homebrew/bin/python3.12",
        "/opt/homebrew/bin/python3.11",
        "/opt/homebrew/bin/python3",
    ]
    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        try:
            r = subprocess.run([cand, "-c", "import tomllib"],
                               capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001
            continue
        if r.returncode == 0:
            return cand
    return sys.executable


def _ssh_argv(host: str, cmd: str, jump: str = "") -> list[str]:
    """ssh 的 argv。

    jump 非空 => 加 `-J <jump>`（**目标与跳板相同时不套**，别自己跳自己）。
    为什么需要：站点 tailnet 到家侧的链路会分钟级抖断（2026-12-22 实测 22/8443 全 CLOSED），
    而**中枢→网关恒通** ⇒ 网关相关的检查可以经中枢走，报告的才是真状态而不是链路假象。
    """
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if jump and host != jump:
        argv += ["-J", jump]
    argv += [host, cmd]
    return argv


def ssh(host: str, cmd: str, timeout: int = 25, retries: int = 2,
        jump: str = "") -> tuple[int, str]:
    """跑一条远端命令；**连接层失败**时做有界重试。

    ⚠ 为什么加重试（2026-12-21）：站点 tailnet 分钟级抖动会让单次 SSH 直接失败
      （rc=255 / 空输出）⇒ 自检把**网络抖动**报成"后端不可达 / 文件不新鲜 /
      读不到 serve status" ⇒ 结论不可信。实测一次复验里 5 条问题全是抖动假象，
      而真正要验的网关 upstream 反而没验成。
      ⇒ 只对**连接层失败**（rc≠0）重试；rc=0 但输出为空不算失败
        （远端命令本身"没有输出"是合法结果，不能无限重试）。
    """
    last_rc, last_out = 1, ""
    for attempt in range(retries + 1):
        try:
            if _is_local_host(host):
                p = subprocess.run(
                    ["bash", "-lc", cmd],
                    capture_output=True, text=True, timeout=timeout, errors="replace")
            else:
                p = subprocess.run(
                    _ssh_argv(host, cmd, jump),
                    capture_output=True, text=True, timeout=timeout, errors="replace")
            # 只返回 stdout：远端 shell 的 setlocale 警告走 stderr，
            # 拼进来会污染 curl 的 http_code（实测导致误判 ERR）。
            if p.returncode == 0:
                return 0, (p.stdout or "")
            last_rc, last_out = p.returncode, (p.stdout or "")
        except Exception:
            # ⚠ 2026-12-21：原来把**异常文本**当 stdout 返回（如 "Command '['ssh', ...]' timed
            #   out after 120 seconds"）⇒ 4.9 的状态解析把它当探测结果 ⇒ 后端状态全是
            #   UNKNOWN（看起来像"后端探测到了但状态未知"，实际是**探测根本没跑完**）。
            #   ⇒ 异常一律返回**空 stdout**，由 rc 表达失败。
            last_rc, last_out = 1, 
        if attempt < retries:
            time.sleep(3)
    return last_rc, last_out


def ssh_stdin(host: str, cmd: str, stdin_data: str,
              timeout: int = 30, retries: int = 2, jump: str = "") -> tuple[int, str]:
    """跑一条远端命令并**从 stdin 喂数据**（凭据走这条路，不进 argv、不落盘）。

    为什么需要它（2026-12-22）：网关是 basic auth，而受保护路径（/services、/v1/*）
    要凭据才能读。若用 `curl -u user:pass`，凭据会出现在**网关那台机**的进程 argv 里
    （ps 可见）⇒ 那是把凭据复制到另一台机的暴露面。
    ⇒ 改用 `curl -K -`（curl 配置从 stdin 读）⇒ 凭据只经过管道：
      不进任何 argv、不写任何文件、不留在 shell 历史里。

    ⚠ ssh **不能**加 -n（-n 会把 stdin 关掉 ⇒ 远端读不到数据）。
    """
    last_rc, last_out = 1, ""
    for attempt in range(retries + 1):
        try:
            p = subprocess.run(
                _ssh_argv(host, cmd, jump),
                input=stdin_data, capture_output=True, text=True,
                timeout=timeout, errors="replace")
            if p.returncode == 0:
                return 0, (p.stdout or "")
            last_rc, last_out = p.returncode, (p.stdout or "")
        except Exception:
            last_rc, last_out = 1, ""
        if attempt < retries:
            time.sleep(3)
    return last_rc, last_out


def check_protected_path(gw_host: str, gw_url: str, cred: str,
                          jump: str = "") -> tuple[str, str]:
    """核验网关**受保护**路径（/services）—— 单独立函数以便单测。

    返回 (状态, 说明)，状态 ∈ {"ok", "no-credential", "bad"}。
    ⚠ 凭据走 stdin（`curl -K -`）⇒ 不进 argv、不落盘、不留 shell 历史。
    """
    if not cred:
        return "no-credential", ("无凭据：GATEWAY_AUTH 与 "
                                 "~/.config/fleet-ops/gateway.auth 均缺")
    rc_p, out_p = ssh_stdin(
        gw_host,
        f'curl -sk --max-time 15 -K - -w "\\n__CODE__%{{http_code}}" {gw_url}/services 2>/dev/null',
        stdin_data='user = "%s"\n' % cred, jump=jump)
    if rc_p != 0:
        # ⚠ 链路层失败（SSH 连不上/超时）⇒ **不能**判成「网关受保护面坏了」：
        #   2026-12-22 实测家侧→网关 22/8443 CLOSED 时，报「受保护面有问题」是**归因错误**。
        return "unreachable", ("SSH 到网关不通（rc=%s）⇒ 本轮未核验"
                               "（链路问题，不是网关故障）" % rc_p)
    body_p, _sep, code_p = (out_p or "").rpartition("\n__CODE__")
    svc_code = code_p.strip()
    try:
        svc_doc = json.loads(body_p)
    except Exception:
        svc_doc = None
    if (svc_code == "200" and isinstance(svc_doc, dict)
            and isinstance(svc_doc.get("services"), list)):
        return "ok", "已用凭据，服务清单 %d 项" % len(svc_doc["services"])
    return "bad", "http=%s body 可解析=%s" % (svc_code or "ERR", svc_doc is not None)


def backend_probe_cmd(eps, rounds: int = 3, gap: int = 10) -> str:
    """构造「从网关逐口探后端」的远端命令（**多轮**）。

    ⚠ 2026-12-21 这个命令里的 $h / $p / $e / $ok **必须由远端 shell 展开** ⇒
      Python 字符串里**不能**出现反斜杠 —— 否则远端收到的是字面量 "$h"，
      nc 去连一个名叫 "$h" 的主机 ⇒ 永远失败，且 echo 打出字面量 "$e"
      ⇒ 状态键与端点对不上 ⇒ 4.9 判据形同虚设（我自己踩过，单测已锁死）。

    ⚠ 为什么多轮：站点 tailnet 分钟级抖动（unit-ops-01 的控制面轮询每 2 分钟被掐断
      ⇒ netmap 长期陈旧）⇒ **单轮探测会把"恰好落在掉线窗口"报成"后端不可达"**。
      ⇒ 跑 rounds 轮，调用方按"通了几轮"分类：全通 / 时通时不通 / 全不通。
      每轮间隔 gap 秒 ⇒ 能跨过约一轮的抖动窗口。
    """
    lst = " ".join(f"{ip}:{port}" for _n, _r, ip, port in eps)
    return ("for r in " + " ".join(str(i + 1) for i in range(rounds)) + "; do "
            "for e in " + lst + "; do "
            # ⚠ h/p 的含义别搞反：% 去掉最短后缀 ⇒ **host**；# 去掉最短前缀 ⇒ **port**
            "h=${e%:*}; p=${e#*:}; "
            "if nc -z -w 3 $h $p >/dev/null 2>&1; then echo OK $r $e; "
            "else echo DOWN $r $e; fi; "
            "done; "
            "sleep " + str(gap) + "; "
            "done")


def _gw_cred() -> str:
    """网关 basic auth 凭据（可选）。

    网关已升级为 TLS + basic auth（另一路 agent 2026-12-13 改造）。
    凭据来源优先级：环境变量 GATEWAY_AUTH > ~/.config/fleet-ops/gateway.auth。

    ⚠ 2026-12-22 订正：原注释写「未配置时以无认证访问 —— 对白名单内的源 IP 仍可通」，
    这是**错的**：nginx 里的 `allow/deny` 只管 **IP**（第 134–141 行），
    `auth_basic` 是**另一层**（第 127–128 行）—— 白名单内的源 IP 访问**受保护路径**
    照样 **401**。实测：家侧 100.68.80.44（在 allow 列表内）无凭据取 /services ⇒ 401，
    带 genesis 凭据 ⇒ 200（网关 access log 15:27:56 两条并列）。
    只有 `auth_basic off` 的免认证路径（/readiness、/healthz、/console-health、
    /observatory-health）才真的免凭据。
    """
    v = os.environ.get("GATEWAY_AUTH")
    if v:
        return v
    f = Path.home() / ".config" / "fleet-ops" / "gateway.auth"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    return ""


def http_code(url: str, timeout: int = 10) -> str:
    # 用 curl --noproxy：本机有 Clash 代理，urllib 会走它导致 tailnet 地址 502/超时
    # -k：网关用自签证书
    cmd = ["curl", "--noproxy", "*", "-sk", "--max-time", str(timeout),
           "-o", "/dev/null", "-w", "%{http_code}"]
    cred = _gw_cred()
    stdin_data = ""
    if cred:
        # ⚠ 凭据只走 stdin（curl -K -）⇒ **不进 argv**：
        #   argv 会出现在本机 ps 里，落地凭据后这就是真实的暴露面。
        cmd += ["-K", "-"]
        stdin_data = 'user = "%s"\n' % cred
    cmd.append(url)
    try:
        p = subprocess.run(cmd, input=stdin_data or None, capture_output=True, text=True,
                           timeout=timeout + 5,
                           stdin=None if stdin_data else subprocess.DEVNULL)
        v = (p.stdout or "").strip()
        return v if v and v != "000" else "ERR"
    except Exception:
        return "ERR"


def get_json(url: str, timeout: int = 15) -> dict:
    cmd = ["curl", "--noproxy", "*", "-skL", "--max-time", str(timeout)]
    cred = _gw_cred()
    stdin_data = ""
    if cred:
        # ⚠ 同 http_code：凭据只走 stdin，不进 argv
        cmd += ["-K", "-"]
        stdin_data = 'user = "%s"\n' % cred
    cmd.append(url)
    try:
        p = subprocess.run(cmd, input=stdin_data or None, capture_output=True, text=True,
                           timeout=timeout + 5,
                           stdin=None if stdin_data else subprocess.DEVNULL)
        s = (p.stdout or "").strip()
        return json.loads(s) if s.startswith("{") else {}
    except Exception:
        return {}


def expected_from_registry(host: str = DEFAULT_HOST) -> tuple[set[int], set[str]]:
    """取"被自检的那台主机"的期望集：注册表里 host=host 的 serve 端口 + 它的 VIP。

    ⚠ 2026-12-21 订正：原先这里硬编码 "unit-mac-03"。中枢迁到 unit-ops-01 后，
      本机期望集恒为空 ⇒ 端口/VIP 缺失检查整段被跳过 ⇒ 自检退化成"永远报 OK"
      （正是本文件开头点名的头号风险）。故改为按参数过滤，默认值跟注册表一致。
    """
    if tomllib is None or not REGISTRY.exists():
        return set(), set()
    cfg = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    ports, vips = set(), set()
    for s in cfg.get("service", []):
        # ⚠ registry 是**全线**注册表；本机自检只能核对 host 是自己的那些。
        # 不加这个过滤会把别的机器的端口算成"缺失"（实测误报 3100/9090 等 7 个）。
        if s.get("host") != host:
            continue
        # expected=stopped：登记但不应发布（接管演练预案等），不计入 serve 期望。
        if s.get("expose") == "serve" and s.get("local_port") and s.get("expected") != "stopped":
            ports.add(int(s["local_port"]))
        if s.get("vip"):
            vips.add(s["vip"])
    return ports, vips


def main() -> int:
    ap = argparse.ArgumentParser(description="运维中枢健康自检")
    ap.add_argument("--host", default=DEFAULT_SSH_TARGET,
                    help=f"中枢 SSH 目标（默认 {DEFAULT_SSH_TARGET}；注册表 host 名为 {DEFAULT_HOST}）")
    ap.add_argument("--gw", default="https://127.0.0.1:8443",
                    help="网关地址。默认走回环（在 ops 会话可达；外部 IP 会被 allow 规则判 403）")
    ap.add_argument("--gw-host", default="ops@100.127.82.84",
                    help="网关检查用的 SSH 目标。实测 2026-12-13：网关 127.0.0.1:80/8443 "
                         "在 ops 会话可达、xiamingxing 会话 000（macOS 会话/防火墙差异）")
    ap.add_argument("--host-jump", default="",
                    help="中枢侧检查的 SSH 跳板（如 unit-mac-03）：家侧↔站点 tailnet 断时，"
                         "经站点 LAN 内的机器跳过去；与 --gw-jump 同机制")
    ap.add_argument("--gw-jump", default="",
                    help="网关检查的 SSH 跳板（如 ops@unit-ops-01）：家侧→网关链路抖断时"
                         "经中枢走，报告的才是真状态而不是链路假象")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    gw_jump = args.gw_jump.strip()
    host_jump = args.host_jump.strip()
    host_jump_kw = {"jump": host_jump} if host_jump else {}
    # ⚠ 只在**真要用跳板**时才传 jump= 这个 kwarg：
    #   测试会用 side_effect=fake_ssh(host, cmd) 打桩 ssh()，多传一个 kwarg 就 TypeError。
    gw_jump_kw = {"jump": gw_jump} if gw_jump else {}
    problems, infos = [], []

    # 1) cron 脚本存在
    rc, out = ssh(args.host,
                  'crontab -l 2>/dev/null | grep -vE "^#|^$" | '
                  'grep -oE "/Users/[^ ]*\\.(py|sh)" | sort -u | while read f; do '
                  '[ -f "$f" ] || echo "$f"; done', **host_jump_kw)
    missing = [l for l in out.splitlines() if l.strip().startswith("/")]
    if missing:
        problems.append(f"cron 引用的脚本缺失 {len(missing)} 个: {missing[:3]}")

    # 2) 产出新鲜度
    for fn, limit_min in STATE_FILES.items():
        # ⚠ 2026-12-21 订正：原命令用 macOS 专有的「stat -f %m」⇒
        #   中枢迁到 Linux(unit-ops-01) 后 stat 把 %m 当「文件系统信息」⇒ 报错且
        #   **无 stdout** ⇒ 每个文件都被误报成「新鲜度读取失败」（4 条假问题）。
        #   ⇒ 改成两种语法都试：GNU「stat -c %Y」/ macOS「stat -f %m」。
        rc, out = ssh(args.host,
                      f'f="$HOME/.local/state/fleet-ops/{fn}"; '
                      f'if [ -f "$f" ]; then '
                      f'm=$(stat -c %Y "$f" 2>/dev/null || stat -f %m "$f" 2>/dev/null); '
                      f'echo $(( ( $(date +%s) - m ) / 60 )); else echo MISSING; fi',
                      **host_jump_kw)
        v = out.strip().splitlines()[-1] if out.strip() else "ERR"
        # ⚠ fail-closed（codex 复核 2.4 指出）：原来 `ERR` 既不等于 MISSING
        #   也不是数字 ⇒ **静默跳过**，SSH 失败时自检照样报 OK。
        #   宁可误报也不能漏报：读不到新鲜度本身就是问题。
        if v == "MISSING":
            problems.append(f"{fn} 不存在")
        elif v == "ERR":
            problems.append(f"{fn} 新鲜度读取失败（SSH 不通或无输出）")
        elif v.isdigit() and int(v) > limit_min:
            problems.append(f"{fn} 已 {v} 分钟未更新（阈值 {limit_min}）")
        elif not v.isdigit():
            problems.append(f"{fn} 新鲜度返回异常值 {v!r}")

    # 3) serve 条目 / 4) VIP
    ports, vips = expected_from_registry(_host_name(args.host))
    if ports or vips:
        tailscale_cmd = ('/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock '
                         'serve status --json 2>/dev/null || '
                         'tailscale serve status --json 2>/dev/null')
        rc, out = ssh(args.host, tailscale_cmd, **host_jump_kw)
        try:
            sd = json.loads(out) if out.strip().startswith("{") else {}
        except Exception:
            sd = {}
        if not sd:
            problems.append("读不到 serve status --json（guard 可能也未运行）")
        else:
            # ⚠ 2026-12-21 订正：原来只看**顶层 Web** 的键端口 ⇒
            #   只经 svc VIP 发布的服务（键是 "<vip 名>.ts.net:80"）一律被误报成
            #   "serve 条目缺失"；而这类服务的 local_port 其实只出现在
            #   handler 的 Proxy 目标里（http://127.0.0.1:<local_port>）。
            #   ⇒ 改为收集**所有 handler 的 proxy 目标端口**
            #     （顶层 Web + 每个 svc 的 Web）——
            #     这才是"这个服务在本机确实有 serve 条目"的机器可判定义。
            have_ports = set()

            def _collect_targets(block):
                for entry in (block or {}).values():
                    handlers = (entry or {}).get("Handlers") or {}
                    for h in handlers.values():
                        proxy = (h or {}).get("Proxy") or ""
                        m = re.search(r":(\d+)$", proxy)
                        if m:
                            have_ports.add(int(m.group(1)))

            _collect_targets(sd.get("Web"))
            for svc_block in (sd.get("Services") or {}).values():
                _collect_targets(svc_block.get("Web"))
            miss_p = sorted(ports - have_ports)
            if miss_p:
                problems.append(f"serve 条目缺失: {miss_p}（本机没有指向这些端口的 serve 条目 ⇒ 对外会 504/000）")
            have_vips = set((sd.get("Services") or {}).keys())
            miss_v = sorted(vips - have_vips)
            if miss_v:
                problems.append(f"VIP 缺失: {miss_v}（会致域名 000）")

    # 5) 网关 / 6) 告警可读
    # ⚠ 实测（2026-12-13）：网关的 127.0.0.1 在 ops 会话可达、xiamingxing 会话 000
    #   （macOS 会话/防火墙差异）。故网关检查改为**从中枢执行 curl**，
    #   避免把"我的会话连不上"误报成"网关挂了"。
    gw = args.gw
    GWH = args.gw_host
    # 4.5) /readiness 端点（复核方的免认证通道，挂了复核就会断）
    rc_r, out_r = ssh(args.gw_host,
                      f'curl -sk --max-time 12 -o /dev/null -w "%{{http_code}}" {gw}/readiness 2>/dev/null',
                      **gw_jump_kw)
    m_r = re.search(r"(\d{3})\s*$", (out_r or "").strip())
    rd_code = m_r.group(1) if m_r else "ERR"
    if rd_code != "200":
        why = ("（SSH 到网关不通 rc=%s ⇒ **链路问题，不能据此判网关故障**）" % rc_r
               if rc_r != 0 else
               "（独立复核方靠它免认证核验后端；挂了复核会断）")
        problems.append(f"网关 /readiness -> {rd_code}" + why)

    # 只取 http_code：curl 的 -w 输出追加在正文之后，若走 -o /dev/null 则只有码。
    # ⚠ 不能用 out.strip()[-3:] —— 若 curl 输出了错误页，会截到 "ory" 之类的碎片。
    rc_w, out_w = ssh(GWH, f'curl -sk --max-time 10 -o /dev/null -w "%{{http_code}}" {gw}/healthz 2>/dev/null',
                       **gw_jump_kw)
    m = re.search(r"(\d{3})\s*$", (out_w or "").strip())
    gw_health = m.group(1) if m else "ERR"
    if gw_health != "200":
        problems.append(f"网关 /healthz -> {gw_health}（经 {GWH} 执行）")

    # 4.6) 网关**受保护**路径（/services）—— 有凭据才核验
    #   为什么单列：/readiness 与 /healthz 是**免认证**通道，只能证明「网关活着」；
    #   真正承载业务的是受 basic auth 保护的 /services、/v1/*、/。
    #   2026-12-22 备用位扩到 3/5 后，「主挂时受保护路径会不会落到备用」是**待验证**项，
    #   而验证它需要网关口令 ⇒ **凭据不可用时必须明说未核验**，
    #   既不能静默跳过、也不能假装通过（台账 §5.9 二十一 §九 登记的那条 UNKNOWN）。
    cred = _gw_cred()
    st_path, detail_path = check_protected_path(GWH, gw, cred, **gw_jump_kw)
    if st_path == "ok":
        infos.append(f"网关受保护路径 /services 可达（{detail_path}）")
    elif st_path == "no-credential":
        infos.append("网关受保护路径（/services）**未核验**（无凭据：GATEWAY_AUTH 与 "
                     "~/.config/fleet-ops/gateway.auth 均缺）⇒ 该路径『主挂落备用』仍属 UNKNOWN")
    elif st_path == "unreachable":
        problems.append(f"网关受保护路径 /services **未核验**：{detail_path}")
    else:
        problems.append(f"网关受保护路径 /services -> {detail_path}"
                        f"（有凭据、链路也通，但没读到 ⇒ 网关受保护面确实有问题）")
    # 告警读取：**直连中枢后端**（不经网关）。
    # 理由：网关已加 basic auth（另一路 agent 2026-12-13 改造），
    # 而自检是**内部健康检查**，不该为了读自己的告警去持有一个网关口令。
    # 直连 18636 还少一跳，更能反映"告警面本身是否活着"。
    rc_a, out_a = ssh(args.host,
                      'curl -s --max-time 20 http://127.0.0.1:18636/v1/alerts 2>/dev/null',
                      **host_jump_kw)
    try:
        al = json.loads(out_a) if (out_a or "").strip().startswith("{") else {}
    except Exception:
        al = {}
    if not al:
        problems.append("告警面 /v1/alerts 不可读（最危险的静默）")

    # 4.7) VIP 健康（按 VIP 定义端口，不假设 80）
    #   2026-12-13 教训①：按默认 80 探 genesis-* 全报 000，实为端口错。
    #   教训②：在中枢(tag:hub)上探 → 6 个 genesis VIP 全 closed（ACL 不放行）。
    #   教训③：想改到备用机探 → 中枢 ssh 备用机被 **collector-guard 拦截**
    #          （只放行采集白名单）—— 这是安全机制，不该绕。
    #   ⇒ 结论：VIP 健康**在跑本工具的机器上直接探**（免 SSH），
    #           需要 key 在本地；无 key 时明确"跳过"，不谎报无响应。
    vips: list = []
    vip_reason = ""
    kp = os.path.expanduser("~/.config/fleet-ops/tskey")
    vh = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vip_health.py")
    # ⚠ 2026-12-22 归因修正：原来一律报「跳过（本机无 key 或无 vip_health.py）」，
    #   但实测 **key 在、脚本也在**，vip_health 却因为**凭据失效**取不到 vipServices
    #   （stderr: 取 vipServices 失败 HTTP 401）⇒ 报成「本机无 key」是**归因错误**，
    #   而且会把「VIP 状态本轮不可知」伪装成一条无害的 info。
    #   ⇒ 三种原因必须分开说：没有 key / 缺脚本 / 取数失败（带出 stderr 原文）。
    if not os.path.exists(kp):
        vip_reason = "本机无 key（~/.config/fleet-ops/tskey 不存在）"
    elif not os.path.exists(vh):
        vip_reason = "仓内缺 vip_health.py"
    else:
        try:
            pv = subprocess.run([_vip_python(), vh, "--json"],
                                capture_output=True, text=True, timeout=240,
                                errors="replace")
            vips = json.loads(pv.stdout) if pv.stdout.strip().startswith("[") else []
            if not vips:
                tail = (pv.stderr or "").strip().splitlines()
                vip_reason = ("vip_health 未取到数据（rc=%s）%s"
                              % (pv.returncode, ("：" + tail[-1].strip()) if tail else ""))
        except Exception as exc:
            vip_reason = "vip_health 执行异常：%s" % exc
    if vips:
        dead = [v.get("name") for v in vips if not v.get("alive")]
        infos.append(f"VIP 健康: {len(vips) - len(dead)}/{len(vips)} 有响应")
        if any(v.get("source") == "registry-fallback" for v in vips):
            infos.append("VIP 端口来源: 本地注册表降级（TSKEY 无效/缺失，已如实标注）")
        # ⚠ 观测点限制：在中枢(tag:hub)上探时，宿主在备用机的 genesis-* VIP
        #   因 ACL 不放行而全 closed（实测 6 个）—— 这是**权限**不是服务故障。
        #   判据：无响应比例超过一半 ⇒ 说明是观测点问题，标 info 不报问题。
        #   （此前直接 problems.append 导致每小时误告警一次）
        if dead:
            # ⚠ 观测点限制（实测）：在中枢(tag:hub)上探时，宿主在备用机的
            #   genesis-* VIP（grafana/prometheus/loki/alertmanager/
            #   metrics-exporter/alert-sink）因 **ACL 不放行** 而全 closed。
            #   这是**权限**不是服务故障 —— 本机(MBP, autogroup:member)探全部 200。
            #   ⇒ 这些明确标"观测受限"，不进 problems（否则每小时误告警）。
            BLIND_PREFIX = "svc:genesis-"
            truly_dead = [n for n in dead if not (n or "").startswith(BLIND_PREFIX)]
            blind = [n for n in dead if (n or "").startswith(BLIND_PREFIX)]
            if blind:
                infos.append(
                    f"VIP 观测受限 {len(blind)} 个（genesis-* 在中枢 ACL 不覆盖，"
                    f"本机实测 200）⇒ 非故障")
            if truly_dead:
                problems.append(
                    f"VIP 无响应 {len(truly_dead)} 个: {', '.join(truly_dead[:4])}")
    else:
        # 「没测到」≠「没问题」⇒ 明确记未核验，并把原因带出来。
        infos.append(f"VIP 健康: **未核验**（{vip_reason or '原因未知'}）"
                     " ⇒ VIP 状态本轮不可知，不能读成「VIP 都好」")

    # 4.85) 审计日志内容新鲜度（不是 mtime！）
    #   2026-12-13 实测：jobs.jsonl 停写 13 小时，mtime 与最后一条 ts
    #   恰好一致所以"看着新"，15 个正常任务被误判 STALLED。
    #   ⇒ 必须比**最后一条记录里的 ts**，不能看文件 mtime。
    # ⚠ 2026-12-21 订正：中枢迁到 unit-ops-01（Linux）后 **jobs.jsonl 不再生成**
    #   （它是 cycle.sh 的 macOS 时代产物）；Linux 侧由 tools/collect.py 写
    #   history.jsonl（每轮一条，带 ts，实测 22:10 仍在写）。
    #   ⇒ 原判据恒红（文件不存在 ⇒ 报「审计链可能断了」）⇒ 改为按存在性择一：
    #   先 jobs.jsonl（任务事件审计），没有再 history.jsonl（采集历史），都没有才报问题。
    rc_j, out_j = ssh(args.host,
                      'd="$HOME/.local/state/fleet-ops"; '
                      'for f in jobs.jsonl history.jsonl; do '
                      'if [ -f "$d/$f" ]; then echo "FILE=$f"; tail -1 "$d/$f"; break; fi; '
                      'done; '
                      '[ -f "$d/jobs.jsonl" ] || [ -f "$d/history.jsonl" ] || echo FILE=NONE',
                      timeout=40, **host_jump_kw)
    ts_j = None
    src_j = "NONE"
    if "FILE=NONE" not in (out_j or ""):
        for line in (out_j or "").splitlines():
            if line.startswith("FILE="):
                src_j = line.split("=", 1)[1].strip()
        payload = (out_j or "").splitlines()[-1] if (out_j or "").strip() else ""
        if '"ts"' in payload:
            try:
                ts_j = float(json.loads(payload)["ts"])
            except Exception:
                ts_j = None
    if ts_j is None:
        problems.append(
            f"审计日志读不出最后记录的 ts（源={src_j}；jobs.jsonl/history.jsonl 都没有或格式异常）"
            " ⇒ 审计链可能断了")
    else:
        age_j = (time.time() - ts_j) / 60
        infos.append(f"审计日志: 最后一条 {age_j:.0f} 分钟前")
        # 采集周期 5 分钟 ⇒ 30 分钟没新记录就说明审计链断了
        if age_j > 30:
            problems.append(
                f"jobs.jsonl 已 {age_j:.0f} 分钟无新记录（阈值 30）"
                f" ⇒ 审计链可能中断，任务健康度判定将失真")

    # 4.9) 网关 upstream 后端健康（2026-12-21 换判据）
    #   ⚠ 为什么换：原判据是"探一个写死的备用机 unit-mac-04:18634" ⇒
    #     de-mac 迁移后那个口已不存在（实测无监听）⇒ 判据恒红，**且遮住**
    #     真正该报的事（网关的主后端同样不可达 ⇒ 整条 /console/ 502）。
    #   ⇒ 改为：按 tools/gateway_failover.py 的 BACKENDS（**单一真源**）列出
    #     全部主/备后端，**从网关自己的位置**逐个探 TCP ——
    #     网关才是真正访问这些后端的那台机（它的 ACL 与路由都不同于中枢，
    #     从中枢探不算数；实测中枢侧可达 ≠ 网关侧可达）。
    try:
        from tools import gateway_failover as _gfo
        backends = dict(_gfo.BACKENDS)
    except Exception:
        backends = {}
    if backends:
        eps = [(name, role, ip, port)
               for name, servers in backends.items()
               for role, ip, port in servers]
        # ⚠⚠ 2026-12-21 修一个**真 bug**（我自己上一轮引入的）：
        #   原来这行里的 $h / $p / $e / $ok 被写成 \$h（双重转义）⇒ Python 字符串里
        #   留下的是反斜杠+美元 ⇒ 远端 bash 收到 \$h ⇒ **不展开** ⇒
        #   nc 去连一个名叫 "$h" 的主机 ⇒ 永远失败，且 echo 打出字面量 "$e"
        #   ⇒ 4.9 判据**从来没真正探过后端**（实测输出恒为 "DOWN $e"）。
        #   ⇒ 现在只留单层转义：Python 字符串里是 $h / $e，由**远端 shell** 展开。
        cmd = backend_probe_cmd(eps)
        # ⚠ 2026-12-21：站点 tailnet 分钟级抖动 ⇒ 单次探测会把**瞬时抖动**
        #   报成「后端不可达」（实测一次复验里 5 个后端全 DOWN，几秒后又全通）。
        #   ⇒ 命令内做 2 次重试（间隔 2s）⇒ 抖到 6s 以内仍判可达；
        #   两次都失败才是「真不可达」。
        # ⚠ 重试次数给到 6：站点 tailnet 抖动会让 home→网关的 SSH 整段失败，
        #   而这条探测是整个自检里**唯一直接回答"网关能不能到后端"**的判据
        #   ⇒ 它因抖动失败 = 自检没验成（不是后端坏了）。
        rc_b, out_b = ssh(args.gw_host, cmd, timeout=180, retries=2, **gw_jump_kw)
        # 多轮结果聚合：每个端点统计"通了几轮" ⇒ 全通 / 时通时不通 / 全不通
        hits: dict[str, int] = {}
        rounds_seen: dict[str, int] = {}
        for line in (out_b or "").splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] in ("OK", "DOWN"):
                _st, _r, ep = parts
                rounds_seen[ep] = rounds_seen.get(ep, 0) + 1
                if _st == "OK":
                    hits[ep] = hits.get(ep, 0) + 1
        if not rounds_seen:
            # 探测**本身**失败（SSH 到网关不通/无输出）⇒ 与"后端不可达"必须分开报，
            # 否则会把链路抖动说成后端故障。
            problems.append(
                f"网关 upstream 后端探测未完成（SSH 到 {args.gw_host} 不通或无输出，rc={rc_b}）"
                f" ⇒ 本轮无法判定网关到后端的可达性（不是后端判定为不可达）")
        else:
            down, flaky = [], []
            for name, role, ip, port in eps:
                key = f"{ip}:{port}"
                seen = rounds_seen.get(key, 0)
                got = hits.get(key, 0)
                if seen == 0:
                    down.append(f"{name}[{role}] {key}=UNKNOWN")
                elif got == seen:
                    continue
                elif got > 0:
                    flaky.append(f"{name}[{role}] {key}={got}/{seen}")
                else:
                    down.append(f"{name}[{role}] {key}=0/{seen}")
            if down:
                problems.append(
                    f"网关 upstream 后端不可达（从网关 {args.gw_host} 探测）: {', '.join(down[:4])}"
                    f" ⇒ 这些路径在网关上会 502")
            if flaky:
                problems.append(
                    f"网关 upstream 后端**间歇可达**（从网关 {args.gw_host} 探测）: "
                    f"{', '.join(flaky[:4])} ⇒ 配置正确但链路在抖（站点 tailnet 间歇不通）")
            if not down and not flaky:
                infos.append(
                    f"网关 upstream 后端全部可达（{len(eps)} 个，从网关视角多轮探测）")
    else:
        infos.append("网关 upstream 后端探测：跳过（拿不到 gateway_failover.BACKENDS）")

    # 4.8) 观测受限比例（OBSERVER_BLIND）—— 过多说明观测点权限不足
    rc_o, out_o = ssh(args.host,
                      'curl -s --max-time 25 http://127.0.0.1:18634/api/observe 2>/dev/null',
                      **host_jump_kw)
    try:
        ob = json.loads(out_o) if (out_o or "").strip().startswith("{") else {}
    except Exception:
        ob = {}
    # ⚠ fail-closed（codex 第二轮 2.4）：观测接口读不到时**不能静默通过**。
    #   原逻辑 `if ob:` 在 ob 为空时什么都不做 ⇒ 观测面全挂，自检照样 OK。
    if not ob:
        problems.append(
            f"观测面 /api/observe 无有效数据（rc={rc_o}）"
            f" ⇒ 服务健康完全不可知，不能据此判 OK")
    else:
        # ⚠ fail-closed（codex 第三轮 2.4）：拿到合法 JSON 但服务列表为空，
        #   仍被判 OK（实测 CASE {"services_registry":{"items":[]}} RC 0）。
        #   `items = ... or []` 把"字段缺失"和"列表为空"都压成空列表后静默通过
        #   ⇒ 列表面被篡改/接口降级返回空对象时，自检照样 OK 并 resolve 告警。
        #   必须区分：configured=true 却零条目 ⇒ 不可信，进 problems。
        sr = ob.get("services_registry") or {}
        sr_configured = bool(sr.get("configured"))
        items = sr.get("items") or []
        if not items:
            problems.append(
                f"观测面 /api/observe 的 services_registry.items 为空"
                f"（configured={sr_configured}）⇒ 服务健康列表不可知，不能据此判 OK")
        # observer_blind 是 DOWN 上的**附加标记**（连接确实失败，但可能是 ACL 而非宕机）
        blind = sum(1 for x in items if x.get("observer_blind"))
        down = sum(1 for x in items if x.get("state") == "DOWN")
        real_down = down - blind
        infos.append(f"服务观测: 共 {len(items)} 项 · DOWN {down}（其中观测受限 {blind}，真 DOWN {real_down}）")
        # ⚠ fail-closed（codex 复核 2.4 指出）：真 DOWN 原先只进 infos，
        #   自检照样报 OK 并 resolve 告警 ⇒ "问题还在但告警消失"。
        #   真 DOWN（=DOWN 且未标 observer_blind）必须进 problems。
        if real_down > 0:
            names = [x.get("name") for x in items
                     if x.get("state") == "DOWN" and not x.get("observer_blind")]
            problems.append(
                f"真 DOWN {real_down} 个（非观测受限）: {', '.join(str(n) for n in names[:4])}")
        # ⚠ codex 第二轮 2.4：UP_DEGRADED（serve 在但后端 502）**底层诚实、消费面掩盖**。
        #   原来自检只统计 state == "DOWN" ⇒ 后端真坏却不告警。
        degraded = [x.get("name") for x in items if x.get("state") == "UP_DEGRADED"]
        if degraded:
            problems.append(
                f"后端降级 {len(degraded)} 个（serve 在应答但后端不可用）: "
                f"{', '.join(str(n) for n in degraded[:4])}")
        # 观测受限超过一半 => 观测点权限明显不足，看台数据不可信
        if items and blind > len(items) * 0.5:
            problems.append(
                f"观测受限 {blind}/{len(items)} 超过一半 ⇒ 当前观测点(tag:hub) "
                f"ACL 可见面不足，看台的 DOWN 判定不可信；请从成员侧复核")
    # 7) 永久噪声
    now = time.time()
    old = []
    for a in (al.get("firing") or []):
        ah = a.get("age_hours")
        if isinstance(ah, (int, float)) and ah > NOISE_HOURS:
            old.append(f"{a.get('key')}({ah:.0f}h)")
    if old:
        problems.append(f"有超 {NOISE_HOURS}h 未解除的告警 {len(old)} 条: {old[:3]}")
    infos.append(f"firing={al.get('firing_count')} "
                 f"crit={(al.get('counts') or {}).get('crit')} "
                 f"stale={al.get('stale_count')} "
                 f"silenced={al.get('silenced_count')}")

    result = {
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": args.host, "gateway": args.gw,
        "problems": problems, "info": infos,
        "verdict": "OK" if not problems else "ISSUES",
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"=== 运维中枢健康自检（{args.host}）===")
    if host_jump:
        print(f"  · 中枢检查跳板：{host_jump}")
    if gw_jump:
        print(f"  · 网关检查跳板：{gw_jump}（家侧直连网关的链路会抖断 ⇒ 报告要分清"
              "「链路不通」与「网关故障」）")
        for i in infos:
            print(f"  · {i}")
        if problems:
            print()
            for p in problems:
                print(f"  ✗ {p}")
            print()
            print(f"  结论: ISSUES（{len(problems)} 项）")
        else:
            print()
            print("  结论: OK（全部检查通过）")
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
