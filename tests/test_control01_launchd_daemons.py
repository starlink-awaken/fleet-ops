"""control-01（hostname mini-home-01）用户域 LaunchAgent -> 系统域 LaunchDaemon 迁移契约测试。

覆盖：
  1. 清单覆盖全部 36 个用户域 agent：26 迁移 + 1 退役废弃 + 9 留用户域；
  2. 26 个模板齐全、无硬编码 home、可渲染为合法系统域 plist；
  3. 健康元数据（端口/HTTP）与 clean_exit_ok 精确匹配；
  4. preflight（假路径/假 runner，不触碰真机）；
  5. 监控器：全量健康、scheduled/keepalive/端口/HTTP/遗留 agent 失败分支；
  6. opt-in live 测试（默认 skip，只读 SSH 探测 control-01）。

所有测试默认不连接真机、不修改系统 launchd。
"""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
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
MANIFEST = REPO / "config" / "control01-launchd-migration.json"
TMPL_DIR = REPO / "hosts" / "control-01" / "launchd-daemon"

EXPECTED_KEEPALIVE = {
    "ai.hermes.gateway",
    "com.agora.daemon",
    "com.cockpit.dashboard",
    "com.kems.cockpit-mcp",
    "com.l4.governance.watch",
    "com.lifeos.pulse",
    "com.omostation.agent-tick-daemon",
    "com.omostation.embed-node",
    "com.omostation.sunset-redirector",
    "com.omostation.zhixing-dashboard",
    "com.omostation.zhixing-tailnet-proxy",
    "com.worldgenesis.node-exporter",
}
EXPECTED_SCHEDULED = {
    "com.l4.mail.daemon",
    "com.l4.resident.scheduler",
    "com.local.mbp-route-beat",
    "com.omostation.agent-brief-materialize",
    "com.omostation.morning-brief",
    "com.omostation.omo-health-refresh",
    "com.omostation.spine-daily-ingress",
    "com.omostation.test-archive-purge-7d",
    "com.omostation.zhixing-projection-fullrefresh",
    "com.omostation.zhixing-projection-republisher",
    "com.work-agent.mac-role-config-backup",
    "com.work-agent.um870-relay-health",
}
EXPECTED_DAEMONS = EXPECTED_KEEPALIVE | EXPECTED_SCHEDULED
EXPECTED_OBSOLETE = {"com.learningevolution.concept-weave.monthly"}
EXPECTED_LEAVE = {
    "ai.risense.respire.runtime.a663954f73a2dac3e98715ce",
    # 2026-12-18 迁移后实测：系统域 LaunchDaemon 无 GUI 会话，读不到登录钥匙串
    # （aetherforge-gw-guard 报"Keychain 中缺 aetherforge-gateway 密钥"；
    #  omlxcd 报 could not resolve oMLX App credential）⇒ 两项退回用户域。
    "com.aetherforge.gateway",
    "com.omlxc.daemon",
    "com.fleetops.incident-feed-shadow",
    "com.fleetops.service-health-pilot",
    "com.fleetops.sync-fleet-repo",
    "com.local.magpie-webdav",
    "com.local.work-agent.studio-pull-backup-unit-mac-02",
    "com.macpaw.CleanMyMac5.Updater",
    "com.work-agent.235h-config-backup",
    "com.yetone.magpie",
}
EXPECTED_ALL = EXPECTED_DAEMONS | EXPECTED_OBSOLETE | EXPECTED_LEAVE
EXPECTED_PORTS = {
    "com.kems.cockpit-mcp": 7431,
    "com.lifeos.pulse": 31337,
    "com.omostation.embed-node": 18700,
    "com.omostation.sunset-redirector": 43910,
    "com.omostation.zhixing-dashboard": 43191,
    "com.omostation.zhixing-tailnet-proxy": 43191,
    "com.worldgenesis.node-exporter": 9100,
}
EXPECTED_HTTP = {
    "com.cockpit.dashboard": ("8090", "http://127.0.0.1:8090/"),
    "com.worldgenesis.node-exporter": ("9100", "http://127.0.0.1:9100/metrics"),
}
LIVE = os.environ.get("FLEETOPS_LIVE_CONTROL01_DAEMONS") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_CONTROL01_DAEMONS=1（只读 SSH 探测 control-01，默认跳过）"


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


