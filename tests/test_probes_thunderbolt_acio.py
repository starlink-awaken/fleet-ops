"""probes.d/thunderbolt_acio.sh 口径与告警链路闭环测试（PATH stub，跨平台 CI 可跑）。"""
import os
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import collect  # noqa: E402

PROBE = REPO / "probes.d" / "thunderbolt_acio.sh"


def run_probe(stubs, timeout=12):
    env = dict(os.environ, PATH=str(stubs) + ":" + os.environ.get("PATH", ""))
    return subprocess.run(
        ["sh", str(PROBE)], capture_output=True, text=True,
        timeout=timeout, stdin=subprocess.DEVNULL, env=env,
    )


class ThunderboltAcioProbeTest(unittest.TestCase):
    def make_stubs(self, root, flags="8863<UP,BROADCAST>", inet_line="\tinet 10.251.247.1 netmask 0xfffffff0", log_body=None, log_sleep=0):
        stubs = root / "bin"
        stubs.mkdir()
        (stubs / "uname").write_text("#!/bin/sh\necho Darwin\n")
        (stubs / "uname").chmod(0o755)
        (stubs / "ifconfig").write_text(
            "#!/bin/sh\n"
            f"echo 'bridge0: flags={flags} mtu 1500'\n"
            + (f"echo '{inet_line}'\n" if inet_line else "")
        )
        (stubs / "ifconfig").chmod(0o755)
        sentinel = root / "log_called"
        lines = log_body if log_body is not None else "".join(f"log {i} ACIO FW IS READY\n" for i in range(45))
        script = f'#!/bin/sh\ntouch "{sentinel}"\n'
        if log_sleep:
            script += f"sleep {log_sleep}\n"
        script += f"cat <<'LOG_EOF'\n{lines}LOG_EOF\n"
        (stubs / "log").write_text(script)
        (stubs / "log").chmod(0o755)
        return stubs, sentinel

    def test_registered_end_to_end(self):
        import tomllib
        sys.path.insert(0, str(REPO))
        try:
            import hawkui.domains as domains
            import hawkui.thresholds as thresholds
        finally:
            sys.path.pop(0)
        metrics = tomllib.loads((REPO / "config/metrics.toml").read_text())
        thr = tomllib.loads((REPO / "config/thresholds.toml").read_text())
        self.assertIn("tb_ip_acio_fw_2m", metrics["metrics"])
        self.assertIn("tb_ip_acio_fw_2m", thr)
        self.assertEqual(thresholds.CHECK_TO_METRIC.get("tb_ip_acio"), "tb_ip_acio_fw_2m")
        self.assertIn("tb_ip_acio_fw_2m", thresholds.GROUP_LABELS)
        self.assertIn("tb_ip_acio_fw_2m", domains.METRIC_UNITS)
        self.assertIsNone(collect.breaches({"tb_ip_acio_fw_2m": 0}, thr)["tb_ip_acio"])
        self.assertEqual(collect.breaches({"tb_ip_acio_fw_2m": 20}, thr)["tb_ip_acio"][0], "warn")
        self.assertEqual(collect.breaches({"tb_ip_acio_fw_2m": 40}, thr)["tb_ip_acio"][0], "crit")

    def test_active_bridge_counts_fw_ready(self):
        with TemporaryDirectory() as td:
            stubs, sentinel = self.make_stubs(Path(td))
            r = run_probe(stubs)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual(r.stdout.strip(), "tb_ip_acio_fw_2m=45")
            self.assertTrue(sentinel.exists())

    def test_bridge_without_ipv4_outputs_zero_without_calling_log(self):
        with TemporaryDirectory() as td:
            stubs, sentinel = self.make_stubs(Path(td), inet_line=None)
            r = run_probe(stubs)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual(r.stdout.strip(), "tb_ip_acio_fw_2m=0")
            self.assertFalse(sentinel.exists(), "桥无 IPv4 时不应调用 log show 浪费探针预算")

    def test_bridge_down_outputs_zero(self):
        with TemporaryDirectory() as td:
            stubs, sentinel = self.make_stubs(Path(td), flags="8862<BROADCAST,MULTICAST>")
            r = run_probe(stubs)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual(r.stdout.strip(), "tb_ip_acio_fw_2m=0")
            self.assertFalse(sentinel.exists())

    def test_log_timeout_outputs_nothing_not_zero(self):
        with TemporaryDirectory() as td:
            stubs, _ = self.make_stubs(Path(td), log_sleep=8)
            r = run_probe(stubs, timeout=10)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertNotIn("tb_ip_acio_fw_2m", r.stdout, "log show 超时时必须整行不输出，禁止拿 0 冒充")


if __name__ == "__main__":
    unittest.main()
