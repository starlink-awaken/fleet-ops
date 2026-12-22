"""unit-mac-03 用户域 LaunchAgent -> 系统域 LaunchDaemon 迁移契约测试。

覆盖：
  1. 清单覆盖全部 37 个用户域 agent：27 迁移 + 6 退役废弃 + 2 disabled 跳过 + 2 留用户域；
  2. 27 个模板齐全、无硬编码 home、可渲染为合法系统域 plist；
  3. 健康元数据（端口/HTTP）与 clean_exit_ok 精确匹配；
  4. preflight（假路径/假 runner，不触碰真机）；
  5. 监控器：27 项健康、scheduled/keepalive/端口/HTTP/遗留 agent/仍加载失败分支；
  6. opt-in live 测试（默认 skip，只读 SSH 探测 unit-mac-03）。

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
MANIFEST = REPO / "config" / "unit-mac03-launchd-migration.json"
TMPL_DIR = REPO / "hosts" / "unit-mac-03" / "launchd-daemon"

EXPECTED_KEEPALIVE = {
    "ai.hermes.gateway",
    "com.agora.daemon",
    "com.fleetops.lmstudio-ensure-loop",
    "com.kems.cockpit-mcp",
    "com.l4.governance.watch",
    "com.lifeos.pulse",
    "com.omlxc.daemon",
    "com.omostation.agent-tick-daemon",
    "com.omostation.embed-node",
    "com.omostation.sunset-redirector",
    "com.worldgenesis.node-exporter",
}
EXPECTED_SCHEDULED = {
    "com.l4.bet-claim-gc",
    "com.l4.mail.daemon",
    "com.l4.resident.decision",
    "com.l4.resident.event-ingest",
    "com.l4.resident.execute",
    "com.l4.resident.inbox",
    "com.l4.resident.promote",
    "com.l4.resident.signals",
    "com.local.lms-resident",
    "com.omostation.agent-brief-materialize",
    "com.omostation.morning-brief",
    "com.omostation.omo-health-refresh",
    "com.omostation.spine-daily-ingress",
    "com.omostation.zhixing-projection-republisher",
    "com.work-agent.maintenance-receipt-sync",
}
EXPECTED_DAEMONS = EXPECTED_KEEPALIVE | EXPECTED_SCHEDULED
EXPECTED_OBSOLETE = {
    "com.fleetops.lan-sampler",
    "com.fleetops.lan-sampler2",
    "com.fleetops.lm-drift-pair",
    "com.fleetops.lmstudio-resident-guard",
    "com.fleetops.m4-controlplane-parent-observe",
    "com.fleetops.m4-model-archive-integrity",
}
EXPECTED_SKIP = {"com.aetherforge.gateway", "com.fleetops.lmstudio-service"}
EXPECTED_LEAVE = {
    "ai.risense.respire.runtime.a663954f73a2dac3e98715ce",
    "com.work-agent.respire-db-offhost",
}
# 2026-12-18 de-mac 轨：model-fleet 迁往 fleet-svc-b，本机 ai.modelfleet.d 用户域
# plist 已被改名 .retired-de-mac-20261218（未加载、18690 无监听）——清单必须声明
# expect_absent，不得把它重新装成系统域 daemon。
EXPECTED_ABSENT = {"ai.modelfleet.d"}
EXPECTED_ALL = (EXPECTED_DAEMONS | EXPECTED_OBSOLETE | EXPECTED_SKIP | EXPECTED_LEAVE
                | EXPECTED_ABSENT)
EXPECTED_PORTS = {
    "com.kems.cockpit-mcp": 7431,
    "com.lifeos.pulse": 31337,
    "com.omostation.embed-node": 18700,
    "com.omostation.sunset-redirector": 43910,
    "com.worldgenesis.node-exporter": 9100,
}
EXPECTED_HTTP = {
    "com.worldgenesis.node-exporter": (9100, "http://127.0.0.1:9100/metrics"),
}
LIVE = os.environ.get("FLEETOPS_LIVE_UNIT_MAC03_DAEMONS") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_UNIT_MAC03_DAEMONS=1（只读 SSH 探测 unit-mac-03，默认跳过）"


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


installer = _load_module("install_launchd_daemons_under_test_mac03", INSTALLER)
monitor = _load_module("launchd_daemon_monitor_under_test_mac03", MONITOR)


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


def _print_out(label, *, state="running", pid=None, path=None, last_exit="0", runs=None):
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


def _monitor_handler(manifest, daemons_dir, pids, *, not_running=(), bad_exit=None,
                     wrong_port_label=None, missing=(), gui_loaded_labels=()):
    entries = {entry["label"]: entry for entry in manifest["daemons"]}
    port_to_label = {entry["port"]: entry["label"]
                     for entry in manifest["daemons"] if entry.get("port") is not None}

    def handler(cmd):
        if cmd[0].endswith("launchctl"):
            if len(cmd) >= 3 and cmd[1] == "print":
                target = cmd[2]
                if target.startswith("system/"):
                    label = target.split("/", 1)[1]
                    entry = entries.get(label)
                    if entry is None or label in missing:
                        return subprocess.CompletedProcess(
                            cmd, 113, "", f'Could not find service "{label}" in domain for system')
                    path = str(daemons_dir / f"{label}.plist")
                    if entry["lifecycle"] == "keepalive":
                        if entry.get("clean_exit_ok"):
                            return subprocess.CompletedProcess(
                                cmd, 0, _print_out(label, state="not running", pid=None, path=path,
                                                   last_exit="0", runs="7"), "")
                        if label in not_running:
                            return subprocess.CompletedProcess(
                                cmd, 0, _print_out(label, state="exited", pid=None, path=path,
                                                   last_exit="0", runs="3"), "")
                        return subprocess.CompletedProcess(
                            cmd, 0, _print_out(label, state="running", pid=pids[label], path=path,
                                               last_exit="0", runs="3"), "")
                    exit_code = "78" if bad_exit == label else "0"
                    return subprocess.CompletedProcess(
                        cmd, 0, _print_out(label, state="not running", pid=None, path=path,
                                           last_exit=exit_code, runs="5"), "")
                if gui_loaded_labels and target.split("/")[-1] in gui_loaded_labels:
                    return subprocess.CompletedProcess(cmd, 0, "state = running\n", "")
                return subprocess.CompletedProcess(cmd, 113, "", "Could not find service in domain")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "lsof" in pathlib.Path(cmd[0]).name:
            port = int(cmd[2].split(":")[1])
            label = port_to_label.get(port)
            if label is None:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            pid = 999999 if wrong_port_label == label else pids[label]
            return subprocess.CompletedProcess(cmd, 0, str(pid) + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return handler


class ManifestAndTemplateContractTest(unittest.TestCase):
    def test_manifest_covers_all_37_user_agents(self):
        manifest = installer.load_manifest(MANIFEST)
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["host"], "unit-mac-03")
        self.assertEqual(manifest["user"], "xiamingxing")
        self.assertEqual(manifest["home"], "/Users/xiamingxing")
        self.assertEqual(manifest["template_dir"], "hosts/unit-mac-03/launchd-daemon")
        labels = [entry["label"] for entry in manifest["daemons"]]
        self.assertEqual(len(labels), 26)
        self.assertEqual(set(labels), EXPECTED_DAEMONS)
        absent = {entry["label"] for entry in manifest["expect_absent"]}
        self.assertEqual(absent, EXPECTED_ABSENT)
        for entry in manifest["expect_absent"]:
            self.assertTrue(entry.get("reason"), entry["label"])
            self.assertEqual(entry["template"], f"{entry['label']}.plist.tmpl")
        self.assertFalse(absent & set(labels))
        keepalive = {entry["label"] for entry in manifest["daemons"]
                     if entry["lifecycle"] == "keepalive"}
        scheduled = {entry["label"] for entry in manifest["daemons"]
                     if entry["lifecycle"] == "scheduled"}
        self.assertEqual(keepalive, EXPECTED_KEEPALIVE)
        self.assertEqual(scheduled, EXPECTED_SCHEDULED)
        self.assertEqual(manifest.get("retire_duplicates"), [])
        self.assertEqual({entry["label"] for entry in manifest["retire_obsolete"]}, EXPECTED_OBSOLETE)
        self.assertEqual({entry["label"] for entry in manifest["skip_disabled"]}, EXPECTED_SKIP)
        self.assertEqual({entry["label"] for entry in manifest["leave_user_domain"]}, EXPECTED_LEAVE)
        clean_exit = {entry["label"] for entry in manifest["daemons"] if entry.get("clean_exit_ok")}
        self.assertEqual(clean_exit, {"com.l4.governance.watch"})
        covered = (set(labels)
                   | {entry["label"] for entry in manifest["retire_obsolete"]}
                   | {entry["label"] for entry in manifest["skip_disabled"]}
                   | {entry["label"] for entry in manifest["leave_user_domain"]}
                   | {entry["label"] for entry in manifest["expect_absent"]})
        self.assertEqual(covered, EXPECTED_ALL)
        self.assertEqual(len(covered), 37)
        for section in ("retire_obsolete", "skip_disabled", "leave_user_domain",
                        "expect_absent"):
            for entry in manifest[section]:
                self.assertTrue(entry.get("reason"), f"{entry['label']} 缺少 reason")

    def test_health_metadata_and_ports(self):
        manifest = installer.load_manifest(MANIFEST)
        ports = {}
        http_entries = {}
        for entry in manifest["daemons"]:
            label = entry["label"]
            if entry.get("port") is not None:
                ports[label] = entry["port"]
            if entry.get("http"):
                self.assertEqual(entry["http"].get("accept"), [200], label)
                self.assertEqual(entry["http"]["url"].split(":")[2].split("/")[0],
                                 str(entry["port"]), label)
                http_entries[label] = (entry["port"], entry["http"]["url"])
        self.assertEqual(ports, EXPECTED_PORTS)
        self.assertEqual(http_entries, EXPECTED_HTTP)

    def test_templates_complete_and_isolated(self):
        manifest = installer.load_manifest(MANIFEST)
        expected = {entry["template"] for entry in manifest["daemons"]}
        expected.update(entry["template"] for entry in manifest["expect_absent"])
        actual = {p.name for p in TMPL_DIR.glob("*.plist.tmpl")}
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 27)
        self.assertTrue((TMPL_DIR / "README.md").is_file())
        for label in EXPECTED_OBSOLETE | EXPECTED_SKIP | EXPECTED_LEAVE:
            self.assertFalse((TMPL_DIR / f"{label}.plist.tmpl").exists(), label)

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
            self.assertTrue(plist["EnvironmentVariables"].get("PATH"), label)
            self.assertNotIn("LimitLoadToSessionType", plist, label)
            self.assertNotIn("Disabled", plist, label)
            if "StandardOutPath" in plist:
                self.assertTrue(plist["StandardOutPath"].startswith("/"), label)
            if "StandardErrorPath" in plist:
                self.assertTrue(plist["StandardErrorPath"].startswith("/"), label)
            if entry["lifecycle"] == "keepalive":
                self.assertIn("KeepAlive", plist, label)
                self.assertIn("ThrottleInterval", plist, label)
            else:
                self.assertTrue("StartInterval" in plist or "StartCalendarInterval" in plist, label)

    def test_templates_use_placeholders_not_hardcoded_home(self):
        for path in sorted(TMPL_DIR.glob("*.plist.tmpl")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/xiamingxing", text, path.name)
            self.assertIn("__USER__", text, path.name)
            self.assertIn("__HOME__", text, path.name)


class PreflightContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        for label in EXPECTED_ALL - EXPECTED_ABSENT:
            (self.paths.agents_dir / f"{label}.plist").write_bytes(b"old-agent")

    def tearDown(self):
        self._tmp.cleanup()

    def _runner(self):
        def handler(cmd):
            return subprocess.CompletedProcess(cmd, 113, "", "Could not find service")
        return FakeRunner(handler)

    def test_preflight_clean_without_fs_checks(self):
        pf = installer.preflight(self.manifest, REPO, self.paths, self._runner(),
                                 hostname="unit-mac-03", check_fs=False)
        self.assertEqual(pf.errors, [])
        self.assertEqual(pf.warnings, [])
        self.assertEqual(len(pf.rendered), 26)
        joined = "\n".join(pf.actions)
        self.assertEqual(joined.count("retire-user-agent:"), 26)
        self.assertEqual(joined.count("retire-obsolete-agent:"), 6)
        self.assertIn("expect-absent: ai.modelfleet.d", joined)
        self.assertIn("skip-disabled: com.aetherforge.gateway", joined)
        self.assertIn("skip-disabled: com.fleetops.lmstudio-service", joined)
        self.assertIn("leave-user-domain: com.work-agent.respire-db-offhost", joined)

    def test_preflight_hostname_mismatch(self):
        pf = installer.preflight(self.manifest, REPO, self.paths, self._runner(),
                                 hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("主机名不匹配" in line and "unit-mac-03" in line
                            for line in pf.errors), pf.errors)

    def test_preflight_obsolete_conflict_with_system_plist_is_error(self):
        (self.paths.daemons_dir / "com.fleetops.lan-sampler.plist").write_bytes(b"x")
        pf = installer.preflight(self.manifest, REPO, self.paths, self._runner(),
                                 hostname="unit-mac-03", check_fs=False)
        self.assertTrue(any("retire_obsolete" in line and "com.fleetops.lan-sampler" in line
                            for line in pf.errors), pf.errors)


class MonitorContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        self.entries = self.manifest["daemons"]
        self.pids = {entry["label"]: 5000 + idx for idx, entry in enumerate(self.entries)}
        self.http_get = lambda url, accept=(200,): (200, "")

    def tearDown(self):
        self._tmp.cleanup()

    def _collect(self, runner=None, *, http_get=None):
        runner = runner or FakeRunner(_monitor_handler(self.manifest, self.paths.daemons_dir,
                                                       self.pids))
        return monitor.collect(
            self.manifest,
            runner=runner,
            http_get=http_get or self.http_get,
            home=self.paths.home,
            agents_dir=self.paths.agents_dir,
            daemons_dir=self.paths.daemons_dir,
            check_http=True,
        )

    def test_healthy_report(self):
        report = self._collect()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["summary"]["total"], 26)
        self.assertEqual(report["summary"]["healthy"], 26)
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["retired_total"], 6)
        self.assertEqual(report["summary"]["retired_failed"], 0)
        self.assertEqual(report["summary"]["expect_absent_total"], 1)
        self.assertEqual(report["summary"]["expect_absent_failed"], 0)
        self.assertEqual(report["summary"]["leftover_agents"], 0)
        self.assertEqual(set(report["skip_disabled"]), EXPECTED_SKIP)
        for item in report["retired"]:
            self.assertEqual(item["kind"], "obsolete")
            self.assertTrue(item["ok"], item)
        gov = next(d for d in report["daemons"] if d["label"] == "com.l4.governance.watch")
        self.assertEqual(gov["state"], "not running")
        self.assertTrue(gov["ok"])
        text = monitor.render_text(report)
        self.assertIn("26/26 healthy", text)
        self.assertIn("retired 6/6", text)
        self.assertIn("absent 1/1", text)
        self.assertIn("RESULT: OK", text)

    def test_failures_detected(self):
        def http_get(url, accept=(200,)):
            if ":9100/" in url:
                return 503, ""
            return 200, ""

        runner = FakeRunner(_monitor_handler(
            self.manifest, self.paths.daemons_dir, self.pids,
            not_running=("com.agora.daemon",),
            bad_exit="com.l4.mail.daemon",
            wrong_port_label="com.lifeos.pulse",
            missing=("com.omlxc.daemon",),
            gui_loaded_labels=("com.fleetops.lan-sampler",),
        ))
        leftover = self.paths.agents_dir / "com.fleetops.lan-sampler.plist"
        leftover.write_bytes(b"leftover")
        with mock.patch.object(monitor, "_uid_for", return_value=501):
            report = self._collect(runner, http_get=http_get)
        self.assertFalse(report["ok"])
        by_label = {d["label"]: {f["code"] for f in d["findings"]} for d in report["daemons"]}
        self.assertIn("not-running", by_label["com.agora.daemon"])
        self.assertIn("not-registered", by_label["com.omlxc.daemon"])
        self.assertIn("scheduled-failed", by_label["com.l4.mail.daemon"])
        self.assertIn("port-pid-mismatch", by_label["com.lifeos.pulse"])
        self.assertIn("http-status", by_label["com.worldgenesis.node-exporter"])
        obs = next(r for r in report["retired"] if r["label"] == "com.fleetops.lan-sampler")
        codes = {f["code"] for f in obs["findings"]}
        self.assertIn("leftover-agent", codes)
        self.assertIn("still-loaded", codes)
        self.assertIn(str(leftover), report["leftover_agents"])


@unittest.skipUnless(LIVE, LIVE_REASON)
class UnitMac03DaemonsLiveTest(unittest.TestCase):
    def test_monitor_over_ssh_reports_ok(self):
        command = ("cd ~/Project/fleet-ops && /usr/bin/python3 "
                   "tools/launchd_daemon_monitor.py --manifest "
                   "config/unit-mac03-launchd-migration.json --json")
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "unit-mac-03", command],
            check=False, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(proc.returncode, 0,
                         proc.stdout[-2000:] + "\n" + proc.stderr[-500:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 26)
        self.assertEqual(report["summary"]["expect_absent_total"], 1)


if __name__ == "__main__":
    unittest.main()
