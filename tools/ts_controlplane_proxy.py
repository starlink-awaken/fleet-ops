#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""单位实验网 Tailscale 控制面专用 HTTP CONNECT -> 多上行 SOCKS5 白名单代理。

设计约束:
1. 只允许 HTTP CONNECT 到精确白名单域名及 443/80 端口, 非白名单一律 403 Forbidden, 绝不成为开放代理;
2. 上行通过 SOCKS5 ATYP=0x03 (域名交由海外 VPS 端解析, 绕过本地 DNS 污染), 并支持多上行顺序故障切换;
3. 仅允许绑定明确指定的内网/回环 IP (--bind), 绝不默认 0.0.0.0。

⚠⚠ 2026-12-10(B1): 白名单新增 **公共 DERP 舰队**这一族(精确正则, 不是通配)。
  为什么: 单位实验网在**对称 NAT**后面 ⇒ ⇒ 直连数据面不成立 ⇒ ⇒ 只能借 DERP 中继;
    而此前白名单只有「控制面 4 域名 + 自建 DERP」⇒ ⇒ **公共 DERP 一律 403**
    ⇒ ⇒ 单位节点的数据面被**封死在自建那一套**⇒ ⇒ 自建中继全挂时数据面是**断**(不是降级)
    ⇒ ⇒ 这是一条单点。
  ⇒ ⇒ 放行公共 DERP ⇒ ⇒ 单位节点可选用整个公共 DERP 舰队 ⇒ ⇒ 单点消掉 ⇒ ⇒ **零成本**。
  ⚠ 为什么是精确正则而不是通配: `*.tailscale.com` 会把 login/log/其他子域一并放进来
    ⇒ ⇒ 暴露面扩大 ⇒ ⇒ 代理离「开放代理」更近一步。
    ⇒ ⇒ 只放行 `derp<数字><可选小写字母>.tailscale.com` 这一族(实测形态, 见 DERP_HOST_PATTERN)。
  ⚠ 走哪条路: 公共 DERP 走 **SOCKS 上行**(海外 VPS)⇒ ⇒ 与控制面同一条路径
    ⇒ ⇒ 单位节点到公共 DERP 的可达性由海外出口保证, 不依赖国内直连。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

DEFAULT_ALLOW_HOSTS: frozenset[str] = frozenset({
    "controlplane.tailscale.com",
    "login.tailscale.com",
    "log.tailscale.com",
    "log.tailscale.io",
})
DEFAULT_ALLOW_PORTS: frozenset[int] = frozenset({443, 80})

# 控制面连接优先从 exec-host-01 直出；SOCKS/HTTP 上行仍作为故障兜底。
# 这只影响控制面精确域名，不改变公共 DERP、自建 DERP 或 Provider 的路由策略。
DEFAULT_CONTROLPLANE_DIRECT_FIRST_HOSTS: frozenset[str] = frozenset({
    "controlplane.tailscale.com",
    "login.tailscale.com",
})

# ⚠⚠ 公共 DERP 主机名族(2026-12-10 实测 93 个, 取自中枢 `tailscale debug derp-map`):
#   形态一律是 derp<数字><可选小写字母>.tailscale.com —— derp1f / derp10b / derp28e / derp9f …
#   ⇒ ⇒ 用**锚定的精确正则**表达这一族 ⇒ ⇒ 新增 DERP 节点不必改代码, 也不必烂在名单里。
#   ⚠ 锚定 + 只匹配这一族 ⇒ ⇒ 绝不会匹配 login/log/controlplane ⇒ ⇒ 暴露面不扩大。
DERP_HOST_PATTERN = re.compile(r"^derp\d+[a-z]?\.tailscale\.com$")
DEFAULT_ALLOW_HOST_PATTERNS: tuple[re.Pattern[str], ...] = (DERP_HOST_PATTERN,)
# ⚠ 正则族**单独一套端口**: 公共 DERP 只跑 HTTPS(443)⇒ ⇒ 80 端口对它没有意义
#   ⇒ ⇒ 不放行 ⇒ ⇒ 暴露面按最小来(精确名单那侧仍保留 443/80, 那是控制面的历史需求)。
DEFAULT_ALLOW_PATTERN_PORTS: frozenset[int] = frozenset({443})

DEFAULT_DIRECT_HOSTS: frozenset[str] = frozenset({
    # 在役 DERP(2026-12-09 起同时承载 region 900 与 901)
    "derp.fshwjw.top",
    # ⚠ 同一台的裸 IP(43.142.115.242)—— 控制台节点形态若改成 HostName=IPv4 就必须放行
    "43.142.115.242",
    # 倒备 DERP(bd-bj 的 derp-bj2)—— 8443 与裸 IP 都在内: 回滚到 bd-bj 时
    # 控制台节点形态是 HostName=IPv4=120.48.23.127(指纹钉住那一支), 裸 IP 必须放行。
    "derp-bj2.fshwjw.top",
    "120.48.23.127",
    # 跨物理故障域第四端点(bwg3), 以 IP + sha256-raw 证书固定。
    "176.122.177.208",
    # 香港独立故障域第五端点(hk-vm), 以 IP + sha256-raw 证书固定。
    "143.203.52.36",
    # 腾讯轻量独立故障域第六端点(tencent-light-01, region 906), 以 IP + sha256-raw 证书固定。
    "82.156.154.76",
    # tencent-sv 候选备用端点，DERP 使用 9443，8443 保留给 Xray。
    "43.173.115.36",
    # Alibaba-US 独立故障域(Region 907)，DERP 使用 8443，IP 自签证书指纹固定。
    "47.253.89.56",
    # ⚠ 2026-12-22 清掉一条死条目(只减不放):
    #   39.105.203.11 —— Alibaba-Beijing (Region 908)，unit 侧到该 DERP 长连接
    #   持续 reset ⇒ NAS/hv04 不可达，已于 2026-12-22 20:09 从 derp_map.toml
    #   移除（ACL 已移除、derper 已停）。白名单不再放行它。
    # ⚠ 2026-12-09 清掉两条**死条目**(只减不放):
    #   derp-bj.fshwjw.top  —— bj-aly 的 DERP, 2026-12-03 已停(derper 停 + 证书回收)
    #   derp-light.fshwjw.top —— tencent-light-01 的 DERP, 2026-12-03 退役撤收
    #   两条都不再被任何 region 指向 ⇒ 留在白名单里只是"多放行两个死域名"。
})
DEFAULT_DIRECT_PORTS: frozenset[int] = frozenset({443, 8443, 9443})

