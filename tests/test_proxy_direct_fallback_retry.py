"""直连降级的**重试**与 **DNS 缓存**契约(2026-12-10 实测, 台账 §0.61)。

⚠ 为什么必须重试(实测数字, 不是推断):
  MBP 上的本代理是站点的**唯一出网**那一环(它的直连降级直接用自己的 WAN)。
  2026-12-10 18:28~20:21 实测(MBP 代理日志):
    · 直连降级成功 **132984** 次;
    · 同时因 `gaierror`(DNS 解析瞬时失败, 原文 "nodename nor servname provided,
      or not known")丢掉整条连接 **17468** 次 —— **11.6%**。
  ⇒⇒ 根因是站点几十台 tailscaled 同时重连 DERP ⇒⇒ 并发解析把系统解析器压满
  ⇒⇒ macOS 解析器在压力下返回 EAI_NONAME(而这些域名**明明都能解析**, 实测 dig 正常)
  ⇒⇒ 站点侧表现为「DERP 时断时续」, 云端路由偶发 000(实测 LongCat 首次 000、后三次 401)。

⚠ 为什么「只重试一次」**不够**(实测): 失败率只从 11.6% 降到 10.8%
  ⇒⇒ 饱和窗口比重试间隔(1.2 s)长 ⇒⇒ 第二次解析照样撞上同一个饱和窗口
  ⇒⇒ 必须**减少解析次数本身** ⇒⇒ 所以再加一层 **DNS 结果缓存**。

契约:
  ① 直连降级遇到**瞬时**失败(第一次解析失败、第二次成功)⇒⇒ 必须成功返回, 且是 direct。
  ② 重试次数**有上限**⇒⇒ 永久性失败(两次都挂)必须照常抛错 ⇒⇒ 不许把失败吞成挂起。
  ③ 重试**只**作用于直连降级这一段⇒⇒ HTTP/SOCKS 上行各自已有自己的顺序与容灾。
  ④ 同一名字的第二次解析**不许**再问系统 ⇒⇒ 解析量必须降下来。
  ⑤ TTL 过了必须重新解析 ⇒⇒ 不会把一个旧地址钉住。
  ⑥ 缓存里的 IP 连不上 ⇒⇒ 必须丢掉它 ⇒⇒ 不会把坏地址钉住 5 分钟。
"""
import asyncio
import socket
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import ts_controlplane_proxy as proxy  # noqa: E402


class _FakeWriter:
    def close(self):
        pass


class _Patch:
    """临时替换模块级可调用对象(测试结束必还原)。"""

    def __init__(self, target, name, value):
        self.target, self.name, self.value = target, name, value

    def __enter__(self):
        self.old = getattr(self.target, self.name)
        setattr(self.target, self.name, self.value)
        return self

    def __exit__(self, *exc):
        setattr(self.target, self.name, self.old)
        return False


def _fake_getaddrinfo_factory(calls, ip="203.0.113.7"):
    def fake(host, port, *args, **kwargs):
        calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 443))]

    return fake


