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
  备用机 **18634 已改绑 tailnet IP**（系统 python3 + 防火墙白名单）
  ⇒ 网关可直连 `http://100.106.3.109:18634`
  ⚠ 3000(hawkui) 仍只绑回环 ⇒ **hawkui 暂不做主备**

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
    # 主：中枢（绑 tailnet IP）
    server %(hub)s:18634 max_fails=2 fail_timeout=30s;
    # 备：unit-mac-04（系统 python3 在防火墙白名单内，绑 tailnet IP）
    # backup = 平时不接流量，只有主全挂才用
    server %(stb)s:18634 max_fails=2 fail_timeout=30s backup;
}
# 2026-12-14：hawkui 主备已可用 —— 备用机跑在 **3001**（3000 被 Grafana 占），
# 并在 ACL 的 `tag:net → tag:hub` 里加了 `tcp:3001`（实测网关可直连 200）。
upstream hawkui_be {
    server %(hub)s:3000 max_fails=2 fail_timeout=30s;
    server %(stb)s:3001 max_fails=2 fail_timeout=30s backup;
}
# 2026-12-14：observatory **必须走 serve**（代码硬编码只绑回环，是安全设计）。
# 难点：serve 只认**自己节点的名字** ⇒ 主备需要**不同的 Host**。
# 解法：proxy_intercept_errors + error_page 到命名 location 换 Host 重试
#      （实测：只配 upstream 不配 proxy_intercept_errors 会一直回 404，
#        backup 永不启用 —— 因为上游的 404 被当成正常响应）。
upstream observatory_be {
    server %(hub)s:18633 max_fails=2 fail_timeout=30s;
    server %(stb)s:18633 max_fails=2 fail_timeout=30s backup;
}
#
# 2026-12-14 新增：services-api / fleet-hub 已部署到备用机（系统 python3 + 绑 tailnet IP）
upstream services_api_be {
    server %(hub)s:18636 max_fails=2 fail_timeout=30s;
    server %(stb)s:18636 max_fails=2 fail_timeout=30s backup;
}
upstream fleet_hub_be {
    server %(hub)s:18637 max_fails=2 fail_timeout=30s;
    server %(stb)s:18637 max_fails=2 fail_timeout=30s backup;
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


def _ensure_upstreams(conf: str) -> str:
    """幂等补入所有 upstream 块（已有则不重复插）。"""
    missing = [blk for name, blk in _upstream_blocks() if name not in conf]
    if not missing:
        return conf
    idx = conf.find("    server {")
    if idx < 0:
        idx = conf.find("server {")
    if idx < 0:
        return conf
    indent = "    " if conf[idx:idx + 4] == "    " else ""
    block = "\n".join(
        (indent + ln) if ln.strip() else ln
        for ln in "\n".join(missing).splitlines())
    return conf[:idx] + block + "\n\n" + conf[idx:]


def _upstream_blocks():
    """返回 [(upstream 名, 文本)]，供幂等检查。"""
    import re as _re
    for m in _re.finditer(r"^upstream (\w+) \{", UPSTREAMS, _re.M):
        name = m.group(1)
        start = m.start()
        # 找该块结尾
        depth, i = 0, m.end() - 1
        while i < len(UPSTREAMS):
            if UPSTREAMS[i] == "{":
                depth += 1
            elif UPSTREAMS[i] == "}":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        yield name, UPSTREAMS[start:i]


def _rewrite_locations(conf: str) -> str:
    """把硬编码后端改为走 upstream；主动切换指令**幂等**（每 location 至多一份）。

    实现要点（踩过两次坑）：
    1 不能用 `pat.sub(func)` + `head[:m.start()]` 拼接 —— 那会让每个匹配
      重建整份文本，多次匹配就**指数级重复**（实测 location 从 15 变 134）。
    2 必须**逐行**处理：见到 proxy_pass 就改后端名，并确保该 location
       内已有 NEXT 三行（缺哪行补哪行）。
    """
    import re as _re

    NEXT = {
        "proxy_next_upstream": "        proxy_next_upstream error timeout "
                               "http_502 http_503 http_504;",
        "proxy_next_upstream_tries": "        proxy_next_upstream_tries 2;",
        "proxy_connect_timeout": "        proxy_connect_timeout 3s;",
    }
    PATS = [
        (_re.compile(r"proxy_pass http://[\d.]+:18634(/[\w/-]*)?;"), "ops_console_be"),
        (_re.compile(r"proxy_pass http://[\d.]+:18636(/[\w/-]*)?;"), "services_api_be"),
        (_re.compile(r"proxy_pass http://[\d.]+:18637(/[\w/-]*)?;"), "fleet_hub_be"),
        (_re.compile(r"proxy_pass http://[\d.]+:3000(/[\w/-]*)?;"), "hawkui_be"),
        (_re.compile(r"proxy_pass http://[\d.]+:18633(/[\w/-]*)?;"), "observatory_be"),
    ]

    def block_start(idx: int) -> int:
        for j in range(idx, -1, -1):
            if "location " in lines[j]:
                return j
        return 0

    def in_named_location(idx: int) -> bool:
        """是否位于 `location @xxx`（命名 location）内 —— 那些**不能改**。

        为什么：@observatory_standby 里的 `proxy_pass http://<备用机>:18633`
        是**故意硬编码**的（它就是要直连备用机并换 Host）。
        若被通用改写逻辑替换成 upstream，就会自我循环、且非幂等。
        """
        j = block_start(idx)
        return "@" in lines[j]

    lines = conf.splitlines(keepends=True)
    # 找出所有需要改的行及其所属 location 的起始行
    targets = []
    for i, ln in enumerate(lines):
        for pat, up in PATS:
            m = pat.search(ln)
            if m:
                if in_named_location(i):   # 命名 location 保持硬编码
                    break
                targets.append((i, up, m.group(1) or ""))
                break

    if not targets:
        return conf

    # 每个 target 往上找最近的 "location" 行；若无则整个文件起点


    out_lines = list(lines)
    # 逆序处理，避免行号漂移
    for i, up, path in sorted(targets, key=lambda x: -x[0]):
        bs = block_start(i)
        block = "".join(out_lines[bs:i])
        indent = " " * (len(out_lines[i]) - len(out_lines[i].lstrip()))
        # 该块缺失的 NEXT 行（按顺序补在 proxy_pass 之前）
        missing = [v for k, v in NEXT.items() if k not in block]
        # observatory 特殊：serve 只认自己节点名 ⇒ 用 error_page 换 Host 重试
        if up == "observatory_be" and "proxy_intercept_errors" not in block:
            missing.insert(0, "        proxy_intercept_errors on;")
            missing.insert(1, "        error_page 404 421 502 503 = @observatory_standby;")
        new_pass = f"{indent}proxy_pass http://{up}{path};"
        out_lines[i] = new_pass + ("\n" if out_lines[i].endswith("\n") else "")
        if missing:
            ins = "\n".join(missing) + "\n"
            out_lines.insert(i, ins)
    return "".join(out_lines)


def _add_obs_standby(conf: str) -> str:
    """补 @observatory_standby 命名 location（幂等）。

    为什么需要：observatory 的 serve **只认自己节点的名字**
    （主 unit-mac-03 / 备 unit-mac-04）⇒ upstream 无法对两端设同一 Host。
    解法：主路径用中枢 Host；上游返回 404/421/502/503 时
    `error_page` 转到此命名 location，**换备用机的 Host** 重试。
    ⇒ 不改 observatory 代码，也不破坏它「只绑回环」的安全设计。

    ⚠ 命名 location **必须位于 server 层级**，不能在其它 location 内部
    （实测：插错层级 ⇒ nginx -t 报
     `named location "@x" can be on the server level only`）。
    """
    if "location @observatory_standby" in conf:
        # 已存在时也要确保里面有 auth_basic off（幂等补丁）：
        # 命名 location 继承 server 级 auth ⇒ 不关会导致"主挂后跳过来变 401"。
        import re as _re
        if _re.search(r"location @observatory_standby \{[^}]*auth_basic off", conf):
            return conf
        return _re.sub(
            r"(location @observatory_standby \{)",
            r"\1\n        auth_basic off;", conf, count=1)
    import re as _re

    block = (
        "\n    location @observatory_standby {\n"
        "        # ⚠ 命名 location 继承 server 级 auth_basic；\n"
        "        #   error_page 跳过来后若再弹 401，用户看到的是 401 不是内容\n"
        "        #   （实测踩到）。必须显式关。\n"
        "        auth_basic off;\n"
        "        # 备用机 serve 只认它自己的节点名 ⇒ 这里换 Host\n"
        "        proxy_set_header Host unit-mac-04.starling-lungfish.ts.net;\n"
        "        proxy_connect_timeout 3s;\n"
        "        proxy_read_timeout 30s;\n"
                "        rewrite ^/observatory/(.*)$ /$1 break;\n"
        "        proxy_pass http://%(stb)s:18633;\n"
        "    }\n" % {"stb": STB}
    )
    # 找 /observatory/ location 的**所属 server 块**结尾，插在它前面。
    m = _re.search(r"( +)location /observatory/ ", conf)
    if not m:
        return conf
    # 从 /observatory/ 往前找 server {
    sstart = conf.rfind("server {", 0, m.start())
    if sstart < 0:
        return conf
    # 从 sstart 往后做括号配平，找到该 server 块的结束
    depth = 0
    i = sstart
    while i < len(conf):
        ch = conf[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                # conf[i] 是 server 块的右花括号；插在它之前
                return conf[:i] + block + conf[i:]
        i += 1
    return conf


def _add_probe(conf: str) -> str:
    """补 /console-health 免 auth 探活端点（幂等）。

    为什么必须：生产 /console/ 有 basic auth，复核者与我们都无密码
    ⇒ codex 2.2 判定「生产网关切换没有端到端证据」。
    该端点只回后端 healthz，不含业务数据，可安全免 auth。
    """
    # ⚠ 不能在这里"两个都在就返回" —— 那样会跳过下面「更新已存在的
    #   observatory-health」逻辑（实测：改了模板却怎么都写不进生产）。
    # 幂等由下方"缺失才加 / 存在则校正"的分支保证。
    probe = (
        "\n    # 主备探活（2026-12-14 加）：免 auth，走**同一 upstream**，\n"
        "    # 用于端到端验证「主挂时是否真的切到备用」。只回后端标识，不含任何数据。\n"
        "    location = /console-health {\n"
        "        auth_basic off;\n"
        "        limit_except GET { deny all; }\n"
        "        proxy_pass_request_body off;\n"
        # 后端有 Host 白名单：不带 Host 一律 404（实测中枢/备用都是）
        "        proxy_set_header Host unit-mac-03.starling-lungfish.ts.net;\n"
        "        proxy_next_upstream error timeout http_502 http_503 http_504;\n"
        "        proxy_next_upstream_tries 2;\n"
        "        proxy_connect_timeout 3s;\n"
        "        proxy_pass http://ops_console_be/;\n"  # 用 / 不用 /healthz：中枢 ops-console 没有 healthz（404）
        "        add_header X-Gateway-Probe 'console' always;\n"
        "    }\n"
    )
    # 锚点必须是 **8443 块内**的位置（生产 /console/ 在 8443 块）
    #   /readiness 是 8443 块里已有的免 auth 端点 ⇒ 插在它前面
    probe2 = (
        "\n    # observatory 探活（免 auth；**直接探备用机** —— 只回答"
        "『备用是否可用』，不参与 /observatory/ 的自动切换判定）\n"
        "    location = /observatory-health {\n"
        "        auth_basic off;\n"
        "        limit_except GET { deny all; }\n"
        "        proxy_pass_request_body off;\n"
        "        proxy_set_header Host unit-mac-04.starling-lungfish.ts.net;\n"
        "        proxy_connect_timeout 3s;\n"
        "        proxy_pass http://%(stb)s:18633/world.html;\n"
        "    }\n"
    ) % {"stb": STB}
    # ⚠ 只在**缺失**时追加对应探活（否则会重复插 /console-health ⇒
    #   nginx -t 报 "duplicate location"）。
    add = ""
    if "location = /console-health" not in conf:
        add += probe
    if "location = /observatory-health" not in conf:
        add += probe2
    else:
        # 已存在：若还是老的 observations_be 版本，替换为「直连备用机」版
        import re as _re
        # ⚠ 不能用 `[^}]*` —— 块内 `limit_except GET { deny all; }` 自带 `}`
        #   会让匹配提前结束（实测）。用「到下一个顶层 }」的模式。
        m2 = _re.search(
            r"    location = /observatory-health \{.*?\n    \}", conf, _re.S)
        if m2 and "ops_console_be" not in m2.group(0):
            block2 = m2.group(0)
            if "observatory_be" in block2:
                fixed = (
                    "    location = /observatory-health {\n"
                    "        auth_basic off;\n"
                    "        limit_except GET { deny all; }\n"
                    "        proxy_pass_request_body off;\n"
                    "        proxy_set_header Host unit-mac-04.starling-lungfish.ts.net;\n"
                    "        proxy_connect_timeout 3s;\n"
                    "        proxy_pass http://%(stb)s:18633/world.html;\n"
                    "    }" % {"stb": STB}
                )
                conf = conf.replace(block2, fixed, 1)
                add = ""
    probe = add if add else ""
    if not probe:
        return conf
    for marker in ("    location = /readiness {", "    location /console/ {",
                   "    location /hawkui/"):
        if marker in conf:
            return conf.replace(marker, probe + "\n" + marker, 1)
    return conf


def render(conf: str) -> str:
    """把 /console/ 改成走 upstream 主备，并按需补 proxy_next_upstream。"""
    if "upstream ops_console_be" in conf:
        # upstream 已在：补可能缺的主动切换指令 + 探活端点（都幂等）
        out = conf
        if "proxy_next_upstream error timeout" not in out:
            out = out.replace(
            "proxy_pass http://ops_console_be/;",
            "proxy_next_upstream error timeout http_502 http_503 http_504;\n"
            "        proxy_next_upstream_tries 2;\n"
            "        proxy_connect_timeout 3s;\n"
            "        proxy_pass http://ops_console_be/;", 1)

        # 早返回也要补齐后来新增的 upstream 与 location 改写（幂等）
        out = _ensure_upstreams(out)
        out = _rewrite_locations(out)
        return _add_probe(_add_obs_standby(out))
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

    # 2) /console/ 改成走 upstream，并补**主动切换**指令
    #    ⚠ 实测教训：只配 backup 不配 proxy_next_upstream，主后端挂了仍持续 502。
    #    必须显式声明"遇到 error/超时/5xx 就试下一个"，并允许 2 次尝试，
    #    才能在用主失败后立刻落到 backup。
    new = new.replace(
        f"proxy_pass http://{HUB}:18634/;",
        "proxy_next_upstream error timeout http_502 http_503 http_504;\n"
        "        proxy_next_upstream_tries 2;\n"
        "        proxy_connect_timeout 3s;\n"
        "        proxy_pass http://ops_console_be/;", 1)

    # 3) 探活端点由 _add_probe 统一处理（见下）
    # hawkui **不改**：upstream 已移除，保持直连中枢
    # 4) services-api 六个路径 + fleet-hub 一处：改走各自 upstream 主备
    #    并补主动切换指令（与 /console/ 同口径：只配 backup 不配
    #    proxy_next_upstream 就永远不切，实测过）。
    import re as _re
    for pat, up in (
        (_re.compile(r"proxy_pass http://[\d.]+:18636(/[\w/-]*);"), "services_api_be"),
        (_re.compile(r"proxy_pass http://[\d.]+:18637;"), "fleet_hub_be"),
    ):
        def _sub(m, up=up):
            path = m.group(1) if m.groups() else ""
            return ("proxy_next_upstream error timeout http_502 http_503 http_504;\n"
                    "        proxy_next_upstream_tries 2;\n"
                    "        proxy_connect_timeout 3s;\n"
                    f"        proxy_pass http://{up}{path};")
        new = pat.sub(_sub, new)

    return _add_probe(_add_obs_standby(new))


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
        # upstream 与 location 都齐了；但可能缺 proxy_next_upstream
        # （实测：只配 backup 不配它就仍持续 502）
        if "proxy_next_upstream error timeout" not in conf:
            new = conf.replace(
                "proxy_pass http://ops_console_be/;",
                "proxy_next_upstream error timeout http_502 http_503 http_504;\n"
                "        proxy_next_upstream_tries 2;\n"
                "        proxy_connect_timeout 3s;\n"
                "        proxy_pass http://ops_console_be/;", 1)
            if new == conf:
                print("\n无需再改")
                return 0
        else:
            print("\n已完整（upstream + proxy_next_upstream 均在）")
            return 0

    if args.render:
        sys.stdout.write(new)
        return 0

    # --apply：走**既有 root timer 通道**，不需要交互 sudo。
    # 为什么：网关 ssh 进来是 ops 用户，sudo 需要 tty 密码（实测
    # "sudo: A terminal is required to authenticate"）。
    # 但系统里本来就有 `fleet-gateway-reload.timer`（每分钟）：
    #   读 ~/gateway/fleet-gateway.conf → nginx -t → 通过才 reload
    #   → 失败则回滚到 last-good，且**不 reload**
    # 这正是本轨需要的"部署安全闸"，且 ops 可写暂存文件 ⇒ 无需 root。
    print("\n=== 应用到网关（经 root timer 通道）===")
    staged = "/home/ops/gateway/fleet-gateway.conf"
    ssh(f"cat > {staged}.tmp <<'NGINXEOF'\n{new}\nNGINXEOF", timeout=60)
    rc, out, err = ssh(f"mv {staged}.tmp {staged} && ls -l {staged}", timeout=30)
    print("  已暂存:", (out or err).strip()[:120])
    if rc != 0:
        return 1
    print("  等待 timer 应用（最多 90s）...")
    import time
    for i in range(9):
        time.sleep(10)
        rc2, o2, _ = ssh(f"grep -c 'upstream ops_console_be' {CONF} 2>/dev/null || echo 0",
                         timeout=20)
        if (o2 or "").strip() not in ("0", ""):
            print(f"  ✓ 已应用（{(i + 1) * 10}s）")
            return 0
    print("  ⚠ 90s 内未见应用，请查 journalctl -u fleet-gateway-reload")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