# ⚠⚠⚥ 舰队**自建 DERP** 的端点 —— 单独第三层(2026-12-10 实测, 台账 §0.60)
#   控制台 region 900(shanghai) 与 901(bjc)**都指向** derp.fshwjw.top(43.142.115.242);
#   节点形态 = HostName=derp.fshwjw.top / 无 IPv4 ⇒⇒ tailscaled 按**主机名**拨号 ⇒ 端口 8443。
#   ⚠ 为什么必须**上行可达**(这一层就是为此存在的):
#     这两个 region 原本只在**直连**名单里 ⇒⇒ 站点没有出网时直连必失败
#     ⇒⇒ 站点只能退到公共 DERP(实测落到 sfo)⇒⇒ 与对端(bjc)**不在同一台中继**
#     ⇒⇒ 数据面中继不通 ⇒⇒ 症状: 中枢 status 里 home-pc-01 显示 relay "bjc",
#        而 `tailscale ping 100.64.43.36` 超时(2026-12-10 实测, 台账 §0.60 §二)。
#     ⇒⇒ 把这几个端点放进**上行**层, 站点就能用回自己那台中国中继。
#   ⚠ 端口按最小: 443(证书名形态的备用端口) + 8443/9443(自建 derper 数据面端口)。
#   ⚠ 两条已退役的自建域名(derp-bj / derp-light)**不许**借这次改动进来。
DEFAULT_ALLOW_FLEET_DERP_HOSTS: frozenset[str] = frozenset({
    "derp.fshwjw.top",      # 在役: region 900 + 901 的节点主机名
    "43.142.115.242",       # 同一台的裸 IP(控制台按 IP 解析时的形态)
    "derp-bj2.fshwjw.top",  # 倒备(bd-bj 的 derp-bj2)
    "120.48.23.127",        # 倒备的裸 IP(控制台形态 HostName=IPv4)
    "176.122.177.208",      # 第四端点(bwg3, IP + sha256-raw 证书)
    "143.203.52.36",        # 第五端点(hk-vm, IP + sha256-raw 证书)
    "43.173.115.36",        # 候选备用(tencent-sv, 9443 + IP sha256-raw 证书)
    "47.253.89.56",        # Alibaba-US (region 907, 8443 + IP sha256-raw 证书)
    "82.156.154.76",        # tencent-light (region 906, IP + sha256-raw 证书);
                            # 2026-12-21 重装 Rocky 9.4 后重新纳管为 DERP Region 906。
                            # ⚠ 缺这一条会让 fleet 所有节点把 derp-906 判为
                            #   "invalid response status from HTTP proxy ... 403 Forbidden"
                            #   (实测 233 次重试/20min) ⇒ Health 长期挂着
                            #   "could not connect to the 'Tencent-Light' relay server"。
                            #   证书名是 sha256-raw 钉住, 与 IP 形态一致(见 config/derp_map.toml:89)。
})
DEFAULT_ALLOW_FLEET_DERP_PORTS: frozenset[int] = frozenset({443, 8443, 9443})

# ⚠⚠⚥ 舰队**云端 Provider 出口** —— 单独第四层(2026-12-10 实测, 台账 §0.61)
#   背景: 站点 WAN 的唯一出口是 5G CPE 的蜂窝上行(实测 waninfo 无 IP/网关/DNS,
#     调制解调器 rsrp=0 未驻网)⇒⇒ 站点**整机**没有出网 ⇒⇒ 网关三条云端路由
#     (nvidia / glm / longcat)的上游调用全部超时(站点侧实测 http=000)。
#   ⇒⇒ 但站点仍有一条**可用的出网**: 救援代理(exec-host-01 的控制面代理)→
#     HTTP 上行 → MBP 出口(实测 43.173.115.36 有 WAN)⇒⇒ 云端 Provider 走这条路可通。
#   ⚠ 为什么要**精确主机名**而不是整族放行:
#     云端 API 是**要花钱、带凭据**的面 ⇒⇒ 放行整族等于把出口交给任意 Provider
#     ⇒⇒ 只放行当前**三条路由真正用到**的两个主机, 端口按最小只 443。
#   ⚠ 为什么**只走上行**、不走直连: 这一层的语义是「站点自己没出网时的兜底」;
#     站点直连恢复后由客户端侧(run-gateway.sh 的直连探测)自动切回直连
#     ⇒⇒ 代理这边保持"上行族"的既有语义, 不改路径优先级(不在 P0 期间动已验证路径)。
#   ⚠ 智谱(open.bigmodel.cn)**不进**这一层: 该路由已改指 NVIDIA 的 z-ai/glm-5.3-flash
#     (2026-12-10 实测, 台账 §0.60)⇒⇒ 智谱原生路由退役 ⇒⇒ 不再为一个退役上游开口子。
DEFAULT_ALLOW_CLOUD_API_HOSTS: frozenset[str] = frozenset({
    "integrate.api.nvidia.com",  # nvidia(minimax-m3.1-flash) + glm(z-ai/glm-5.3-flash) 两条路由的 Provider
    "api.longcat.chat",          # longcat(LongCat-2.0) 路由的 Provider
})
DEFAULT_ALLOW_CLOUD_API_PORTS: frozenset[int] = frozenset({443})

