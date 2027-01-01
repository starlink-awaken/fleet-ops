"""ts_socks5_tunnel_check 契约测试：结果判据正确且远端脚本严格只读。"""
import json
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ts_socks5_tunnel_check as chk  # noqa: E402


def healthy_raw(meta):
    out = {
        "ts_active": "active",
        "ts_env": f"Environment=HTTP_PROXY= HTTPS_PROXY= ALL_PROXY={meta['expected_all_proxy']} NO_PROXY=localhost,100.64.0.0/10,fshwjw.top,82.156.154.76",
        "tailscale_status_json": json.dumps({"BackendState": "Running", "Health": []}),
        "ss_listen": "LISTEN 0 128 127.0.0.1:11080 0.0.0.0:*\nLISTEN 0 128 192.168.77.31:11080 0.0.0.0:*",
        "socks5_http_rc": 0,
        "socks5_http": "200",
    }
    if meta["check_tunnel_service"]:
        out["relay_active"] = "active"
        out["relay_enabled"] = "enabled"
    return out


class TsSocks5CheckTests(unittest.TestCase):
    def test_remote_script_is_read_only(self):
        for forbidden in ("restart", "systemctl stop", "bootout", "kill ", "os.remove", "open(", "rm -", "sysctl -w"):
            for meta in chk.HOSTS.values():
                script = chk.build_remote_script(meta["local_socks5"], meta["check_tunnel_service"])
                self.assertNotIn(forbidden, script)

    def test_all_healthy_returns_zero_and_writes_state(self):
        import tempfile
        raw_by_name = {n: json.dumps(healthy_raw(m)).encode() for n, m in chk.HOSTS.items()}
        def fake_run(cmd, **kwargs):
            target = cmd[-2] if "python3" in cmd[-1] else cmd[-1]
            for n, m in chk.HOSTS.items():
                if m["ssh_target"] in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=raw_by_name[n], stderr=b"")
            raise AssertionError(f"unexpected cmd {cmd}")
        with tempfile.TemporaryDirectory() as d:
            sf = Path(d) / "state.json"
            with mock.patch.object(chk.subprocess, "run", side_effect=fake_run):
                rc = chk.main(["--no-lock", "--quiet", "--state-file", str(sf)])
            self.assertEqual(rc, 0)
            saved = json.loads(sf.read_text())
            self.assertTrue(saved["ok"])
            self.assertEqual(len(saved["results"]), 3)

    def test_evaluate_flags_proxy_mismatch_and_health_timeout(self):
        meta = chk.HOSTS["unit-net-01"]
        bad = healthy_raw(meta)
        bad["ts_env"] = "Environment="
        r = chk.evaluate_host("unit-net-01", meta, bad, "")
        self.assertFalse(r["ok"])
        self.assertTrue(any("ALL_PROXY mismatch" in p for p in r["problems"]))

        bad2 = healthy_raw(meta)
        bad2["tailscale_status_json"] = json.dumps({"BackendState": "Running", "Health": ["hasn't received a network map"]})
        r2 = chk.evaluate_host("unit-net-01", meta, bad2, "")
        self.assertFalse(r2["ok"])
        self.assertTrue(any("Health=" in p for p in r2["problems"]))

    def test_evaluate_flags_derp_routed_into_socks5(self):
        meta = chk.HOSTS["unit-net-01"]
        bad = healthy_raw(meta)
        bad["ts_env"] = f"Environment=ALL_PROXY={meta['expected_all_proxy']} NO_PROXY=localhost,100.64.0.0/10"
        r = chk.evaluate_host("unit-net-01", meta, bad, "")
        self.assertFalse(r["ok"])
        self.assertTrue(any("DERP" in p for p in r["problems"]))

    def _run_with_mocked_hosts_and_notify(self, healthy_flags, tmpdir, extra_args):
        """运行 main：按主机名返回固定健康/失败结果；notify.py 子进程只记录不执行。"""
        state_file = str(Path(tmpdir) / "state.json")
        seq_map = healthy_flags  # host_substr -> True/False
        notify_calls = []

        def fake_run(cmd, **kwargs):
            if any(str(x).endswith("notify.py") for x in cmd):
                notify_calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            for n, m in chk.HOSTS.items():
                if m["ssh_target"] in cmd:
                    key = next((k for k in seq_map if k in n), None)
                    is_ok = seq_map[key]
                    raw = healthy_raw(m)
                    if not is_ok:
                        raw["socks5_http"] = "000"
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(raw).encode(), stderr=b"")
            raise AssertionError(f"unexpected cmd {cmd}")

        argv = ["--no-lock", "--quiet", "--state-file", state_file, *extra_args]
        import contextlib
        import io
        with mock.patch.object(chk.subprocess, "run", side_effect=fake_run), contextlib.redirect_stdout(io.StringIO()):
            rc = chk.main(argv)
        saved = json.loads(Path(state_file).read_text())
        return rc, saved, notify_calls

    def test_notify_disabled_by_default(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rc, _, calls = self._run_with_mocked_hosts_and_notify(
                {"net-01": False, "ops-01": True, "obs-01": True}, d, [])
            self.assertEqual(rc, 1)
            self.assertEqual(calls, [])

    def test_notify_edge_threshold_and_resolve(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            bad_flags = {"net-01": False, "ops-01": True, "obs-01": True}
            # 第 1 次失败（计数=1 < 阈值 2）：不发 send
            rc1, s1, c1 = self._run_with_mocked_hosts_and_notify(bad_flags, d, ["--notify"])
            self.assertEqual(rc1, 1)
            self.assertEqual([x for x in c1 if "send" in x], [])
            self.assertEqual(next(r for r in s1["results"] if r["host"] == "unit-net-01")["consecutive_failures"], 1)
            # 第 2 次连续失败：恰好发 1 次 send（warn），不涉及其他健康主机
            _, s2, c2 = self._run_with_mocked_hosts_and_notify(bad_flags, d, ["--notify"])
            sends = [x for x in c2 if "send" in x]
            self.assertEqual(len(sends), 1)
            self.assertIn("unit-net-01", sends[0])
            self.assertIn("warn", sends[0])
            self.assertEqual([x for x in c2 if "resolve" in x], [])
            self.assertEqual(s2["notify_errors"], [])
            # 恢复健康：只给上一周期失败过的 unit-net-01 发 resolve，不发 send
            ok_flags = {"net-01": True, "ops-01": True, "obs-01": True}
            rc3, s3, c3 = self._run_with_mocked_hosts_and_notify(ok_flags, d, ["--notify"])
            self.assertEqual(rc3, 0)
            self.assertEqual([x for x in c3 if "send" in x], [])
            resolves = [x for x in c3 if "resolve" in x]
            self.assertEqual(len(resolves), 1)
            self.assertIn("unit-net-01", resolves[0])
            # 下一轮持续健康（prev_c=0）：完全不调用 notify.py
            _, _, c4 = self._run_with_mocked_hosts_and_notify(ok_flags, d, ["--notify"])
            self.assertEqual(c4, [])

    def test_notify_failure_does_not_crash_or_change_rc(self):
        results = [{"host": "unit-net-01", "ok": False, "problems": ["x"], "consecutive_failures": 2}]
        with mock.patch.object(chk.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="err")):
            errs = chk.notify_results(results, {}, 2)
        self.assertEqual(len(errs), 1)

    def test_evaluate_flags_relay_down_and_ssh_failure(self):
        meta = chk.HOSTS["unit-ops-01"]
        bad = healthy_raw(meta)
        bad["relay_active"] = "inactive"
        r = chk.evaluate_host("unit-ops-01", meta, bad, "")
        self.assertFalse(r["ok"])
        self.assertTrue(any("ts-relay-tunnel" in p for p in r["problems"]))

        r2 = chk.evaluate_host("unit-ops-01", meta, None, "timeout")
        self.assertFalse(r2["ok"])


if __name__ == "__main__":
    unittest.main()
