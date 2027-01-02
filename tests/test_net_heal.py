"""Tests for tools/fleet-net-heal.sh under mocked commands and minimal PATH."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fleet-net-heal.sh"

FAKE_TS = """#!/usr/bin/env python3
import json
peers = [
    {"DNSName": "unit-bot-02.starling-lungfish.ts.net", "TailscaleIPs": ["100.82.35.75"]},
    {"DNSName": "unit-unknown-9.starling-lungfish.ts.net", "TailscaleIPs": ["100.99.99.99"]},
]
print(json.dumps({"Peer": {"a": peers[0], "b": peers[1]}}))
"""

FAKE_CURL = """#!/bin/bash
# curl down for .22 probe, down elsewhere -> simulate metrics check failure for test target
exit 1
"""

FAKE_SSH = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
target = next(a for a in args if "@" in a and not a.startswith("ProxyCommand"))
user, ip = target.split("@", 1)
script = sys.argv[-1]
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps({"user": user, "ip": ip, "restart": "nohup" in script}) + "\n")
if "pgrep" in script:
    sys.exit(1)  # process not running
if "nohup" in script:
    print("# HELP node_up Node exporter alive")
    sys.exit(0)
sys.exit(0)
"""


class NetHealTests(unittest.TestCase):
    def run_heal(self, extra_args=None, curl_script=FAKE_CURL):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ts = t / "ts"; ts.write_text(FAKE_TS); ts.chmod(0o755)
            cu = t / "curl"; cu.write_text(curl_script); cu.chmod(0o755)
            ss = t / "ssh"; ss.write_text(FAKE_SSH); ss.chmod(0o755)
            log_dir = t / "state"
            env = dict(os.environ)
            env["PATH"] = "/usr/bin:/bin"  # LaunchAgent minimal PATH
            env.update({
                "NET_HEAL_TS_BIN": str(ts),
                "NET_HEAL_CURL_BIN": str(cu),
                "NET_HEAL_SSH_BIN": str(ss),
                "NET_HEAL_LOG_DIR": str(log_dir),
                "FLEET_OPS_REPO": str(t),  # nonexistent tools dir -> chlog no-op safely
                "NET_HEAL_JUMP": "",
                "FAKE_CALLS": str(t / "calls.jsonl"),
            })
            # ensure no cred files path issues by letting defaults point to nonexistent in test HOME
            env["HOME"] = str(t)
            r = _run_guard.run(["/bin/bash", str(SCRIPT)] + (extra_args or []),
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, msg=f"stdout={r.stdout}\nstderr={r.stderr}")
            ev = [json.loads(l) for l in (log_dir / "net-heal.jsonl").read_text().splitlines()]
            calls = [json.loads(l) for l in (t / "calls.jsonl").read_text().splitlines()] if (t / "calls.jsonl").exists() else []
            return ev, calls

    def test_discovers_under_minimal_path_and_whitelist_unit_prefix_matches(self):
        ev, calls = self.run_heal(["--dry-run"])
        # bot-02 matched whitelist via unit- prefix -> would_restart via root@, not no_ssh_whitelist
        bot2 = [e for e in ev if e.get("node") == "unit-bot-02"]
        self.assertTrue(bot2, msg=str(ev))
        self.assertEqual(bot2[0]["status"], "would_restart", msg=str(bot2))
        self.assertTrue(any(c["user"] == "root" for c in calls), msg=str(calls))

    def test_is_in_ssh_whitelist_short_name_ignores_polluted_global_name(self):
        import re
        text = SCRIPT.read_text(encoding="utf-8")
        m = re.search(r"is_in_ssh_whitelist\(\) \{.*?\n\}", text, re.S)
        self.assertIsNotNone(m)
        code = (
            "set -u\n"
            'SSH_WHITELIST=("ops-01|100.2.2.2|ops")\n'
            'name="unit-bot-05"\n'  # 外层全局变量故意污染成另一个主机名
            + m.group(0) + "\n"
            'is_in_ssh_whitelist "unit-ops-01"\n'
        )
        r = _run_guard.run(["/bin/bash", "-c", code], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, msg=f"stdout={r.stdout} stderr={r.stderr}")
        self.assertEqual(r.stdout.strip(), "100.2.2.2|ops")

    def test_non_whitelist_node_never_restarted(self):
        ev, calls = self.run_heal([])
        unk = [e for e in ev if e.get("node") == "unit-unknown-9"]
        self.assertTrue(unk)
        self.assertEqual(unk[0]["reason"], "no_ssh_whitelist")
        self.assertFalse(any("99.99.99.99" in c["ip"] for c in calls))

    def test_probe_http_404_not_treated_as_up(self):
        # 模拟真实 curl 对 HTTP 404 的行为：无 -f 时退出码 0，带 -f 时退出码 22
        curl_404 = '#!/bin/bash\nfor a in "$@"; do [ "$a" = "-f" ] && exit 22; done\nexit 0\n'
        ev, _ = self.run_heal(curl_script=curl_404)
        up_rows = [e for e in ev if e.get("status") == "up"]
        self.assertEqual(up_rows, [], f"HTTP 404 不得判为 up: {up_rows}")