# ⚠⚠⚥ DNS 结果缓存(2026-12-10 实测, 台账 §0.61)
#   现象: 直连降级每失败一次就要解析一次域名 ⇒⇒ 站点几十台 tailscaled 同时重连 DERP
#     ⇒⇒ 并发解析把系统解析器压满 ⇒⇒ macOS 的解析器在压力下返回
#     **EAI_NONAME**(报文 "nodename nor servname provided, or not known"),
#     而这些域名**明明存在**(实测 dig 与 getaddrinfo 全部正常)⇒⇒ 是压力, 不是域名错。
#   实测(MBP 代理日志 18:28~20:21): 成功 132984 次 / DNS 失败 17468 次 ⇒⇒ **11.6%**。
#   ⚠ 为什么「重试一次」不够(实测): 失败率只从 11.6% 降到 10.8%
#     ⇒⇒ 因为饱和窗口比重试间隔(1.2 s)长 ⇒⇒ 第二次解析照样撞上同一个饱和窗口
#     ⇒⇒ **必须减少解析次数本身**, 而不是多试一次。
#   ⇒⇒ 缓存解析结果(DERP 这一族只有 32~93 个名字)⇒⇒ 解析量从「每次拨号一次」
#     降到「每个名字每 5 分钟一次」⇒⇒ 解析器不再饱和 ⇒⇒ 失败率应当塌下去。
#   ⚠ 只缓存 **IPv4**: 出口是 IPv4 的(MBP 的 WAN 就是 IPv4)⇒⇒ 少一条路 = 少一种失败。
#   ⚠ 缓存里的 IP 连不上时**必须丢掉它**⇒⇒ 下次重新解析 ⇒⇒ 不会把一个坏地址钉住。
DNS_CACHE_TTL = 300.0
DNS_CACHE_MAX_ENTRIES = 512
_DNS_CACHE: dict[str, tuple[str, float]] = {}

# 2026-12-23: 强制断开「有未确认数据在飞」的拥塞死连接(见 _enable_tcp_keepalive 注释)。
# 取值依据: 实测 RTT 150–260ms, 180s ≈ 700 倍 RTT, 正常慢连接不会被误杀。
TCP_USER_TIMEOUT_MS = 180_000

def _raise_fd_limit() -> str:
    """把本进程的 **fd 软上限**抬到硬上限(能抬多高抬多高)。

    ⚠⚠⚥ 为什么必须做这件事(2026-12-10 实测, 台账 §0.61):
      launchd 起的代理进程继承 **256** 的 fd 软上限(实测 `launchctl limit maxfiles`
      = `256 unlimited`)⇒⇒ 本代理是**站点唯一的出网**那一环, 站点几十台 tailscaled
      的 DERP 隧道**同时**开着 ⇒⇒ 每条隧道吃 2 个 fd(客户端 + 上行)⇒⇒
      fd 数很快撞到 256 ⇒⇒ 新 CONNECT 直接 **EMFILE**(`[Errno 24] Too many open files`)
      ⇒⇒ 实测症状: 20:31:57 一次 nvidia 云端调用因此 500,
      站点侧表现为「DERP 时断时续 / 云端路由偶发失败」。
      ⚠ 关键点: 光调 `LimitNOFILE` 配置不够 —— 那是**机器本地**的, 而代理的真源在仓里
      ⇒⇒ 在代码里自己抬(软上限 ≤ 硬上限, 不需要特权)⇒⇒ 两台(launchd / systemd)都自动受益。
    """
    try:
        import resource
    except ImportError:  # pragma: no cover —— 非 POSIX 平台没有这个概念
        return "不可用(非 POSIX)"
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = 65536 if hard == resource.RLIM_INFINITY else min(hard, 65536)
    if target <= soft:
        return f"已是 {soft}(硬上限 {hard})⇒⇒ 不动"
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError) as exc:
        return f"抬升失败({type(exc).__name__}: {exc})⇒⇒ 保持 {soft}"
    return f"{soft} ⇒⇒ {target}(硬上限 {hard})"


LOG = logging.getLogger("ts_controlplane_proxy")


def is_allowed(
    host: str,
    port: int,
    allow_hosts: Iterable[str] = DEFAULT_ALLOW_HOSTS,
    allow_ports: Iterable[int] = DEFAULT_ALLOW_PORTS,
    allow_patterns: Iterable[re.Pattern[str]] = DEFAULT_ALLOW_HOST_PATTERNS,
    allow_pattern_ports: Iterable[int] = DEFAULT_ALLOW_PATTERN_PORTS,
    fleet_derp_hosts: Iterable[str] = DEFAULT_ALLOW_FLEET_DERP_HOSTS,
    fleet_derp_ports: Iterable[int] = DEFAULT_ALLOW_FLEET_DERP_PORTS,
    cloud_api_hosts: Iterable[str] = DEFAULT_ALLOW_CLOUD_API_HOSTS,
    cloud_api_ports: Iterable[int] = DEFAULT_ALLOW_CLOUD_API_PORTS,
) -> bool:
    """校验目标主机名与端口是否在严格白名单内。

    ⚠ 白名单由四部分组成: **精确主机名集合**(端口用 allow_ports)+ **锚定的正则族**
      (端口用 allow_pattern_ports, 默认只有 443)+ **舰队自建 DERP 端点集合**
      (端口用 fleet_derp_ports, 默认 443/8443)+ **云端 Provider 主机集合**
      (端口用 cloud_api_ports, 默认只有 443)。
    ⚠ 直连那条路径显式传 `allow_patterns=()`、`fleet_derp_hosts=()` 与 `cloud_api_hosts=()`
      ⇒ ⇒ 直连只认写死的主机名
      ⇒ ⇒ 「哪一族走 SOCKS、哪一族走直连」是显式的, 不是默认继承来的。
    """
    normalized = host.strip().rstrip(".").lower()
    if not normalized or len(normalized) > 253:
        return False
    allowed_set = {h.strip().rstrip(".").lower() for h in allow_hosts}
    if normalized in allowed_set:
        return port in set(allow_ports)
    for pattern in allow_patterns:
        if pattern.match(normalized):
            return port in set(allow_pattern_ports)
    # ⚠ 舰队自建 DERP 这一层**独立于**上面两层: 它是「我们自己拥有的中继」,
    #   端口与直连那一支一致 ⇒⇒ 放行面仍然只包含已登记的自建端点 × 3 个端口。
    fleet_set = {h.strip().rstrip(".").lower() for h in fleet_derp_hosts}
    if normalized in fleet_set:
        return port in set(fleet_derp_ports)
    # ⚠⚠ 云端 Provider 这一层同样独立: 它是「站点自己没出网时的兜底出口」,
    #   只认两个精确主机名, 端口只 443 ⇒⇒ 放行面 = 2 个主机 × 1 个端口。
    cloud_set = {h.strip().rstrip(".").lower() for h in cloud_api_hosts}
    if normalized in cloud_set:
        return port in set(cloud_api_ports)
    return False