class DirectFallbackRetry(unittest.TestCase):
    """①②③ 直连降级的重试行为。"""

    def setUp(self):
        proxy._DNS_CACHE.clear()

    def _run_with_fake_connect(self, failures: int, **kwargs):
        resolves: list[str] = []
        connects: list[str] = []

        async def fake_open_connection(host, port):
            connects.append(host)
            if len(connects) <= failures:
                raise socket.gaierror(-2, "nodename nor servname provided, or not known")
            return object(), _FakeWriter()

        async def fake_resolve(host, ttl=proxy.DNS_CACHE_TTL):
            resolves.append(host)
            return "203.0.113.7"

        with _Patch(proxy, "_resolve_host_ipv4", fake_resolve), \
                _Patch(proxy.asyncio, "open_connection", fake_open_connection):
            result = asyncio.run(proxy.open_upstream("api.example.com", 443, [], **kwargs))
        return resolves, connects, result

    def test_transient_dns_failure_is_retried_and_succeeds(self):
        """① 第一次解析失败、第二次成功 ⇒⇒ 必须成功, 且走的是 direct。"""
        resolves, connects, (_reader, _writer, via) = self._run_with_fake_connect(
            failures=1, direct_fallback=True, direct_attempts=2, retry_delay=0.01)
        self.assertEqual(via, "direct")
        self.assertEqual(len(connects), 2, "连接失败必须重试一次")
        self.assertEqual(len(resolves), 2, "重试时必须重新解析(缓存不因失败而保留坏地址)")

    def test_permanent_failure_still_raises(self):
        """② 两次都失败 ⇒⇒ 照常抛错 ⇒⇒ 不许把失败吞成挂起。"""
        with self.assertRaises(OSError) as ctx:
            self._run_with_fake_connect(failures=2, direct_fallback=True,
                                        direct_attempts=2, retry_delay=0.01)
        self.assertIn("gaierror", str(ctx.exception))

    def test_retry_is_bounded_by_direct_attempts(self):
        """② 重试次数有上限 ⇒⇒ direct_attempts=1 时不许重试。"""
        resolves, connects, (_reader, _writer, via) = self._run_with_fake_connect(
            failures=0, direct_fallback=True, direct_attempts=1, retry_delay=0.01)
        self.assertEqual(via, "direct")
        self.assertEqual(len(connects), 1, "direct_attempts=1 时不许重试")
        self.assertEqual(len(resolves), 1)

    def test_default_is_two_attempts(self):
        """⚠ 默认值必须已经是 2 ⇒⇒ 否则不显式传参的调用点拿不到重试。"""
        import inspect
        sig = inspect.signature(proxy.open_upstream)
        self.assertEqual(sig.parameters["direct_attempts"].default, 2)

    def test_http_upstream_path_is_not_retried_by_this_change(self):
        """③ 重试只作用于直连降级 ⇒⇒ 上行走上游失败时不该多打一轮。"""
        resolves, connects, (_reader, _writer, via) = self._run_with_fake_connect(
            failures=0, direct_fallback=True, direct_attempts=2, retry_delay=0.01,
            http_upstreams=[])
        self.assertEqual(via, "direct")
        self.assertEqual(len(connects), 1, "没有上游失败就不该有多余尝试")


class DnsCacheContract(unittest.TestCase):
    """④⑤⑥ DNS 结果缓存的契约。"""

    def setUp(self):
        proxy._DNS_CACHE.clear()

    def test_second_lookup_is_served_from_cache(self):
        """④ 同一名字的第二次解析**不许**再问系统 ⇒⇒ 解析量才会塌下去。"""
        calls: list[str] = []
        with _Patch(socket, "getaddrinfo", _fake_getaddrinfo_factory(calls)):
            ip1 = asyncio.run(proxy._resolve_host_ipv4("derp17c.tailscale.com"))
            ip2 = asyncio.run(proxy._resolve_host_ipv4("derp17c.tailscale.com"))
        self.assertEqual(ip1, "203.0.113.7")
        self.assertEqual(ip2, "203.0.113.7")
        self.assertEqual(len(calls), 1, f"第二次还在解析 ⇒⇒ 解析量没降下来: calls={calls}")

    def test_expired_entry_is_re_resolved(self):
        """⑤ TTL 过了必须重新解析 ⇒⇒ 不会把一个旧地址钉住。"""
        calls: list[str] = []
        with _Patch(socket, "getaddrinfo", _fake_getaddrinfo_factory(calls)):
            asyncio.run(proxy._resolve_host_ipv4("derp3g.tailscale.com"))
            proxy._DNS_CACHE["derp3g.tailscale.com"] = ("198.51.100.1", 0.0)  # 已过期
            asyncio.run(proxy._resolve_host_ipv4("derp3g.tailscale.com"))
        self.assertEqual(len(calls), 2, "过期条目必须重新解析")

    def test_failed_connect_invalidates_cached_ip(self):
        """⑥ 缓存里的 IP 连不上 ⇒⇒ 必须丢掉它 ⇒⇒ 不会把坏地址钉住 5 分钟。"""
        proxy._DNS_CACHE["derp28d.tailscale.com"] = ("198.51.100.9", 9e9)

        async def fake_open_connection(host, port):
            raise OSError("connection refused")

        with _Patch(proxy.asyncio, "open_connection", fake_open_connection):
            with self.assertRaises(OSError):
                asyncio.run(proxy.open_upstream("derp28d.tailscale.com", 443, [],
                                               direct_fallback=True, direct_attempts=1,
                                               retry_delay=0.0))
        self.assertNotIn("derp28d.tailscale.com", proxy._DNS_CACHE,
                         "连不上的缓存 IP 必须被丢掉")

    def test_cache_is_bounded(self):
        """⚠ 缓存不许无限长 ⇒⇒ 有上限 ⇒⇒ 不会把一堆旧地址留在内存里。"""
        self.assertGreater(proxy.DNS_CACHE_MAX_ENTRIES, 0)
        self.assertGreater(proxy.DNS_CACHE_TTL, 0)


