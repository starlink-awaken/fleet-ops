"""fleet-monitor-heal.sh 严格 JSON 回执、launchd 恢复与真实退出码契约测试（2026-12-31）。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "fleet-monitor-heal.sh"

# 假 pgrep：按共享 state json 中的进程布尔标志返回
FAKE_PGREP = r"""#!/usr/bin/env python3
import json, os, sys
st = json.load(open(os.environ["FAKE_STATE_JSON"]))
pat = sys.argv[-1]
if "prometheus-fleet" in pat:
    sys.exit(0 if st.get("prom_proc") else 1)
if "grafana" in pat:
    sys.exit(0 if st.get("grafana_proc") else 1)
sys.exit(1)
"""

# 假 curl：输出 HTTP 状态码；非 200 返回非零（模拟真实 curl 连接失败）
FAKE_CURL = r"""#!/usr/bin/env python3
import json, os, sys
st = json.load(open(os.environ["FAKE_STATE_JSON"]))
url = sys.argv[-1]
if "9091" in url:
    # 模拟真实 Prometheus --web.config basic auth：未带 --config 或 stdin 无 user 配置一律 401
    authed = "--config" in sys.argv and 'user = "admin:' in sys.stdin.read()
    code = st["prom_http"] if authed else "401"
else:
    code = st["grafana_http"]
sys.stdout.write(str(code))
sys.exit(0 if str(code) == "200" else 7)
"""

# 假 launchctl：记录 kickstart/bootstrap；可选在 kickstart 后把对应服务状态改为健康
FAKE_LAUNCHCTL = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state_path = os.environ["FAKE_STATE_JSON"]
st = json.load(open(state_path))
if args and args[0] == "print":
    sys.exit(0 if st.get("loaded", True) else 1)
with open(os.environ["FAKE_KICKS"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
if args and args[0] == "kickstart" and os.environ.get("FAKE_HEAL_ON_KICK") == "1":
    target = args[-1]
    if target.endswith("com.worldgenesis.prometheus-fleet"):
        st["prom_proc"] = True
        st["prom_http"] = "200"
    elif target.endswith("sh.brew.grafana"):
        st["grafana_proc"] = True
        st["grafana_http"] = "200"
    st["loaded"] = True
    json.dump(st, open(state_path, "w"))
sys.exit(0)
"""


class MonitorHealTests(unittest.TestCase):
    def run_mh(self, state: dict, *, dry_run: bool = False, heal_on_kick: bool = True):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            sfile = t / "state.json"
            sfile.write_text(json.dumps(state), encoding="utf-8")
            pbin = t / "pgrep"; pbin.write_text(FAKE_PGREP); pbin.chmod(0o755)
            cbin = t / "curl"; cbin.write_text(FAKE_CURL); cbin.chmod(0o755)
            lbin = t / "launchctl"; lbin.write_text(FAKE_LAUNCHCTL); lbin.chmod(0o755)
            log_dir = t / "logs"
            pw_file = t / "prom-pw.txt"
            pw_file.write_text("testpass123\n", encoding="utf-8")
            kicks = t / "kicks.jsonl"
            env = dict(os.environ)
            env.update({
                "MONITOR_HEAL_LOG_DIR": str(log_dir),
                "MONITOR_HEAL_CHANGE_LOG": str(t / "nonexistent-chlog"),
                "MONITOR_HEAL_PGREP_BIN": str(pbin),
                "MONITOR_HEAL_CURL_BIN": str(cbin),
                "MONITOR_HEAL_LAUNCHCTL_BIN": str(lbin),
                "MONITOR_HEAL_SLEEP_SEC": "0",
                "MONITOR_HEAL_PROM_PASSWORD_FILE": str(pw_file),
                "FAKE_STATE_JSON": str(sfile),
                "FAKE_KICKS": str(kicks),
                "FAKE_HEAL_ON_KICK": "1" if heal_on_kick else "0",
            })
            args = [str(SCRIPT)] + (["--dry-run"] if dry_run else [])
            r = subprocess.run(args, env=env, capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL)
            log_file = log_dir / "monitor-heal.jsonl"
            raw_lines = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
            parsed = [json.loads(l) for l in raw_lines]  # 任一行非法 JSON 直接抛错使测试失败
            klines = [json.loads(l) for l in kicks.read_text(encoding="utf-8").splitlines()] if kicks.exists() else []
            self.assertNotIn("testpass123", r.stdout + r.stderr)
            for k in klines:
                self.assertNotIn("testpass123", str(k))
            return r.returncode, parsed, klines

    def test_both_up_valid_json_and_zero_rc_no_kickstart(self):
        rc, recs, kicks = self.run_mh({"prom_proc": True, "prom_http": "200", "grafana_proc": True, "grafana_http": "200"})
        self.assertEqual(rc, 0)
        self.assertEqual([(r["service"], r["status"]) for r in recs], [("prometheus", "up"), ("grafana", "up")])
        self.assertEqual(kicks, [])
        for r in recs:
            self.assertEqual(sorted(r.keys()), ["service", "status", "ts"])

    def test_http_unhealthy_uses_launchctl_kickstart_label_and_recovers(self):
        rc, recs, kicks = self.run_mh(
            {"prom_proc": True, "prom_http": "503", "grafana_proc": True, "grafana_http": "200"},
            heal_on_kick=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(recs[0]["status"], "restarted")
        self.assertEqual(recs[1]["status"], "up")
        self.assertTrue(any(k and k[0] == "kickstart" and k[-1].endswith("/com.worldgenesis.prometheus-fleet") for k in kicks), f"kicks={kicks}")
        # 不得出现直接运行 prometheus/grafana 二进制路径的调用
        for k in kicks:
            for a in k:
                self.assertNotIn("/prometheus-fleet/prometheus", a)
                self.assertNotIn("/bin/grafana", a)

    def test_failed_heal_returns_nonzero_and_records_failed_with_valid_json(self):
        rc, recs, _ = self.run_mh(
            {"prom_proc": True, "prom_http": "200", "grafana_proc": False, "grafana_http": "000"},
            heal_on_kick=False,
        )
        self.assertEqual(rc, 1, "服务恢复失败必须返回非零退出码")
        self.assertEqual(recs[0]["status"], "up")
        self.assertEqual(recs[-1]["service"], "grafana")
        self.assertEqual(recs[-1]["status"], "failed")

    def test_dry_run_does_not_kickstart_and_reports_would_restart(self):
        rc, recs, kicks = self.run_mh(
            {"prom_proc": False, "prom_http": "000", "grafana_proc": True, "grafana_http": "200"},
            dry_run=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(kicks, [])
        self.assertEqual(recs[0]["status"], "would_restart")


if __name__ == "__main__":
    unittest.main()