installer = _load_module("install_launchd_daemons_under_test_ctl01", INSTALLER)
monitor = _load_module("launchd_daemon_monitor_under_test_ctl01", MONITOR)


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
                     wrong_port_label=None, missing=(), system_leave=()):
    entries = {entry["label"]: entry for entry in manifest["daemons"]}
    # 真实 lsof 对同一端口号会列出所有绑定者（control-01 的 43191 由 dashboard 与
    # tailnet-proxy 分别绑 127.0.0.1 与 tailnet IP），因此假实现同样返回全部 pid。
    port_to_labels = {}
    for entry in manifest["daemons"]:
        if entry.get("port") is not None:
            port_to_labels.setdefault(entry["port"], []).append(entry["label"])

    def handler(cmd):
        if cmd[0].endswith("launchctl"):
            if len(cmd) >= 3 and cmd[1] == "print":
                target = cmd[2]
                if target.startswith("system/"):
                    label = target.split("/", 1)[1]
                    entry = entries.get(label)
                    if label in system_leave:
                        return subprocess.CompletedProcess(
                            cmd, 0,
                            _print_out(label, state="running", pid=7007,
                                       path=str(daemons_dir / f"{label}.plist"),
                                       last_exit="1", runs="7"), "")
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
                return subprocess.CompletedProcess(cmd, 113, "", "Could not find service in domain")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "lsof" in pathlib.Path(cmd[0]).name:
            port = int(cmd[2].split(":")[1])
            labels = port_to_labels.get(port)
            if not labels:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            port_pids = []
            for label in labels:
                port_pids.append(999999 if wrong_port_label == label else pids[label])
            return subprocess.CompletedProcess(cmd, 0, "\n".join(str(p) for p in port_pids) + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return handler


class ManifestAndTemplateContractTest(unittest.TestCase):
    def test_manifest_covers_all_36_user_agents(self):
        manifest = installer.load_manifest(MANIFEST)
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["host"], "mini-home-01")
        self.assertEqual(manifest["user"], "xiamingxing")
        self.assertEqual(manifest["home"], "/Users/xiamingxing")
        self.assertEqual(manifest["template_dir"], "hosts/control-01/launchd-daemon")
        labels = [entry["label"] for entry in manifest["daemons"]]
        self.assertEqual(len(labels), 24)
        self.assertEqual(set(labels), EXPECTED_DAEMONS)
        keepalive = {entry["label"] for entry in manifest["daemons"]
                     if entry["lifecycle"] == "keepalive"}
        scheduled = {entry["label"] for entry in manifest["daemons"]
                     if entry["lifecycle"] == "scheduled"}
        self.assertEqual(keepalive, EXPECTED_KEEPALIVE)
        self.assertEqual(scheduled, EXPECTED_SCHEDULED)
        self.assertEqual(manifest.get("retire_duplicates"), [])
        self.assertEqual({entry["label"] for entry in manifest["retire_obsolete"]}, EXPECTED_OBSOLETE)
        self.assertEqual(manifest.get("skip_disabled"), [])
        self.assertEqual({entry["label"] for entry in manifest["leave_user_domain"]}, EXPECTED_LEAVE)
        clean_exit = {entry["label"] for entry in manifest["daemons"] if entry.get("clean_exit_ok")}
        self.assertEqual(clean_exit, {"com.l4.governance.watch"})
        covered = (set(labels)
                   | {entry["label"] for entry in manifest["retire_obsolete"]}
                   | {entry["label"] for entry in manifest["leave_user_domain"]})
        self.assertEqual(covered, EXPECTED_ALL)
        self.assertEqual(len(covered), 36)
        for section in ("retire_obsolete", "leave_user_domain"):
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
                http_entries[label] = (entry["http"]["url"].split(":")[2].split("/")[0],
                                       entry["http"]["url"])
        self.assertEqual(ports, EXPECTED_PORTS)
        self.assertEqual(http_entries, EXPECTED_HTTP)

    def test_templates_complete_and_isolated(self):
        manifest = installer.load_manifest(MANIFEST)
        expected = {entry["template"] for entry in manifest["daemons"]}
        expected.update(entry["template"] for entry in manifest["leave_user_domain"]
                        if entry.get("template"))
        actual = {p.name for p in TMPL_DIR.glob("*.plist.tmpl")}
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 26)
        self.assertTrue((TMPL_DIR / "README.md").is_file())
        templated_leave = {entry["label"] for entry in manifest["leave_user_domain"]
                           if entry.get("template")}
        self.assertEqual(templated_leave, {"com.aetherforge.gateway", "com.omlxc.daemon"})
        for label in (EXPECTED_OBSOLETE | EXPECTED_LEAVE) - templated_leave:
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
        for label in EXPECTED_ALL:
            (self.paths.agents_dir / f"{label}.plist").write_bytes(b"old-agent")

    def tearDown(self):
        self._tmp.cleanup()

    def _runner(self):
        def handler(cmd):
            return subprocess.CompletedProcess(cmd, 113, "", "Could not find service")
        return FakeRunner(handler)

    def test_preflight_clean_without_fs_checks(self):
        pf = installer.preflight(self.manifest, REPO, self.paths, self._runner(),
                                 hostname="mini-home-01", check_fs=False)
        self.assertEqual(pf.errors, [])
        self.assertEqual(pf.warnings, [])
        self.assertEqual(len(pf.rendered), 24)
        joined = "\n".join(pf.actions)
        self.assertEqual(joined.count("retire-user-agent:"), 24)
        self.assertEqual(joined.count("retire-obsolete-agent:"), 1)
        self.assertIn("leave-user-domain: com.local.magpie-webdav", joined)
        self.assertIn("leave-user-domain: com.yetone.magpie", joined)

    def test_preflight_hostname_mismatch(self):
        pf = installer.preflight(self.manifest, REPO, self.paths, self._runner(),
                                 hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("主机名不匹配" in line and "mini-home-01" in line
                            for line in pf.errors), pf.errors)

    def test_preflight_obsolete_conflict_with_system_plist_is_error(self):
        (self.paths.daemons_dir / "com.learningevolution.concept-weave.monthly.plist").write_bytes(b"x")
        pf = installer.preflight(self.manifest, REPO, self.paths, self._runner(),
                                 hostname="mini-home-01", check_fs=False)
        self.assertTrue(any("retire_obsolete" in line
                            and "com.learningevolution.concept-weave.monthly" in line
                            for line in pf.errors), pf.errors)


class MonitorContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        self.entries = self.manifest["daemons"]
        self.pids = {entry["label"]: 6000 + idx for idx, entry in enumerate(self.entries)}
        self.http_get = lambda url, accept=(200,): (200, "")
        # require_user_agent 的留用户域项：回滚后它们回到用户域，用户域 plist 必须在
        for entry in self.manifest["leave_user_domain"]:
            if entry.get("require_user_agent"):
                (self.paths.agents_dir / (entry["label"] + ".plist")).write_bytes(b"user-agent")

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
        self.assertEqual(report["summary"]["total"], 24)
        self.assertEqual(report["summary"]["healthy"], 24)
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["retired_total"], 1)
        self.assertEqual(report["summary"]["retired_failed"], 0)
        self.assertEqual(report["summary"]["leftover_agents"], 0)
        for item in report["retired"]:
            self.assertEqual(item["kind"], "obsolete")
            self.assertTrue(item["ok"], item)
        gov = next(d for d in report["daemons"] if d["label"] == "com.l4.governance.watch")
        self.assertEqual(gov["state"], "not running")
        self.assertTrue(gov["ok"])
        text = monitor.render_text(report)
        self.assertIn("24/24 healthy", text)
        self.assertIn("retired 1/1", text)
        self.assertIn("RESULT: OK", text)

    def test_leave_user_domain_flags_system_service_still_installed(self):
        # 迁移后未回滚干净的样子：留用户域的项却还装着系统域 daemon
        runner = FakeRunner(_monitor_handler(
            self.manifest, self.paths.daemons_dir, self.pids,
            system_leave=("com.aetherforge.gateway",)))
        report = self._collect(runner)
        self.assertFalse(report["ok"])
        item = next(x for x in report["leave_user_domain"]
                    if x["label"] == "com.aetherforge.gateway")
        self.assertIn("unexpected-system-service", {f["code"] for f in item["findings"]})
        self.assertEqual(report["summary"]["leave_total"], 11)
        self.assertEqual(report["summary"]["leave_failed"], 1)
        text = monitor.render_text(report)
        self.assertIn("leave com.aetherforge.gateway", text)

    def test_leave_user_domain_requires_user_agent_when_declared(self):
        for entry in self.manifest["leave_user_domain"]:
            if entry.get("require_user_agent"):
                (self.paths.agents_dir / (entry["label"] + ".plist")).unlink()
        report = self._collect()
        self.assertFalse(report["ok"])
        item = next(x for x in report["leave_user_domain"]
                    if x["label"] == "com.omlxc.daemon")
        self.assertIn("missing-user-agent", {f["code"] for f in item["findings"]})

    def test_failures_detected(self):
        def http_get(url, accept=(200,)):
            if ":8090/" in url:
                return 503, ""
            return 200, ""

        runner = FakeRunner(_monitor_handler(
            self.manifest, self.paths.daemons_dir, self.pids,
            not_running=("com.omostation.embed-node",),
            bad_exit="com.l4.mail.daemon",
            wrong_port_label="com.lifeos.pulse",
            missing=("com.kems.cockpit-mcp",),
        ))
        leftover = self.paths.agents_dir / "com.learningevolution.concept-weave.monthly.plist"
        leftover.write_bytes(b"leftover")
        report = self._collect(runner, http_get=http_get)
        self.assertFalse(report["ok"])
        by_label = {d["label"]: {f["code"] for f in d["findings"]} for d in report["daemons"]}
        self.assertIn("not-running", by_label["com.omostation.embed-node"])
        self.assertIn("not-registered", by_label["com.kems.cockpit-mcp"])
        self.assertIn("scheduled-failed", by_label["com.l4.mail.daemon"])
        self.assertIn("port-pid-mismatch", by_label["com.lifeos.pulse"])
        self.assertIn("http-status", by_label["com.cockpit.dashboard"])
        obs = next(r for r in report["retired"]
                   if r["label"] == "com.learningevolution.concept-weave.monthly")
        self.assertIn("leftover-agent", {f["code"] for f in obs["findings"]})
        self.assertIn(str(leftover), report["leftover_agents"])