def parse_connect_request(raw: bytes) -> tuple[str, int] | None:
    """解析 HTTP CONNECT 请求首行, 返回 (host, port); 非法或非 CONNECT 返回 None。"""
    try:
        header_text = raw.decode("latin-1")
    except UnicodeDecodeError:
        return None
    first_line = header_text.splitlines()[0].strip() if header_text.splitlines() else ""
    parts = first_line.split()
    if len(parts) != 3:
        return None
    method, authority, version = parts
    if method.upper() != "CONNECT" or not version.upper().startswith("HTTP/"):
        return None
    if any(ch in authority for ch in ("/", "@", "[", "]", " ")):
        return None
    host, sep, port_str = authority.rpartition(":")
    if sep != ":" or not host or not port_str.isdigit():
        return None
    port = int(port_str)
    if not (1 <= port <= 65535):
        return None
    return host.strip().rstrip(".").lower(), port


def parse_upstream_spec(spec: str, timeout: float) -> tuple[str, int, float]:
    """解析 'host:port' 格式的上行 SOCKS5 地址。"""
    host, sep, port_str = spec.strip().rpartition(":")
    if sep != ":" or not host or not port_str.isdigit():
        raise ValueError(f"非法上行地址 {spec!r}, 需为 host:port")
    port = int(port_str)
    if not (1 <= port <= 65535):
        raise ValueError(f"非法上行端口 {port}")
    return host, port, timeout


def _enable_tcp_keepalive(writer: asyncio.StreamWriter | None) -> None:
    """在 TCP socket 上开启内核 Keepalive 与 TCP_USER_TIMEOUT, 防止永久 ESTAB 僵尸连接。

    ⚠ 2026-12-23: 只开 SO_KEEPALIVE 不够。Keepalive 只探测**空闲**死对端, 而实测到的僵尸连接是
      「**在传数据但卡死**」的拥塞态: `cwnd:1 backoff:13 rto:120000 bytes_retrans:18120
      bytes_acked:19525 lastrcv:821715ms Send-Q:22799` —— 有未确认数据在飞, 所以 Keepalive 永远
      不触发, 连接在 ESTAB 里挂 13+ 分钟, 把调用方的长轮询一起拖死。
    ⇒ TCP_USER_TIMEOUT 正是为这个场景设计的: 一旦「已发送未确认」超过设定时长就强制断开,
      与 Keepalive 是否触发无关。默认 180s(≈ 实测 RTT 150–260ms 的 700 倍, 不会误杀慢连接)。
    """
    if writer is None:
        return
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # 这三个常量在 macOS 上存在但 Pyright typeshed 未声明, 统一用 getattr 取。
        keepidle = getattr(socket, "TCP_KEEPIDLE", None)
        if keepidle is not None:
            sock.setsockopt(socket.IPPROTO_TCP, keepidle, 30)
        keepintvl = getattr(socket, "TCP_KEEPINTVL", None)
        if keepintvl is not None:
            sock.setsockopt(socket.IPPROTO_TCP, keepintvl, 10)
        keepcnt = getattr(socket, "TCP_KEEPCNT", None)
        if keepcnt is not None:
            sock.setsockopt(socket.IPPROTO_TCP, keepcnt, 3)
        # TCP_USER_TIMEOUT 为 Linux 特有 (macOS 无), 缺失时静默跳过, 不影响其他平台。
        user_timeout = getattr(socket, "TCP_USER_TIMEOUT", None)
        if user_timeout is not None:
            sock.setsockopt(socket.IPPROTO_TCP, user_timeout, TCP_USER_TIMEOUT_MS)
    except OSError:
        pass


async def _close_writer(writer: asyncio.StreamWriter | None, timeout: float = 1.0) -> None:
    if writer is None:
        return
    try:
        if not writer.is_closing():
            writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=timeout)
    except Exception:
        pass


async def _dial_socks5(
    socks_host: str,
    socks_port: int,
    target_host: str,
    target_port: int,
    timeout: float,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """经 SOCKS5 拨号目标域名 (ATYP=0x03 远端解析)。"""
    host_bytes = target_host.encode("ascii")
    if not host_bytes or len(host_bytes) > 255:
        raise ValueError(f"SOCKS5 域名长度超限: {target_host!r}")

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(socks_host, socks_port),
        timeout=timeout,
    )
    try:
        writer.write(b"\x05\x01\x00")
        await asyncio.wait_for(writer.drain(), timeout=timeout)
        greeting = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
        if greeting != b"\x05\x00":
            raise OSError(f"SOCKS5 认证协商失败: {greeting!r}")

        req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", target_port)
        writer.write(req)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        hdr = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
        ver, rep, _rsv, atyp = hdr
        if ver != 5 or rep != 0:
            raise OSError(f"SOCKS5 CONNECT 被拒: ver={ver} rep={rep}")

        if atyp == 1:
            await asyncio.wait_for(reader.readexactly(6), timeout=timeout)
        elif atyp == 3:
            alen = (await asyncio.wait_for(reader.readexactly(1), timeout=timeout))[0]
            await asyncio.wait_for(reader.readexactly(alen + 2), timeout=timeout)
        elif atyp == 4:
            await asyncio.wait_for(reader.readexactly(18), timeout=timeout)
        else:
            raise OSError(f"未知 SOCKS5 BND ATYP={atyp}")

        return reader, writer
    except Exception:
        await _close_writer(writer)
        raise


