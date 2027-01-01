"""ts_controlplane_proxy 并行竞速 + 自适应熔断 + 败者资源回收契约测试。"""
import asyncio
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import ts_controlplane_proxy as proxy  # noqa: E402


class _FakeWriter:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class ProxyUpstreamRacingTests(unittest.TestCase):
    def setUp(self):
        proxy.reset_upstream_breakers()

    def tearDown(self):
        proxy.reset_upstream_breakers()

    def test_parallel_racing_picks_fast_healthy_over_slow_dead(self):
        async def fake_socks(uh, up, th, tp, to):
            if up == 1111:
                await asyncio.sleep(5)
                raise OSError("should have been cancelled")
            await asyncio.sleep(0.03)
            return object(), _FakeWriter()

        async def scenario():
            t0 = asyncio.get_running_loop().time()
            with mock.patch.object(proxy, "_dial_socks5", fake_socks):
                r, w, via = await proxy.open_upstream(
                    "controlplane.tailscale.com", 443,
                    [("127.0.0.1", 1111, 5.0), ("127.0.0.1", 2222, 5.0)],
                    direct_fallback=False,
                )
            dt = asyncio.get_running_loop().time() - t0
            w.close()
            return via, dt

        via, dt = asyncio.run(scenario())
        self.assertTrue(via.startswith("socks5://"), via)
        self.assertLess(dt, 0.5, f"并行竞速不应被慢上游拖住，实测 {dt:.3f}s")

    def test_breaker_skips_repeatedly_failing_upstream(self):
        calls = {"bad": 0, "good": 0}

        async def fake_socks(uh, up, th, tp, to):
            if up == 1111:
                calls["bad"] += 1
                raise OSError("Connection refused")
            calls["good"] += 1
            return object(), _FakeWriter()

        with mock.patch.object(proxy, "_dial_socks5", fake_socks):
            # 两次仅坏上游的调用 -> 触发熔断（阈值=2）
            for _ in range(2):
                with self.assertRaises(OSError):
                    asyncio.run(proxy.open_upstream(
                        "h", 443, [("127.0.0.1", 1111, 0.2)],
                        direct_fallback=False, retry_delay=0,
                    ))
            self.assertTrue(proxy._upstream_is_open("socks", "127.0.0.1", 1111, __import__("time").monotonic()))
            # 第三次同时给坏和好上游：坏上游熔断中被跳过，坏上游计数不再增加
            r, w, via = asyncio.run(proxy.open_upstream(
                "h", 443, [("127.0.0.1", 1111, 0.2), ("127.0.0.1", 2222, 0.2)],
                direct_fallback=False,
            ))
            w.close()
        self.assertEqual(calls["bad"], 2, f"熔断上游不应再被拨号: {calls}")
        self.assertEqual(calls["good"], 1)

    def test_all_breakers_open_half_open_still_races(self):
        async def fake_socks(uh, up, th, tp, to):
            return object(), _FakeWriter()

        now = __import__("time").monotonic()
        proxy._UPSTREAM_BREAKER[("socks", "127.0.0.1", 1111)] = (0, now + 60)
        proxy._UPSTREAM_BREAKER[("socks", "127.0.0.1", 2222)] = (0, now + 60)
        with mock.patch.object(proxy, "_dial_socks5", fake_socks):
            r, w, via = asyncio.run(proxy.open_upstream(
                "h", 443, [("127.0.0.1", 1111, 0.2), ("127.0.0.1", 2222, 0.2)],
                direct_fallback=False,
            ))
            w.close()
        self.assertTrue(via.startswith("socks5://"), via)

    def test_http_403_error_message_preserved(self):
        async def deny_http(ph, pp, th, tp, to):
            raise OSError("HTTP CONNECT 上游拒绝: 403")

        with mock.patch.object(proxy, "_dial_http_connect", deny_http):
            with self.assertRaises(OSError) as ctx:
                asyncio.run(proxy.open_upstream(
                    "h", 443, [], http_upstreams=[("127.0.0.1", 18080, 0.5)],
                    direct_fallback=False,
                ))
        self.assertIn("403", str(ctx.exception))

    def test_abandoned_success_writer_is_closed(self):
        made: list[_FakeWriter] = []

        async def fake_socks(uh, up, th, tp, to):
            await asyncio.sleep(0.005 if up == 1111 else 0.08)
            w = _FakeWriter()
            made.append(w)
            return object(), w

        with mock.patch.object(proxy, "_dial_socks5", fake_socks):
            r, w, via = asyncio.run(proxy.open_upstream(
                "h", 443, [("127.0.0.1", 1111, 1.0), ("127.0.0.1", 2222, 1.0)],
                direct_fallback=False,
            ))
            w.close()
        # 其余非胜者 writer 必须全被关闭
        for item in made:
            if item is not w:
                self.assertTrue(item.closed, "被舍弃候选的 writer 未关闭（fd 泄漏）")


