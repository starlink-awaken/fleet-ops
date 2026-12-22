#!/usr/bin/env python3
"""给网关加 upstream 主备故障转移（F4 控制面接管）。

## 为什么需要
2026-12-13 实测：Tailscale VIP `svc:ops-console` 已有 2 个宿主且均 approved:auto，
但 kill 中枢后 **VIP 持续 502**（12s+）直到看门狗把中枢拉起
⇒ **VIP 多宿主 ≠ 故障切换**。
所以主备切换只能自己在网关层做 —— 网关是本轨完全控制的一层。

## 后端拓扑（2026-12-22 按实测重写；真源 = BACKENDS 表）
中枢 = **unit-ops-01 / 100.111.221.105**（de-mac 迁移后六条中枢服务的唯一在役宿主）。
⚠ 旧主 unit-mac-03 (100.93.88.38) 的六旧实例 2026-12-18 已退役 ⇒ 继续指它 = 必然 502。
✅ 备用 = **unit-mac-04 (100.106.3.109) 上的三个备用实例**（2026-12-22 恢复并实测）：
  ops-console(18634) / services-api(18636) / fleet-hub(18637)
  —— 形态：绑**自己的 tailnet IP**（不是回环+serve）+ cron 监督（该机无免密 sudo、
  无 gui 域、用户域 LaunchAgent 在无 console 登录时不加载 ⇒ cron 是唯一无头可用的机制）。
  三个都是**只读面** ⇒ 挂 backup 不会产生写分歧。
  ⇒ BACKENDS 里这三条 upstream 各有一条 backup 行。
  ⚠ 另两个端口（3000 hawkui / 18633 观察台）**故意不挂 backup** ——
    逐条理由与实测见下方注释与 hosts/unit-mac-04/standby/README.md。
  ⚠ 备用实例绑的是**自己的 tailnet IP**（不是回环+serve）：
     网关的 Host 头是**主**后端节点名，而 tailscale serve 按 Host 路由
     ⇒ 走 serve 的话备用机会被判成「别的 Host」而 404。
     详见 hosts/unit-mac-04/standby/README.md。

## 机制要点（都是实测踩出来的）
- 后端清单的**唯一真源**是 BACKENDS：upstream 块、ops_selfcheck 的网关侧探测、
  契约测试三处共用同一份 ⇒ 不会再出现「网关指着已退役主机而无人发现」。
- `tailscale serve` **按 Host 路由**且**原样透传 Host** ⇒
  Host 头必须是 serve 注册时用的节点 FQDN（unit-ops-01.starling-lungfish.ts.net）；
  观察台还额外要求把该 FQDN 加进自己的 `--allow-host` 白名单（否则 421）。
- 网关**没有 MagicDNS**（systemd-resolved stub）⇒ upstream 只能写 tailnet IP。
- nginx 的 `max_fails`/`fail_timeout` 是**被动**健康检查：要等真实请求失败才切换；
  只配 backup 不配 `proxy_next_upstream` ⇒ 主后端挂了仍持续 502（实测）。

## 边界（诚实）
- 这是**降级**手段，不替代 F4 完整接管（后者还要求数据面一致 + 人工演练）
- 备用位空缺 ⇒ 当前**没有自动故障转移能力**（只有一条活路）

## 用法
    python3 tools/gateway_failover.py --check     # 只检查，不改
    python3 tools/gateway_failover.py --render    # 输出新配置到 stdout
    python3 tools/gateway_failover.py --apply     # 写远端 + nginx -t + reload
    python3 tools/gateway_failover.py --apply --gw-host ops@192.168.77.237
"""
from __future__ import annotations

import argparse
import subprocess
import sys

GW_HOST = "ops@100.127.82.84"
CONF = "/etc/nginx/conf.d/fleet-gateway.conf"