class RollbackPreviewContractTest(unittest.TestCase):
    """回滚预演契约：**只读**、零写入、算清将要发生的每一件事。

    背景：回滚是**不可逆动作**（删系统域 plist、还原用户域 plist、bootout 系统域服务），
    而回滚路径在本仓**零测试覆盖**、**至今没在任何真机上真实跑过**
    ⇒ 必须能「先看到将要发生什么」再动手。
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.paths = _paths(self.root)
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def _make_backup(self, *, daemons=(), agents=(), retired=(), obsolete=()):
        """造一份备份目录（模拟一次已完成的 apply 留下的东西）。"""
        stamp = "20260101T000000Z"
        backup = self.paths.state_dir / stamp
        backup.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": 1,
            "user": self.manifest["user"],
            "daemons": list(daemons),
            "retired_duplicates": list(retired),
            "retired_obsolete": list(obsolete),
        }
        (backup / "backup.json").write_text(json.dumps(record), encoding="utf-8")
        for label in agents:
            (backup / f"{label}.agent.plist").write_text(
                f"<plist>{label}</plist>", encoding="utf-8")
        (self.paths.state_dir / "LATEST").write_text(stamp + "\n", encoding="utf-8")
        return backup

    def _snapshot(self):
        out = {}
        for base in (self.paths.agents_dir, self.paths.daemons_dir, self.paths.state_dir):
            for p in sorted(base.rglob("*")):
                out[str(p)] = p.stat().st_mtime_ns if p.is_file() else None
        return out

    def test_preview_is_read_only(self):
        """预演必须零写入：跑完之后文件系统一模一样。"""
        self._make_backup(daemons=["a.one", "b.two"], agents=["a.one"])
        before = self._snapshot()
        plan = installer.preview_rollback(self.manifest, self.paths)
        after = self._snapshot()
        self.assertEqual(before, after, "回滚预演不得改动任何文件")
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["mode"], "rollback-dry-run")

    def test_preview_reports_removed_daemons_and_restored_agents(self):
        self._make_backup(daemons=["a.one", "b.two"], agents=["a.one"])
        plan = installer.preview_rollback(self.manifest, self.paths)
        self.assertEqual(plan["daemons_removed"], ["a.one", "b.two"])
        self.assertEqual(plan["agents_restored"], ["a.one"])
        self.assertEqual(plan["gui_bootstrap_targets"], ["a.one"])
        self.assertEqual(plan["gui_domain"], f"gui/{self.paths.uid}")

    def test_preview_keeps_restored_daemon_when_backup_has_one(self):
        """备份里有同名 .daemon.plist ⇒ 系统域 plist 会被恢复而不是删除。"""
        backup = self._make_backup(daemons=["c.three"], agents=[])
        (backup / "c.three.daemon.plist").write_text("<plist/>", encoding="utf-8")
        plan = installer.preview_rollback(self.manifest, self.paths)
        self.assertEqual(plan["daemons_restored"], ["c.three"])
        self.assertEqual(plan["daemons_removed"], [])

    def test_preview_skips_expect_absent_labels(self):
        """expect_absent 项别的轨已退役 ⇒ 回滚不得复活（预演要单独列出）。"""
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        manifest["expect_absent"] = [{"label": "gone.one", "reason": "别的轨已退役"}]
        self._make_backup(daemons=["gone.one", "keep.two"], agents=["gone.one", "keep.two"])
        plan = installer.preview_rollback(manifest, self.paths)
        self.assertEqual(plan["skipped_decommissioned"], ["gone.one"])
        self.assertNotIn("gone.one", plan["daemons_removed"])
        self.assertNotIn("gone.one", plan["agents_restored"])
        self.assertIn("keep.two", plan["agents_restored"])

    def test_preview_reports_current_filesystem_state(self):
        """预演要报当前真实文件（系统域 plist 在、用户域已被退役改名）。"""
        self._make_backup(daemons=["x.one"], agents=["x.one"])
        (self.paths.daemons_dir / "x.one.plist").write_text("<plist/>", encoding="utf-8")
        (self.paths.agents_dir / "x.one.plist.retired-launchd-daemon-20260101T000000Z").write_text(
            "<plist/>", encoding="utf-8")
        plan = installer.preview_rollback(self.manifest, self.paths)
        self.assertEqual(plan["system_plists_present"], ["x.one.plist"])
        self.assertEqual(
            plan["retired_agents_present"],
            ["x.one.plist.retired-launchd-daemon-20260101T000000Z"],
        )

    def test_preview_reports_reinstall_and_fresh_sets(self):
        """reinstall = 回滚拆掉、随后的 --apply 会重装；fresh = 清单新增。"""
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        manifest["daemons"] = [{"label": "old.one"}, {"label": "new.one"}]
        self._make_backup(daemons=["old.one"], agents=["old.one"])
        plan = installer.preview_rollback(manifest, self.paths)
        self.assertEqual(plan["reinstall_on_next_apply"], ["old.one"])
        self.assertEqual(plan["fresh_on_next_apply"], ["new.one"])

    def test_cli_rollback_dry_run_prints_plan_and_writes_nothing(self):
        """CLI：--rollback --dry-run 打印计划、退出码 0、零写入。"""
        self._make_backup(daemons=["z.one"], agents=["z.one"])
        before = self._snapshot()
        original = installer.default_paths
        installer.default_paths = lambda manifest: self.paths
        try:
            rc = installer.main([
                "--manifest", str(MANIFEST),
                "--repo", str(REPO),
                "--rollback", "--dry-run",
            ])
        finally:
            installer.default_paths = original
        self.assertEqual(rc, 0)
        self.assertEqual(before, self._snapshot(), "CLI 回滚预演也不得写盘")

    def test_cli_rejects_dry_run_with_apply(self):
        """--dry-run 与 --apply 同用必须报错（apply 本身就是写操作）。"""
        rc = installer.main([
            "--manifest", str(MANIFEST),
            "--repo", str(REPO),
            "--apply", "--dry-run",
        ])
        self.assertEqual(rc, 2)


class RollbackGuiDomainGateTest(unittest.TestCase):
    """回滚的 **GUI 会话域硬闸**：没有登录会话就不许回滚。

    背景：回滚会先卸掉系统域服务、把用户域副本还原回 ~/Library/LaunchAgents，
    再逐项 `launchctl bootstrap gui/<uid>`。没有 Aqua 登录会话时这一句直接报
    125（Domain does not support specified action）⇒ 系统域服务已卸、用户域拉不起来
    ⇒ 中枢服务集体下线。
    control-01 实测（非理论风险）：睡醒后 gui/502 不可达（who 空、console owner=root），
    而前一天有人登录时可达 ⇒ 本批次即将执行的真实回滚就卡在这个前置上。
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.paths = _paths(self.root)
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def _make_backup(self, *, daemons=(), agents=()):
        stamp = "20260101T000000Z"
        backup = self.paths.state_dir / stamp
        backup.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": 1,
            "user": self.manifest["user"],
            "daemons": list(daemons),
            "retired_duplicates": [],
            "retired_obsolete": [],
        }
        (backup / "backup.json").write_text(json.dumps(record), encoding="utf-8")
        for label in agents:
            (backup / f"{label}.agent.plist").write_text(
                f"<plist>{label}</plist>", encoding="utf-8")
        (self.paths.state_dir / "LATEST").write_text(stamp + "\n", encoding="utf-8")
        return backup

    def _snapshot(self):
        out = {}
        for base in (self.paths.agents_dir, self.paths.daemons_dir, self.paths.state_dir):
            for p in sorted(base.rglob("*")):
                out[str(p)] = p.stat().st_mtime_ns if p.is_file() else None
        return out

    def _runner(self, *, gui_ok, bootstrap_ok=True):
        def handler(cmd):
            if cmd[0].endswith("launchctl"):
                if len(cmd) >= 3 and cmd[1] == "print" and cmd[2].startswith("gui/"):
                    if gui_ok:
                        return subprocess.CompletedProcess(cmd, 0, "gui domain = {}\n", "")
                    return subprocess.CompletedProcess(
                        cmd, 125, "",
                        "Could not print domain: 125: Domain does not support specified action")
                if len(cmd) >= 3 and cmd[1] == "bootstrap":
                    if bootstrap_ok:
                        return subprocess.CompletedProcess(cmd, 0, "", "")
                    return subprocess.CompletedProcess(
                        cmd, 125, "", "125: Domain does not support specified action")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return FakeRunner(handler)

    def _root_ctx(self):
        """回滚要求 root；测试里把 geteuid 伪装成 0，并让 chown 变成空操作。"""
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(installer.os, "geteuid", return_value=0))
        stack.enter_context(mock.patch.object(installer.os, "chown", lambda *a, **k: None))
        return stack

    def test_rollback_refuses_when_gui_domain_unavailable(self):
        """gui 域不可达 ⇒ 拒绝回滚，且**一个字节都不许写**。"""
        self._make_backup(daemons=["a.one"], agents=["a.one"])
        runner = self._runner(gui_ok=False)
        before = self._snapshot()
        with self._root_ctx(), self.assertRaises(ValueError) as ctx:
            installer.rollback(self.manifest, REPO, self.paths, runner)
        self.assertIn("gui/", str(ctx.exception))
        self.assertEqual(before, self._snapshot(), "被闸门拦下的回滚不得写任何文件")

    def test_rollback_override_reports_partial_not_complete(self):
        """强制执行（--allow-missing-gui-domain）时：文件还原了但作业没起来 ⇒ 不许说完成。"""
        self._make_backup(daemons=["a.one"], agents=["a.one"])
        runner = self._runner(gui_ok=False, bootstrap_ok=False)
        with self._root_ctx():
            result = installer.rollback(self.manifest, REPO, self.paths, runner,
                                        allow_missing_gui_domain=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["complete"], "用户域作业没拉起来就不许说完成")
        self.assertFalse(result["gui_domain_available"])
        self.assertEqual(result["gui_pending"], ["a.one"])
        self.assertEqual(result["restored_agents"], ["a.one"])

    def test_rollback_complete_when_gui_domain_available(self):
        """gui 域可达 ⇒ 回滚完整完成，gui_pending 为空。"""
        self._make_backup(daemons=["a.one"], agents=["a.one"])
        runner = self._runner(gui_ok=True)
        with self._root_ctx():
            result = installer.rollback(self.manifest, REPO, self.paths, runner)
        self.assertTrue(result["complete"])
        self.assertEqual(result["gui_pending"], [])
        self.assertTrue(result["gui_domain_available"])

    def test_preview_reports_gui_domain_state_and_stays_read_only(self):
        """预演要读出 gui 域可达性（只读探测），且仍然零写入。"""
        self._make_backup(daemons=["a.one"], agents=["a.one"])
        before = self._snapshot()
        plan = installer.preview_rollback(self.manifest, self.paths,
                                          runner=self._runner(gui_ok=False))
        self.assertFalse(plan["gui_domain_available"])
        self.assertEqual(before, self._snapshot(), "预演不得写盘")
        plan_ok = installer.preview_rollback(self.manifest, self.paths,
                                             runner=self._runner(gui_ok=True))
        self.assertTrue(plan_ok["gui_domain_available"])
        self.assertIsNone(installer.preview_rollback(self.manifest, self.paths)[
            "gui_domain_available"], "不传 runner 时不得臆断 gui 域状态")

    def test_cli_dry_run_warns_when_gui_domain_unavailable(self):
        """CLI 预演在 gui 域不可达时必须**大声提示**，而不是默默给出一份计划。"""
        self._make_backup(daemons=["a.one"], agents=["a.one"])
        original_paths = installer.default_paths
        original_runner = installer.Runner
        installer.default_paths = lambda manifest: self.paths
        installer.Runner = lambda: self._runner(gui_ok=False)
        err = io.StringIO()
        out = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                rc = installer.main(["--manifest", str(MANIFEST), "--repo", str(REPO),
                                     "--rollback", "--dry-run"])
        finally:
            installer.default_paths = original_paths
            installer.Runner = original_runner
        self.assertEqual(rc, 0)
        self.assertIn("WARN", err.getvalue())
        self.assertIn("gui_domain_available", out.getvalue())

    def test_cli_rollback_refuses_when_gui_domain_unavailable(self):
        """CLI 真实回滚在 gui 域不可达时退出码 2（拒绝执行，不写盘）。"""
        self._make_backup(daemons=["a.one"], agents=["a.one"])
        original_paths = installer.default_paths
        original_runner = installer.Runner
        installer.default_paths = lambda manifest: self.paths
        installer.Runner = lambda: self._runner(gui_ok=False)
        err = io.StringIO()
        before = self._snapshot()
        try:
            with self._root_ctx(), contextlib.redirect_stderr(err):
                rc = installer.main([
                    "--manifest", str(MANIFEST), "--repo", str(REPO), "--rollback"])
        finally:
            installer.default_paths = original_paths
            installer.Runner = original_runner
        self.assertEqual(rc, 2)
        self.assertIn("GUI", err.getvalue())
        self.assertEqual(before, self._snapshot(), "被拒绝的回滚不得写盘")