async def _dial_http_connect(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    timeout: float,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """经 **HTTP CONNECT** 上行拨号目标(上游本身是 CONNECT 代理)。

    ⚠ 为什么要这一条(2026-12-10 单位站断网事故, 台账 §0.59):
      单位站点的出口(5G CPE)掉线 ⇒⇒ 站点内所有机器没有出网 ⇒⇒
      exec-host-01 上的这个代理(单位侧 tailscaled 的唯一出口)也随之没有出网 ⇒⇒
      单位侧整片 tailnet 熄火。
      ⇒⇒ 而**有出网**的机器(例如 MBP)上跑着**同一个**代理 ⇒⇒
      把本代理的「上行」指向那台 ⇒⇒ 单位侧重新有出网。
    ⚠ 为什么上游用**同一个白名单代理**而不是随手一个开放代理:
      上游仍是本工具 ⇒⇒ **白名单仍然在链路上守** ⇒⇒ 单位侧借道出去也只能到
      控制面与 DERP ⇒⇒ 暴露面不扩大。
    """
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(proxy_host, proxy_port), timeout=timeout
    )
    try:
        authority = f"{target_host}:{target_port}"
        request = (
            f"CONNECT {authority} HTTP/1.1\r\n"
            f"Host: {authority}\r\n"
            "User-Agent: ts-controlplane-proxy\r\n"
            "Proxy-Connection: keep-alive\r\n\r\n"
        )
        writer.write(request.encode("latin-1"))
        await asyncio.wait_for(writer.drain(), timeout=timeout)
        status_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not status_line:
            raise OSError("HTTP 上行未回状态行")
        parts = status_line.decode("latin-1", "replace").split()
        if len(parts) < 2 or not parts[1].isdigit():
            raise OSError(f"HTTP 上行状态行异常: {status_line[:80]!r}")
        if int(parts[1]) != 200:
            raise OSError(f"HTTP 上行拒绝 CONNECT: {status_line[:80]!r}")
        # ⚠ 必须把响应**头**读完 —— 剩下的字节才是隧道数据, 混在流里会坏包。
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=timeout)
            if not line or line in (b"\r\n", b"\n"):
                break
        return reader, writer
    except Exception:
        await _close_writer(writer)
        raise


async def _resolve_host_ipv4(host: str, ttl: float = DNS_CACHE_TTL) -> str:
    """解析主机名并缓存结果(只取 IPv4)。

    ⚠ 为什么要有这层缓存(2026-12-10 实测, 台账 §0.61):
      直连降级**每失败一次就要解析一次** ⇒⇒ 站点几十台 tailscaled 同时重连 DERP
      ⇒⇒ 并发解析把系统解析器压满 ⇒⇒ macOS 解析器在压力下返回 EAI_NONAME
      (实测日志: 成功 132984 / DNS 失败 17468 ⇒⇒ 11.6%, 而这些域名明明都能解析)
      ⇒⇒ 缓存把解析量降到「每个名字每 5 分钟一次」⇒⇒ 饱和自然消失。
    ⚠ 只取 IPv4: 出口是 IPv4 的 ⇒⇒ 少一条路 = 少一种失败。
    ⚠ 缓存条目用完上限就整体清空(而不是 LRU)⇒⇒ 实现简单且不会长期持有旧地址。
    """
    now = time.monotonic()
    cached = _DNS_CACHE.get(host)
    if cached is not None and cached[1] > now:
        return cached[0]
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM, family=socket.AF_INET)
    if not infos:
        raise OSError(f"DNS 无 IPv4 结果: {host!r}")
    ip = str(infos[0][4][0])
    if len(_DNS_CACHE) >= DNS_CACHE_MAX_ENTRIES:
        _DNS_CACHE.clear()
    _DNS_CACHE[host] = (ip, now + ttl)
    return ip