# ── 后端拓扑（2026-12-21 按实测重写）────────────────────────────────────
# 中枢后端（主）：de-mac 迁移收口后，六条中枢服务的**唯一在役宿主**是
# unit-ops-01（实测：6 个 systemd 单元 running，单元名自述 "migrated from Mac"；
# 127.0.0.1 上 3000/18633/18634/18636/18637/18690 全 LISTEN；台账 §5.9 十七）。
# ⚠ 旧值 100.93.88.38（unit-mac-03）的六旧实例已于 2026-12-18 14:53 退役
#   （实测该机已无 serve 配置、无相关监听）⇒ 继续指它 = 网关必然 502。
HUB = "100.111.221.105"
# tailscale 的 serve **按 Host 路由**，只认**自己节点的名字**
# ⇒ 代理到新中枢时 Host 头必须是 unit-ops-01（既不是旧名，也不是 VIP 名）。
HUB_HOST = "unit-ops-01"
OLD_HUB_HOST = "unit-mac-03"      # 迁移前的中枢节点名（Host 头订正用）
# 备用机后端（备）—— 2026-12-22 起该机有三个**实测活着**的只读备用实例：
#   18634 ops-console / 18636 services-api / 18637 fleet-hub。
#   该机其余两个端口（3000 hawkui / 18633 观察台）**故意不挂 backup**：
#     · 3000 hawkui：启动即每 45s SSH 扫全舰队采集 ⇒ 抖动 tailnet 上代价过大；
#     · 18633 观察台：代码与数据源都不在 fleet-ops 仓 ⇒ 跨机数据面必然不一致。
#   备用实例的部署与回滚：hosts/unit-mac-04/standby/README.md
STB = "100.106.3.109"
STB_HOST = "unit-mac-04"

# ── 单一真源：upstream 名 → [(角色, IP, 端口)] ─────────────────────────
# 为什么要有这张表：upstream 块、ops_selfcheck 的网关后端探测、契约测试
# 三处都要同一份后端清单；各写一份必然漂 —— 实测 2026-12-21：网关仍指着
# 已退役的 unit-mac-03，而仓内**没有任何检查**发现过这件事。
# ⚠ 备用位的现状（2026-12-21 21:5x 从**网关视角**逐口实测）：
#   unit-mac-04 (100.106.3.109)：
#     - 18633（观察台备用）：tailnet 端口**可连**，且 serve 按 Host 路由正确
#       （Host=unit-mac-04... → 502；其他 Host → 404）⇒ **路由在、应用不在**
#       ⇒ 502 ⇒ 备用**不可服务**（该机 launchd 批次 2026-12-18 已退役，
#         并发轨道正在重建 ops-console/services-api/fleet-hub，观察台不在批次内）
#     - 18634/18636/18637/3000/3001：端口**无监听**
#   ⇒⇒ 现在**没有任何可服务的备用实例** ⇒⇒ 五条 upstream 一律 primary-only。
#   ⚠ 探针口径（我自己踩的坑，写下来免得再犯）：Ubuntu 的 netcat-openbsd
#     **不支持 -G**（nc: invalid option -- 'G' ⇒ 非 0 退出 ⇒ 被误读成「端口关闭」，
#     一度误判 mac-04 六端口全死）⇒ 站点侧一律用 nc -z -w 3 或 bash /dev/tcp。
#   ⇒ 挂死 backup 不会让 failover 更快，只会让「有备用」的错觉持续
#     （本仓既定口径：不把计划/候选写成正式运行完成）。
#   ⇒ 并发轨道正在用 launchd 批次重建 mac-04 的 ops-console/services-api/
#     fleet-hub（**不含观察台**）；等那批实例**实测在监听**之后，
#     在这里加一行 ("backup", STB, 18634) 即可 ——
#     渲染、收敛、契约测试三处会自动跟上（BACKENDS 是唯一真源）。
# ✅ 2026-12-22 更新：ops-console(18634) 已在 unit-mac-04 上**实测恢复**
#   （实例形态：绑 100.106.3.109 的 tailnet IP + cron 监督，
#    见 hosts/unit-mac-04/standby/README.md）
#   ⇒ ops_console_be 挂上 backup 行；其余四条上游**仍 primary-only**
#     （该机 18636/18637/3000/18633 至今无监听 ⇒ 挂死备无意义）。
#   ⚠ 备用实例一旦停摆，BACKENDS 这行就变成死备 ⇒ ops_selfcheck 的 4.9
#     多轮探测会把它读出来（"时通时不通/全不通"），别把它当装饰。
BACKENDS = {
    # ✅ 2026-12-22：备用 = unit-mac-04 上的备用实例（**实测在监听**；
    #    形态 = 绑自己的 tailnet IP + cron 监督，见 hosts/unit-mac-04/standby/README.md）
    #    ⚠ 三个备用实例都是**只读面**（services-api 默认无 --allow-write；
    #      fleet-hub 只有 do_GET；ops-console 是只读聚合面）⇒ 挂 backup 不产生写分歧。
    "ops_console_be":  [("primary", HUB, 18634), ("backup", STB, 18634)],
    "services_api_be": [("primary", HUB, 18636), ("backup", STB, 18636)],
    "fleet_hub_be":    [("primary", HUB, 18637), ("backup", STB, 18637)],
    # ⚠ 这两条**故意保持 primary-only**（2026-12-22 逐条实测后的决定）：
    #   hawkui：启动即每 45s SSH 扫全舰队采集（observation_warm_loop）
    #           ⇒ 在分钟级抖动的 tailnet 上代价与副作用过大；
    #   observatory：代码（world_observatory 包）与数据源（genesis-ops 工作区）
    #           都不在 fleet-ops 仓，mac-04 上没有工作区副本
    #           ⇒ 跨机数据面必然不一致（空/陈旧）⇒ 假绿比没备用更危险。
    "hawkui_be":       [("primary", HUB, 3000)],
    "observatory_be":  [("primary", HUB, 18633)],
}

