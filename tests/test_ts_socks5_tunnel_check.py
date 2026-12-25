"""ts_socks5_tunnel_check 契约测试：结果判据正确且远端脚本严格只读。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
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