async def open_upstream(
    host: str,
    port: int,
    upstreams: Sequence[tuple[str, int, float]],
    *,
    http_upstreams: Sequence[tuple[str, int, float]] = (),
    direct_fallback: bool = True,
    direct_first: bool = False,
    direct_timeout: float = 4.5,
    direct_attempts: int = 2,
    retry_delay: float = 1.2,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    """按顺序尝试多路上行: 默认 **HTTP 上行 → SOCKS5 上行 → 直连降级**；
    `direct_first=True` 时先试一次直连，再回退到 HTTP/SOCKS，最后再按策略重试直连。

    ⚠ 默认顺序是刻意的(2026-12-10 单位站断网事故): HTTP 上行排在最前, 因为它是
      「借道**有出网**的那台机器上的白名单代理」⇒⇒ 站点自己没出网时它是唯一能用的路。
    ⚠ SOCKS5 上行保留在后面: 站点自己有出网时, 走 SOCKS 隧道仍是首选(不改既有行为)。

    ⚠⚠⚥ 直连降级**必须重试**(2026-12-10 实测, 台账 §0.61):
      MBP 上的本代理(唯一有出网的那台)在 20:0x~20:2x 之间, 直连降级共 **134956 次**成功,
      同时有 **18056 次**因为 `gaierror`(DNS 解析瞬时失败, 报文原文
      "nodename nor servname provided, or not known")把**整条连接**丢掉 —— **13%**。
      ⇒⇒ 根因: 站点几十台 tailscaled 同时重连 DERP ⇒⇒ 并发解析把系统解析器压满
      ⇒⇒ 单次解析失败 = 这条连接当场报废 ⇒⇒ 站点侧表现为「DERP 时断时续」,
        云端路由偶发 000(实测 LongCat 首次 000、后三次 401)。
      ⇒⇒ 重试一次(短延迟)即可吃掉绝大多数瞬时解析失败 ⇒⇒ 改动极小、收益直接。
      ⇒⇒ 只重试**直连降级**这一段: HTTP/SOCKS 上行各自已有自己的重试/容灾顺序。
    """
    errors: list[str] = []

    async def try_direct(attempt_count: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str] | None:
        for direct_attempt in range(max(1, attempt_count)):
            if direct_attempt > 0 and retry_delay > 0:
                await asyncio.sleep(retry_delay)
            try:
                ip = await _resolve_host_ipv4(host)
            except (OSError, asyncio.TimeoutError) as exc:
                errors.append(f"dns({host}) -> {type(exc).__name__}: {exc}")
                continue
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(ip, port),
                    timeout=direct_timeout,
                )
                return reader, writer, "direct"
            except (OSError, asyncio.TimeoutError) as exc:
                errors.append(f"direct -> {type(exc).__name__}: {exc}")
                # ⚠ 缓存里的 IP 连不上 ⇒⇒ 可能已失效 ⇒⇒ 丢掉它, 下次重新解析
                #   (否则一个坏地址会被钉住 5 分钟)
                _DNS_CACHE.pop(host, None)
        return None

    if direct_first and direct_fallback:
        direct_result = await try_direct(1)
        if direct_result is not None:
            return direct_result

    attempts = 2 if (upstreams and not direct_fallback and retry_delay > 0) else 1
    for attempt in range(attempts):
        if attempt > 0:
            await asyncio.sleep(retry_delay)
        for h_host, h_port, timeout in http_upstreams:
            try:
                reader, writer = await _dial_http_connect(h_host, h_port, host, port, timeout)
                return reader, writer, f"http://{h_host}:{h_port}"
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError) as exc:
                errors.append(f"http://{h_host}:{h_port} -> {type(exc).__name__}: {exc}")
        for u_host, u_port, timeout in upstreams:
            try:
                reader, writer = await _dial_socks5(u_host, u_port, host, port, timeout)
                return reader, writer, f"socks5://{u_host}:{u_port}"
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError) as exc:
                errors.append(f"socks5://{u_host}:{u_port} -> {type(exc).__name__}: {exc}")

    if direct_fallback:
        direct_result = await try_direct(direct_attempts)
        if direct_result is not None:
            return direct_result

    raise OSError("; ".join(errors) or "无可用上行链路")


async def _read_http_header(reader: asyncio.StreamReader, max_bytes: int = 16384, timeout: float = 5.0) -> bytes:
    buf = bytearray()
    while len(buf) < max_bytes:
        chunk = await asyncio.wait_for(reader.read(4096), timeout=timeout)
        if not chunk:
            break
        buf.extend(chunk)
        if b"\r\n\r\n" in buf or b"\n\n" in buf:
            break
    return bytes(buf)


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await src.read(65536)
            if not data:
                break
            dst.write(data)
            await dst.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            if dst.can_write_eof() and not dst.is_closing():
                dst.write_eof()
        except Exception:
            pass


async def _relay_bidirectional(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    up_writer: asyncio.StreamWriter,
    *,
    half_close_timeout: float = 5.0,
) -> None:
    """双向转发; 上游断流时立刻终止下游防半开僵尸连接, 客户端半关闭时允许短时排空响应。"""
    c2u = asyncio.create_task(_pipe(client_reader, up_writer))
    u2c = asyncio.create_task(_pipe(up_reader, client_writer))
    try:
        done, pending = await asyncio.wait({c2u, u2c}, return_when=asyncio.FIRST_COMPLETED)
        if u2c in done and not c2u.done():
            c2u.cancel()
        elif c2u in done and not u2c.done():
            try:
                await asyncio.wait_for(asyncio.shield(u2c), timeout=half_close_timeout)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                u2c.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    finally:
        for task in (c2u, u2c):
            if not task.done():
                task.cancel()
        await asyncio.gather(c2u, u2c, return_exceptions=True)


