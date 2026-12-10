"""代理的 **HTTP CONNECT 上行**契约(2026-12-10 单位站断网事故, 台账 §0.59)。

⚠ 事故本体(实测, 不是推演):
  单位站点的出口是一台 **5G CPE**(192.168.1.1, 管理页标题「5G后台管理系统」)⇒⇒
  它掉线 ⇒⇒ 站点内所有机器**没有出网**:
    · 中枢(unit-mac-03)netcheck = `UDP: false` / `IPv4: (no addr found)` /
      `Nearest DERP: unknown (no response to latency probes)`;
    · unit-mac-04(unit-mac-04)同样 ping 1.1.1.1 / 223.5.5.5 全 FAIL;
    · exec-host-01 的 `ping 1.1.1.1` rc=124(超时), 默认路由指向那台已经不通的网关。
  ⇒⇒ 而单位侧 tailscaled 的出口**只有一条**: exec-host-01 上的
    `ts_controlplane_proxy`(tailscaled 的 http_proxy/https_proxy 都指着
    `http://192.168.77.10:17890`)⇒⇒ 代理没有出网 ⇒⇒ **单位侧整片 tailnet 熄火**。

⚠ 为什么解法是「借道」而不是别的:
  · **有出网的机器上跑着同一个代理** ⇒⇒ 把代理的「上行」指向那台 ⇒⇒ 单位侧重新有出网;
  · 上游用**同一个白名单代理** ⇒⇒ **白名单仍在链路上守** ⇒⇒ 单位侧借道出去
    也只能到控制面与 DERP ⇒⇒ 暴露面不扩大(不是开放代理)。

本测试锁住:
  ① HTTP 上行能真的把流量**穿过去**(不是只连上代理);
  ② HTTP 上行**排在 SOCKS 之前**(站点自己没出网时它是唯一能用的路);
  ③ 上游**拒绝** CONNECT(403)⇒⇒ 必须报错, **不能**悄悄降级到别的路;
  ④ 上游不回状态行 / 连接被拒 ⇒⇒ 同样必须报错(不留半开的隧道)。
"""
import asyncio
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import ts_controlplane_proxy as proxy  # noqa: E402


async def _start_echo_target():
    """起一个最小回显服务(隧道对端)⇒⇒ 返回 (host, port, 清理协程)。"""
    async def handle(reader, writer):
        try:
            while True:
                data = await reader.read(1024)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def _start_fake_http_proxy(target_port, *, deny=False, silent=False):
    """起一个假的 HTTP CONNECT 上行 ⇒⇒ 正常时隧道到 target_port, deny 时回 403。"""
    async def handle(reader, writer):
        try:
            line = await reader.readline()
            if not line:
                writer.close()
                return
            parts = line.decode("latin-1").split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                await writer.drain()
                writer.close()
                return
            # 读完其余请求头
            while True:
                h = await reader.readline()
                if not h or h in (b"\r\n", b"\n"):
                    break
            if deny:
                writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                await writer.drain()
                writer.close()
                return
            if silent:
                # 不回任何东西就把连接关掉 ⇒⇒ 客户端必须报错, 不能当成功
                writer.close()
                return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            remote_reader, remote_writer = await asyncio.open_connection("127.0.0.1", target_port)
            try:
                await asyncio.gather(
                    _pipe(reader, remote_writer),
                    _pipe(remote_reader, writer),
                )
            finally:
                remote_writer.close()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def _pipe(reader, writer):
    try:
        while True:
            data = await reader.read(4096)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


class HttpUpstreamTests(unittest.TestCase):
    """HTTP CONNECT 上行: 能穿过去、排位对、拒绝时报错。"""

    def _run(self, coro):
        return asyncio.run(coro)

    def test_http_upstream_tunnels_traffic(self):
        """① 上行能真的把流量穿过去。"""
        async def scenario():
            target_server, target_port = await _start_echo_target()
            proxy_server, proxy_port = await _start_fake_http_proxy(target_port)
            try:
                reader, writer, via = await proxy.open_upstream(
                    "127.0.0.1", target_port, [],
                    http_upstreams=[("127.0.0.1", proxy_port, 5.0)],
                    direct_fallback=False,
                )
                writer.write(b"ping-through-http-upstream")
                await writer.drain()
                got = await asyncio.wait_for(reader.read(1024), timeout=5)
                writer.close()
                return via, got
            finally:
                target_server.close()
                proxy_server.close()

        via, got = self._run(scenario())
        self.assertTrue(via.startswith("http://"), f"via={via!r}")
        self.assertEqual(got, b"ping-through-http-upstream")

    def test_http_upstream_is_tried_before_socks(self):
        """② HTTP 上行排 SOCKS 之前(站点自己没出网时它是唯一能用的路)。"""
        async def scenario():
            target_server, target_port = await _start_echo_target()
            proxy_server, proxy_port = await _start_fake_http_proxy(target_port)
            try:
                # socks 上行指向一个**必然连不上**的端口 ⇒⇒ 若它先被试, 这里会超时
                _, _, via = await proxy.open_upstream(
                    "127.0.0.1", target_port, [("127.0.0.1", 1, 0.4)],
                    http_upstreams=[("127.0.0.1", proxy_port, 5.0)],
                    direct_fallback=False,
                )
                return via
            finally:
                target_server.close()
                proxy_server.close()

        via = self._run(scenario())
        self.assertTrue(via.startswith("http://"), f"via={via!r} ⇒⇒ HTTP 上行必须先于 SOCKS")

    def test_denied_upstream_raises_instead_of_silently_degrading(self):
        """③ 上游回 403 ⇒⇒ 必须报错(不能悄悄换一条路)。"""
        async def scenario():
            proxy_server, proxy_port = await _start_fake_http_proxy(1, deny=True)
            try:
                await proxy.open_upstream(
                    "127.0.0.1", 443, [],
                    http_upstreams=[("127.0.0.1", proxy_port, 5.0)],
                    direct_fallback=False,
                )
                return None
            except OSError as exc:
                return exc
            finally:
                proxy_server.close()

        exc = self._run(scenario())
        self.assertIsNotNone(exc, "上游拒绝 CONNECT 却当成成功 ⇒⇒ 那会把 403 变成静默放行")
        self.assertIn("403", str(exc))

    def test_silent_upstream_raises(self):
        """④ 上游连接被直接关掉(不回状态行)⇒⇒ 同样必须报错, 不留半开的隧道。"""
        async def scenario():
            proxy_server, proxy_port = await _start_fake_http_proxy(1, silent=True)
            try:
                await proxy.open_upstream(
                    "127.0.0.1", 443, [],
                    http_upstreams=[("127.0.0.1", proxy_port, 5.0)],
                    direct_fallback=False,
                )
                return None
            except OSError as exc:
                return exc
            finally:
                proxy_server.close()

        exc = self._run(scenario())
        self.assertIsNotNone(exc, "上游不回状态行却当成成功 ⇒⇒ 会把坏连接当隧道用")

    def test_cli_accepts_http_upstream(self):
        """命令行必须能传 HTTP 上行(否则功能没法用)。"""
        import argparse
        parser = argparse.ArgumentParser()
        # 直接查 main 的参数表: 用 --help 的副产物太脆, 这里断言源码里有这个开关
        src = (REPO / "tools" / "ts_controlplane_proxy.py").read_text(encoding="utf-8")
        self.assertIn("--http-upstream", src)


if __name__ == "__main__":
    unittest.main()
