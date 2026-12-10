#!/usr/bin/env -S uv run --script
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
import re
import signal
import socket
import struct
import sys
from collections.abc import Iterable, Sequence

DEFAULT_ALLOW_HOSTS: frozenset[str] = frozenset({
    "controlplane.tailscale.com",
    "login.tailscale.com",
    "log.tailscale.com",
    "log.tailscale.io",
})
DEFAULT_ALLOW_PORTS: frozenset[int] = frozenset({443, 80})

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
    # ⚠ 2026-12-09 清掉两条**死条目**(只减不放):
    #   derp-bj.fshwjw.top  —— bj-aly 的 DERP, 2026-12-03 已停(derper 停 + 证书回收)
    #   derp-light.fshwjw.top —— tencent-light-01 的 DERP, 2026-12-03 退役撤收
    #   两条都不再被任何 region 指向 ⇒ 留在白名单里只是"多放行两个死域名"。
})
DEFAULT_DIRECT_PORTS: frozenset[int] = frozenset({443, 8443})

# ⚠⚠⚥ 舰队**自建 DERP** 的端点 —— 单独第三层(2026-12-10 实测, 台账 §0.60)
#   控制台 region 900(shanghai) 与 901(bjc)**都指向** derp.fshwjw.top(43.142.115.242);
#   节点形态 = HostName=derp.fshwjw.top / 无 IPv4 ⇒⇒ tailscaled 按**主机名**拨号 ⇒ 端口 8443。
#   ⚠ 为什么必须**上行可达**(这一层就是为此存在的):
#     这两个 region 原本只在**直连**名单里 ⇒⇒ 站点没有出网时直连必失败
#     ⇒⇒ 站点只能退到公共 DERP(实测落到 sfo)⇒⇒ 与对端(bjc)**不在同一台中继**
#     ⇒⇒ 数据面中继不通 ⇒⇒ 症状: 中枢 status 里 home-pc-01 显示 relay "bjc",
#        而 `tailscale ping 100.64.43.36` 超时(2026-12-10 实测, 台账 §0.60 §二)。
#     ⇒⇒ 把这几个端点放进**上行**层, 站点就能用回自己那台中国中继。
#   ⚠ 端口按最小: 443(证书名形态的备用端口) + 8443(自建 derper 的真实数据面端口)。
#   ⚠ 两条已退役的自建域名(derp-bj / derp-light)**不许**借这次改动进来。
DEFAULT_ALLOW_FLEET_DERP_HOSTS: frozenset[str] = frozenset({
    "derp.fshwjw.top",      # 在役: region 900 + 901 的节点主机名
    "43.142.115.242",       # 同一台的裸 IP(控制台按 IP 解析时的形态)
    "derp-bj2.fshwjw.top",  # 倒备(bd-bj 的 derp-bj2)
    "120.48.23.127",        # 倒备的裸 IP(控制台形态 HostName=IPv4)
})
DEFAULT_ALLOW_FLEET_DERP_PORTS: frozenset[int] = frozenset({443, 8443})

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
) -> bool:
    """校验目标主机名与端口是否在严格白名单内。

    ⚠ 白名单由三部分组成: **精确主机名集合**(端口用 allow_ports)+ **锚定的正则族**
      (端口用 allow_pattern_ports, 默认只有 443)+ **舰队自建 DERP 端点集合**
      (端口用 fleet_derp_ports, 默认 443/8443)。
    ⚠ 直连那条路径显式传 `allow_patterns=()` 与 `fleet_derp_hosts=()`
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
    #   端口与直连那一支一致 ⇒⇒ 放行面仍然只有 4 个端点 × 2 个端口。
    fleet_set = {h.strip().rstrip(".").lower() for h in fleet_derp_hosts}
    if normalized in fleet_set:
        return port in set(fleet_derp_ports)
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
    """在 TCP socket 上开启内核 Keepalive, 防止 CGNAT/直连静默黑洞造成永久 ESTAB 僵尸连接。"""
    if writer is None:
        return
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "TCP_KEEPIDLE"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
        if hasattr(socket, "TCP_KEEPINTVL"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
        if hasattr(socket, "TCP_KEEPCNT"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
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


async def open_upstream(
    host: str,
    port: int,
    upstreams: Sequence[tuple[str, int, float]],
    *,
    http_upstreams: Sequence[tuple[str, int, float]] = (),
    direct_fallback: bool = True,
    direct_timeout: float = 4.5,
    retry_delay: float = 1.2,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    """按顺序尝试多路上行: **HTTP 上行 → SOCKS5 上行 → 直连降级**。

    ⚠ 顺序是刻意的(2026-12-10 单位站断网事故): HTTP 上行排在最前, 因为它是
      「借道**有出网**的那台机器上的白名单代理」⇒⇒ 站点自己没出网时它是唯一能用的路。
    ⚠ SOCKS5 上行保留在后面: 站点自己有出网时, 走 SOCKS 隧道仍是首选(不改既有行为)。
    """
    errors: list[str] = []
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
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=direct_timeout,
            )
            return reader, writer, "direct"
        except (OSError, asyncio.TimeoutError) as exc:
            errors.append(f"direct -> {type(exc).__name__}: {exc}")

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
    direct_hosts: Iterable[str] = DEFAULT_DIRECT_HOSTS,
    direct_ports: Iterable[int] = DEFAULT_DIRECT_PORTS,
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
                                 fleet_derp_ports=fleet_derp_ports)
        # ⚠ 直连那条路径**不认正则族、也不认舰队 DERP 层** ⇒ ⇒ 只有写死的主机名能直连
        #   ⇒ ⇒ 「哪一族走 SOCKS、哪一族走直连」是显式的。
        allow_direct = (not allow_socks) and is_allowed(host, port, allow_hosts=direct_hosts,
                                                        allow_ports=direct_ports,
                                                        allow_patterns=(),
                                                        fleet_derp_hosts=(),
                                                        fleet_derp_ports=())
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
    direct_hosts: Iterable[str] = DEFAULT_DIRECT_HOSTS,
    direct_ports: Iterable[int] = DEFAULT_DIRECT_PORTS,
    direct_fallback: bool = True,
    active_tasks: set[asyncio.Task[object]] | None = None,
) -> list[asyncio.AbstractServer]:
    """在所有指定的显式 IP 上启动 TCP 监听 (绝不允许 0.0.0.0)。"""
    servers: list[asyncio.AbstractServer] = []
    for addr in binds:
        if addr.strip() in ("0.0.0.0", "::", "*"):
            raise ValueError(f"安全限制: 禁止绑定通配地址 {addr!r}")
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
                direct_hosts=direct_hosts,
                direct_ports=direct_ports,
                direct_fallback=direct_fallback,
                active_tasks=active_tasks,
            ),
            host=addr,
            port=port,
        )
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
    ap.add_argument("--bind", action="append", default=None, help="监听 IP (可多次指定, 默认 192.168.77.10 与 127.0.0.1)")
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

    binds = args.bind if args.bind else ["192.168.77.10", "127.0.0.1"]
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
