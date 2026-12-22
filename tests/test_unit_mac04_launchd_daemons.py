"""unit-mac-04 用户域 LaunchAgent -> 系统域 LaunchDaemon 迁移的契约测试。

覆盖：
  1. 清单 14 迁移 + 2 退役去重 + 1 disabled 跳过，模板齐全且无越界文件；
  2. 14 个模板全部可渲染为合法系统域 plist（UserName/HOME/无 LimitLoadToSessionType/健康元数据）；
  3. 安装器 CLI（默认 dry-run、--apply/--rollback root 门禁、--force 冲突门禁、备份/LATEST）；
  4. preflight 主机名/替代服务/端口归属/既有 daemon 冲突检查（假 runner，不碰真机）；
  5. apply/rollback 全流程（临时目录 + 假 runner）：备份、退役改名、bootstrap、验收、回滚恢复；
  6. 监控器 collect/render/notify 与各失败分支；
  7. opt-in live 测试（默认 skip，只读探测 mac-04）。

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
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent
INSTALLER = REPO / "scripts" / "install_launchd_daemons.py"
MONITOR = REPO / "tools" / "launchd_daemon_monitor.py"
INSTALLER_WRAPPER = REPO / "scripts" / "install_unit_mac04_launchd_daemons.py"
MONITOR_WRAPPER = REPO / "tools" / "unit_mac04_daemon_monitor.py"
MANIFEST = REPO / "config" / "unit-mac04-launchd-migration.json"
TMPL_DIR = REPO / "hosts" / "unit-mac-04" / "launchd-daemon"
DOC_BACKUP_TEMPLATE = "com.fleetops.doc-backup-tunnel.plist.tmpl"

EXPECTED_DAEMONS = {
    "ai.modelfleet.d",
    "com.fleetops.logrotate",
    "com.genesis.bark-bridge",
    "com.genesis.restore-drill",
    "com.kos.cycle",
    "com.kos.web",
    "com.local.tailnet-forward",
    "com.local.work-agent.flash-next",
    "com.worldgenesis.t01-watchdog",
}
# 2026-12-18 de-mac 轨已把这些服务迁出 unit-mac-04（plist 改名 .retired-de-mac-20261218），
# 清单必须把它们声明为 expect_absent（确认不在线），而不是再次装回系统域。
EXPECTED_ABSENT = {
    "com.fleetops.fleet-hub",
    "com.fleetops.ops-console",
    "com.fleetops.services-api",
    "com.omostation.agora-sse",
    "com.omostation.cockpit-dashboard",
}
ABSENT_PORTS = (18634, 18636, 18637)
EXPECTED_RETIRED = {
    "sh.brew.tailscale": "com.tailscale.tailscaled",
    "com.omlx.server": "com.local.work-agent.studio-omlx-headless",
}
EXPECTED_SKIPPED = {"com.kos.indexer"}
EXPECTED_SCHEDULED = {"com.fleetops.logrotate", "com.genesis.restore-drill"}
EXPECTED_HTTP = {
    "ai.modelfleet.d": (18690, "http://127.0.0.1:18690/health"),
    "com.genesis.bark-bridge": (9098, "http://127.0.0.1:9098/health"),
    "com.kos.web": (8766, "http://127.0.0.1:8766/api/v1/health"),
}
EXPECTED_PORTS_WITHOUT_HTTP = {
    "com.local.tailnet-forward": 9000,
    "com.local.work-agent.flash-next": 18186,
}
LIVE = os.environ.get("FLEETOPS_LIVE_UNIT_MAC04_DAEMONS") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_UNIT_MAC04_DAEMONS=1（只读 SSH 探测 mac-04，默认跳过）"


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


installer = _load_module("install_unit_mac04_launchd_daemons_under_test", INSTALLER)
monitor = _load_module("unit_mac04_daemon_monitor_under_test", MONITOR)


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


def _print_out(label, *, state="running", pid=4242, path=None, last_exit="0"):
    lines = [f"system/{label} = {{"]
    lines.append(f"\tstate = {state}")
    if pid is not None:
        lines.append(f"\tpid = {pid}")
    if path is not None:
        lines.append(f"\tpath = {path}")
    if last_exit is not None:
        lines.append(f"\tlast exit code = {last_exit}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _healthy_handler(daemons_dir, *, missing=(), absent=(), wrong_path=(),
                     not_running=(), scheduled_failed=(), spawn_crash=(), conflict_pid=319,
                     tailscale_pid=326, conflict_missing=False, lsof_map=None,
                     lsof_empty=()):
    lsof_map = lsof_map or {}

    def handler(cmd):
        if cmd[0].endswith("launchctl"):
            if len(cmd) >= 3 and cmd[1] == "print":
                domain, _, label = cmd[2].partition("/")
                if domain == "gui" and "/" not in label:
                    # GUI 登录会话域可达（回滚的硬前置）：假装机器上有 Aqua 会话。
                    # 只应答裸域探测 gui/<uid>；gui/<uid>/<label> 是作业查询，仍走原逻辑。
                    return subprocess.CompletedProcess(cmd, 0, "gui domain = {}\n", "")
                if domain != "system" or label in missing or label in absent:
                    return subprocess.CompletedProcess(
                        cmd, 113, "",
                        f'Could not find service "{label}" in domain for {domain}')
                if label == "com.tailscale.tailscaled":
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, pid=tailscale_pid,
                                   path=f"/Library/LaunchDaemons/{label}.plist"), "")
                if label == "com.local.work-agent.studio-omlx-headless":
                    if conflict_missing:
                        return subprocess.CompletedProcess(
                            cmd, 113, "",
                            f'Could not find service "{label}" in domain for system')
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, pid=conflict_pid,
                                   path=f"/Library/LaunchDaemons/{label}.plist"), "")
                path = str(daemons_dir / f"{label}.plist")
                if label in wrong_path:
                    path = f"/Library/LaunchAgents/{label}.plist"
                if label in spawn_crash:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, state="spawn scheduled", pid=None, path=path,
                                   last_exit="3"), "")
                if label in scheduled_failed:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, state="not running", pid=None, path=path,
                                   last_exit="78"), "")
                if label in not_running:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, state="exited", pid=None, path=path, last_exit="0"), "")
                if label in EXPECTED_SCHEDULED:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, state="not running", pid=None, path=path,
                                   last_exit="0"), "")
                if label == "com.kos.cycle":
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, state="spawn scheduled", pid=None, path=path,
                                   last_exit="0"), "")
                if label == "com.worldgenesis.t01-watchdog":
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        _print_out(label, state="not running", pid=None, path=path,
                                   last_exit="0"), "")
                return subprocess.CompletedProcess(
                    cmd, 0,
                    _print_out(label, state="running", pid=4242, path=path, last_exit="0"), "")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "lsof" in pathlib.Path(cmd[0]).name:
            port = int(cmd[2].split(":")[1])
            if port in lsof_empty:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            if port == 8000:
                pid_text = lsof_map.get(8000, str(conflict_pid))
            else:
                pid_text = lsof_map.get(port, "4242")
            if pid_text == "":
                return subprocess.CompletedProcess(cmd, 1, "", "")
            return subprocess.CompletedProcess(cmd, 0, pid_text + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return handler


def _paths(tmp, *, home_name="home"):
    home = tmp / home_name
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
    def test_manifest_lists_9_migrate_2_retire_1_skip_5_absent(self):
        manifest = installer.load_manifest(MANIFEST)
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["host"], "unit-mac-04")
        self.assertEqual(manifest["user"], "xiamingxing")
        self.assertEqual(manifest["home"], "/Users/xiamingxing")
        self.assertEqual(manifest["template_dir"], "hosts/unit-mac-04/launchd-daemon")
        labels = [entry["label"] for entry in manifest["daemons"]]
        self.assertEqual(len(labels), 9)
        self.assertEqual(set(labels), EXPECTED_DAEMONS)
        absent = {entry["label"] for entry in manifest["expect_absent"]}
        self.assertEqual(absent, EXPECTED_ABSENT)
        for entry in manifest["expect_absent"]:
            self.assertTrue(entry.get("reason"), entry["label"])
            self.assertEqual(entry["template"], f"{entry['label']}.plist.tmpl")
        self.assertFalse(absent & set(labels),
                         "已退役服务不得同时出现在 daemons 与 expect_absent")
        retired = {entry["label"]: entry["conflicts_with"]
                   for entry in manifest["retire_duplicates"]}
        self.assertEqual(retired, EXPECTED_RETIRED)
        self.assertEqual({entry["label"] for entry in manifest["skip_disabled"]},
                         EXPECTED_SKIPPED)
        omlx_retire = next(entry for entry in manifest["retire_duplicates"]
                           if entry["label"] == "com.omlx.server")
        self.assertEqual(omlx_retire.get("port"), 8000)
        clean_exit = {entry["label"] for entry in manifest["daemons"]
                      if entry.get("clean_exit_ok")}
        self.assertEqual(clean_exit, {"com.worldgenesis.t01-watchdog"})
        all_labels = set(labels) | set(retired) | EXPECTED_SKIPPED | absent
        self.assertNotIn("com.fleetops.doc-backup-tunnel", all_labels,
                         "doc-backup 隧道已单独迁移，不得进入本迁移清单")

    def test_templates_complete_and_no_stray_files(self):
        manifest = installer.load_manifest(MANIFEST)
        expected_templates = {entry["template"] for entry in manifest["daemons"]}
        expected_templates.update(entry["template"] for entry in manifest["expect_absent"])
        expected_templates.add(DOC_BACKUP_TEMPLATE)
        actual = {p.name for p in TMPL_DIR.glob("*.plist.tmpl")}
        self.assertEqual(actual, expected_templates)
        for label in list(EXPECTED_RETIRED) + list(EXPECTED_SKIPPED):
            self.assertFalse((TMPL_DIR / f"{label}.plist.tmpl").exists(),
                             f"{label} 不应有迁移模板")
        self.assertTrue((TMPL_DIR / "README.md").is_file())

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
            self.assertTrue(plist.get("StandardOutPath", "").startswith("/"), label)
            self.assertTrue(plist.get("StandardErrorPath", "").startswith("/"), label)
            if entry["lifecycle"] == "keepalive":
                self.assertIn("KeepAlive", plist, label)
                self.assertIn("ThrottleInterval", plist, label)
            else:
                self.assertIn(label, EXPECTED_SCHEDULED)
                self.assertIn("StartCalendarInterval", plist, label)
                self.assertNotIn("KeepAlive", plist, label)

    def test_templates_use_placeholders_not_hardcoded_home(self):
        for path in sorted(TMPL_DIR.glob("*.plist.tmpl")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/xiamingxing", text,
                             f"{path.name} 应使用 __HOME__ 占位符而非硬编码路径")
            self.assertIn("__USER__", text, path.name)
            self.assertIn("__HOME__", text, path.name)

    def test_health_metadata_matches_expected_services(self):
        manifest = installer.load_manifest(MANIFEST)
        http_entries = {}
        port_only = {}
        for entry in manifest["daemons"]:
            label = entry["label"]
            if entry.get("http"):
                self.assertEqual(entry["http"].get("accept"), [200], label)
                self.assertEqual(entry["http"]["url"].split(":")[2].split("/")[0],
                                 str(entry["port"]), label)
                http_entries[label] = (entry["port"], entry["http"]["url"])
            elif entry.get("port") is not None:
                port_only[label] = entry["port"]
        self.assertEqual(http_entries, EXPECTED_HTTP)
        self.assertEqual(port_only, EXPECTED_PORTS_WITHOUT_HTTP)

    def test_installer_cli_surface(self):
        text = INSTALLER.read_text(encoding="utf-8")
        for needle in ("--dry-run", "--apply", "--rollback", "--force", "backup.json",
                       "LATEST", "retired-launchd-daemon-", "bootout", "bootstrap",
                       "launchctl", "plistlib", "os.geteuid() != 0"):
            self.assertIn(needle, text, f"安装器缺少契约要件: {needle}")
        self.assertNotIn("tomllib", text, "安装器需兼容 mac-04 的 Python 3.9，不得依赖 tomllib")
        parser = installer.build_parser()
        default = parser.parse_args([])
        self.assertFalse(default.apply)
        self.assertIsNone(default.rollback)
        self.assertTrue(parser.parse_args(["--apply"]).apply)
        self.assertEqual(parser.parse_args(["--rollback"]).rollback, "LATEST")
        self.assertEqual(parser.parse_args(["--rollback", "/tmp/b"]).rollback, "/tmp/b")
        with self.assertRaises(SystemExit):
            parser.parse_args(["--apply", "--rollback"])

    def test_generic_entrypoints_require_manifest_and_mac04_wrappers_exist(self):
        self.assertEqual(installer.main([]), 2)
        self.assertEqual(monitor.main([]), 2)
        for wrapper in (INSTALLER_WRAPPER, MONITOR_WRAPPER):
            self.assertTrue(wrapper.is_file(), wrapper)
            self.assertIn("unit-mac04-launchd-migration.json",
                          wrapper.read_text(encoding="utf-8"))

    def test_apply_and_rollback_require_root(self):
        manifest = installer.load_manifest(MANIFEST)
        with tempfile.TemporaryDirectory() as raw:
            tmp = pathlib.Path(raw)
            paths = _paths(tmp)
            runner = FakeRunner(_healthy_handler(paths.daemons_dir))
            with mock.patch.object(installer.os, "geteuid", return_value=501):
                with self.assertRaises(PermissionError):
                    installer.apply(manifest, REPO, paths, runner)
                with self.assertRaises(PermissionError):
                    installer.rollback(manifest, REPO, paths, runner)

    def test_validate_rendered_rejects_bad_daemon_shapes(self):
        manifest = installer.load_manifest(MANIFEST)
        entry = next(item for item in manifest["daemons"]
                     if item["label"] == "ai.modelfleet.d")
        good = plistlib.loads(installer.render_entry(manifest, entry, REPO))

        def mutated(**changes):
            data = dict(good)
            for key, value in changes.items():
                if value is None:
                    data.pop(key, None)
                else:
                    data[key] = value
            return plistlib.dumps(data)

        bad_cases = {
            "missing_user": mutated(UserName=None),
            "wrong_user": mutated(UserName="root"),
            "session_type": mutated(LimitLoadToSessionType=["System"]),
            "disabled": mutated(Disabled=True),
            "missing_home": mutated(EnvironmentVariables={"PATH": "/usr/bin:/bin"}),
            "placeholder": mutated(ProgramArguments=["/usr/bin/true", "__HOME__/x.py"]),
            "no_keepalive": mutated(KeepAlive=None),
        }
        for name, payload in bad_cases.items():
            with self.subTest(case=name), self.assertRaises((TypeError, ValueError)):
                installer.validate_rendered(manifest, entry, payload)


class PreflightContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)

    def tearDown(self):
        self._tmp.cleanup()

    def test_preflight_clean_with_matching_hostname(self):
        (self.paths.agents_dir / "ai.modelfleet.d.plist").write_bytes(b"old-agent")
        (self.paths.agents_dir / "com.omlx.server.plist").write_bytes(b"old-omlx")
        (self.paths.agents_dir / "sh.brew.tailscale.plist").write_bytes(b"old-tailscale")
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-04", check_fs=False)
        self.assertEqual(pf.errors, [])
        self.assertEqual(pf.warnings, [])
        self.assertEqual(len(pf.rendered), 9)
        joined = "\n".join(pf.actions)
        self.assertIn("retire-user-agent:", joined)
        self.assertIn("retire-duplicate-agent:", joined)
        self.assertIn("skip-disabled: com.kos.indexer", joined)

    def test_preflight_expect_absent_blocks_resurrection(self):
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir, absent=EXPECTED_ABSENT))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-04", check_fs=False)
        self.assertEqual(pf.errors, [])
        self.assertTrue(any("expect-absent: com.fleetops.fleet-hub" in line
                            for line in pf.actions), pf.actions)

        # 系统域 plist 复活 -> 报错
        (self.paths.daemons_dir / "com.fleetops.fleet-hub.plist").write_bytes(b"revived")
        pf2 = installer.preflight(self.manifest, REPO, self.paths, runner,
                                  hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("com.fleetops.fleet-hub" in line and "系统域 plist" in line
                            for line in pf2.errors), pf2.errors)
        (self.paths.daemons_dir / "com.fleetops.fleet-hub.plist").unlink()

        # 用户域 plist 复活 -> 报错（登录后会被拉起）
        (self.paths.agents_dir / "com.fleetops.fleet-hub.plist").write_bytes(b"revived")
        pf3 = installer.preflight(self.manifest, REPO, self.paths, runner,
                                  hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("com.fleetops.fleet-hub" in line and "用户域 plist" in line
                            for line in pf3.errors), pf3.errors)

    def test_preflight_hostname_mismatch_is_error(self):
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="macbook-pro", check_fs=False)
        self.assertTrue(any("主机名不匹配" in line for line in pf.errors), pf.errors)

    def test_preflight_requires_conflict_service_running(self):
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir, conflict_missing=True))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("com.omlx.server" in line and "system/com.local.work-agent.studio-omlx-headless" in line
                            for line in pf.errors), pf.errors)

    def test_preflight_requires_port_8000_owned_by_conflict_service(self):
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir, lsof_map={8000: "999"}))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("端口 8000" in line and "不一致" in line for line in pf.errors),
                        pf.errors)

    def test_preflight_existing_daemon_plist_conflict_requires_force(self):
        dst = self.paths.daemons_dir / "ai.modelfleet.d.plist"
        dst.write_bytes(b"different-daemon-plist")
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-04", check_fs=False)
        self.assertTrue(any("--force" in line for line in pf.errors), pf.errors)
        pf_force = installer.preflight(self.manifest, REPO, self.paths, runner,
                                       hostname="unit-mac-04", check_fs=False, force=True)
        self.assertEqual(pf_force.errors, [])
        self.assertTrue(any("--force" in line for line in pf_force.warnings))

    def test_preflight_identical_daemon_plist_is_warning_only(self):
        entry = self.manifest["daemons"][0]
        rendered = installer.render_entry(self.manifest, entry, REPO)
        dst = self.paths.daemons_dir / f"{entry['label']}.plist"
        dst.write_bytes(rendered)
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir))
        pf = installer.preflight(self.manifest, REPO, self.paths, runner,
                                 hostname="unit-mac-04", check_fs=False)
        self.assertEqual(pf.errors, [])
        self.assertTrue(any("内容一致" in line for line in pf.warnings))


class ApplyRollbackContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.paths = _paths(self.tmp)
        self.manifest = installer.load_manifest(MANIFEST)
        self.orig_agent_bytes = {}
        for label in ("ai.modelfleet.d", "com.fleetops.logrotate",
                      "com.omlx.server", "sh.brew.tailscale"):
            payload = f"original-agent-{label}".encode()
            self.orig_agent_bytes[label] = payload
            (self.paths.agents_dir / f"{label}.plist").write_bytes(payload)
        self.runner = FakeRunner(_healthy_handler(self.paths.daemons_dir))
        self.http_get = lambda url, accept=(200,): (200, "")

    def tearDown(self):
        self._tmp.cleanup()

    def _apply(self, manifest=None, *, force=False):
        with mock.patch.object(installer.os, "geteuid", return_value=0), \
                mock.patch.object(installer.os, "chown"):
            return installer.apply(
                manifest or self.manifest, REPO, self.paths, self.runner,
                force=force, verify_wait=0, hostname="unit-mac-04", check_fs=False,
                http_get=self.http_get, sleep=lambda _seconds: None)

    def _rollback(self, backup_dir):
        with mock.patch.object(installer.os, "geteuid", return_value=0), \
                mock.patch.object(installer.os, "chown"):
            return installer.rollback(self.manifest, REPO, self.paths, self.runner,
                                      backup_dir=backup_dir, sleep=lambda _seconds: None)

    def test_apply_retries_transient_eio5_bootstrap(self):
        """BTM 登记未收敛 ⇒ 首个 bootstrap 报 EIO(5)：installer 应重试并成功。

        真实案例：control-01 2026-12-19 06:21 的回滚→重装循环里，
        com.lifeos.pulse 的首次 bootstrap 报 "Bootstrap failed: 5"，
        人工重试即成功 ⇒ 这类瞬态必须由安装器自己扛住。
        """
        base = _healthy_handler(self.paths.daemons_dir)
        label = self.manifest["daemons"][0]["label"]
        state = {"n": 0}

        def handler(cmd):
            if len(cmd) >= 4 and cmd[1] == "bootstrap" and cmd[3].endswith(f"/{label}.plist"):
                state["n"] += 1
                if state["n"] == 1:
                    return subprocess.CompletedProcess(cmd, 5, "", "Input/output error")
            return base(cmd)

        runner = FakeRunner(handler)
        with mock.patch.object(installer.os, "geteuid", return_value=0), \
                mock.patch.object(installer.os, "chown"):
            result = installer.apply(
                self.manifest, REPO, self.paths, runner,
                force=False, verify_wait=0, hostname="unit-mac-04", check_fs=False,
                http_get=self.http_get, sleep=lambda _seconds: None)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["errors"], [])
        self.assertIn(label, result["installed"])
        self.assertEqual(state["n"], 2, "首个 EIO(5) 之后必须重试一次")
        retried = {item["label"] for item in result.get("bootstrap_retried") or []}
        self.assertIn(label, retried, "重试成功必须被记录，不能悄悄吞掉")

    def test_apply_backs_up_retires_user_agents_and_bootstraps_all(self):
        result = self._apply()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["errors"], [])
        self.assertEqual(set(result["installed"]), EXPECTED_DAEMONS)
        self.assertEqual(set(result["retired"]),
                         {"com.omlx.server", "sh.brew.tailscale"})
        backup_dir = pathlib.Path(result["backup_dir"])
        self.assertTrue(backup_dir.is_dir())
        self.assertEqual((self.paths.state_dir / "LATEST").read_text(encoding="utf-8").strip(),
                         backup_dir.name)
        record = json.loads((backup_dir / "backup.json").read_text(encoding="utf-8"))
        self.assertEqual(set(record["daemons"]), EXPECTED_DAEMONS)
        self.assertEqual(set(record["retired_duplicates"]), set(EXPECTED_RETIRED))
        for label in self.orig_agent_bytes:
            self.assertIn(label, record["user_agent_backups"])
            self.assertEqual((backup_dir / f"{label}.agent.plist").read_bytes(),
                             self.orig_agent_bytes[label])
        self.assertEqual(len(record["installed_sha256"]), 9)
        self.assertIn("ai.modelfleet.d", record["retired_renames"])
        self.assertIn("com.omlx.server", record["retired_renames"])
        self.assertIn("sh.brew.tailscale", record["retired_renames"])

        # 用户域 plist 已改名退役，不在 LaunchAgents 原路径
        for label in self.orig_agent_bytes:
            self.assertFalse((self.paths.agents_dir / f"{label}.plist").exists())
            retired_files = list(self.paths.agents_dir.glob(f"{label}.plist.retired-launchd-daemon-*"))
            self.assertEqual(len(retired_files), 1, label)

        # 14 个系统域 plist 内容与渲染一致；退役/跳过项没有 daemon plist
        for entry in self.manifest["daemons"]:
            label = entry["label"]
            dst = self.paths.daemons_dir / f"{label}.plist"
            self.assertTrue(dst.is_file(), label)
            self.assertEqual(dst.read_bytes(),
                             installer.render_entry(self.manifest, entry, REPO))
        for label in list(EXPECTED_RETIRED) + list(EXPECTED_SKIPPED):
            self.assertFalse((self.paths.daemons_dir / f"{label}.plist").exists(), label)

        # 每个迁移项都 bootstrap 到 system，并先 bootout 旧 gui 域
        bootstrapped = [call[3] for call in self.runner.calls
                        if call[:3] == ["/bin/launchctl", "bootstrap", "system"]]
        self.assertEqual(len(bootstrapped), 9)
        booted_out = {call[2] for call in self.runner.calls
                      if call[:2] == ["/bin/launchctl", "bootout"]}
        self.assertIn(f"gui/{self.paths.uid}/ai.modelfleet.d", booted_out)
        self.assertIn("system/ai.modelfleet.d", booted_out)
        self.assertEqual([item["label"] for item in result["verify"]],
                         [entry["label"] for entry in self.manifest["daemons"]])
        self.assertTrue(all(item["ok"] for item in result["verify"]))

    def test_rollback_removes_new_daemons_and_restores_agents(self):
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
            self.assertTrue(agent.is_file(), label)
            self.assertEqual(agent.read_bytes(), payload)
        for entry in self.manifest["daemons"]:
            self.assertFalse((self.paths.daemons_dir / f"{entry['label']}.plist").exists())
        self.assertTrue(list(pathlib.Path(backup_dir).glob("rollback-*.json")))

    def test_rollback_restores_preexisting_daemon_plist(self):
        mini = dict(self.manifest)
        mini["daemons"] = [entry for entry in self.manifest["daemons"]
                           if entry["label"] == "ai.modelfleet.d"]
        mini["retire_duplicates"] = []
        mini["skip_disabled"] = []
        dst = self.paths.daemons_dir / "ai.modelfleet.d.plist"
        old_daemon = b"preexisting-daemon-plist"
        dst.write_bytes(old_daemon)
        result = self._apply(mini, force=True)
        self.assertTrue(result["ok"], result)
        backup_dir = pathlib.Path(result["backup_dir"])
        self.assertTrue((backup_dir / "ai.modelfleet.d.daemon.plist").is_file())
        rolled = self._rollback(str(backup_dir))
        self.assertTrue(rolled["ok"], rolled)
        self.assertIn("ai.modelfleet.d", rolled["restored_daemons"])
        self.assertEqual(dst.read_bytes(), old_daemon)
        bootstrapped = [call for call in self.runner.calls
                        if call[:3] == ["/bin/launchctl", "bootstrap", "system"]
                        and call[3] == str(dst)]
        self.assertGreaterEqual(len(bootstrapped), 2)


    def test_rollback_does_not_revive_expect_absent_labels(self):
        # 造一份"已把 5 个服务装成系统域 daemon"的旧清单，apply 后再用现行清单回滚：
        # 现行清单已把它们声明为 expect_absent，回滚不得把它们复活回用户域。
        mini = dict(self.manifest)
        mini["daemons"] = list(self.manifest["daemons"]) + [
            {"label": entry["label"], "template": entry["template"],
             "lifecycle": "keepalive", "port": entry.get("port")}
            for entry in self.manifest["expect_absent"]
        ]
        mini["expect_absent"] = []
        for entry in self.manifest["expect_absent"]:
            (self.paths.agents_dir / f"{entry['label']}.plist").write_bytes(
                f"original-agent-{entry['label']}".encode())
        result = self._apply(mini)
        self.assertTrue(result["ok"], result)
        backup_dir = pathlib.Path(result["backup_dir"])
        record = json.loads((backup_dir / "backup.json").read_text(encoding="utf-8"))
        self.assertTrue(EXPECTED_ABSENT.issubset(set(record["daemons"])))

        rolled = self._rollback(str(backup_dir))
        self.assertTrue(rolled["ok"], rolled)
        self.assertTrue(EXPECTED_ABSENT.issubset(set(rolled["skipped_decommissioned"])),
                        rolled["skipped_decommissioned"])
        for label in EXPECTED_ABSENT:
            self.assertFalse((self.paths.agents_dir / f"{label}.plist").exists(),
                             f"{label} 已被别的轨退役，回滚不得复活")
            self.assertNotIn(label, rolled["restored_agents"])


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
        runner = runner or FakeRunner(_healthy_handler(
            self.paths.daemons_dir, absent=EXPECTED_ABSENT, lsof_empty=ABSENT_PORTS))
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
        self.assertEqual(report["summary"]["total"], 9)
        self.assertEqual(report["summary"]["healthy"], 9)
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["retired_total"], 2)
        self.assertEqual(report["summary"]["retired_failed"], 0)
        self.assertEqual(report["summary"]["expect_absent_total"], 5)
        self.assertEqual(report["summary"]["expect_absent_failed"], 0)
        self.assertEqual(report["summary"]["leftover_agents"], 0)
        self.assertEqual(report["skip_disabled"], ["com.kos.indexer"])
        cycle = next(d for d in report["daemons"] if d["label"] == "com.kos.cycle")
        self.assertEqual(cycle["state"], "spawn scheduled")
        self.assertTrue(cycle["ok"])
        watchdog = next(d for d in report["daemons"]
                        if d["label"] == "com.worldgenesis.t01-watchdog")
        self.assertEqual(watchdog["state"], "not running")
        self.assertTrue(watchdog["ok"])
        text = monitor.render_text(report)
        self.assertIn("RESULT: OK", text)
        self.assertIn("9/9 healthy", text)
        self.assertIn("absent 5/5", text)

    def test_not_registered_failure(self):
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir, missing=("com.kos.web",)))
        report = self._collect(runner)
        self.assertFalse(report["ok"])
        item = next(d for d in report["daemons"] if d["label"] == "com.kos.web")
        self.assertFalse(item["ok"])
        self.assertIn("not-registered", {f["code"] for f in item["findings"]})

    def test_path_drift_and_not_running(self):
        runner = FakeRunner(_healthy_handler(
            self.paths.daemons_dir, wrong_path=("ai.modelfleet.d",),
            not_running=("com.local.work-agent.flash-next",)))
        report = self._collect(runner)
        drift = next(d for d in report["daemons"] if d["label"] == "ai.modelfleet.d")
        self.assertIn("path-drift", {f["code"] for f in drift["findings"]})
        stopped = next(d for d in report["daemons"]
                       if d["label"] == "com.local.work-agent.flash-next")
        self.assertIn("not-running", {f["code"] for f in stopped["findings"]})

    def test_spawn_scheduled_crash_still_fails(self):
        runner = FakeRunner(_healthy_handler(self.paths.daemons_dir,
                                             spawn_crash=("com.kos.web",)))
        report = self._collect(runner)
        self.assertFalse(report["ok"])
        item = next(d for d in report["daemons"] if d["label"] == "com.kos.web")
        self.assertIn("not-running", {f["code"] for f in item["findings"]})

    def test_port_pid_mismatch_and_not_listening(self):
        runner = FakeRunner(_healthy_handler(
            self.paths.daemons_dir, absent=EXPECTED_ABSENT,
            lsof_map={18690: "999"}, lsof_empty=(9000,) + ABSENT_PORTS))
        report = self._collect(runner)
        mismatch = next(d for d in report["daemons"] if d["label"] == "ai.modelfleet.d")
        self.assertIn("port-pid-mismatch", {f["code"] for f in mismatch["findings"]})
        listening = next(d for d in report["daemons"]
                         if d["label"] == "com.local.tailnet-forward")
        self.assertIn("port-not-listening", {f["code"] for f in listening["findings"]})

    def test_http_failures_and_scheduled_exit_code(self):
        def http_get(url, accept=(200,)):
            if ":9098/" in url:
                return None, "URLError: timed out"
            if ":8766/" in url:
                return 503, ""
            return 200, ""

        runner = FakeRunner(_healthy_handler(
            self.paths.daemons_dir, scheduled_failed=("com.fleetops.logrotate",)))
        report = self._collect(runner, http_get=http_get)
        bark = next(d for d in report["daemons"] if d["label"] == "com.genesis.bark-bridge")
        self.assertIn("http-failed", {f["code"] for f in bark["findings"]})
        kos = next(d for d in report["daemons"] if d["label"] == "com.kos.web")
        self.assertIn("http-status", {f["code"] for f in kos["findings"]})
        sched = next(d for d in report["daemons"]
                     if d["label"] == "com.fleetops.logrotate")
        self.assertIn("scheduled-failed", {f["code"] for f in sched["findings"]})

    def test_leftover_user_agent_detected(self):
        leftover = self.paths.agents_dir / "ai.modelfleet.d.plist"
        leftover.write_bytes(b"should-not-be-here")
        report = self._collect()
        self.assertFalse(report["ok"])
        self.assertIn(str(leftover), report["leftover_agents"])
        item = next(d for d in report["daemons"] if d["label"] == "ai.modelfleet.d")
        self.assertIn("leftover-agent", {f["code"] for f in item["findings"]})

    def test_retired_duplicate_failures(self):
        runner = FakeRunner(_healthy_handler(
            self.paths.daemons_dir, conflict_missing=True, lsof_map={8000: "999"}))
        report = self._collect(runner)
        self.assertFalse(report["ok"])
        omlx = next(r for r in report["retired"] if r["label"] == "com.omlx.server")
        self.assertIn("duplicate-conflict-missing",
                      {f["code"] for f in omlx["findings"]})
        tailscale = next(r for r in report["retired"] if r["label"] == "sh.brew.tailscale")
        self.assertTrue(all(f["code"] != "duplicate-conflict-missing"
                            for f in tailscale["findings"]))
        self.assertEqual(tailscale["conflicts_with"], "com.tailscale.tailscaled")

        runner2 = FakeRunner(_healthy_handler(self.paths.daemons_dir, lsof_map={8000: "999"},
                                              tailscale_pid=999999))
        report2 = self._collect(runner2)
        omlx2 = next(r for r in report2["retired"] if r["label"] == "com.omlx.server")
        self.assertIn("duplicate-port-mismatch", {f["code"] for f in omlx2["findings"]})

    def test_monitor_expect_absent_detects_resurrection(self):
        report = self._collect()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["summary"]["expect_absent_total"], 5)
        self.assertEqual(report["summary"]["expect_absent_failed"], 0)
        self.assertEqual({item["label"] for item in report["expect_absent"]}, EXPECTED_ABSENT)
        text = monitor.render_text(report)
        self.assertIn("absent com.fleetops.fleet-hub", text)
        self.assertIn("absent 5/5", text)

        # 服务被重新注册 -> 判失败
        revived = self._collect(FakeRunner(_healthy_handler(self.paths.daemons_dir)))
        self.assertFalse(revived["ok"])
        item = next(a for a in revived["expect_absent"]
                    if a["label"] == "com.fleetops.fleet-hub")
        self.assertIn("unexpected-system-service", {f["code"] for f in item["findings"]})
        self.assertIn("port-still-listening", {f["code"] for f in item["findings"]})

        # 端口仍被占用 -> 判失败
        port_back = self._collect(FakeRunner(_healthy_handler(
            self.paths.daemons_dir, absent=EXPECTED_ABSENT, lsof_empty=())))
        self.assertFalse(port_back["ok"])
        item2 = next(a for a in port_back["expect_absent"]
                     if a["label"] == "com.fleetops.fleet-hub")
        self.assertIn("port-still-listening", {f["code"] for f in item2["findings"]})

        # 用户域残留 -> 判失败
        (self.paths.agents_dir / "com.fleetops.fleet-hub.plist").write_bytes(b"revived")
        leftover = self._collect()
        self.assertFalse(leftover["ok"])
        item3 = next(a for a in leftover["expect_absent"]
                     if a["label"] == "com.fleetops.fleet-hub")
        self.assertIn("unexpected-agent-plist", {f["code"] for f in item3["findings"]})
        self.assertIn(str(self.paths.agents_dir / "com.fleetops.fleet-hub.plist"),
                      leftover["leftover_agents"])

    def test_cli_json_and_exit_codes(self):
        healthy = self._collect()
        failed = self._collect(FakeRunner(
            _healthy_handler(self.paths.daemons_dir, missing=("com.kos.web",))))
        with mock.patch.object(monitor, "collect", return_value=healthy):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = monitor.main(["--manifest", str(MANIFEST), "--json"])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])
        with mock.patch.object(monitor, "collect", return_value=failed):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = monitor.main(["--manifest", str(MANIFEST)])
            self.assertEqual(code, 1)
            self.assertIn("RESULT: FAILED", out.getvalue())

    def test_notify_sends_and_resolves(self):
        fake_repo = self.tmp / "repo"
        (fake_repo / "tools").mkdir(parents=True)
        (fake_repo / "tools" / "notify.py").write_text("# stub\n", encoding="utf-8")
        healthy = self._collect()
        failed = self._collect(FakeRunner(
            _healthy_handler(self.paths.daemons_dir, missing=("com.kos.web",))))
        runner = FakeRunner(lambda cmd: subprocess.CompletedProcess(cmd, 0, "ok", ""))
        ok, detail = monitor.notify(healthy, self.manifest, repo=fake_repo, runner=runner,
                                    python_exe="/usr/bin/python3")
        self.assertTrue(ok, detail)
        self.assertEqual(runner.calls[-1][2], "resolve")
        self.assertIn("launchd-daemons", runner.calls[-1])
        ok2, _detail2 = monitor.notify(failed, self.manifest, repo=fake_repo, runner=runner,
                                       python_exe="/usr/bin/python3")
        self.assertTrue(ok2)
        sent = runner.calls[-1]
        self.assertEqual(sent[2], "send")
        self.assertIn("crit", sent)
        self.assertTrue(any("com.kos.web" in token for token in sent))
        missing_repo = self.tmp / "empty-repo"
        ok3, detail3 = monitor.notify(healthy, self.manifest, repo=missing_repo, runner=runner,
                                      python_exe="/usr/bin/python3")
        self.assertFalse(ok3)
        self.assertIn("notify.py", detail3)


@unittest.skipUnless(LIVE, LIVE_REASON)
class UnitMac04DaemonsLiveTest(unittest.TestCase):
    def test_monitor_over_ssh_reports_ok(self):
        command = ("cd ~/Project/fleet-ops && /usr/bin/python3 "
                   "tools/unit_mac04_daemon_monitor.py --json")
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "unit-mac-04", command],
            check=False, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(proc.returncode, 0,
                         proc.stdout[-2000:] + "\n" + proc.stderr[-500:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 9)
        self.assertEqual(report["summary"]["expect_absent_total"], 5)


if __name__ == "__main__":
    unittest.main()
