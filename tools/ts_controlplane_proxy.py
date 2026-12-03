#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""单位实验网 Tailscale 控制面专用 HTTP CONNECT -> 多上行 SOCKS5 白名单代理。

设计约束:
1. 只允许 HTTP CONNECT 到精确白名单域名及 443/80 端口, 非白名单一律 403 Forbidden, 绝不成为开放代理;
2. 上行通过 SOCKS5 ATYP=0x03 (域名交由海外 VPS 端解析, 绕过本地 DNS 污染), 并支持多上行顺序故障切换;
3. 仅允许绑定明确指定的内网/回环 IP (--bind), 绝不默认 0.0.0.0。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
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

DEFAULT_DIRECT_HOSTS: frozenset[str] = frozenset({
    "derp.fshwjw.top",
    "derp-bj.fshwjw.top",
    "derp-bj2.fshwjw.top",
    "120.48.23.127",
    "derp-light.fshwjw.top",
})
DEFAULT_DIRECT_PORTS: frozenset[int] = frozenset({443, 8443})

LOG = logging.getLogger("ts_controlplane_proxy")


def is_allowed(
    host: str,
    port: int,
    allow_hosts: Iterable[str] = DEFAULT_ALLOW_HOSTS,
    allow_ports: Iterable[int] = DEFAULT_ALLOW_PORTS,
) -> bool:
    """校验目标主机名与端口是否在严格白名单内。"""
    normalized = host.strip().rstrip(".").lower()
    if not normalized or len(normalized) > 253:
        return False
    allowed_set = {h.strip().rstrip(".").lower() for h in allow_hosts}
    return normalized in allowed_set and port in set(allow_ports)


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


async def _close_writer(writer: asyncio.StreamWriter | None) -> None:
    if writer is None:
        return
    try:
        if not writer.is_closing():
            writer.close()
        await writer.wait_closed()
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


async def open_upstream(
    host: str,
    port: int,
    upstreams: Sequence[tuple[str, int, float]],
    *,
    direct_fallback: bool = True,
    direct_timeout: float = 4.5,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    """按顺序尝试多路 SOCKS5 上行, 全部失败后按配置决定是否降级直连。"""
    errors: list[str] = []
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


async def handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    *,
    upstreams: Sequence[tuple[str, int, float]],
    allow_hosts: Iterable[str] = DEFAULT_ALLOW_HOSTS,
    allow_ports: Iterable[int] = DEFAULT_ALLOW_PORTS,
    direct_hosts: Iterable[str] = DEFAULT_DIRECT_HOSTS,
    direct_ports: Iterable[int] = DEFAULT_DIRECT_PORTS,
    direct_fallback: bool = True,
    direct_timeout: float = 4.5,
) -> None:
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
        allow_socks = is_allowed(host, port, allow_hosts=allow_hosts, allow_ports=allow_ports)
        allow_direct = (not allow_socks) and is_allowed(host, port, allow_hosts=direct_hosts, allow_ports=direct_ports)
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
                    direct_fallback=direct_fallback,
                    direct_timeout=direct_timeout,
                )
            except OSError as exc:
                LOG.error("[FAIL] peer=%s target=%s:%d err=%s", peer, host, port, exc)
                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 11\r\n\r\nBad Gateway")
                await client_writer.drain()
                return

            LOG.info("[ALLOW] peer=%s target=%s:%d via=%s", peer, host, port, via)

        client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client_writer.drain()

        await asyncio.gather(
            _pipe(client_reader, up_writer),
            _pipe(up_reader, client_writer),
            return_exceptions=True,
        )
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        await _close_writer(up_writer)
        await _close_writer(client_writer)


async def run_server(
    binds: Sequence[str],
    port: int,
    upstreams: Sequence[tuple[str, int, float]],
    *,
    allow_hosts: Iterable[str] = DEFAULT_ALLOW_HOSTS,
    allow_ports: Iterable[int] = DEFAULT_ALLOW_PORTS,
    direct_hosts: Iterable[str] = DEFAULT_DIRECT_HOSTS,
    direct_ports: Iterable[int] = DEFAULT_DIRECT_PORTS,
    direct_fallback: bool = True,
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
                allow_hosts=allow_hosts,
                allow_ports=allow_ports,
                direct_hosts=direct_hosts,
                direct_ports=direct_ports,
                direct_fallback=direct_fallback,
            ),
            host=addr,
            port=port,
        )
        servers.append(srv)
        LOG.info("listening on %s:%d (upstreams=%s direct_fallback=%s)", addr, port, upstreams, direct_fallback)
    return servers


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bind", action="append", default=None, help="监听 IP (可多次指定, 默认 192.168.77.10 与 127.0.0.1)")
    ap.add_argument("--port", type=int, default=17890, help="监听端口 (默认 17890)")
    ap.add_argument("--upstream", action="append", default=None, help="SOCKS5 上行 host:port (按顺序容灾, 默认 127.0.0.1:17891, 127.0.0.1:17892)")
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

    async def _serve() -> None:
        servers = await run_server(
            binds,
            args.port,
            upstreams,
            direct_fallback=not args.no_direct_fallback,
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        await stop.wait()
        for srv in servers:
            srv.close()
            await srv.wait_closed()

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