if __name__ == "__main__":
    unittest.main()

class PartialBindTests(unittest.TestCase):
    """--allow-partial-bind 仅跳过不可用显式绑定；默认仍严格报错；全不可用仍退出。"""

    def test_partial_bind_skips_missing_ip_keeps_loopback(self):
        fake_srv = object()
        calls = []

        async def fake_start_server(cb, host=None, port=None):
            calls.append(host)
            if host == "192.168.77.2":
                raise OSError(49, "Can't assign requested address")
            return fake_srv

        with mock.patch.object(proxy.asyncio, "start_server", fake_start_server):
            servers = asyncio.run(proxy.run_server(
                ["192.168.77.2", "127.0.0.1"], 17890, [],
                direct_fallback=True, skip_unavailable_binds=True,
            ))
        self.assertEqual(servers, [fake_srv])
        self.assertIn("127.0.0.1", calls)

    def test_default_strict_bind_still_raises_on_missing_ip(self):
        async def fake_start_server(cb, host=None, port=None):
            raise OSError(49, "Can't assign requested address")

        with mock.patch.object(proxy.asyncio, "start_server", fake_start_server):
            with self.assertRaises(OSError):
                asyncio.run(proxy.run_server(
                    ["192.168.77.2"], 17890, [], direct_fallback=True,
                ))

    def test_all_binds_unavailable_still_exits_error(self):
        async def fake_start_server(cb, host=None, port=None):
            raise OSError(49, "Can't assign requested address")

        with mock.patch.object(proxy.asyncio, "start_server", fake_start_server):
            with self.assertRaises(OSError):
                asyncio.run(proxy.run_server(
                    ["192.168.77.2", "192.168.77.99"], 17890, [],
                    direct_fallback=True, skip_unavailable_binds=True,
                ))


class ControlPlaneDirectFirstFlagTests(unittest.TestCase):
    def _capture_run_server_kwargs(self, extra_argv):
        captured = {}

        async def fake_run_server(*args, **kwargs):
            captured.update(kwargs)
            raise KeyboardInterrupt

        with mock.patch.object(
            sys, "argv",
            ["ts_controlplane_proxy.py", "--bind", "127.0.0.1"] + extra_argv,
        ), mock.patch.object(proxy, "run_server", fake_run_server):
            rc = proxy.main()
        self.assertEqual(rc, 0)
        return captured

    def test_default_keeps_controlplane_direct_first(self):
        kwargs = self._capture_run_server_kwargs([])
        self.assertEqual(
            set(kwargs["direct_first_hosts"]),
            set(proxy.DEFAULT_CONTROLPLANE_DIRECT_FIRST_HOSTS),
        )

    def test_flag_disables_controlplane_direct_first(self):
        kwargs = self._capture_run_server_kwargs(["--no-controlplane-direct-first"])
        self.assertEqual(kwargs["direct_first_hosts"], ())


class FleetDerpUpstreamRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_fleet_derp_skips_socks_tunnels_and_uses_http_upstream(self):
        socks_conns = []
        http_lines = []

        async def socks_handler(r, w):
            socks_conns.append(1)
            w.close()

        async def http_handler(r, w):
            hdr = await r.readuntil(b"\r\n\r\n")
            http_lines.append(hdr.decode("latin-1").splitlines()[0])
            w.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await w.drain()
            try:
                await r.read(1024)
            except Exception:
                pass
            w.close()

        socks_srv = await asyncio.start_server(socks_handler, host="127.0.0.1", port=0)
        http_srv = await asyncio.start_server(http_handler, host="127.0.0.1", port=0)
        socks_port = socks_srv.sockets[0].getsockname()[1]
        http_port = http_srv.sockets[0].getsockname()[1]

        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r, w,
                upstreams=[("127.0.0.1", socks_port, 2.0)],
                http_upstreams=[("127.0.0.1", http_port, 2.0)],
                direct_fallback=False,
                fleet_derp_hosts={"derp.fshwjw.top"},
                fleet_derp_ports={8443},
            ),
            host="127.0.0.1", port=0,
        )
        proxy_port = proxy_srv.sockets[0].getsockname()[1]
        try:
            r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
            w.write(b"CONNECT derp.fshwjw.top:8443 HTTP/1.1\r\nHost: derp.fshwjw.top:8443\r\n\r\n")
            await w.drain()
            status = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=3.0)
            self.assertTrue(status.startswith(b"HTTP/1.1 200"), status)
            w.close()
            await w.wait_closed()
            await asyncio.sleep(0.05)
            self.assertEqual(socks_conns, [], "舰队自建 DERP 不得送进 SSH SOCKS 隧道（permitopen 必拒）")
            self.assertEqual(http_lines, ["CONNECT derp.fshwjw.top:8443 HTTP/1.1"])
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()
            socks_srv.close()
            await socks_srv.wait_closed()
            http_srv.close()
            await http_srv.wait_closed()



class QuietAllowFlagTests(unittest.TestCase):
    def _capture_kwargs(self, extra_argv):
        captured = {}

        async def fake_run_server(*args, **kwargs):
            captured.update(kwargs)
            raise KeyboardInterrupt

        with mock.patch.object(
            sys, "argv", ["ts_controlplane_proxy.py", "--bind", "127.0.0.1"] + extra_argv,
        ), mock.patch.object(proxy, "run_server", fake_run_server):
            rc = proxy.main()
        self.assertEqual(rc, 0)
        return captured

    def test_default_log_allow_true(self):
        self.assertTrue(self._capture_kwargs([])["log_allow"])

    def test_quiet_allow_sets_log_allow_false(self):
        self.assertFalse(self._capture_kwargs(["--quiet-allow"])["log_allow"])


class QuietAllowBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def _run_once(self, log_allow_flag):
        async def echo_handler(r, w):
            data = await r.read(64)
            w.write(data)
            await w.drain()
            w.close()

        srv = await asyncio.start_server(echo_handler, host="127.0.0.1", port=0)
        up_port = srv.sockets[0].getsockname()[1]
        proxy_srv = await asyncio.start_server(
            lambda r, w: proxy.handle_client(
                r, w,
                upstreams=[],
                allow_hosts=(), allow_ports=(), allow_patterns=(),
                direct_hosts={"127.0.0.1"}, direct_ports={up_port},
                direct_fallback=False, log_allow=log_allow_flag,
            ),
            host="127.0.0.1", port=0,
        )
        pp = proxy_srv.sockets[0].getsockname()[1]
        info_logs = []
        try:
            r, w = await asyncio.open_connection("127.0.0.1", pp)
            w.write(f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\nHost: 127.0.0.1:{up_port}\r\n\r\n".encode())
            await w.drain()
            hdr = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=3.0)
            w.close()
            await w.wait_closed()
            await asyncio.sleep(0.05)
            return hdr, info_logs
        finally:
            proxy_srv.close()
            await proxy_srv.wait_closed()
            srv.close()
            await srv.wait_closed()

    async def test_quiet_allow_suppresses_allow_info_but_serves_200(self):
        # run via mock LOG.info capture
        logs = []
        with mock.patch.object(proxy.LOG, "info", side_effect=lambda m, *a: logs.append(m)):
            hdr, _ = await self._run_once(False)
        self.assertTrue(hdr.startswith(b"HTTP/1.1 200"), hdr)
        self.assertFalse(any("[ALLOW" in m for m in logs), logs)

    async def test_default_logs_allow_info(self):
        logs = []
        with mock.patch.object(proxy.LOG, "info", side_effect=lambda m, *a: logs.append(m)):
            hdr, _ = await self._run_once(True)
        self.assertTrue(hdr.startswith(b"HTTP/1.1 200"), hdr)
        self.assertTrue(any("[ALLOW" in m for m in logs), logs)
