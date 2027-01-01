"""站网关判据的**演练**(负对照 + 正对照)与**两侧合并**(2026-12-10, 台账 §0.49)。

为什么要有它:
  · §0.46 的评估器只从 24h 真实样本里选口径, 且要求「窗口内抓到过失败」
    ⇒ ⇒ **健康的网络天然没有失败** ⇒ ⇒ 窗口跑满也只会得到「不可判定」
    ⇒ ⇒ **第三层会永远卡住**。
  · 缺的那一半是「**能不能发现故障**」(漏报侧)⇒ ⇒ 那个失败不必等它自然发生:
    用**保留的不可达地址**做负对照当场就能证。

契约(本文件逐条钉住):
  ① **负对照**: 打保留地址 ⇒ ⇒ 三个口径都必须报 `fail` ⇒ ⇒ 才算证明了漏报侧。
  ② **正对照**: 打真实网关 ⇒ ⇒ 三个口径都必须报 `ok` ⇒ ⇒ 同变量对照。
  ③ **fail-closed**: 探针缺失(⇒ `unavailable`)或保留地址竟可达(⇒ `ok`)
     ⇒ ⇒ 结论一律「不可判定」⇒ ⇒ 绝不把没验过的说成验过了。
  ④ **不碰生产**: 演练样本写到**隔离文件** ⇒ ⇒ 生产样本流一字不动; 也不碰真实网关可用性。
  ⑤ **两侧合并**: 窗口零误报 + 演练证明漏报 ⇒ ⇒ 才给 `candidate`; 缺任一半 ⇒ ⇒ 不可判定。

用例 hermetic: 探针用替身 ⇒ ⇒ 不发真包、不依赖本机网络; 生产样本流只读不写。
"""
import json
import os
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import station_gateway_criterion as sgc  # noqa: E402
import station_gateway_rehearsal as sgr  # noqa: E402

OBSERVER = REPO / "hosts" / "unit-mac-03" / "bin" / "station-gateway-observer.sh"

PROBE_STUB = """#!/bin/sh
# 替身: 对 RFC 5737 保留地址一律失败(不可达), 其余成功(可达)。
for a in "$@"; do
  case "$a" in
    203.0.113.*|198.51.100.*|192.0.2.*) exit 1 ;;
  esac
done
printf 'round-trip min/avg/max/stddev = 1.000/1.000/1.000/0.000 ms\\n'
exit 0
"""


class ControlValidity(unittest.TestCase):
    """① ② ③ 对照本身的有效性判据。"""

    def test_all_fail_is_a_valid_negative_control(self):
        sample = {"icmp": "fail", "tcp443": "fail", "tcp80": "fail"}
        ok, why = sgr.evaluate_negative(sample)
        self.assertTrue(ok, why)

    def test_unavailable_invalidates_the_negative_control(self):
        """探针没跑起来(unavailable)⇒ ⇒ 这不是「发现故障」的证据 ⇒ ⇒ 不可判。"""
        sample = {"icmp": "fail", "tcp443": "unavailable", "tcp80": "fail"}
        ok, why = sgr.evaluate_negative(sample)
        self.assertFalse(ok)
        self.assertIn("unavailable", why)

    def test_ok_invalidates_the_negative_control(self):
        """保留地址竟报 ok ⇒ ⇒ 对照失去意义 ⇒ ⇒ 不可判。"""
        sample = {"icmp": "fail", "tcp443": "ok", "tcp80": "fail"}
        ok, why = sgr.evaluate_negative(sample)
        self.assertFalse(ok)
        self.assertIn("ok", why)

    def test_all_ok_is_a_valid_positive_control(self):
        ok, why = sgr.evaluate_positive({"icmp": "ok", "tcp443": "ok", "tcp80": "ok"})
        self.assertTrue(ok, why)

    def test_positive_control_requires_all_ok(self):
        ok, why = sgr.evaluate_positive({"icmp": "ok", "tcp443": "fail", "tcp80": "ok"})
        self.assertFalse(ok)
        self.assertIn("不成立", why)


