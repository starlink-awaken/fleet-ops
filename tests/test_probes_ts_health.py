"""probes.d/ts_health.sh 的口径契约。

背景: 2026-12-05 unit-mac-04 重启后 Tailscale 没起来 —— App Store 版依赖图形登录会话,
没人登录桌面它就不在; 而 unit-mac-03 用 standalone tailscaled(LaunchDaemon)所以没事。
⇒ 把"运行形态"变成可见指标, 让"重启后会失联"在重启之前就能看见。
"""
import pathlib
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "ts_health.sh"

sys.path.insert(0, str(ROOT / "tools"))
sys.path.append(str(ROOT))          # collect.py 要 import hawkui.observation
import collect  # noqa: E402

from hawkui import domains, thresholds  # noqa: E402

THRESHOLDS = ROOT / "config" / "thresholds.toml"
METRICS = ROOT / "config" / "metrics.toml"


class TsHealthProbeTests(unittest.TestCase):
    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_probe_reports_mode_and_gui_dependency(self):
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = {line.split("=", 1)[0]: line.split("=", 1)[1]
               for line in proc.stdout.splitlines() if "=" in line}
        self.assertIn("ts_mode", out)
        self.assertIn(out["ts_mode"], {"standalone", "appstore", "none"})
        self.assertIn(out["ts_running"], {"0", "1"})
        self.assertIn(out["ts_gui_only"], {"0", "1"})
        self.assertEqual(out["ts_gui_only"], "1" if out["ts_mode"] == "appstore" else "0")


# ── 形态判据(用 PATH 影子造假 ps, 让三种形态各自能单独红) ─────────────

def _fake_ps(root, names):
    """造假 ps: 输出若干进程名(带路径前缀 —— 顺带验证探针会剥掉路径前缀)。"""
    bin_dir = pathlib.Path(root) / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "ps"
    quoted = " ".join(f"'{n}'" for n in names)
    script.write_text(f"#!/bin/sh\nprintf '%s\\n' {quoted}\n")
    script.chmod(0o755)
    return bin_dir


def _run_probe_with_ps(names):
    """在假 ps 的 PATH 下跑探针, 返回 key=value 字典。"""
    import os
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = _fake_ps(tmp, names)
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                              env=env, timeout=20)
    assert proc.returncode == 0, proc.stderr
    return {line.split("=", 1)[0]: line.split("=", 1)[1]
            for line in proc.stdout.splitlines() if "=" in line}


class TsHealthModeTests(unittest.TestCase):
    """形态判据: 有 tailscaled ⇒ standalone; 只有 Tailscale ⇒ appstore; 都没有 ⇒ none。"""

    def test_tailscaled_process_means_standalone(self):
        out = _run_probe_with_ps(["/usr/local/bin/tailscaled", "/sbin/launchd"])
        self.assertEqual(out["ts_mode"], "standalone")
        self.assertEqual(out["ts_running"], "1")
        self.assertEqual(out["ts_gui_only"], "0")

    def test_gui_process_only_means_appstore(self):
        out = _run_probe_with_ps(["/Applications/Tailscale.app/Contents/MacOS/Tailscale"])
        self.assertEqual(out["ts_mode"], "appstore")
        self.assertEqual(out["ts_running"], "1")
        self.assertEqual(out["ts_gui_only"], "1")

    def test_no_tailscale_process_means_none(self):
        out = _run_probe_with_ps(["/sbin/launchd", "/usr/bin/sshd"])
        self.assertEqual(out["ts_mode"], "none")
        self.assertEqual(out["ts_running"], "0")
        self.assertEqual(out["ts_gui_only"], "0")

    def test_standalone_wins_when_both_processes_present(self):
        out = _run_probe_with_ps(["/usr/local/bin/tailscaled",
                                  "/Applications/Tailscale.app/Contents/MacOS/Tailscale"])
        self.assertEqual(out["ts_mode"], "standalone")
        self.assertEqual(out["ts_gui_only"], "0")


# ── 指标注册(未在 metrics.toml 注册的键会被 parse_probe 静默丢弃) ────────

