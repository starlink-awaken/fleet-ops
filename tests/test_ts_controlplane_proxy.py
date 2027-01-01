"""ts_controlplane_proxy 单元测试: 白名单校验、CONNECT 解析、SOCKS5 转发与故障切换。"""
import asyncio
import socket
import struct
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ts_controlplane_proxy as proxy  # noqa: E402


async def _start_mock_socks5(reply_payload: bytes) -> tuple[asyncio.AbstractServer, int, list[tuple[str, int]]]:
    seen_targets: list[tuple[str, int]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            greeting = await reader.readexactly(3)
            if greeting[:2] != b"\x05\x01":
                writer.close()
                return
            writer.write(b"\x05\x00")
            await writer.drain()

            hdr = await reader.readexactly(4)
            _ver, _cmd, _rsv, atyp = hdr
            if atyp != 3:
                writer.write(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                await writer.drain()
                writer.close()
                return
            dlen = (await reader.readexactly(1))[0]
            host = (await reader.readexactly(dlen)).decode("ascii")
            port = struct.unpack("!H", await reader.readexactly(2))[0]
            seen_targets.append((host, port))

            writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            await writer.drain()

            payload = await reader.read(1024)
            writer.write(reply_payload + payload)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    srv = await asyncio.start_server(handle, host="127.0.0.1", port=0)
    port = srv.sockets[0].getsockname()[1]
    return srv, port, seen_targets


async def _start_echo_server(banner: bytes) -> tuple[asyncio.AbstractServer, int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            data = await reader.read(1024)
            writer.write(banner + data)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    srv = await asyncio.start_server(handle, host="127.0.0.1", port=0)
    return srv, srv.sockets[0].getsockname()[1]


def _unused_loopback_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AllowlistAndParseTests(unittest.TestCase):
    def test_allowlist_accepts_only_exact_tailscale_domains_and_ports(self):
        self.assertTrue(proxy.is_allowed("controlplane.tailscale.com", 443))
        self.assertTrue(proxy.is_allowed("ControlPlane.Tailscale.COM.", 443))
        self.assertTrue(proxy.is_allowed("login.tailscale.com", 443))
        self.assertTrue(proxy.is_allowed("log.tailscale.io", 443))
        self.assertTrue(proxy.is_allowed("controlplane.tailscale.com", 80))

        self.assertFalse(proxy.is_allowed("example.com", 443))
        self.assertFalse(proxy.is_allowed("127.0.0.1", 443))
        self.assertFalse(proxy.is_allowed("controlplane.tailscale.com", 22))
        self.assertFalse(proxy.is_allowed("evil-tailscale.com", 443))
        self.assertFalse(proxy.is_allowed("sub.evil-controlplane.tailscale.com", 443))

    def test_direct_allowlist_accepts_only_exact_derp_domains_and_ports(self):
        for host in ("derp.fshwjw.top", "derp-bj2.fshwjw.top", "120.48.23.127",
                     "176.122.177.208", "143.203.52.36", "82.156.154.76"):
            self.assertTrue(proxy.is_allowed(host, 443, allow_hosts=proxy.DEFAULT_DIRECT_HOSTS, allow_ports=proxy.DEFAULT_DIRECT_PORTS))
            self.assertTrue(proxy.is_allowed(host, 8443, allow_hosts=proxy.DEFAULT_DIRECT_HOSTS, allow_ports=proxy.DEFAULT_DIRECT_PORTS))
        self.assertTrue(proxy.is_allowed("43.173.115.36", 9443,
                                         allow_hosts=proxy.DEFAULT_DIRECT_HOSTS,
                                         allow_ports=proxy.DEFAULT_DIRECT_PORTS))
        self.assertFalse(proxy.is_allowed("derp.fshwjw.top", 22, allow_hosts=proxy.DEFAULT_DIRECT_HOSTS, allow_ports=proxy.DEFAULT_DIRECT_PORTS))
        self.assertFalse(proxy.is_allowed("evil.fshwjw.top", 8443, allow_hosts=proxy.DEFAULT_DIRECT_HOSTS, allow_ports=proxy.DEFAULT_DIRECT_PORTS))

    def test_retired_derp_domains_are_not_in_the_direct_allowlist(self):
        """2026-12-09: 两条**死** DERP 域名必须不在白名单里。

        derp-bj.fshwjw.top(bj-aly, 2026-12-03 停)与 derp-light.fshwjw.top(light, 2026-12-03
        退役撤收)都不再被任何 region 指向 ⇒ 留在白名单里只是多放行两个死域名。
        ⚠ 这条是**只减不放**的守卫: 以后有人"顺手把旧域名加回来"就会红。
        """
        for host in ("derp-bj.fshwjw.top", "derp-light.fshwjw.top"):
            self.assertNotIn(host, proxy.DEFAULT_DIRECT_HOSTS)
            self.assertFalse(proxy.is_allowed(host, 8443, allow_hosts=proxy.DEFAULT_DIRECT_HOSTS, allow_ports=proxy.DEFAULT_DIRECT_PORTS))

    def test_parse_connect_request_handles_valid_and_invalid_lines(self):
        self.assertEqual(
            proxy.parse_connect_request(b"CONNECT controlplane.tailscale.com:443 HTTP/1.1\r\nHost: x\r\n\r\n"),
            ("controlplane.tailscale.com", 443),
        )
        self.assertIsNone(proxy.parse_connect_request(b"GET http://controlplane.tailscale.com/ HTTP/1.1\r\n\r\n"))
        self.assertIsNone(proxy.parse_connect_request(b"CONNECT controlplane.tailscale.com HTTP/1.1\r\n\r\n"))
        self.assertIsNone(proxy.parse_connect_request(b"CONNECT user@controlplane.tailscale.com:443 HTTP/1.1\r\n\r\n"))


class ProxyForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_allowed_uses_socks5_atyp3_and_denies_other_hosts(self):
        socks_srv, socks_port, seen = await _start_mock_socks5(b"MOCK_S5:")
        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", socks_port, 2.0)],
                direct_fallback=False,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy_port = proxy_srv.sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(b"CONNECT controlplane.tailscale.com:443 HTTP/1.1\r\nHost: controlplane.tailscale.com:443\r\n\r\n")
            await w.drain()
            status = await r.readuntil(b"\r\n\r\n")
            self.assertTrue(status.startswith(b"HTTP/1.1 200"))
            w.write(b"HELLO")
            w.write_eof()
            await w.drain()
            echoed = await r.read()
            self.assertEqual(echoed, b"MOCK_S5:HELLO")
            w.close()
            await w.wait_closed()
            self.assertEqual(seen, [("controlplane.tailscale.com", 443)])

            r2, w2 = await asyncio.open_connection("127.0.0.1", proxy_port)
            w2.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
            await w2.drain()
            deny_resp = await r2.read()
            self.assertTrue(deny_resp.startswith(b"HTTP/1.1 403 Forbidden"))
            w2.close()
            await w2.wait_closed()
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()
            socks_srv.close()
            await socks_srv.wait_closed()

    async def test_controlplane_direct_first_keeps_socks_fallback(self):
        socks_srv, socks_port, seen_socks = await _start_mock_socks5(b"SOCKS:")
        direct_srv, direct_port = await _start_echo_server(b"DIRECT:")
        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", socks_port, 1.0)],
                allow_hosts={"127.0.0.1"},
                allow_ports={direct_port},
                direct_first_hosts={"127.0.0.1"},
                direct_fallback=True,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy_port = proxy_srv.sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(f"CONNECT 127.0.0.1:{direct_port} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            status = await r.readuntil(b"\r\n\r\n")
            self.assertTrue(status.startswith(b"HTTP/1.1 200"))
            w.write(b"DIRECT")
            w.write_eof()
            await w.drain()
            self.assertEqual(await r.read(), b"DIRECT:DIRECT")
            self.assertEqual(seen_socks, [])
            w.close()
            await w.wait_closed()
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()
            socks_srv.close()
            await socks_srv.wait_closed()
            direct_srv.close()
            await direct_srv.wait_closed()

        dead_port = _unused_loopback_port()
        socks_srv2, socks_port2, seen_socks2 = await _start_mock_socks5(b"SOCKS_FALLBACK:")
        proxy_srv2 = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", socks_port2, 1.0)],
                allow_hosts={"127.0.0.1"},
                allow_ports={dead_port},
                direct_first_hosts={"127.0.0.1"},
                direct_fallback=True,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy_port2 = proxy_srv2.sockets[0].getsockname()[1]
        try:
            r2, w2 = await asyncio.open_connection("127.0.0.1", proxy_port2)
            w2.write(f"CONNECT 127.0.0.1:{dead_port} HTTP/1.1\r\n\r\n".encode())
            await w2.drain()
            status2 = await r2.readuntil(b"\r\n\r\n")
            self.assertTrue(status2.startswith(b"HTTP/1.1 200"))
            w2.write(b"FALLBACK")
            w2.write_eof()
            await w2.drain()
            self.assertEqual(await r2.read(), b"SOCKS_FALLBACK:FALLBACK")
            self.assertEqual(seen_socks2, [("127.0.0.1", dead_port)])
            w2.close()
            await w2.wait_closed()
        finally:
            proxy_srv2.close()
            await proxy_srv2.wait_closed()
            socks_srv2.close()
            await socks_srv2.wait_closed()

    async def test_failover_between_primary_backup_socks5_and_direct_fallback(self):
        dead_port = _unused_loopback_port()
        backup_srv, backup_port, seen_backup = await _start_mock_socks5(b"BACKUP:")
        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", dead_port, 1.0), ("127.0.0.1", backup_port, 1.0)],
                direct_fallback=False,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy_port = proxy_srv.sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(b"CONNECT login.tailscale.com:443 HTTP/1.1\r\nHost: login.tailscale.com:443\r\n\r\n")
            await w.drain()
            status = await r.readuntil(b"\r\n\r\n")
            self.assertTrue(status.startswith(b"HTTP/1.1 200"))
            w.write(b"PING")
            w.write_eof()
            await w.drain()
            self.assertEqual(await r.read(), b"BACKUP:PING")
            self.assertEqual(seen_backup, [("login.tailscale.com", 443)])
            w.close()
            await w.wait_closed()
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()
            backup_srv.close()
            await backup_srv.wait_closed()

        echo_srv, echo_port = await _start_echo_server(b"DIRECT:")
        proxy2_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", dead_port, 1.0)],
                allow_hosts={"127.0.0.1"},
                allow_ports={echo_port},
                direct_fallback=True,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy2_port = proxy2_srv.sockets[0].getsockname()[1]

        try:
            r3, w3 = await asyncio.open_connection("127.0.0.1", proxy2_port)
            w3.write(f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\n\r\n".encode())
            await w3.drain()
            status3 = await r3.readuntil(b"\r\n\r\n")
            self.assertTrue(status3.startswith(b"HTTP/1.1 200"))
            w3.write(b"OK")
            w3.write_eof()
            await w3.drain()
            self.assertEqual(await r3.read(), b"DIRECT:OK")
            w3.close()
            await w3.wait_closed()
        finally:
            proxy2_srv.close()
            await proxy2_srv.wait_closed()
            echo_srv.close()
            await echo_srv.wait_closed()

    async def test_all_upstreams_down_without_fallback_returns_502(self):
        dead_port = _unused_loopback_port()
        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", dead_port, 1.0)],
                direct_fallback=False,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy_port = proxy_srv.sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(b"CONNECT controlplane.tailscale.com:443 HTTP/1.1\r\n\r\n")
            await w.drain()
            resp = await r.read()
            self.assertTrue(resp.startswith(b"HTTP/1.1 502 Bad Gateway"))
            w.close()
            await w.wait_closed()
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()

    async def test_direct_allowlist_bypasses_socks5_and_denies_wrong_port_or_subdomain(self):
        socks_srv, socks_port, seen_socks = await _start_mock_socks5(b"SOCKS:")
        direct_srv, direct_port = await _start_echo_server(b"DIRECT_DERP:")
        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r,
                w,
                upstreams=[("127.0.0.1", socks_port, 1.0)],
                direct_hosts={"127.0.0.1"},
                direct_ports={direct_port},
                direct_fallback=False,
            ),
            host="127.0.0.1",
            port=0,
        )
        proxy_port = proxy_srv.sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(f"CONNECT 127.0.0.1:{direct_port} HTTP/1.1\r\nHost: 127.0.0.1:{direct_port}\r\n\r\n".encode())
            await w.drain()
            status = await r.readuntil(b"\r\n\r\n")
            self.assertTrue(status.startswith(b"HTTP/1.1 200"))
            w.write(b"DERP")
            w.write_eof()
            await w.drain()
            self.assertEqual(await r.read(), b"DIRECT_DERP:DERP")
            self.assertEqual(seen_socks, [])
            w.close()
            await w.wait_closed()

            for blocked in (b"CONNECT derp-light.fshwjw.top:22 HTTP/1.1\r\n\r\n", b"CONNECT evil.fshwjw.top:8443 HTTP/1.1\r\n\r\n"):
                rb, wb = await asyncio.open_connection("127.0.0.1", proxy_port)
                wb.write(blocked)
                await wb.drain()
                resp = await rb.read()
                self.assertTrue(resp.startswith(b"HTTP/1.1 403 Forbidden"))
                wb.close()
                await wb.wait_closed()
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()
            socks_srv.close()
            await socks_srv.wait_closed()
            direct_srv.close()
            await direct_srv.wait_closed()

    async def test_upstream_eof_closes_idle_client_immediately(self):
        async def drop_immediately(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(b"BYE")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        up_srv = await asyncio.start_server(drop_immediately, host="127.0.0.1", port=0)
        up_port = up_srv.sockets[0].getsockname()[1]
        active: set[asyncio.Task[object]] = set()
        servers = await proxy.run_server(
            ["127.0.0.1"],
            0,
            upstreams=[],
            direct_hosts={"127.0.0.1"},
            direct_ports={up_port},
            direct_fallback=False,
            active_tasks=active,
        )
        proxy_port = servers[0].sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            status = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=1.0)
            self.assertTrue(status.startswith(b"HTTP/1.1 200"))
            # 客户端不关闭写端(模拟长轮询空闲), 上游断开后应立刻收到 EOF
            data = await asyncio.wait_for(r.read(), timeout=1.5)
            self.assertEqual(data, b"BYE")
            w.close()
            await w.wait_closed()
        finally:
            await proxy.shutdown_servers(servers, active, timeout=1.0)
            up_srv.close()
            await up_srv.wait_closed()

    async def test_shutdown_servers_closes_active_connections_fast(self):
        hold_evt = asyncio.Event()

        async def hold_open(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                await hold_evt.wait()
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

        up_srv = await asyncio.start_server(hold_open, host="127.0.0.1", port=0)
        up_port = up_srv.sockets[0].getsockname()[1]
        active: set[asyncio.Task[object]] = set()
        servers = await proxy.run_server(
            ["127.0.0.1"],
            0,
            upstreams=[],
            direct_hosts={"127.0.0.1"},
            direct_ports={up_port},
            direct_fallback=False,
            active_tasks=active,
        )
        proxy_port = servers[0].sockets[0].getsockname()[1]

        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            status = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=1.0)
            self.assertTrue(status.startswith(b"HTTP/1.1 200"))
            self.assertGreaterEqual(len(active), 1)
            await asyncio.wait_for(proxy.shutdown_servers(servers, active, timeout=1.5), timeout=2.0)
            eof = await asyncio.wait_for(r.read(), timeout=1.0)
            self.assertEqual(eof, b"")
            w.close()
            await w.wait_closed()
        finally:
            hold_evt.set()
            up_srv.close()
            await up_srv.wait_closed()

    async def test_no_direct_fallback_retries_transient_upstream_window(self):
        # 模拟双隧道瞬时不可达(第1次拨号失败), 短暂等待后上行恢复
        socks_srv, socks_port, seen = await _start_mock_socks5(b"RECOVERED:")
        socks_srv.close()
        await socks_srv.wait_closed()

        restarted: list[asyncio.AbstractServer] = []

        async def _bring_back() -> None:
            await asyncio.sleep(0.15)
            srv2 = await asyncio.start_server(
                lambda r, w: self._single_socks_reply(r, w, b"RECOVERED:", seen),
                host="127.0.0.1",
                port=socks_port,
            )
            restarted.append(srv2)

        task = asyncio.create_task(_bring_back())
        try:
            r, w, via = await proxy.open_upstream(
                "controlplane.tailscale.com",
                443,
                [("127.0.0.1", socks_port, 0.5)],
                direct_fallback=False,
                retry_delay=0.35,
            )
            self.assertEqual(via, f"socks5://127.0.0.1:{socks_port}")
            w.write(b"OK")
            w.write_eof()
            await w.drain()
            self.assertEqual(await r.read(), b"RECOVERED:OK")
            w.close()
            await w.wait_closed()
        finally:
            await task
            for s in restarted:
                s.close()
                await s.wait_closed()

    @staticmethod
    async def _single_socks_reply(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        prefix: bytes,
        seen: list[tuple[str, int]],
    ) -> None:
        try:
            await reader.readexactly(3)
            writer.write(b"\x05\x00")
            await writer.drain()
            await reader.readexactly(4)
            dlen = (await reader.readexactly(1))[0]
            host = (await reader.readexactly(dlen)).decode("ascii")
            port = struct.unpack("!H", await reader.readexactly(2))[0]
            seen.append((host, port))
            writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            await writer.drain()
            data = await reader.read(1024)
            writer.write(prefix + data)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


class TcpKeepaliveTests(unittest.TestCase):
    """2026-12-23: 僵尸连接是「有未确认数据在飞」的拥塞态, Keepalive 永不触发。

    实测证据(um870): `cwnd:1 backoff:13 rto:120000 bytes_retrans:18120 bytes_acked:19525
    lastrcv:821715ms Send-Q:22799` —— 连接在 ESTAB 里挂 13 分钟, 长轮询被拖死。
    ⇒ 必须加 TCP_USER_TIMEOUT。本组钉住这个契约。
    """

    class _FakeSock:
        def __init__(self) -> None:
            self.calls: list[tuple[int, int, int]] = []

        def setsockopt(self, level: int, opt: int, value: int) -> None:
            self.calls.append((level, opt, value))

    class _FakeWriter:
        def __init__(self, sock: "TcpKeepaliveTests._FakeSock") -> None:
            self._sock = sock

        def get_extra_info(self, name: str) -> object:
            return self._sock if name == "socket" else None

    def _apply(self) -> list[tuple[int, int, int]]:
        sock = self._FakeSock()
        proxy._enable_tcp_keepalive(self._FakeWriter(sock))
        return sock.calls

    def test_linux_sets_tcp_user_timeout(self):
        """Linux 必须同时设 SO_KEEPALIVE 与 TCP_USER_TIMEOUT。"""
        with (
            mock.patch.object(socket, "TCP_USER_TIMEOUT", 18, create=True),
            mock.patch.object(socket, "TCP_KEEPIDLE", 4, create=True),
        ):
            calls = self._apply()
        options = {opt: value for _level, opt, value in calls}
        self.assertEqual(options.get(socket.SO_KEEPALIVE), 1)
        self.assertEqual(options.get(18), proxy.TCP_USER_TIMEOUT_MS)
        self.assertEqual(options.get(4), 30)

    def test_user_timeout_value_is_tuned_for_high_rtt_links(self):
        """180s ≈ 实测 RTT(150–260ms)的 700 倍, 不能短到会误杀慢连接。"""
        self.assertGreaterEqual(proxy.TCP_USER_TIMEOUT_MS, 180_000)
        self.assertLessEqual(proxy.TCP_USER_TIMEOUT_MS, 300_000)

    def test_missing_constant_is_skipped_not_fatal(self):
        """macOS 无 TCP_USER_TIMEOUT / TCP_KEEPIDLE 常量 ⇒ 必须静默跳过且不崩。"""
        saved = {
            name: getattr(socket, name, None)
            for name in ("TCP_USER_TIMEOUT", "TCP_KEEPIDLE")
        }
        for name in saved:
            if hasattr(socket, name):
                delattr(socket, name)
        try:
            calls = self._apply()
        finally:
            for name, value in saved.items():
                if value is not None:
                    setattr(socket, name, value)
        options = {opt for _level, opt, _value in calls}
        self.assertIn(socket.SO_KEEPALIVE, options)
        self.assertNotIn(18, options)

    def test_none_writer_and_missing_socket_are_safe(self):
        proxy._enable_tcp_keepalive(None)

        class _NoSock:
            def get_extra_info(self, name: str) -> object:
                return None

        proxy._enable_tcp_keepalive(_NoSock())  # type: ignore[arg-type]


class ProxyProcessShutdownTests(unittest.TestCase):
    def test_sigterm_exits_zero_fast_with_stuck_dns_thread_and_long_lived_clients(self):
        import json
        import socket as socket_mod
        import subprocess

        with socket_mod.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        tools_dir = str(Path(__file__).resolve().parent.parent / "tools")
        child_src = (
            "import sys, time, asyncio\n"
            f"sys.path.insert(0, {tools_dir!r})\n"
            "import ts_controlplane_proxy as proxy\n"
            "_orig = proxy.run_server\n"
            "async def _wrapped(*a, **kw):\n"
            "    srvs = await _orig(*a, **kw)\n"
            "    asyncio.get_running_loop().run_in_executor(None, time.sleep, 30)\n"
            "    return srvs\n"
            "proxy.run_server = _wrapped\n"
            f"sys.argv = ['proxy', '--bind', '127.0.0.1', '--port', '{port}']\n"
            "sys.exit(proxy.main())\n"
        )
        driver_src = (
            "import json, signal, socket, subprocess, sys, time\n"
            f"child_src = {child_src!r}\n"
            "p = subprocess.Popen([sys.executable, '-c', child_src], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL)\n"
            f"port = {port}\n"
            "deadline = time.monotonic() + 5\n"
            "socks = []\n"
            "while time.monotonic() < deadline:\n"
            "    try:\n"
            "        s = socket.create_connection(('127.0.0.1', port), timeout=0.3)\n"
            "        socks.append(s)\n"
            "    except OSError:\n"
            "        time.sleep(0.05)\n"
            "        continue\n"
            "    break\n"
            "for _ in range(3):\n"
            "    try:\n"
            "        socks.append(socket.create_connection(('127.0.0.1', port), timeout=0.3))\n"
            "    except OSError:\n"
            "        pass\n"
            "time.sleep(0.4)\n"
            "t0 = time.monotonic()\n"
            "p.send_signal(signal.SIGTERM)\n"
            "try:\n"
            "    rc = p.wait(timeout=5)\n"
            "except subprocess.TimeoutExpired:\n"
            "    p.kill()\n"
            "    rc = p.wait(timeout=5)\n"
            "elapsed = time.monotonic() - t0\n"
            "for s in socks:\n"
            "    s.close()\n"
            "out = p.stdout.read() if p.stdout else ''\n"
            "print(json.dumps({'rc': rc, 'elapsed': elapsed, 'tail': out[-500:]}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", driver_src],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(result["rc"], 0, result)
        self.assertLess(result["elapsed"], 3.5, result)


if __name__ == "__main__":
    unittest.main()