# 每个 upstream 的 why（渲染时写进配置 ⇒ 配置本身要能自解释）
_UPSTREAM_WHY = {
    "ops_console_be": "运维台（控制面，F4 的接管目标）",
    "services_api_be": "服务管理 API（/v1/services、/v1/alerts 等六条路径）",
    "fleet_hub_be": "舰队导航门户（网关根路径 /）",
    "hawkui_be": "HawkUI 面板",
    "observatory_be": "世界观察台（只读；serve 按 Host 路由 ⇒ Host 必须是本节点 FQDN）",
}


def _render_upstreams() -> str:
    """由 BACKENDS 渲染 upstream 块 —— 模板与机器可读表不可能各写一份。"""
    blocks = []
    for name, servers in BACKENDS.items():
        lines = ["upstream %s {" % name, "    # %s" % _UPSTREAM_WHY.get(name, "")]
        for role, ip, port in servers:
            if role == "backup":
                lines.append("    # 备：%s（%s）" % (STB_HOST, ip))
                lines.append("    # backup = 平时不接流量，只有主全挂才用")
                lines.append("    server %s:%d max_fails=2 fail_timeout=30s backup;" % (ip, port))
            else:
                lines.append("    # 主：中枢 %s（%s）" % (HUB_HOST, ip))
                lines.append("    server %s:%d max_fails=2 fail_timeout=30s;" % (ip, port))
        lines.append("}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


UPSTREAMS = (
    "\n# ── 主备 upstream（F4 控制面）────────────────────────────────\n"
    "# 为什么用 upstream 而不是 VIP：实测 Tailscale VIP 多宿主不做故障切换\n"
    "# （kill 中枢后持续 502）。nginx 的 max_fails/fail_timeout 是被动检查，\n"
    "# 有真实请求失败即摘除该后端、fail_timeout 后自动探回。\n"
    "# ⚠ 后端清单的**单一真源**是 BACKENDS（见上）⇒ 改后端只改那张表。\n"
    + _render_upstreams() + "\n"
)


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
    """把配置里的 upstream 块**收敛到 BACKENDS 声明的拓扑**（存在即替换，不只补缺）。

    ⚠ 2026-12-21 订正：原实现只在 upstream **名字缺失**时插入 ⇒ 后端 IP 换了
      也不会更新已存在的块（实测：网关仍指着已退役的 unit-mac-03，而工具报
      「已完整」）⇒ 改为按 BACKENDS 渲染结果**替换**同名块。
    """
    import re as _re
    for name, blk in _upstream_blocks():
        pattern = _re.compile(r"^upstream %s \{.*?^\}\n" % _re.escape(name), _re.S | _re.M)
        if pattern.search(conf):
            conf = pattern.sub(lambda _m, b=blk: b + "\n", conf, count=1)
            continue
        idx = conf.find("server {")
        if idx < 0:
            return conf
        block = "\n".join(blk.splitlines())
        conf = conf[:idx] + block + "\n\n" + conf[idx:]
    return conf


def _rewrite_hosts(conf: str) -> str:
    """把主后端的 Host 头从迁移前的中枢节点名换成新中枢的 serve 注册名。

    为什么必须：tailscale 的 serve **按 Host 路由** ⇒ Host 头必须与 serve 注册时
    的名字一致（拿旧名 unit-mac-03 配新 IP ⇒ 直接 404，不是 502）。
    ⚠ 只改主后端；命名 location @observatory_standby 用的是**备用机**的名字
      （unit-mac-04），必须原样保留 ⇒ 故按完整的 "Host <name>." 前缀替换。
    """
    return conf.replace("Host %s.starling-lungfish.ts.net" % OLD_HUB_HOST,
                        "Host %s.starling-lungfish.ts.net" % HUB_HOST)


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


def _obs_backup():
    """返回 observatory_be 的备用项（(role, ip, port)）或 None。

    单一真源在 BACKENDS ⇒ 备用位的有无只看那张表，不看现场。
    """
    for role, ip, port in BACKENDS.get("observatory_be", []):
        if role == "backup":
            return (role, ip, port)
    return None


def _remove_obs_standby(conf: str) -> str:
    """删掉 @observatory_standby 命名 location（当 BACKENDS 没有备用时）。

    为什么必须删：它硬编码直连 unit-mac-04:18633，而该机 2026-12-21 21:50
    实测**无监听** ⇒ 留着 = 一条指向死实例的「备用通道」；
    更糟的是主路径一旦 404/421/502/503 就会 error_page 跳过去 ⇒
    用户被引到一个死地址，比直接 502 更难排查。
    """
    import re as _re
    conf = _re.sub(r"\n    location @observatory_standby \{.*?\n    \}\n", "\n", conf,
                   flags=_re.S)
    # ⚠ 必须连同**引用**一起清掉：/observatory/ 里有
    #   `error_page 404 421 502 503 = @observatory_standby;`
    # 留着它 ⇒ nginx -t 报 "unknown named location @observatory_standby" ⇒
    #   整份配置被 reload 闸门拒掉（网关会一直跑旧配置）。
    had_ref = bool(_re.search(r"error_page[^\n]*= @observatory_standby;", conf))
    conf = _re.sub(r"\n[ \t]*error_page[^\n]*= @observatory_standby;\n", "\n", conf)
    if had_ref:
        # proxy_intercept_errors 只服务于上面那条 error_page ⇒ 一并去掉
        conf = _re.sub(r"\n[ \t]*proxy_intercept_errors on;\n", "\n", conf)
    return conf


def _add_obs_standby(conf: str) -> str:
    """按 BACKENDS 维护 @observatory_standby 命名 location（幂等）。

    为什么需要它（**当存在备用实例时**）：observatory 经 tailscale serve
    暴露，serve **按 Host 路由**（只认注册时用的节点名）⇒ upstream 无法对
    主备两端设同一 Host。解法：主路径用主节点 Host；上游返回
    404/421/502/503 时 `error_page` 转到此命名 location，**换备用机 Host** 重试。

    ⚠ 2026-12-21：BACKENDS 里**没有备用行**（mac-04 六端口实测全无监听）
    ⇒ 本函数改为**删除**该命名 location（见 _remove_obs_standby）。
    备用实例重建后，在 BACKENDS 加一行 ("backup", STB, 18633) 即可自动恢复。

    ⚠ 命名 location **必须位于 server 层级**，不能在其它 location 内部
    （实测：插错层级 ⇒ nginx -t 报
     `named location "@x" can be on the server level only`）。
    """
    if not _obs_backup():
        return _remove_obs_standby(conf)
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
    """补/校正 /console-health 与 /observatory-health 免 auth 探活端点（幂等）。

    为什么必须：生产 /console/ 有 basic auth，复核者与我们都无密码
    ⇒ codex 2.2 判定「生产网关切换没有端到端证据」。
    该端点只回后端 healthz，不含业务数据，可安全免 auth。

    ⚠ 幂等的关键（2026-12-21 重写）：同名 location **只能有一个**
      （重复插 ⇒ nginx -t 报 "duplicate location"）⇒
      **已有就校正内容、没有才插入**；旧实现只"缺失才加"，
      于是模板改了却写不进生产（实测踩过）。
    """
    import re as _re

    probes = (
        ("location = /console-health",
         ("\n    # 主备探活（2026-12-14 加）：免 auth，走**同一 upstream**，\n"
          "    # 用于端到端验证「主挂时是否真的切到备用」。只回后端标识，不含任何数据。\n"
          "    location = /console-health {\n"
          "        auth_basic off;\n"
          "        limit_except GET { deny all; }\n"
          "        proxy_pass_request_body off;\n"
          # 后端有 Host 白名单：不带 Host 一律 404（实测中枢/备用都是）
          "        proxy_set_header Host %(hub)s.starling-lungfish.ts.net;\n"
          "        proxy_next_upstream error timeout http_502 http_503 http_504;\n"
          "        proxy_next_upstream_tries 2;\n"
          "        proxy_connect_timeout 3s;\n"
          "        proxy_pass http://ops_console_be/;\n"  # 用 / 不用 /healthz：中枢 ops-console 没有 healthz（404）
          "        add_header X-Gateway-Probe 'console' always;\n"
          "    }\n") % {"hub": HUB_HOST}),
        # ⚠ 2026-12-21：探活改为走**同一个 upstream**（不再是"直探备用机"）。
        #   原因：备用机六端口实测全无监听 ⇒ 直探备用机只会恒 502，
        #   而这个端点存在的意义是回答「观察台后端可达吗」⇒ 应探真实主上游。
        ("location = /observatory-health",
         ("\n    # observatory 探活（免 auth；走同一 upstream，只回答『观察台可达吗』）\n"
          "    location = /observatory-health {\n"
          "        auth_basic off;\n"
          "        limit_except GET { deny all; }\n"
          "        proxy_pass_request_body off;\n"
          "        proxy_set_header Host %(hub)s.starling-lungfish.ts.net;\n"
          "        proxy_connect_timeout 3s;\n"
          "        proxy_pass http://observatory_be/world.html;\n"
          "    }\n") % {"hub": HUB_HOST}),
    )

    for anchor, desired in probes:
        # ⚠ 不能用 `[^}]*` —— 块内 `limit_except GET { deny all; }` 自带 `}`
        #   会让匹配提前结束（实测）。用「到下一个顶层 }」的模式。
        # ⚠ 连同 location **上面那几行注释**一起匹配 —— 否则替换后
        #   旧注释残留、新块又带一遍 ⇒ 注释逐轮翻倍（实测 render 不幂等）。
        pat = _re.compile(r"(?:\n    #[^\n]*)*\n    %s \{.*?\n    \}\n"
                          % _re.escape(anchor), _re.S)
        m = pat.search(conf)
        if m:
            if m.group(0) != desired:
                conf = conf[:m.start()] + desired + conf[m.end():]
            continue
        # 锚点必须是 **8443 块内**的位置（生产 /console/ 在 8443 块）
        #   /readiness 是 8443 块里已有的免 auth 端点 ⇒ 插在它前面
        for marker in ("    location = /readiness {", "    location /console/ {",
                       "    location /hawkui/"):
            if marker in conf:
                conf = conf.replace(marker, desired + "\n" + marker, 1)
                break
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
        # ⚠ _rewrite_hosts 必须**最后**做：_add_probe 会新插入一段探活配置，
        #   那段里的 Host 头同样是旧中枢名 ⇒ 顺序反了就漏改。
        return _rewrite_hosts(_add_probe(_add_obs_standby(out)))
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

    return _rewrite_hosts(_add_probe(_add_obs_standby(new)))


def main() -> int:
    global GW_HOST
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--apply", action="store_true")
    # ⚠ 2026-12-21 新增：站点 tailnet 抖动时，改走站点 LAN（192.168.77.237）
    #   或经 unit-mac-03 跳板 ⇒ 目标机必须可覆盖，否则工具直接不可用。
    ap.add_argument("--gw-host", default=None,
                    help="网关 SSH 目标（默认 %s）" % GW_HOST)
    args = ap.parse_args()

    if args.gw_host:
        GW_HOST = args.gw_host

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