class TsHealthMetricWiring(unittest.TestCase):
    def test_metrics_registry_registers_ts_keys(self):
        raw = tomllib.loads(METRICS.read_text())["metrics"]
        self.assertEqual(raw["ts_running"]["type"], "int")
        self.assertEqual(raw["ts_mode"]["type"], "text")
        self.assertEqual(raw["ts_gui_only"]["type"], "int")
        for key in ("ts_running", "ts_mode", "ts_gui_only"):
            with self.subTest(key=key):
                self.assertFalse(raw[key]["history"])

    def test_parse_probe_keeps_registered_ts_keys(self):
        out = collect.parse_probe("ts_running=1\nts_mode=appstore\nts_gui_only=1\n")
        self.assertEqual(out["ts_running"], 1)
        self.assertEqual(out["ts_mode"], "appstore")
        self.assertEqual(out["ts_gui_only"], 1)

    def test_parse_probe_keeps_text_mode_none(self):
        """none 也是有效读数(机器上确实没有 tailscale 进程), 不能被当成"没测到"。"""
        out = collect.parse_probe("ts_running=0\nts_mode=none\nts_gui_only=0\n")
        self.assertEqual(out["ts_mode"], "none")
        self.assertEqual(out["ts_running"], 0)
        self.assertEqual(out["ts_gui_only"], 0)


# ── 阈值与采集器判定(只对点名的机器告警) ──────────────────────────────

class TsHealthThresholdContract(unittest.TestCase):
    def _thr(self):
        return tomllib.loads(THRESHOLDS.read_text())

    def test_group_has_warn_crit_and_host_allowlist(self):
        raw = self._thr()
        self.assertIn("ts_gui_only", raw)
        group = raw["ts_gui_only"]
        self.assertEqual(group["warn"], 0.5)
        self.assertEqual(group["crit"], 1.5)
        self.assertEqual(group["alert_hosts"], ["unit-mac-01", "unit-mac-04"])

    def test_collector_alerts_allowlisted_host(self):
        out = collect.breaches({"ts_gui_only": 1}, self._thr(), "worker", "unit-mac-01")
        self.assertIsNotNone(out.get("ts_gui"))
        self.assertEqual(out["ts_gui"][0], "warn")

    def test_collector_does_not_alert_other_hosts(self):
        """白名单之外的机器只在面板显示 —— 全队告警只会变成噪声。"""
        out = collect.breaches({"ts_gui_only": 1}, self._thr(), "worker", "unit-mac-02")
        self.assertNotIn("ts_gui", out)

    def test_collector_reports_normal_when_not_gui_only(self):
        out = collect.breaches({"ts_gui_only": 0}, self._thr(), "worker", "unit-mac-04")
        self.assertIn("ts_gui", out)
        self.assertIsNone(out["ts_gui"])

    def test_collector_ignores_missing_metric(self):
        out = collect.breaches({"ts_running": 1}, self._thr(), "worker", "unit-mac-01")
        self.assertNotIn("ts_gui", out)


# ── 面板接线(采到了必须看得见) ──────────────────────────────────────

def _host(**kw):
    base = {"state": "up", "status": "up", "observed_at": 1000.0,
            "observation_age_s": 30.0, "fault_layer": "ok",
            "observation_source": {"collector": "unit-mac-01", "transport": "tailnet"}}
    base.update(kw)
    return base


class TsHealthPanelWiring(unittest.TestCase):
    def test_check_name_is_registered_in_check_to_metric(self):
        """不登记 ⇒ 面板"阈值命中"视图会跳过这条告警(A2 评审查出的真实缺口)。"""
        self.assertEqual(thresholds.CHECK_TO_METRIC.get("ts_gui"), "ts_gui_only")

    def test_threshold_group_has_chinese_label(self):
        self.assertIn("ts_gui_only", thresholds.GROUP_LABELS)

    def test_text_metric_is_in_always_metrics(self):
        """ts_mode 是文本型且无阈值组 ⇒ 不进这个集合就只是 state 里的死条目。"""
        self.assertIn("ts_mode", domains.COMPUTE_ALWAYS_METRICS)
        self.assertIn("ts_running", domains.COMPUTE_ALWAYS_METRICS)

    def test_compute_domain_shows_ts_metrics(self):
        rules = thresholds.flatten(thresholds.parse(THRESHOLDS.read_text()))
        d = domains.compute_domain(
            {"h": _host(ts_running=1, ts_mode="appstore", ts_gui_only=1)}, {}, rules, now=1000.0)
        metrics = d["objects"][0]["metrics"]
        self.assertIn("ts_mode", metrics)
        self.assertTrue(metrics["ts_mode"]["collected"])
        self.assertEqual(metrics["ts_mode"]["value"], "appstore")
        self.assertIn("ts_running", metrics)
        self.assertIn("ts_gui_only", metrics)
        self.assertEqual(metrics["ts_gui_only"]["status"], "warn")


if __name__ == "__main__":
    unittest.main()