class RehearsalRuns(unittest.TestCase):
    """① ② ④ 真跑一遍演练(探针用替身 ⇒ ⇒ 不发真包)。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        for name in ("ping", "nc"):
            p = self.bin / name
            p.write_text(PROBE_STUB, encoding="utf-8")
            p.chmod(0o755)

    def _env(self):
        env = dict(os.environ)
        env.update({
            "STATION_PING": str(self.bin / "ping"),
            "STATION_NC": str(self.bin / "nc"),
            "HOME": str(self.tmp / "home"),
        })
        return env

    def test_rehearsal_is_proven(self):
        env = self._env()
        old = {k: os.environ.get(k) for k in ("STATION_PING", "STATION_NC")}
        os.environ.update({k: v for k, v in env.items() if k in ("STATION_PING", "STATION_NC")})
        try:
            result = sgr.rehearse()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(result["verdict"], "proven", result["reason"])
        self.assertEqual(sorted(result["detects"]), ["icmp", "tcp443", "tcp80"])
        self.assertEqual(result["negative"]["target"], "203.0.113.1")
        self.assertEqual(result["negative"]["criteria"]["icmp"], "fail")
        self.assertEqual(result["positive"]["criteria"]["icmp"], "ok")

    def test_rehearsal_does_not_touch_production_state(self):
        """④ 演练的样本必须落在隔离文件 ⇒ ⇒ 生产样本流一字不动。"""
        env = self._env()
        old = {k: os.environ.get(k) for k in ("STATION_PING", "STATION_NC")}
        os.environ.update({k: v for k, v in env.items() if k in ("STATION_PING", "STATION_NC")})
        try:
            sgr.rehearse()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        prod = self.tmp / "home" / ".local" / "state" / "fleet-ops" / "station-gateway.jsonl"
        self.assertFalse(prod.exists(), "演练写进了生产样本流 ⇒ ⇒ 生产数据被污染")


class StateFileOverride(unittest.TestCase):
    """④ 观测脚本的 STATION_STATE_FILE 出口(演练隔离靠它)。"""

    def test_state_file_can_be_redirected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            target = Path(tmp) / "elsewhere" / "samples.jsonl"
            env = dict(os.environ)
            env.update({"HOME": str(home), "STATION_STATE_FILE": str(target),
                        "STATION_PING": "/nonexistent/ping", "STATION_NC": "/nonexistent/nc"})
            out = subprocess.run(["/bin/sh", str(OBSERVER)], capture_output=True, text=True, env=env,
                                stdin=subprocess.DEVNULL, timeout=60)  # §0.53: 断 stdin + 兜底超时
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue(target.exists(), "样本没落到指定文件")
            json.loads(target.read_text(encoding="utf-8").strip())
            prod = home / ".local" / "state" / "fleet-ops" / "station-gateway.jsonl"
            self.assertFalse(prod.exists(), "重定向后仍写了默认路径")


class TwoHalvesCombined(unittest.TestCase):
    """⑤ 窗口(无误报) + 演练(不漏报) = 完整判据; 缺一半 ⇒ ⇒ 不可判定。"""

    def _window(self):
        """造一个「窗口 24h + 289 样本」且**全部健康**的样本集。

        ⚠ 时间戳必须**真的**覆盖 24h: 按小时字段回绕造数会让窗口变成 0h
        ⇒ ⇒ 被「样本不足」先拦下 ⇒ ⇒ 断言根本走不到被测分支。
        """
        from datetime import datetime, timedelta, timezone
        base = datetime(2026, 12, 9, 0, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        window = []
        for i in range(289):
            window.append({
                "ts": (base + timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M:%S%z"),
                "gateway": "192.168.77.1", "icmp": "ok", "tcp443": "ok", "tcp80": "ok",
                "icmp_ms": 1.0, "alert": False,
            })
        return window

    def test_window_alone_is_still_undecidable(self):
        out = sgc.analyze(self._window(), 24)
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("没失败过", out["reason"])

    def test_proven_rehearsal_completes_the_criterion(self):
        rehearsal = {"verdict": "proven", "detects": ["icmp", "tcp443", "tcp80"]}
        out = sgc.analyze(self._window(), 24, rehearsal=rehearsal)
        self.assertEqual(out["verdict"], "candidate", out["reason"])
        self.assertIn("两侧都验过", out["reason"])
        self.assertIn("并集", out["reason"])

    def test_unproven_rehearsal_is_not_proof(self):
        for bad in ({"verdict": "invalid", "detects": []},
                    {"verdict": "proven", "detects": []},
                    None,
                    {}):
            out = sgc.analyze(self._window(), 24, rehearsal=bad)
            self.assertEqual(out["verdict"], "undecidable",
                             f"演练 {bad!r} 被当成了证明 ⇒ ⇒ 输出说谎")

    def test_conjunction_needs_all_three_to_fail(self):
        """并集口径: 只断一条**不算**站网关不可达(那会造成误报)。"""
        samples = self._window()
        samples[10].update({"icmp": "fail"})
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["conjunction"]["all_fail"], 0)
        self.assertEqual(out["conjunction"]["partial_fail"], 1)
        self.assertEqual(out["verdict"], "undecidable")


if __name__ == "__main__":
    unittest.main()
