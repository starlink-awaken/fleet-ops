#!/usr/bin/env python3
"""给网关加 upstream 主备故障转移（F4 控制面接管）。

## 为什么需要
2026-12-13 实测：Tailscale VIP `svc:ops-console` 已有 2 个宿主且均 approved:auto，
但 kill 中枢后 **VIP 持续 502**（12s+）直到看门狗把中枢拉起
⇒ **VIP 多宿主 ≠ 故障切换**。
所以主备切换只能自己在网关层做 —— 网关是本轨完全控制的一层。

## 可行性（实测）
网关能到的后端：
  中枢 100.93.88.38:18634  OPEN（ops-console 绑 tailnet IP）
  中枢 100.93.88.38:3000   OPEN（hawkui）
  备用机 **18634/3000 只绑 127.0.0.1 ⇒ 直连 closed**，
        但 **:80 OPEN**（tailscale serve 在 80 上按 Host 路由）
  ⇒ 备用机必须走 `http://100.106.3.109:80` + 正确 Host 头

## 边界（诚实）
- 只有 **hawkui(3000) + ops-console(18634)** 在两个后端都有
- observatory(18633)/services-api(18636)/hub(18637) **只有中枢有** ⇒ 这些不做主备
- nginx 的 `max_fails`/`fail_timeout` 是**被动**健康检查：要等真实请求失败才切换
- 这是**降级**手段，不替代 F4 完整接管（后者还要求数据面一致 + 人工演练）

## 用法
    python3 tools/gateway_failover.py --check     # 只检查，不改
    python3 tools/gateway_failover.py --render    # 输出新配置到 stdout
    python3 tools/gateway_failover.py --apply     # 写远端 + nginx -t + reload
"""
from __future__ import annotations

import argparse
import subprocess
import sys

GW_HOST = "ops@100.127.82.84"
CONF = "/etc/nginx/conf.d/fleet-gateway.conf"

# 中枢后端（主）
HUB = "100.93.88.38"
# 备用机后端（备）—— 必须走 :80，因为 3000/18634 只绑回环
STB = "100.106.3.109"

UPSTREAMS = '''
# ── 主备 upstream（2026-12-13 加，F4 控制面）────────────────────
# 为什么用 upstream 而不是 VIP：实测 Tailscale VIP 多宿主不做故障切换
# （kill 中枢后持续 502）。nginx 的 max_fails/fail_timeout 是被动检查，
# 有真实请求失败即摘除该后端、fail_timeout 后自动探回。
upstream ops_console_be {
    server %(hub)s:18634 max_fails=2 fail_timeout=30s;
    server %(stb)s:80     max_fails=2 fail_timeout=30s backup;
    keepalive 8;
}
upstream hawkui_be {
    server %(hub)s:3000 max_fails=2 fail_timeout=30s;
    server %(stb)s:80   max_fails=2 fail_timeout=30s backup;
    keepalive 8;
}
''' % {"hub": HUB, "stb": STB}


def ssh(cmd: str, timeout: int = 30) -> tuple[int, str, str]:
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12", GW_HOST, cmd],
        capture_output=True, text=True, timeout=timeout, errors="replace",
    )
    return p.returncode, p.stdout, p.stderr


def read_conf() -> str:
    rc, out, err = ssh(f"sudo cat {CONF} 2>/dev/null || cat {CONF} 2>/dev/null")
    if rc != 0 or not out.strip():
        raise SystemExit(f"读不到网关配置: {err[:200]}")
    return out


def check(conf: str) -> dict:
    """不动配置，只报告现状与可做性。"""
    return {
        "has_upstream": "upstream ops_console_be" in conf,
        "has_console_location": "location /console/" in conf,
        "has_hawkui_location": "location /hawkui/" in conf,
        "console_points_to_hub": "proxy_pass http://%s:18634/" % HUB in conf,
        "hawkui_points_to_hub": "proxy_pass http://%s:3000/" % HUB in conf,
    }


def render(conf: str) -> str:
    """把两个 location 的 proxy_pass 改成 upstream，并插入 upstream 块。"""
    if "upstream ops_console_be" in conf:
        return conf

    new = conf
    # 1) 在 http {} 内最前面插 upstream。找第一个 "server {" 之前插。
    idx = new.find("    server {")
    if idx < 0:
        idx = new.find("server {")
    if idx < 0:
        raise SystemExit("配置里找不到 server 块，拒绝改")
    indent = "    " if new[idx:idx + 4] == "    " else ""
    block = "\n".join(
        (indent + ln) if ln.strip() else ln for ln in UPSTREAMS.splitlines()
    )
    new = new[:idx] + block + "\n\n" + new[idx:]

    # 2) 两个 location 改成走 upstream
    new = new.replace(
        f"proxy_pass http://{HUB}:18634/;", "proxy_pass http://ops_console_be/;", 1)
    new = new.replace(
        f"proxy_pass http://{HUB}:3000/;", "proxy_pass http://hawkui_be/;", 1)
    return new


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    conf = read_conf()
    st = check(conf)
    print("=== 网关主备现状 ===")
    for k, v in st.items():
        print(f"  {k:<28} {'是' if v else '否'}")

    if args.check or not (args.render or args.apply):
        print()
        print("可做: hawkui + ops-console（备用机两者都有）")
        print("不做: observatory/services-api/hub（只有中枢有）")
        return 0

    new = render(conf)
    if new == conf:
        print("\n已配置过 upstream，无需再改")
        return 0

    if args.render:
        sys.stdout.write(new)
        return 0

    # --apply：写远端临时文件 → 语法检查 → 原子替换 → reload
    print("\n=== 应用到网关 ===")
    tmp = "/tmp/fleet-gateway.conf.failover"
    ssh(f"cat > {tmp} <<'NGINXEOF'\n{new}\nNGINXEOF", timeout=40)
    rc, out, err = ssh(
        f"sudo cp {tmp} {CONF} && sudo nginx -t 2>&1", timeout=60)
    print("  nginx -t:", (out or err).strip()[:300])
    if rc != 0 or "test is successful" not in (out + err):
        print("  ✗ 语法检查失败，回滚")
        ssh(f"sudo cp /tmp/gw-backup-*.conf {CONF} 2>/dev/null; sudo nginx -t 2>&1",
            timeout=40)
        return 1
    rc, out, err = ssh("sudo systemctl reload nginx 2>&1 && echo RELOADED", timeout=40)
    print("  reload:", (out or err).strip()[:120])
    return 0 if "RELOADED" in out else 1


if __name__ == "__main__":
    raise SystemExit(main())