async def handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    *,
    upstreams: Sequence[tuple[str, int, float]],
    http_upstreams: Sequence[tuple[str, int, float]] = (),
    allow_hosts: Iterable[str] = DEFAULT_ALLOW_HOSTS,
    allow_ports: Iterable[int] = DEFAULT_ALLOW_PORTS,
    allow_patterns: Iterable[re.Pattern[str]] = DEFAULT_ALLOW_HOST_PATTERNS,
    allow_pattern_ports: Iterable[int] = DEFAULT_ALLOW_PATTERN_PORTS,
    fleet_derp_hosts: Iterable[str] = DEFAULT_ALLOW_FLEET_DERP_HOSTS,
    fleet_derp_ports: Iterable[int] = DEFAULT_ALLOW_FLEET_DERP_PORTS,
    cloud_api_hosts: Iterable[str] = DEFAULT_ALLOW_CLOUD_API_HOSTS,
    cloud_api_ports: Iterable[int] = DEFAULT_ALLOW_CLOUD_API_PORTS,
    direct_hosts: Iterable[str] = DEFAULT_DIRECT_HOSTS,
    direct_ports: Iterable[int] = DEFAULT_DIRECT_PORTS,
    direct_first_hosts: Iterable[str] = DEFAULT_CONTROLPLANE_DIRECT_FIRST_HOSTS,
    direct_fallback: bool = True,
    direct_timeout: float = 4.5,
    half_close_timeout: float = 5.0,
    active_tasks: set[asyncio.Task[object]] | None = None,
) -> None:
    current = asyncio.current_task()
    if active_tasks is not None and current is not None:
        active_tasks.add(current)
    peer_info = client_writer.get_extra_info("peername")
    peer = f"{peer_info[0]}:{peer_info[1]}" if isinstance(peer_info, tuple) and len(peer_info) >= 2 else str(peer_info)
    up_writer: asyncio.StreamWriter | None = None

    try:
        try:
            raw_hdr = await _read_http_header(client_reader)
        except (OSError, asyncio.TimeoutError):
            return

        if not raw_hdr:
            return

        target = parse_connect_request(raw_hdr)
        if target is None:
            first_line = raw_hdr.decode("latin-1", errors="replace").splitlines()[0][:120]
            LOG.warning("[DENY] peer=%s req=%r", peer, first_line)
            client_writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 9\r\n\r\nForbidden")
            await client_writer.drain()
            return

        host, port = target
        allow_socks = is_allowed(host, port, allow_hosts=allow_hosts, allow_ports=allow_ports,
                                 allow_patterns=allow_patterns,
                                 allow_pattern_ports=allow_pattern_ports,
                                 fleet_derp_hosts=fleet_derp_hosts,
                                 fleet_derp_ports=fleet_derp_ports,
                                 cloud_api_hosts=cloud_api_hosts,
                                 cloud_api_ports=cloud_api_ports)
        # ⚠ 直连那条路径**不认正则族、不认舰队 DERP 层、也不认云端 Provider 层**
        #   ⇒ ⇒ 只有写死的主机名能直连
        #   ⇒ ⇒ 「哪一族走 SOCKS、哪一族走直连」是显式的。
        allow_direct = (not allow_socks) and is_allowed(host, port, allow_hosts=direct_hosts,
                                                        allow_ports=direct_ports,
                                                        allow_patterns=(),
                                                        fleet_derp_hosts=(),
                                                        fleet_derp_ports=(),
                                                        cloud_api_hosts=(),
                                                        cloud_api_ports=())
        prefer_direct = allow_socks and host in direct_first_hosts
        if not (allow_socks or allow_direct):
            first_line = raw_hdr.decode("latin-1", errors="replace").splitlines()[0][:120]
            LOG.warning("[DENY] peer=%s req=%r", peer, first_line)
            client_writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 9\r\n\r\nForbidden")
            await client_writer.drain()
            return

        if allow_direct:
            try:
                up_reader, up_writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port),
                    timeout=direct_timeout,
                )
            except (OSError, asyncio.TimeoutError) as exc:
                LOG.error("[FAIL] peer=%s target=%s:%d via=direct err=%s: %s", peer, host, port, type(exc).__name__, exc)
                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 11\r\n\r\nBad Gateway")
                await client_writer.drain()
                return
            LOG.info("[ALLOW-DIRECT] peer=%s target=%s:%d via=direct", peer, host, port)
        else:
            try:
                up_reader, up_writer, via = await open_upstream(
                    host,
                    port,
                    upstreams,
                    http_upstreams=http_upstreams,
                    direct_fallback=direct_fallback,
                    direct_first=prefer_direct,
                    direct_timeout=direct_timeout,
                )
            except OSError as exc:
                LOG.error("[FAIL] peer=%s target=%s:%d err=%s", peer, host, port, exc)
                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 11\r\n\r\nBad Gateway")
                await client_writer.drain()
                return

            LOG.info("[ALLOW] peer=%s target=%s:%d via=%s", peer, host, port, via)

        _enable_tcp_keepalive(client_writer)
        _enable_tcp_keepalive(up_writer)
        client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client_writer.drain()

        await _relay_bidirectional(
            client_reader,
            client_writer,
            up_reader,
            up_writer,
            half_close_timeout=half_close_timeout,
        )
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        await _close_writer(up_writer)
        await _close_writer(client_writer)
        if active_tasks is not None and current is not None:
            active_tasks.discard(current)


def _tailscale_ip() -> str:
    """本机 Tailscale 地址（无 tailscale CLI ⇒ 空串）。"""
    candidates = [
        shutil.which("tailscale"),
        str(Path.home() / ".local/bin/tailscale"),
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ]
    for candidate in candidates:
        if not candidate or not os.path.exists(candidate):
            continue
        try:
            result = subprocess.run(
                [candidate, "ip", "-4"], capture_output=True, text=True, timeout=10
            )
        except (OSError, subprocess.SubprocessError):
            continue
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if lines:
            return lines[0]
    return ""