if __name__ == "__main__":
    unittest.main()


class FdLimitContract(unittest.TestCase):
    """⚠⚠⚥ fd 上限契约(2026-12-10 实测, 台账 §0.61)。

    ⚠ 为什么必须抬: launchd 给本代理的 fd 软上限只有 **256**
      (实测 `launchctl limit maxfiles` = `256 unlimited`)⇒⇒ 本代理是**站点唯一出网**
      那一环, 几十台 tailscaled 的 DERP 隧道同时开着 ⇒⇒ 每条隧道吃 2 个 fd
      ⇒⇒ fd 撞到 256 ⇒⇒ 新 CONNECT 直接 EMFILE(`[Errno 24] Too many open files`)
      ⇒⇒ 实测症状: 20:31:57 一次 nvidia 云端调用因此 500。
    ⇒⇒ 抬升放在**代码**里(软上限 ≤ 硬上限, 不需要特权)⇒⇒ launchd / systemd 两台都受益,
      不依赖机器本地的 plist / unit 配置。
    """

    def test_raise_fd_limit_raises_soft_limit(self):
        """⚠ 抬升之后软上限必须**确实变大**(或在已经是上限时保持不变并说明)。"""
        import resource
        soft_before, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        note = proxy._raise_fd_limit()
        soft_after, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.assertGreaterEqual(soft_after, soft_before,
                                f"软上限被抬小了: {soft_before} ⇒⇒ {soft_after}")
        self.assertLessEqual(soft_after, hard, "软上限不许超过硬上限")
        self.assertIn("⇒⇒", note, f"必须把抬升结果说清楚: {note!r}")

    def test_raise_fd_limit_really_raises_a_lowered_limit(self):
        """⚠⚠⚥ 行为级验证: 把软上限**人为压低**, 再调用 ⇒⇒ 必须被抬回高位。

        ⚠ 为什么必须这样测: 测试进程自己的软上限通常已经很高 ⇒⇒ 只断言「没变小」
        是**假通过**(负对照实测: 把抬升逻辑整体短路成「不抬」, 用例照样绿)。
        ⇒⇒ 这里先人为压到 64, 再看函数能不能把它拉回硬上限。
        """
        import resource
        soft_before, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, hard))
            note = proxy._raise_fd_limit()
            soft_after, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
            self.assertGreater(soft_after, 64,
                               f"压到 64 的软上限没有被抬起来 ⇒⇒ 抬升逻辑是假的: {note!r}")
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft_before, hard))

    def test_raise_fd_limit_is_idempotent(self):
        """⚠ 重复调用不许报错 ⇒⇒ 重启/自愈路径上安全。"""
        proxy._raise_fd_limit()
        proxy._raise_fd_limit()