class BootstrapEioRetryTest(unittest.TestCase):
    """launchd EIO(5) 重试：control-01 2026-12-19 实测的 **BTM 登记未收敛**瞬态。

    背景：回滚刚把用户域 agent 装回 gui/502、紧接着又要装回系统域时，
    backgroundtaskmanagementd 里同 label 有两条登记（`16.*` legacy daemon 与
    `8.*` legacy agent）⇒ launchctl bootstrap 报
    `Bootstrap failed: 5: Input/output error`。登记随后自己收敛
    （实测 `sfltool dumpbtm`：`8.*` 记录消失）⇒ 等一下重试同一路径即成功。
    ⇒ installer 必须自己扛住这个瞬态，而不是让整批 apply 因一条冲突判失败。
    """

    def _runner(self, codes):
        """codes = 按调用次序返回的 rc 列表（用尽后取最后一个）。"""
        state = {"n": 0}

        def handler(cmd):
            rc = codes[min(state["n"], len(codes) - 1)]
            state["n"] += 1
            return subprocess.CompletedProcess(
                cmd, rc, "", "Input/output error" if rc == 5 else "")

        return FakeRunner(handler), state

    def test_retries_on_eio5_then_succeeds(self):
        runner, state = self._runner([5, 0])
        slept = []
        res, attempts = installer.bootstrap_with_retry(
            runner, "system", "/Library/LaunchDaemons/x.plist", sleep=slept.append)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(attempts, [5, 0])
        self.assertEqual(len(slept), 1, "重试前必须等待，让 BTM 登记收敛")
        self.assertEqual(state["n"], 2)

    def test_does_not_retry_on_other_rc(self):
        runner, state = self._runner([125])
        res, attempts = installer.bootstrap_with_retry(
            runner, "gui/502", "/x.plist", sleep=lambda _s: None)
        self.assertEqual(res.returncode, 125)
        self.assertEqual(attempts, [125], "gui 域不可达(125) 是真前置缺失，不得重试")
        self.assertEqual(state["n"], 1)

    def test_gives_up_after_max_retries(self):
        runner, state = self._runner([5])
        res, attempts = installer.bootstrap_with_retry(
            runner, "system", "/x.plist", sleep=lambda _s: None)
        self.assertEqual(res.returncode, 5)
        self.assertEqual(attempts, [5, 5, 5, 5], "初次 + 3 次重试")
        self.assertEqual(state["n"], 4)

    def test_default_retry_window_covers_thirty_second_throttle(self):
        """默认重试必须跨过 launchd 的 30 秒 throttle 窗口（06:21 实测机制）。"""
        kw = installer.bootstrap_with_retry.__kwdefaults__
        self.assertEqual(kw["retries"], 3)
        self.assertEqual(kw["delay"], 10.0)
        runner, _state = self._runner([5, 5, 5, 0])
        slept = []
        res, attempts = installer.bootstrap_with_retry(
            runner, "system", "/x.plist", sleep=slept.append)
        self.assertEqual(attempts, [5, 5, 5, 0])
        self.assertEqual(res.returncode, 0)
        self.assertEqual(slept, [10.0, 10.0, 10.0], "三次等待合计 30s")


@unittest.skipUnless(LIVE, LIVE_REASON)
class Control01DaemonsLiveTest(unittest.TestCase):
    def test_monitor_over_ssh_reports_ok(self):
        command = ("cd ~/Project/fleet-ops && /usr/bin/python3 "
                   "tools/launchd_daemon_monitor.py --manifest "
                   "config/control01-launchd-migration.json --json")
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "control-01", command],
            check=False, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(proc.returncode, 0,
                         proc.stdout[-2000:] + "\n" + proc.stderr[-500:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 26)


if __name__ == "__main__":
    unittest.main()