def _default_route_ip() -> str:
    """本机对外地址（默认路由源地址）—— UDP connect 技巧，不真发包。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return ""
    try:
        sock.settimeout(1.0)
        sock.connect(("1.1.1.1", 80))
        return str(sock.getsockname()[0])
    except OSError:
        return ""
    finally:
        sock.close()


def resolve_bind_spec(spec: str) -> str:
    """`auto` ⇒ 本机当前尾网地址（回退默认路由地址）；其它 ⇒ 原样。

    ⚠ 2026-12-24: 写死 `192.168.77.x` ⇒ 本机换网段后绑不上 ⇒
    launchd KeepAlive 每轮 exit 1 ⇒ 累计失败 7187 次(thrash)⇒ 服务一直没起来。
    ⇒ 改 `auto`: **每次启动重新解析**(同 local-ops `bin/ollama-server-launch.sh`
    2026-12-10 的「每轮重解析」修法), 绑失败再解析一次重试。
    """
    if spec != "auto":
        return spec
    address = _tailscale_ip() or _default_route_ip()
    if not address:
        raise RuntimeError("无法解析本机当前地址(auto) ⇒ 请显式给 --bind <IP>")
    return address

async def run_server(
    binds: Sequence[str],
    port: int,
    upstreams: Sequence[tuple[str, int, float]],
    *,
    http_upstreams: Sequence[tuple[str, int, float]] = (),
    allow_hosts: Iterable[str] = DEFAULT_ALLOW_HOSTS,
    allow_ports: Iterable[int] = DEFAULT_ALLOW_PORTS,
    allow_patterns: Iterable[re.Pattern[str]] = DEFAULT_ALLOW_HOST_PATTERNS,
    allow_pattern_ports: Iterable[int] = DEFAULT_ALLOW_PATTERN_PORTS,
    fleet_derp_hosts: Iterable[str] = DEFAULT_ALLOW_FLEET_DERP_HOSTS,
    fleet_derp_ports: Iterable[int] = DEFAULT_ALLOW_FLEET_DERP_PORTS,
    cloud_api_hosts: Iterable[str] = DEFAULT_ALLOW_CLOUD_API_HOSTS,
    cloud_api_ports: Iterable[int] = DEFAULT_ALLOW_CLOUD_API_PORTS,
    direct_hosts: Iterable[str] = DEFAULT_DIRECT_HOSTS,
    direct_ports: Iterable[int] = DEFAULT_DIRECT_PORTS,
    direct_first_hosts: Iterable[str] = DEFAULT_CONTROLPLANE_DIRECT_FIRST_HOSTS,
    direct_fallback: bool = True,
    active_tasks: set[asyncio.Task[object]] | None = None,
) -> list[asyncio.AbstractServer]:
    """在所有指定的显式 IP 上启动 TCP 监听 (绝不允许 0.0.0.0)。"""
    servers: list[asyncio.AbstractServer] = []
    for spec in binds:
        if spec.strip() in ("0.0.0.0", "::", "*"):
            raise ValueError(f"安全限制: 禁止绑定通配地址 {spec!r}")
        addr = resolve_bind_spec(spec)
        for attempt in range(2):
            try:
                srv = await asyncio.start_server(
                    lambda r, w: handle_client(
                        r,
                        w,
                        upstreams=upstreams,
                        http_upstreams=http_upstreams,
                        allow_hosts=allow_hosts,
                        allow_ports=allow_ports,
                        allow_patterns=allow_patterns,
                        allow_pattern_ports=allow_pattern_ports,
                        fleet_derp_hosts=fleet_derp_hosts,
                        fleet_derp_ports=fleet_derp_ports,
                        cloud_api_hosts=cloud_api_hosts,
                        cloud_api_ports=cloud_api_ports,
                        direct_hosts=direct_hosts,
                        direct_ports=direct_ports,
                        direct_first_hosts=direct_first_hosts,
                        direct_fallback=direct_fallback,
                        active_tasks=active_tasks,
                    ),
                    host=addr,
                    port=port,
                )
                break
            except OSError as exc:
                try:
                    new_addr = resolve_bind_spec(spec) if spec == "auto" else ""
                except RuntimeError:
                    new_addr = ""
                if not new_addr or new_addr == addr or attempt == 1:
                    raise
                LOG.warning("绑定 %s 失败(%s) ⇒ 重新解析为 %s 重试", addr, exc, new_addr)
                addr = new_addr
        servers.append(srv)
        LOG.info("listening on %s:%d (upstreams=%s direct_fallback=%s)", addr, port, upstreams, direct_fallback)
    return servers


async def shutdown_servers(
    servers: Sequence[asyncio.AbstractServer],
    active_tasks: set[asyncio.Task[object]],
    *,
    timeout: float = 2.0,
) -> None:
    """快速停机: 停止监听, 取消活跃转发任务并主动关闭客户端连接, 避免 systemd 90s SIGTERM 挂死。"""
    for srv in servers:
        srv.close()
    pending = [t for t in list(active_tasks) if not t.done()]
    for task in pending:
        task.cancel()
    if pending:
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=timeout)
        except asyncio.TimeoutError:
            pass
    for srv in servers:
        if hasattr(srv, "close_clients"):
            srv.close_clients()
        try:
            await asyncio.wait_for(srv.wait_closed(), timeout=timeout)
        except asyncio.TimeoutError:
            if hasattr(srv, "abort_clients"):
                srv.abort_clients()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bind", action="append", default=None, help="监听 IP (可多次指定; auto = 本机当前尾网地址, 默认 auto 与 127.0.0.1)")
    ap.add_argument("--port", type=int, default=17890, help="监听端口 (默认 17890)")
    ap.add_argument("--upstream", action="append", default=None, help="SOCKS5 上行 host:port (按顺序容灾, 默认 127.0.0.1:17891, 127.0.0.1:17892)")
    ap.add_argument("--http-upstream", action="append", default=None,
                    help="HTTP CONNECT 上行 host:port (可多次指定)。"
                         "用于「本机没有出网、但同网段另一台有出网」时借道 —— "
                         "上游应当也是**本工具**, 这样白名单仍在链路上守(台账 §0.59)")
    ap.add_argument("--no-direct-fallback", action="store_true", help="禁用双 SOCKS5 均不可达时的直连降级")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    # ⚠⚠⚥ 抬 fd 上限必须**在**开始收连接**之前**做 ⇒⇒ launchd 给的 256 根本不够用
    LOG.info("fd 软上限: %s", _raise_fd_limit())

    binds = args.bind if args.bind else ["auto", "127.0.0.1"]
    upstream_specs = args.upstream if args.upstream else ["127.0.0.1:17891", "127.0.0.1:17892"]
    upstreams = [
        parse_upstream_spec(spec, 3.5 if idx == 0 else 4.5)
        for idx, spec in enumerate(upstream_specs)
    ]
    # ⚠ HTTP 上行**排最前**(见 open_upstream 的顺序说明)⇒⇒ 站点自己没出网时它是唯一能用的路。
    http_upstreams = [
        parse_upstream_spec(spec, 4.5)
        for spec in (args.http_upstream or [])
    ]

    async def _serve() -> None:
        active_tasks: set[asyncio.Task[object]] = set()
        servers = await run_server(
            binds,
            args.port,
            upstreams,
            http_upstreams=http_upstreams,
            direct_fallback=not args.no_direct_fallback,
            active_tasks=active_tasks,
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        await stop.wait()
        await shutdown_servers(servers, active_tasks)

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
