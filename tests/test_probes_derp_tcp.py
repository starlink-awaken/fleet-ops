"""probes.d/derp_tcp.sh 的封顶与口径契约。

事故背景(2026-12-10 中枢实测): 单位站点没有 WAN 之后, macOS 自带 nc 的 `-w` 并不约束
connect —— `time nc -z -w 2 derp.fshwjw.top 8443` 实测 **1 分 15.09 秒**(等满内核 TCP 超时,
连它前面那次 DNS 解析都不在 -w 的管辖内)。⇒ ⇒ 每台站点机器的远端探针被这段拖过 40s
共享预算 ⇒ ⇒ 采集器把**活着的**机器判成 down(中枢自己都是 down/local:超时)。

两条契约:
  1. **封顶**: 整个 DERP 拨测(含 DNS 解析)必须自己封顶, 绝不拖死共享预算 ⇒ 用
     probes.d/_template.sh 规定的 bg+kill 范式, 不依赖 nc 的 -w 是否真的生效。
  2. **口径**: 本机没有直连出口时(单位站点走救援代理)直连 DERP 拨测**不适用**
     ⇒ ⇒ 整段不输出 derp_* 指标(不是 0, 也不是 1)⇒ ⇒ 既不制造假告警, 也不把
     "代理模式"误报成"在役中继断了"。
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

PROBE = ROOT / "probes.d" / "derp_tcp.sh"


def fake_nc(tmp: str, body: str) -> str:
    """造一个假的 nc 放进 PATH 首位 ⇒ 片段里的 `command -v nc` 命中它。"""
    d = pathlib.Path(tmp)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "nc"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(0o755)
    return str(d)


def run_probe(path_dir: str | None, env_extra: dict | None = None, timeout: int = 20):
    env = dict(os.environ)
    if path_dir:
        env["PATH"] = path_dir + os.pathsep + env.get("PATH", "")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                          timeout=timeout, env=env)


def parse_keys(stdout: str) -> dict:
    out = {}
    for line in stdout.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


class DerpProbeBoundTest(unittest.TestCase):
    """封顶: 卡住的 nc 不得拖死整段探针。"""

    def test_hanging_nc_is_killed_and_reported_unreachable(self):
        with tempfile.TemporaryDirectory() as tmp:
            nc_dir = fake_nc(tmp, "sleep 10")
            t0 = time.time()
            res = run_probe(nc_dir, {"FLEET_EGRESS": "1"})
            elapsed = time.time() - t0
        self.assertLess(elapsed, 9, f"DERP 拨测没有封顶, 用了 {elapsed:.1f}s")
        keys = parse_keys(res.stdout)
        # 卡住 = 不可达 ⇒ 记 1(不是"读不到", 不是 0)
        self.assertEqual(keys.get("derp_bj_fail"), "1")
        self.assertEqual(keys.get("derp_sh_fail"), "1")

    def test_reachable_nc_reports_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            nc_dir = fake_nc(tmp, "exit 0")
            res = run_probe(nc_dir, {"FLEET_EGRESS": "1"})
        keys = parse_keys(res.stdout)
        self.assertEqual(keys.get("derp_bj_fail"), "0")
        self.assertEqual(keys.get("derp_sh_fail"), "0")


class DerpProbeScopeTest(unittest.TestCase):
    """口径: 没有直连出口 ⇒ 这条测法在本机不适用 ⇒ 不输出指标。"""

    def test_no_direct_egress_emits_no_derp_metric(self):
        with tempfile.TemporaryDirectory() as tmp:
            nc_dir = fake_nc(tmp, "exit 0")
            res = run_probe(nc_dir, {"FLEET_EGRESS": "0"})
        self.assertNotIn("derp_bj_fail", res.stdout)
        self.assertNotIn("derp_sh_fail", res.stdout)

    def test_probe_exports_direct_egress_flag(self):
        """PROBE 段必须导出 FLEET_EGRESS ⇒ 片段才知道"有没有直连出口"。"""
        import collect
        self.assertIn("FLEET_EGRESS=1", collect.PROBE)
        self.assertIn("FLEET_EGRESS=0", collect.PROBE)


if __name__ == "__main__":
    unittest.main()
