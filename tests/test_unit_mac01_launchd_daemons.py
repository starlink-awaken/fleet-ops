"""studio-01（hostname unit-mac-01）用户域 LaunchAgent -> 系统域 LaunchDaemon 迁移契约测试。

覆盖：
  1. 清单 2 迁移 + 1 退役去重（allow_idle_replacement）+ 1 退役废弃 + 5 留用户域；
  2. 2 个模板可渲染为合法系统域 plist（UserName/HOME/无 LimitLoadToSessionType/无密钥）；
  3. preflight：同 label 系统服务不重写、scheduled/空闲替代服务校验、废弃项冲突门禁；
  4. apply/rollback：备份、双类退役改名、bootstrap、验收、回滚恢复，不触碰既有系统 daemon plist；
  5. 监控器：迁移项健康、idle 替代服务校验、废弃项残留/仍加载失败分支；
  6. opt-in live 测试（默认 skip，只读探测 unit-mac-01）。

所有测试默认不连接真机、不修改系统 launchd。
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent
INSTALLER = REPO / "scripts" / "install_launchd_daemons.py"
MONITOR = REPO / "tools" / "launchd_daemon_monitor.py"
MANIFEST = REPO / "config" / "unit-mac01-launchd-migration.json"
TMPL_DIR = REPO / "hosts" / "unit-mac-01" / "launchd-daemon"

EXPECTED_DAEMONS = {"ai.modelfleet.d", "com.worldgenesis.node-exporter"}
EXPECTED_RETIRED_DUPLICATES = {"com.fleetops.logrotate": "com.fleetops.logrotate"}
EXPECTED_RETIRED_OBSOLETE = {"com.user.mount-shared-disks"}
EXPECTED_LEAVE = {
    "com.yetone.magpie.serve",
    "ai.multica.daemon",
    "com.google.GoogleUpdater.wake",
    "com.google.keystone.agent",
    "com.google.keystone.xpcservice",
}
EXPECTED_HTTP = {
    "ai.modelfleet.d": (18690, "http://127.0.0.1:18690/health"),
    "com.worldgenesis.node-exporter": (9100, "http://127.0.0.1:9100/metrics"),
}
LIVE = os.environ.get("FLEETOPS_LIVE_UNIT_MAC01_DAEMONS") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_UNIT_MAC01_DAEMONS=1（只读 SSH 探测 unit-mac-01，默认跳过）"


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


installer = _load_module("install_launchd_daemons_under_test_mac01", INSTALLER)
monitor = _load_module("launchd_daemon_monitor_under_test_mac01", MONITOR)


class FakeRunner:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def run(self, argv, timeout=20):
        cmd = [str(a) for a in argv]
        self.calls.append(cmd)
        result = self.handler(cmd)
        if result is None:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if not result.args:
            result.args = cmd
        return result


def _print_out(label, *, state="running", pid=4242, path=None, last_exit="0", runs=None):
    lines = [f"system/{label} = {{"]
    lines.append(f"\tstate = {state}")
    if pid is not None:
        lines.append(f"\tpid = {pid}")
    if path is not None:
        lines.append(f"\tpath = {path}")
    if last_exit is not None:
        lines.append(f"\tlast exit code = {last_exit}")
    if runs is not None:
        lines.append(f"\truns = {runs}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _make_handler(daemons_dir, *, running=True, pids=None, logrotate_state="not running",
                  logrotate_runs="8", logrotate_exit="0", logrotate_missing=False,
                  lsof_map=None, obsolete_loaded=False):
    pids = pids or {"ai.modelfleet.d": 6001, "com.worldgenesis.node-exporter": 6002}
    lsof_map = lsof_map or {18690: pids["ai.modelfleet.d"],
                            9100: pids["com.worldgenesis.node-exporter"]}

    def handler(cmd):
        if cmd[0].endswith("launchctl"):
            if len(cmd) >= 3 and cmd[1] == "print":
                target = cmd[2]
                if target.startswith("system/"):
                    label = target.split("/", 1)[1]
                    if label == "com.fleetops.logrotate":
                        if logrotate_missing:
                            return subprocess.CompletedProcess(
                                cmd, 113, "", 'Could not find service "com.fleetops.logrotate" in domain for system')
                        return subprocess.CompletedProcess(
                            cmd, 0,
                            _print_out(label, state=logrotate_state, pid=None,
                                       path=str(daemons_dir / f"{label}.plist"),
                                       last_exit=logrotate_exit, runs=logrotate_runs), "")
                    if label in EXPECTED_DAEMONS:
                        if not running:
                            return subprocess.CompletedProcess(
                                cmd, 113, "", f'Could not find service "{label}" in domain for system')
                        return subprocess.CompletedProcess(
                            cmd, 0,
                            _print_out(label, state="running", pid=pids[label],
                                       path=str(daemons_dir / f"{label}.plist"),
                                       last_exit="0", runs="3"), "")
                    return subprocess.CompletedProcess(
                        cmd, 113, "", f'Could not find service "{label}" in domain for system')
                if target.startswith("gui/") and target.count("/") == 1:
                    # GUI 登录会话域可达（回滚的硬前置）：假装机器上有 Aqua 会话。
                    # 只应答裸域探测 gui/<uid>；gui/<uid>/<label> 是作业查询，仍走原逻辑。
                    return subprocess.CompletedProcess(cmd, 0, "gui domain = {}\n", "")
                if obsolete_loaded and target.endswith("/com.user.mount-shared-disks"):
                    return subprocess.CompletedProcess(cmd, 0, "state = running\n", "")
                return subprocess.CompletedProcess(cmd, 113, "", "Could not find service in domain")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "lsof" in pathlib.Path(cmd[0]).name:
            port = int(cmd[2].split(":")[1])
            pid_text = lsof_map.get(port)
            if not pid_text:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            return subprocess.CompletedProcess(cmd, 0, str(pid_text) + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return handler


def _paths(tmp):
    home = tmp / "home"
    agents = home / "Library" / "LaunchAgents"
    daemons = tmp / "LaunchDaemons"
    state = home / ".local" / "state" / "fleet-ops" / "launchd-migration"
    for directory in (agents, daemons, state):
        directory.mkdir(parents=True, exist_ok=True)
    return installer.Paths(
        home=home,
        user="xiamingxing",
        group="staff",
        uid=os.getuid(),
        gid=os.getgid(),
        agents_dir=agents,
        daemons_dir=daemons,
        state_dir=state,
    )


class ManifestAndTemplateContractTest(unittest.TestCase):
    def test_manifest_sections(self):
        manifest = installer.load_manifest(MANIFEST)
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["host"], "unit-mac-01")
        self.assertEqual(manifest["user"], "xiamingxing")
        self.assertEqual(manifest["home"], "/Users/xiamingxing")
        self.assertEqual(manifest["template_dir"], "hosts/unit-mac-01/launchd-daemon")
        self.assertEqual({entry["label"] for entry in manifest["daemons"]}, EXPECTED_DAEMONS)
        dup = {entry["label"]: entry for entry in manifest["retire_duplicates"]}
        self.assertEqual(set(dup), set(EXPECTED_RETIRED_DUPLICATES))
        self.assertEqual(dup["com.fleetops.logrotate"]["conflicts_with"], "com.fleetops.logrotate")
        self.assertIs(dup["com.fleetops.logrotate"].get("allow_idle_replacement"), True)
        self.assertEqual({entry["label"] for entry in manifest["retire_obsolete"]},
                         EXPECTED_RETIRED_OBSOLETE)
        self.assertEqual(manifest.get("skip_disabled"), [])
        self.assertEqual({entry["label"] for entry in manifest["leave_user_domain"]}, EXPECTED_LEAVE)

    def test_templates_complete_and_no_secret_or_stray_files(self):
        manifest = installer.load_manifest(MANIFEST)
        expected = {entry["template"] for entry in manifest["daemons"]}
        actual = {p.name for p in TMPL_DIR.glob("*.plist.tmpl")}
        self.assertEqual(actual, expected)
        self.assertTrue((TMPL_DIR / "README.md").is_file())
        for path in TMPL_DIR.glob("*.plist.tmpl"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("MAGPIE_WEB_KEY", text, path.name)
            self.assertNotIn("7890", text, path.name)
        manifest_text = MANIFEST.read_text(encoding="utf-8")
        self.assertNotIn("socks5h://", manifest_text)
        self.assertNotIn("MAGPIE_WEB_KEY=", manifest_text)
        self.assertNotIn("MAGPIE_WEB_KEY\":\"", manifest_text)

    def test_each_template_renders_to_valid_system_daemon_plist(self):
        manifest = installer.load_manifest(MANIFEST)
        for entry in manifest["daemons"]:
            label = entry["label"]
            rendered = installer.render_entry(manifest, entry, REPO)
            plist = installer.validate_rendered(manifest, entry, rendered)
            text = rendered.decode("utf-8")
            self.assertNotIn("__USER__", text, label)
            self.assertNotIn("__HOME__", text, label)
            self.assertEqual(plist["Label"], label)
            self.assertEqual(plist["UserName"], "xiamingxing")
            self.assertEqual(plist["EnvironmentVariables"]["HOME"], "/Users/xiamingxing")
            self.assertNotIn("LimitLoadToSessionType", plist, label)
            self.assertNotIn("Disabled", plist, label)
            self.assertIn("KeepAlive", plist, label)
            self.assertIn("ThrottleInterval", plist, label)
            self.assertTrue(plist.get("StandardOutPath", "").startswith("/"), label)
            self.assertTrue(plist.get("StandardErrorPath", "").startswith("/"), label)

    def test_templates_use_placeholders_not_hardcoded_home(self):
        for path in sorted(TMPL_DIR.glob("*.plist.tmpl")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/xiamingxing", text, path.name)
            self.assertIn("__USER__", text, path.name)
            self.assertIn("__HOME__", text, path.name)

    def test_health_metadata(self):
        manifest = installer.load_manifest(MANIFEST)
        found = {}
        for entry in manifest["daemons"]:
            self.assertEqual(entry["lifecycle"], "keepalive")
            self.assertEqual(entry["http"].get("accept"), [200], entry["label"])
            self.assertEqual(entry["http"]["url"].split(":")[2].split("/")[0],
                             str(entry["port"]), entry["label"])
            found[entry["label"]] = (entry["port"], entry["http"]["url"])
        self.assertEqual(found, EXPECTED_HTTP)


class PreflightContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        for label in ("ai.modelfleet.d", "com.worldgenesis.node-exporter",
                      "com.fleetops.logrotate", "com.user.mount-shared-disks"):
            (self.paths.agents_dir / f"{label}.plist").write_bytes(b"old-agent")
        self.system_logrotate = self.paths.daemons_dir / "com.fleetops.logrotate.plist"
        self.system_logrotate.write_bytes(b"pre-existing-system-logrotate")

    def tearDown(self):
        self._tmp.cleanup()

    def test_preflight_clean(self):
        runner = FakeRunner(_make_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-01", check_fs=False)
        self.assertEqual(pf.errors, [])
        self.assertEqual(pf.warnings, [])
        self.assertEqual(len(pf.rendered), 2)
        joined = "\n".join(pf.actions)
        self.assertIn("retire-user-agent:", joined)
        self.assertIn("retire-duplicate-agent:", joined)
        self.assertIn("keep-system-daemon:", joined)
        self.assertIn("retire-obsolete-agent:", joined)
        self.assertIn("leave-user-domain: com.yetone.magpie.serve", joined)

    def test_preflight_hostname_mismatch(self):
        runner = FakeRunner(_make_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="mbp", check_fs=False)
        self.assertTrue(any("主机名不匹配" in line and "unit-mac-01" in line
                            for line in pf.errors), pf.errors)

    def test_preflight_requires_idle_replacement_to_have_run_cleanly(self):
        for kwargs in ({"logrotate_runs": "0"}, {"logrotate_exit": "1"},
                       {"logrotate_state": "waiting"}):
            with self.subTest(**kwargs):
                runner = FakeRunner(_make_handler(self.paths.daemons_dir, **kwargs))
                pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                         hostname="unit-mac-01", check_fs=False)
                self.assertTrue(any("com.fleetops.logrotate" in line
                                    and "system/com.fleetops.logrotate" in line
                                    for line in pf.errors), pf.errors)

    def test_preflight_requires_replacement_service_registered(self):
        runner = FakeRunner(_make_handler(self.paths.daemons_dir, logrotate_missing=True))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-01", check_fs=False)
        self.assertTrue(any("com.fleetops.logrotate" in line and "未找到替代系统服务" in line
                            for line in pf.errors), pf.errors)

    def test_preflight_obsolete_conflict_with_system_plist_is_error(self):
        (self.paths.daemons_dir / "com.user.mount-shared-disks.plist").write_bytes(b"x")
        runner = FakeRunner(_make_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-01", check_fs=False)
        self.assertTrue(any("retire_obsolete" in line and "com.user.mount-shared-disks" in line
                            for line in pf.errors), pf.errors)


class ApplyRollbackContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        self.orig_agent_bytes = {}
        for label in ("ai.modelfleet.d", "com.worldgenesis.node-exporter",
                      "com.fleetops.logrotate", "com.user.mount-shared-disks"):
            payload = f"original-agent-{label}".encode()
            self.orig_agent_bytes[label] = payload
            (self.paths.agents_dir / f"{label}.plist").write_bytes(payload)
        self.system_logrotate_bytes = b"pre-existing-system-logrotate"
        (self.paths.daemons_dir / "com.fleetops.logrotate.plist").write_bytes(
            self.system_logrotate_bytes)
        self.runner = FakeRunner(_make_handler(self.paths.daemons_dir))
        self.http_get = lambda url, accept=(200,): (200, "")

    def tearDown(self):
        self._tmp.cleanup()

    def _apply(self, manifest=None, *, force=False):
        with mock.patch.object(installer.os, "geteuid", return_value=0), \
                mock.patch.object(installer.os, "chown"):
            return installer.apply(
                manifest or self.manifest, REPO, self.paths, self.runner,
                force=force, verify_wait=0, hostname="unit-mac-01", check_fs=False,
                http_get=self.http_get, sleep=lambda _seconds: None)

    def _rollback(self, backup_dir):
        with mock.patch.object(installer.os, "geteuid", return_value=0), \
                mock.patch.object(installer.os, "chown"):
            return installer.rollback(self.manifest, REPO, self.paths, self.runner,
                                      backup_dir=backup_dir, sleep=lambda _seconds: None)

    def test_apply_installs_two_daemons_and_retires_duplicate_and_obsolete(self):
        result = self._apply()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["errors"], [])
        self.assertEqual(set(result["installed"]), EXPECTED_DAEMONS)
        self.assertEqual(set(result["retired"]),
                         {"com.fleetops.logrotate", "com.user.mount-shared-disks"})
        backup_dir = pathlib.Path(result["backup_dir"])
        self.assertEqual((self.paths.state_dir / "LATEST").read_text(encoding="utf-8").strip(),
                         backup_dir.name)
        record = json.loads((backup_dir / "backup.json").read_text(encoding="utf-8"))
        self.assertEqual(set(record["daemons"]), EXPECTED_DAEMONS)
        self.assertEqual(set(record["retired_duplicates"]), {"com.fleetops.logrotate"})
        self.assertEqual(set(record["retired_obsolete"]), EXPECTED_RETIRED_OBSOLETE)
        for label, payload in self.orig_agent_bytes.items():
            self.assertEqual((backup_dir / f"{label}.agent.plist").read_bytes(), payload)
        self.assertEqual(len(record["installed_sha256"]), 2)
        for entry in self.manifest["daemons"]:
            label = entry["label"]
            dst = self.paths.daemons_dir / f"{label}.plist"
            self.assertTrue(dst.is_file(), label)
            self.assertEqual(dst.read_bytes(), installer.render_entry(self.manifest, entry, REPO))
        # 同 label 既有系统 plist 不重写；退役废弃项不产生系统 daemon
        self.assertEqual((self.paths.daemons_dir / "com.fleetops.logrotate.plist").read_bytes(),
                         self.system_logrotate_bytes)
        self.assertFalse((self.paths.daemons_dir / "com.user.mount-shared-disks.plist").exists())
        for label in self.orig_agent_bytes:
            self.assertFalse((self.paths.agents_dir / f"{label}.plist").exists(), label)
            retired_files = list(self.paths.agents_dir.glob(f"{label}.plist.retired-launchd-daemon-*"))
            self.assertEqual(len(retired_files), 1, label)
        bootstrapped = [call[3] for call in self.runner.calls
                        if call[:3] == ["/bin/launchctl", "bootstrap", "system"]]
        self.assertEqual(len(bootstrapped), 2)
        booted_out = {call[2] for call in self.runner.calls
                      if call[:2] == ["/bin/launchctl", "bootout"]}
        for label in self.orig_agent_bytes:
            self.assertIn(f"gui/{self.paths.uid}/{label}", booted_out)
        self.assertTrue(all(item["ok"] for item in result["verify"]))

    def test_rollback_removes_new_daemons_and_restores_all_agents(self):
        result = self._apply()
        self.assertTrue(result["ok"], result)
        backup_dir = result["backup_dir"]
        rolled = self._rollback(backup_dir)
        self.assertTrue(rolled["ok"], rolled)
        self.assertEqual(set(rolled["removed_daemons"]), EXPECTED_DAEMONS)
        self.assertEqual(rolled["restored_daemons"], [])
        self.assertEqual(set(rolled["restored_agents"]), set(self.orig_agent_bytes))
        for label, payload in self.orig_agent_bytes.items():
            agent = self.paths.agents_dir / f"{label}.plist"
            self.assertEqual(agent.read_bytes(), payload, label)
        for entry in self.manifest["daemons"]:
            self.assertFalse((self.paths.daemons_dir / f"{entry['label']}.plist").exists())
        self.assertEqual((self.paths.daemons_dir / "com.fleetops.logrotate.plist").read_bytes(),
                         self.system_logrotate_bytes)
        self.assertTrue(list(pathlib.Path(backup_dir).glob("rollback-*.json")))


class MonitorContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        self.http_get = lambda url, accept=(200,): (200, "")

    def tearDown(self):
        self._tmp.cleanup()

    def _collect(self, runner=None, *, http_get=None, check_http=True):
        runner = runner or FakeRunner(_make_handler(self.paths.daemons_dir))
        return monitor.collect(
            self.manifest,
            runner=runner,
            http_get=http_get or self.http_get,
            home=self.paths.home,
            agents_dir=self.paths.agents_dir,
            daemons_dir=self.paths.daemons_dir,
            check_http=check_http,
        )

    def test_healthy_report(self):
        report = self._collect()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["summary"]["total"], 2)
        self.assertEqual(report["summary"]["healthy"], 2)
        self.assertEqual(report["summary"]["retired_total"], 2)
        self.assertEqual(report["summary"]["retired_failed"], 0)
        self.assertEqual(report["summary"]["leftover_agents"], 0)
        dup = next(r for r in report["retired"] if r["label"] == "com.fleetops.logrotate")
        self.assertEqual(dup["kind"], "duplicate")
        self.assertTrue(dup["ok"])
        obs = next(r for r in report["retired"] if r["label"] == "com.user.mount-shared-disks")
        self.assertEqual(obs["kind"], "obsolete")
        self.assertTrue(obs["ok"])
        text = monitor.render_text(report)
        self.assertIn("RESULT: OK", text)
        self.assertIn("2/2 healthy", text)
        self.assertIn("retired 2/2", text)
        self.assertIn("(obsolete)", text)

    def test_idle_replacement_not_clean_fails(self):
        runner = FakeRunner(_make_handler(self.paths.daemons_dir, logrotate_runs="0"))
        report = self._collect(runner)
        self.assertFalse(report["ok"])
        dup = next(r for r in report["retired"] if r["label"] == "com.fleetops.logrotate")
        self.assertIn("duplicate-conflict-not-running",
                      {f["code"] for f in dup["findings"]})

    def test_obsolete_leftover_and_still_loaded_detected(self):
        leftover = self.paths.agents_dir / "com.user.mount-shared-disks.plist"
        leftover.write_bytes(b"leftover")
        with mock.patch.object(monitor, "_uid_for", return_value=501):
            report = self._collect(FakeRunner(
                _make_handler(self.paths.daemons_dir, obsolete_loaded=True)))
        self.assertFalse(report["ok"])
        obs = next(r for r in report["retired"] if r["label"] == "com.user.mount-shared-disks")
        codes = {f["code"] for f in obs["findings"]}
        self.assertIn("leftover-agent", codes)
        self.assertIn("still-loaded", codes)
        self.assertIn(str(leftover), report["leftover_agents"])

    def test_daemon_failures_detected(self):
        def http_get(url, accept=(200,)):
            if ":9100/" in url:
                return 503, ""
            return 200, ""

        runner = FakeRunner(_make_handler(self.paths.daemons_dir, running=False))
        report = self._collect(runner, http_get=http_get)
        self.assertFalse(report["ok"])
        self.assertEqual(report["summary"]["failed"], 2)
        codes = {f["code"] for d in report["daemons"] for f in d["findings"]}
        self.assertIn("not-registered", codes)

        runner2 = FakeRunner(_make_handler(self.paths.daemons_dir, lsof_map={18690: "999"}))
        report2 = self._collect(runner2, http_get=http_get)
        self.assertFalse(report2["ok"])
        mf = next(d for d in report2["daemons"] if d["label"] == "ai.modelfleet.d")
        self.assertIn("port-pid-mismatch", {f["code"] for f in mf["findings"]})
        ne = next(d for d in report2["daemons"]
                  if d["label"] == "com.worldgenesis.node-exporter")
        self.assertIn("http-status", {f["code"] for f in ne["findings"]})


@unittest.skipUnless(LIVE, LIVE_REASON)
class UnitMac01DaemonsLiveTest(unittest.TestCase):
    def test_monitor_over_ssh_reports_ok(self):
        command = ("cd ~/Project/fleet-ops && /usr/bin/python3 "
                   "tools/launchd_daemon_monitor.py --manifest "
                   "config/unit-mac01-launchd-migration.json --json")
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "studio-01", command],
            check=False, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(proc.returncode, 0,
                         proc.stdout[-2000:] + "\n" + proc.stderr[-500:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 2)


if __name__ == "__main__":
    unittest.main()