POST_CURL = """#!/bin/bash
set -u
prev=""
for a in "$@"; do
  if [ "$prev" = "-d" ]; then printf '%s\\n' "$a" >> "$FAKE_POSTS"; fi
  prev="$a"
done
is_post=0
for a in "$@"; do [ "$a" = "-X" ] && is_post=1; done
if [ "$is_post" = "1" ]; then exit "${FAKE_POST_RC:-0}"; fi
case "$*" in
  *100.82.35.75*) exit 0 ;;
  *) exit 1 ;;
esac
"""

FAKE_TS_EXTRA = """#!/usr/bin/env python3
import json
peers = [
    {"DNSName": "cloud-vps-01.starling-lungfish.ts.net", "TailscaleIPs": ["100.74.71.119"]},
    {"DNSName": "genesis-obs-01.starling-lungfish.ts.net", "TailscaleIPs": ["100.108.26.53"]},
    {"DNSName": "unit-unknown-9.starling-lungfish.ts.net", "TailscaleIPs": ["100.99.99.99"]},
]
print(json.dumps({"Peer": {str(i): p for i, p in enumerate(peers)}}))
"""


class NetHealScopeAlertTests(unittest.TestCase):
    def _run(self, with_targets_json, runs=1, post_rc=0):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ts = t / "ts"; ts.write_text(FAKE_TS_EXTRA); ts.chmod(0o755)
            cu = t / "curl"; cu.write_text(POST_CURL); cu.chmod(0o755)
            log_dir = t / "state"
            home = t / "home"
            cred_dir = home / ".config" / "genesis"
            cred_dir.mkdir(parents=True)
            (cred_dir / "prometheus-am.username").write_text("u")
            (cred_dir / "prometheus-am.password").write_text("p")
            targets_json = t / "node-fleet.json"
            if with_targets_json:
                targets_json.write_text(json.dumps([
                    {"targets": ["100.99.19.109:9100"], "labels": {"instance": "compute-i9-01"}},
                    {"targets": ["100.82.35.75:9100"], "labels": {"instance": "bot-02"}},
                    {"targets": ["100.82.35.75:9100"], "labels": {"instance": "vm-browser-01"}},
                ]), encoding="utf-8")
            env = dict(os.environ, HOME=str(home), PATH="/usr/bin:/bin",
                       NET_HEAL_TS_BIN=str(ts), NET_HEAL_CURL_BIN=str(cu),
                       NET_HEAL_LOG_DIR=str(log_dir), NET_HEAL_TARGETS_JSON=str(targets_json),
                       FLEET_OPS_REPO=str(t), FAKE_POSTS=str(t / "posts.jsonl"),
                       FAKE_POST_RC=str(post_rc))
            for _ in range(runs):
                r = _run_guard.run(["/bin/bash", str(SCRIPT)], env=env,
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, msg=r.stderr)
            ev = [json.loads(l) for l in (log_dir / "net-heal.jsonl").read_text().splitlines()]
            posts_path = t / "posts.jsonl"
            posts = [json.loads(l) for l in posts_path.read_text().splitlines()] if posts_path.exists() else []
            return ev, posts

    def test_targets_json_scope_and_per_node_alert_instances(self):
        ev, posts = self._run(with_targets_json=True, runs=2)
        ev_nodes = {e.get("node") for e in ev}
        self.assertIn("compute-i9-01", ev_nodes)
        self.assertNotIn("cloud-vps-01", ev_nodes, "有目标清单时不应把清单外 Tailscale 节点纳入守护")
        # 防抖：第 1 轮失败不发，第 2 轮仍失败才发 1 批
        self.assertEqual(len(posts), 1, f"期望连续两轮失败后发 1 批告警，实际 posts={posts}")
        batch = posts[0]
        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0]["labels"]["instance"], "compute-i9-01")
        self.assertNotIn(" ", batch[0]["labels"]["instance"])
        self.assertIn("endsAt", batch[0])
        summary = [e for e in ev if e.get("node") == "_summary"]
        self.assertIn("vm-browser-01", ev_nodes, "策展清单内的目标不应被旧前缀黑名单剔除")
        self.assertEqual(summary[-1]["checked"], 3)

    def test_single_round_failure_does_not_alert(self):
        """单次探针瞬断（1 轮失败、下一轮即恢复）不得发 NetHealUnreachable。"""
        ev, posts = self._run(with_targets_json=True, runs=1)
        self.assertEqual(posts, [], f"单轮失败应防抖不发告警，实际 posts={posts}")
        ev_nodes = {e.get("node") for e in ev}
        self.assertIn("compute-i9-01", ev_nodes)

    def test_fallback_discovery_applies_is_excluded_and_emits_clean_resolve_json(self):
        ev, posts = self._run(with_targets_json=False)
        ev_nodes = {e.get("node") for e in ev}
        self.assertIn("unit-unknown-9", ev_nodes)
        self.assertIn("cloud-vps-01", ev_nodes)  # 不在排除前缀内的非白名单节点仍按原逻辑记录 unreachable
        self.assertNotIn("genesis-obs-01", ev_nodes)  # genesis-obs-01 命中 EXCLUDE_PREFIXES(genesis-) 必须跳过
        summary = [e for e in ev if e.get("node") == "_summary"]
        self.assertEqual(summary[-1]["checked"], 2)
        for p in posts:
            self.assertIsInstance(p, list)

    def test_alert_post_non2xx_records_send_failed_not_sent(self):
        ev, posts = self._run(with_targets_json=True, runs=2, post_rc=22)
        self.assertEqual(len(posts), 1, f"POST 尝试一次（即使 HTTP 失败）: {posts}")
        alert_rows = [e for e in ev if e.get("node") == "_alert"]
        self.assertFalse(any(e.get("status") == "sent" for e in alert_rows),
                         f"HTTP 失败不得记 status=sent: {alert_rows}")
        self.assertTrue(any(e.get("status") == "send_failed" for e in alert_rows),
                        f"应有 status=send_failed 回执: {alert_rows}")

    def test_am_send_failure_falls_back_to_bark_bypass(self):
        """AM POST 失败时走公网 Bark 旁路（2027-01-02 手册候选②落地契约）。"""
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ts = t / "ts"; ts.write_text(FAKE_TS_EXTRA); ts.chmod(0o755)
            cu = t / "curl"; cu.write_text(POST_CURL); cu.chmod(0o755)
            log_dir = t / "state"
            home = t / "home"
            cred_dir = home / ".config" / "genesis"
            cred_dir.mkdir(parents=True)
            (cred_dir / "prometheus-am.username").write_text("u")
            (cred_dir / "prometheus-am.password").write_text("p")
            # 模拟 push_dual.sh：记录收到的标题/正文并可控退出
            pd = t / "push_dual_fake.sh"
            pd.write_text(
                "#!/bin/sh\n"
                'printf \"%s|%s\\n\" \"$1\" \"$2\" >> \"$FAKE_BYPASS_LOG\"\n'
                "exit 0\n")
            pd.chmod(0o755)
            bypass_log = t / "bypass.log"
            env = dict(os.environ, HOME=str(home), PATH="/usr/bin:/bin",
                       NET_HEAL_TS_BIN=str(ts), NET_HEAL_CURL_BIN=str(cu),
                       NET_HEAL_LOG_DIR=str(log_dir), NET_HEAL_TARGETS_JSON=str(t / "none.json"),
                       FLEET_OPS_REPO=str(t), FAKE_POSTS=str(t / "posts.jsonl"),
                       FAKE_POST_RC="22", NET_HEAL_PUSH_DUAL=str(pd),
                       FAKE_BYPASS_LOG=str(bypass_log))
            for _ in range(2):
                r = _run_guard.run(["/bin/bash", str(SCRIPT)], env=env,
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, msg=r.stderr)
            ev = [json.loads(l) for l in (log_dir / "net-heal.jsonl").read_text().splitlines()]
            alert_rows = [e for e in ev if e.get("node") == "_alert"]
            # 旁路成功 ⇒ 回执 bark_bypass_sent，且 push_dual 收到含节点名的正文
            self.assertTrue(any(e.get("status") == "bark_bypass_sent" for e in alert_rows),
                            f"应有 bark_bypass_sent 回执: {alert_rows}")
            calls = bypass_log.read_text().splitlines()
            self.assertTrue(any("net-heal AM send_failed" in c and "cloud-vps-01" in c
                                for c in calls), f"旁路应收到标题与节点: {calls}")

    def test_am_send_failure_bypass_failure_records_bark_bypass_failed(self):
        """旁路也失败时如实回执 bark_bypass_failed，不得静默。"""
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ts = t / "ts"; ts.write_text(FAKE_TS_EXTRA); ts.chmod(0o755)
            cu = t / "curl"; cu.write_text(POST_CURL); cu.chmod(0o755)
            log_dir = t / "state"
            home = t / "home"
            cred_dir = home / ".config" / "genesis"
            cred_dir.mkdir(parents=True)
            (cred_dir / "prometheus-am.username").write_text("u")
            (cred_dir / "prometheus-am.password").write_text("p")
            pd = t / "push_dual_fail.sh"
            pd.write_text("#!/bin/sh\nexit 1\n")
            pd.chmod(0o755)
            env = dict(os.environ, HOME=str(home), PATH="/usr/bin:/bin",
                       NET_HEAL_TS_BIN=str(ts), NET_HEAL_CURL_BIN=str(cu),
                       NET_HEAL_LOG_DIR=str(log_dir), NET_HEAL_TARGETS_JSON=str(t / "none.json"),
                       FLEET_OPS_REPO=str(t), FAKE_POSTS=str(t / "posts.jsonl"),
                       FAKE_POST_RC="22", NET_HEAL_PUSH_DUAL=str(pd))
            for _ in range(2):
                r = _run_guard.run(["/bin/bash", str(SCRIPT)], env=env,
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, msg=r.stderr)
            ev = [json.loads(l) for l in (log_dir / "net-heal.jsonl").read_text().splitlines()]
            alert_rows = [e for e in ev if e.get("node") == "_alert"]
            self.assertTrue(any(e.get("status") == "bark_bypass_failed" for e in alert_rows),
                            f"应有 bark_bypass_failed 回执: {alert_rows}")


if __name__ == "__main__":
    unittest.main()
