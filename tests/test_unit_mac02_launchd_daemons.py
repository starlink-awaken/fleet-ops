"""unit-mac-02 用户域 LaunchAgent -> 系统域 LaunchDaemon 迁移的契约测试。

覆盖：
  1. 清单 4 迁移 + 3 留用户域，模板齐全且无越界文件；
  2. 4 个模板可渲染为合法系统域 plist（UserName/HOME/无 LimitLoadToSessionType/KeepAlive）；
  3. kill_port_holders：预检告警占端口的孤儿进程，apply 先清理再拉起 daemon；
  4. 监控器 collect/render 与端口归属、HTTP 失败分支；
  5. opt-in live 测试（默认 skip，只读探测 unit-mac-02）。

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
MANIFEST = REPO / "config" / "unit-mac02-launchd-migration.json"
TMPL_DIR = REPO / "hosts" / "unit-mac-02" / "launchd-daemon"

EXPECTED_DAEMONS = {
    "ai.modelfleet.d",
    "com.worldgenesis.memory-hub",
    "com.worldgenesis.memory-hub-public",
    "com.worldgenesis.node-exporter",
}
EXPECTED_LEAVE = {
    "ai.multica.daemon",
    "com.t3tools.t3code.service",
    "com.user.mihomo",
}
EXPECTED_PORTS = {
    "ai.modelfleet.d": 18690,
    "com.worldgenesis.memory-hub": 8090,
    "com.worldgenesis.memory-hub-public": 8091,
    "com.worldgenesis.node-exporter": 9100,
}
EXPECTED_HTTP = {
    "ai.modelfleet.d": "http://127.0.0.1:18690/health",
    "com.worldgenesis.memory-hub": "http://127.0.0.1:8090/api/types",
    "com.worldgenesis.memory-hub-public": "http://127.0.0.1:8091/api/types",
    "com.worldgenesis.node-exporter": "http://127.0.0.1:9100/metrics",
}
# 2026-12-18 实测：退出登录后遗留的孤儿进程（ppid=1）占着端口，
# 用户域作业 runs 约 1.7 万 / exit 1 的崩溃循环由此而来。
ORPHAN_HOLDERS = {
    18690: 16252,
    8090: 84606,
    8091: 84610,
    9100: 86453,
}
ORPHAN_PID_BY_LABEL = {
    "ai.modelfleet.d": 16252,
    "com.worldgenesis.memory-hub": 84606,
    "com.worldgenesis.memory-hub-public": 84610,
    "com.worldgenesis.node-exporter": 86453,
}
DAEMON_PID = 4242
LIVE = os.environ.get("FLEETOPS_LIVE_UNIT_MAC02_DAEMONS") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_UNIT_MAC02_DAEMONS=1（只读 SSH 探测 unit-mac-02，默认跳过）"


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


installer = _load_module("install_launchd_daemons_under_test_mac02", INSTALLER)
monitor = _load_module("launchd_daemon_monitor_under_test_mac02", MONITOR)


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


def _print_out(label, *, state="running", pid=DAEMON_PID, path=None, last_exit="0"):
    lines = ["system/" + label + " = {"]
    lines.append("\tstate = " + state)
    if pid is not None:
        lines.append("\tpid = " + str(pid))
    if path is not None:
        lines.append("\tpath = " + path)
    lines.append("\tlast exit code = " + last_exit)
    lines.append("}")
    return "\n".join(lines) + "\n"


class PortState:
    """端口占用状态：孤儿进程占位 -> 被杀 -> 系统域 daemon 占位。"""

    def __init__(self, manifest, *, holders=None, bootstrapped=()):
        self.ports = {entry["label"]: entry.get("port") for entry in manifest["daemons"]}
        self.holders = dict(holders or {})
        self.bootstrapped = set(bootstrapped)
        self.killed = []

    def kill(self, pid, sig):
        self.killed.append((pid, sig))
        for port, holder in list(self.holders.items()):
            if holder == pid:
                del self.holders[port]
        return True


def _handler(state, manifest, daemons_dir):
    def handler(cmd):
        if cmd[0].endswith("launchctl"):
            if len(cmd) >= 3 and cmd[1] == "print":
                domain, _, label = cmd[2].partition("/")
                if domain != "system" or label not in state.ports:
                    return subprocess.CompletedProcess(
                        cmd, 113, "",
                        "Could not find service " + label + " in domain for " + domain)
                return subprocess.CompletedProcess(
                    cmd, 0,
                    _print_out(label, pid=DAEMON_PID,
                               path=str(daemons_dir / (label + ".plist"))), "")
            if len(cmd) >= 4 and cmd[1] == "bootstrap" and cmd[2] == "system":
                state.bootstrapped.add(pathlib.Path(cmd[3]).stem)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "lsof" in pathlib.Path(cmd[0]).name:
            port = int(cmd[2].split(":")[1])
            for label, declared in state.ports.items():
                if declared != port:
                    continue
                holder = state.holders.get(port)
                if holder is not None:
                    return subprocess.CompletedProcess(cmd, 0, str(holder) + "\n", "")
                if label in state.bootstrapped:
                    return subprocess.CompletedProcess(cmd, 0, str(DAEMON_PID) + "\n", "")
                return subprocess.CompletedProcess(cmd, 1, "", "")
            return subprocess.CompletedProcess(cmd, 1, "", "")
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
    def setUp(self):
        self.manifest = installer.load_manifest(MANIFEST)

    def test_manifest_lists_4_migrate_3_leave(self):
        self.assertEqual(self.manifest["schema"], 1)
        self.assertEqual(self.manifest["host"], "unit-mac-02")
        self.assertEqual(self.manifest["user"], "xiamingxing")
        self.assertEqual(self.manifest["home"], "/Users/xiamingxing")
        self.assertEqual(self.manifest["template_dir"], "hosts/unit-mac-02/launchd-daemon")
        labels = [entry["label"] for entry in self.manifest["daemons"]]
        self.assertEqual(len(labels), 4)
        self.assertEqual(set(labels), EXPECTED_DAEMONS)
        self.assertEqual({entry["label"] for entry in self.manifest["leave_user_domain"]},
                         EXPECTED_LEAVE)
        self.assertEqual(self.manifest["retire_duplicates"], [])
        self.assertEqual(self.manifest["retire_obsolete"], [])
        self.assertEqual(self.manifest["skip_disabled"], [])
        for entry in self.manifest["leave_user_domain"]:
            self.assertTrue(entry.get("reason"), entry["label"])

    def test_ports_http_and_kill_port_holders(self):
        ports = {}
        for entry in self.manifest["daemons"]:
            label = entry["label"]
            ports[label] = entry.get("port")
            self.assertEqual(entry["http"]["accept"], [200], label)
            self.assertEqual(entry["http"]["url"], EXPECTED_HTTP[label], label)
            self.assertTrue(entry.get("kill_port_holders"), label)
        self.assertEqual(ports, EXPECTED_PORTS)

    def test_manifest_rejects_non_bool_kill_port_holders(self):
        broken = json.loads(MANIFEST.read_text(encoding="utf-8"))
        broken["daemons"][0]["kill_port_holders"] = "yes"
        with tempfile.TemporaryDirectory() as raw:
            path = pathlib.Path(raw) / "broken.json"
            path.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaises(ValueError):
                installer.load_manifest(path)

    def test_templates_complete_and_no_stray_files(self):
        expected = {entry["template"] for entry in self.manifest["daemons"]}
        actual = {p.name for p in TMPL_DIR.glob("*.plist.tmpl")}
        self.assertEqual(actual, expected)
        self.assertTrue((TMPL_DIR / "README.md").is_file())
        for label in EXPECTED_LEAVE:
            self.assertFalse((TMPL_DIR / (label + ".plist.tmpl")).exists(), label)

    def test_each_template_renders_to_valid_system_daemon_plist(self):
        for entry in self.manifest["daemons"]:
            label = entry["label"]
            rendered = installer.render_entry(self.manifest, entry, REPO)
            plist = installer.validate_rendered(self.manifest, entry, rendered)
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

    def test_memory_hub_env_differs_only_by_port_and_public_flag(self):
        envs = {}
        for entry in self.manifest["daemons"]:
            if not entry["label"].startswith("com.worldgenesis.memory-hub"):
                continue
            plist = installer.validate_rendered(
                self.manifest, entry,
                installer.render_entry(self.manifest, entry, REPO))
            envs[entry["label"]] = plist["EnvironmentVariables"]
        self.assertEqual(len(envs), 2)
        private = envs["com.worldgenesis.memory-hub"]
        public = envs["com.worldgenesis.memory-hub-public"]
        self.assertEqual(private["MEMORY_HUB_PORT"], "8090")
        self.assertEqual(private["MEMORY_HUB_PUBLIC"], "0")
        self.assertEqual(public["MEMORY_HUB_PORT"], "8091")
        self.assertEqual(public["MEMORY_HUB_PUBLIC"], "1")
        for key in ("MEMORY_HUB_WORKSPACE", "MOS_STORE_PATH", "PYTHONPATH"):
            self.assertEqual(private[key], public[key], key)

    def test_installer_cli_surface(self):
        text = INSTALLER.read_text(encoding="utf-8")
        for needle in ("--dry-run", "--apply", "--rollback", "--force", "backup.json",
                       "LATEST", "retired-launchd-daemon-", "bootout", "bootstrap",
                       "launchctl", "plistlib", "os.geteuid() != 0", "kill_port_holders"):
            self.assertIn(needle, text, "安装器缺少契约要件: " + needle)
        self.assertNotIn("tomllib", text, "安装器需兼容远端 Python 3.9，不得依赖 tomllib")
        parser = installer.build_parser()
        self.assertFalse(parser.parse_args([]).apply)
        self.assertEqual(parser.parse_args(["--rollback"]).rollback, "LATEST")

    def test_apply_and_rollback_require_root(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = pathlib.Path(raw)
            paths = _paths(tmp)
            manifest = installer.load_manifest(MANIFEST)
            state = PortState(manifest)
            runner = FakeRunner(_handler(state, manifest, paths.daemons_dir))
            with mock.patch.object(installer.os, "geteuid", return_value=501):
                with self.assertRaises(PermissionError):
                    installer.apply(manifest, REPO, paths, runner)
                with self.assertRaises(PermissionError):
                    installer.rollback(manifest, REPO, paths, runner)



class KillPortHoldersContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        for label in EXPECTED_DAEMONS:
            (self.paths.agents_dir / (label + ".plist")).write_bytes(
                ("original-agent-" + label).encode())

    def tearDown(self):
        self._tmp.cleanup()

    def test_preflight_warns_about_orphan_port_holders(self):
        state = PortState(self.manifest, holders=ORPHAN_HOLDERS)
        runner = FakeRunner(_handler(state, self.manifest, self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-02", check_fs=False)
        self.assertEqual(pf.errors, [])
        joined = "\n".join(pf.warnings)
        self.assertIn("孤儿进程遗留", joined)
        self.assertIn("16252", joined)
        self.assertIn("retire-user-agent:", "\n".join(pf.actions))

    def test_apply_kills_orphan_holders_then_bootstraps(self):
        state = PortState(self.manifest, holders=ORPHAN_HOLDERS)
        runner = FakeRunner(_handler(state, self.manifest, self.paths.daemons_dir))
        http_get = lambda url, accept=(200,): (200, "")
        # 隔离真实系统状态: kill_port_holders 用真实 _pid_alive() 判断是否升级 SIGKILL,
        # 而这里的 kill 是假的(不真杀)。若本机恰好有同名 pid 存活(如 pid 16252 =
        # macOS installerauthagent), 就会多记一次 SIGKILL ⇒ "每个孤儿只杀一次"误红。
        # ⇒ 让 _pid_alive 反映假 kill 的世界: 被假 kill 过的 pid 一律视为已死。
        alive = lambda pid: pid not in {p for p, _ in state.killed}
        with mock.patch.object(installer.os, "geteuid", return_value=0), \
                mock.patch.object(installer.os, "chown"), \
                mock.patch.object(installer, "_pid_alive", side_effect=alive):
            result = installer.apply(
                self.manifest, REPO, self.paths, runner, verify_wait=0,
                hostname="unit-mac-02", check_fs=False, http_get=http_get,
                sleep=lambda _s: None, kill=state.kill)
        self.assertTrue(result["ok"], result)
        self.assertEqual(set(result["installed"]), EXPECTED_DAEMONS)
        self.assertEqual(result["killed_port_holders"],
                         {label: [pid] for label, pid in ORPHAN_PID_BY_LABEL.items()})
        self.assertEqual(sorted(pid for pid, _sig in state.killed),
                         sorted(ORPHAN_PID_BY_LABEL.values()))
        for entry in self.manifest["daemons"]:
            label = entry["label"]
            dst = self.paths.daemons_dir / (label + ".plist")
            self.assertTrue(dst.is_file(), label)
            self.assertEqual(dst.read_bytes(),
                             installer.render_entry(self.manifest, entry, REPO))
            self.assertFalse((self.paths.agents_dir / (label + ".plist")).exists(), label)
        record = json.loads((pathlib.Path(result["backup_dir"]) / "backup.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(record["killed_port_holders"], result["killed_port_holders"])

    def test_no_kill_without_manifest_flag(self):
        entry = {"label": "com.demo.d", "template": "com.demo.d.plist.tmpl",
                 "lifecycle": "keepalive", "port": 9999}
        state = PortState(self.manifest, holders={9999: 555})
        runner = FakeRunner(_handler(state, self.manifest, self.paths.daemons_dir))
        killed = installer.kill_port_holders(entry, self.paths, runner,
                                             sleep=lambda _s: None, kill=state.kill)
        self.assertEqual(killed, [])
        self.assertEqual(state.killed, [])



class MonitorContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        self.http_get = lambda url, accept=(200,): (200, "")

    def tearDown(self):
        self._tmp.cleanup()

    def _collect(self, runner=None, *, http_get=None):
        runner = runner or FakeRunner(_handler(
            PortState(self.manifest, bootstrapped=EXPECTED_DAEMONS),
            self.manifest, self.paths.daemons_dir))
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
        self.assertEqual(report["summary"]["total"], 4)
        self.assertEqual(report["summary"]["healthy"], 4)
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["leftover_agents"], 0)
        text = monitor.render_text(report)
        self.assertIn("4/4 healthy", text)
        self.assertIn("RESULT: OK", text)

    def test_port_pid_mismatch_detected(self):
        state = PortState(self.manifest, bootstrapped=EXPECTED_DAEMONS)
        state.holders = {8090: 99999}
        runner = FakeRunner(_handler(state, self.manifest, self.paths.daemons_dir))
        report = self._collect(runner)
        self.assertFalse(report["ok"])
        item = next(d for d in report["daemons"]
                    if d["label"] == "com.worldgenesis.memory-hub")
        self.assertIn("port-pid-mismatch", {f["code"] for f in item["findings"]})

    def test_http_failure_detected(self):
        def http_get(url, accept=(200,)):
            if ":8091/" in url:
                return 503, ""
            return 200, ""

        report = self._collect(http_get=http_get)
        self.assertFalse(report["ok"])
        item = next(d for d in report["daemons"]
                    if d["label"] == "com.worldgenesis.memory-hub-public")
        self.assertIn("http-status", {f["code"] for f in item["findings"]})

    def test_leftover_user_agent_detected(self):
        leftover = self.paths.agents_dir / "ai.modelfleet.d.plist"
        leftover.write_bytes(b"should-not-be-here")
        report = self._collect()
        self.assertFalse(report["ok"])
        self.assertIn(str(leftover), report["leftover_agents"])

    def test_cli_exit_codes(self):
        healthy = self._collect()
        with mock.patch.object(monitor, "collect", return_value=healthy):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = monitor.main(["--manifest", str(MANIFEST), "--json"])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])


@unittest.skipUnless(LIVE, LIVE_REASON)
class UnitMac02DaemonsLiveTest(unittest.TestCase):
    def test_monitor_over_ssh_reports_ok(self):
        command = ("cd ~/Project/fleet-ops && /usr/bin/python3 "
                   "tools/launchd_daemon_monitor.py --manifest "
                   "config/unit-mac02-launchd-migration.json --json")
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "unit-mac-02", command],
            check=False, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(proc.returncode, 0,
                         proc.stdout[-2000:] + "\n" + proc.stderr[-500:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 4)


if __name__ == "__main__":
    unittest.main()

