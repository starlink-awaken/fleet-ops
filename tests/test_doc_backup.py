"""doc-backup 的单元测试（全部使用临时目录，不碰真实路径）。

覆盖：
  - 配置解析（[server] 默认值 + [[job]]）
  - 最近修改文件排除清单生成（find -mmin）
  - 快照保留策略与快照名格式
  - /healthz 健康逻辑（全 ok 新鲜 -> 200；过期/失败/未跑 -> 503）
  - HTTP API 鉴权与状态码（401/404/409/202）及 /api/status、/ HTML 仪表盘
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "hosts" / "infer-01" / "bin" / "doc-backup"
_loader = importlib.machinery.SourceFileLoader("doc_backup_mod", str(BIN))
_spec = importlib.util.spec_from_loader("doc_backup_mod", _loader)
doc_backup = importlib.util.module_from_spec(_spec)
_loader.exec_module(doc_backup)


def _write_config(tmp: Path, token_file: Path) -> Path:
    p = tmp / "doc-backup.toml"
    p.write_text(
        f"""
[server]
bind = "100.68.80.44"
port = 18500
token_file = "{token_file}"
max_age_hours = 26
fleet_ops_repo = "{(tmp / 'fleet-ops').as_posix()}"

[[job]]
name = "alpha"
sources = ["~/Documents"]
dest = "unit-nas-01:/tmp/backups/alpha"
keep = 2
min_age_seconds = 3600
excludes = [".DS_Store"]
sqlite = ["~/x.sqlite"]

[[job]]
name = "beta"
sources = ["~/.codex"]
dest = "unit-nas-01:/tmp/backups/beta"
keep = 3
min_age_seconds = 3600
""",
        encoding="utf-8",
    )
    return p


def _http(url: str, method: str = "GET", headers: dict | None = None,
          body: bytes | None = None) -> tuple[int, str, dict]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8"), dict(exc.headers)


class ConfigTest(unittest.TestCase):
    def test_load_config_defaults_and_jobs(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg_path = _write_config(tmp, tmp / "token")
            cfg = doc_backup.load_config(cfg_path)
            self.assertEqual(cfg["server"]["bind"], "100.68.80.44")
            self.assertEqual(cfg["server"]["port"], 18500)
            self.assertEqual(cfg["server"]["max_age_hours"], 26)
            self.assertEqual([j["name"] for j in cfg["jobs"]], ["alpha", "beta"])
            self.assertEqual(cfg["jobs"][0]["keep"], 2)
            self.assertIsNotNone(doc_backup.get_job(cfg, "beta"))
            self.assertIsNone(doc_backup.get_job(cfg, "nope"))

    def test_invalid_job_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.toml"
            p.write_text('[[job]]\nname = "x"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                doc_backup.load_config(p)


class ExcludeTest(unittest.TestCase):
    def test_recent_file_excludes(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            (src / "sub").mkdir(parents=True)
            old = src / "old.txt"
            fresh = src / "sub" / "fresh file.txt"
            old.write_text("old")
            fresh.write_text("new")
            now = time.time()
            os.utime(old, (now - 7200, now - 7200))
            os.utime(fresh, (now, now))
            excludes = doc_backup.recent_file_excludes(str(src), 3600)
            self.assertEqual(excludes, ["/sub/fresh file.txt"])

    def test_escape_filter_line_keeps_spaces_literal(self):
        self.assertEqual(doc_backup._escape_filter_line("a b/c*d?e[f].txt"),
                         "a b/c\\*d\\?e\\[f].txt")
        self.assertEqual(doc_backup._escape_filter_line("#x"), "\\#x")

    def test_recent_file_excludes_disabled_or_missing(self):
        self.assertEqual(doc_backup.recent_file_excludes("/nonexistent/path", 3600), [])
        self.assertEqual(doc_backup.recent_file_excludes("/nonexistent/path", 0), [])

    def test_stat_is_dataless_flag(self):
        self.assertTrue(doc_backup.stat_is_dataless(SimpleNamespace(st_flags=0x40000000)))
        self.assertTrue(doc_backup.stat_is_dataless(SimpleNamespace(st_flags=0x40000060)))
        self.assertFalse(doc_backup.stat_is_dataless(SimpleNamespace(st_flags=0x40)))
        self.assertFalse(doc_backup.stat_is_dataless(SimpleNamespace(st_flags=0)))

    def test_scan_source_excludes_skips_dataless_and_counts(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            normal = src / "normal.txt"
            dataless = src / "icloud-placeholder.md"
            normal.write_text("ok")
            dataless.write_text("placeholder")
            old = time.time() - 7200
            os.utime(normal, (old, old))
            os.utime(dataless, (old, old))
            orig_lstat = os.lstat

            def fake_lstat(path, *args, **kwargs):
                st = orig_lstat(path, *args, **kwargs)
                if str(path) == str(dataless):
                    return SimpleNamespace(st_flags=0x40000060, st_mtime=st.st_mtime)
                return SimpleNamespace(st_flags=getattr(st, "st_flags", 0), st_mtime=st.st_mtime)

            with mock.patch.object(doc_backup.os, "lstat", side_effect=fake_lstat):
                patterns, skipped = doc_backup.scan_source_excludes(str(src), 3600)
            self.assertEqual(skipped, 1)
            self.assertIn("/icloud-placeholder.md", patterns)
            self.assertNotIn("/normal.txt", patterns)

    def test_scan_source_excludes_dedups_recent_and_dataless(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            f = src / "both.txt"
            f.write_text("x")
            os.utime(f, (time.time(), time.time()))
            orig_lstat = os.lstat

            def fake_lstat(path, *args, **kwargs):
                st = orig_lstat(path, *args, **kwargs)
                if str(path) == str(f):
                    return SimpleNamespace(st_flags=0x40000000, st_mtime=st.st_mtime)
                return SimpleNamespace(st_flags=0, st_mtime=st.st_mtime)

            with mock.patch.object(doc_backup.os, "lstat", side_effect=fake_lstat):
                patterns, skipped = doc_backup.scan_source_excludes(str(src), 3600)
            self.assertEqual(skipped, 1)
            self.assertEqual(patterns, ["/both.txt"])

    def test_build_exclude_patterns_accepts_preresolved(self):
        job = {"excludes": [".DS_Store"], "sqlite": ["~/x.sqlite"], "min_age_seconds": 0}
        patterns = doc_backup.build_exclude_patterns(
            job, "/nonexistent", scanned_excludes=["/skip-me"])
        self.assertEqual(patterns, [".DS_Store", "*.sqlite*", "/skip-me"])

    def test_build_exclude_patterns_adds_sqlite_glob(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            (src / "a.sqlite").write_text("x")
            job = {"excludes": [".DS_Store"], "sqlite": ["~/x.sqlite"], "min_age_seconds": 0}
            patterns = doc_backup.build_exclude_patterns(job, str(src))
            self.assertIn(".DS_Store", patterns)
            self.assertIn("*.sqlite*", patterns)

    def test_source_subdir(self):
        self.assertEqual(doc_backup.source_subdir("~/Documents"), "Documents")
        self.assertEqual(doc_backup.source_subdir("~/.codex"), ".codex")
        self.assertEqual(doc_backup.source_subdir("~/.local/share/opencode"),
                         ".local/share/opencode")


class DestTest(unittest.TestCase):
    def _job(self):
        return {
            "name": "alpha",
            "dest": "unit-nas-01:/backup/alpha",
            "dest_lan": "192.168.77.235:/backup/alpha",
        }

    def test_resolve_dest_prefers_reachable_lan_with_source_binding(self):
        job = self._job()
        with mock.patch.object(doc_backup, "lan_source_candidates",
                               return_value=["192.168.77.217", "192.168.77.2"]) as cands, \
             mock.patch.object(doc_backup, "probe_lan_source",
                               return_value=(True, "ssh+rsync")) as probe:
            eff, label = doc_backup.resolve_job_dest(job)
        self.assertEqual(eff["dest"], "192.168.77.235:/backup/alpha")
        self.assertEqual(label, "lan(192.168.77.235) src=192.168.77.217")
        self.assertEqual(eff["_src_ip"], "192.168.77.217")
        self.assertEqual(job["dest"], "unit-nas-01:/backup/alpha")
        cands.assert_called_once_with("192.168.77.235")
        probe.assert_called_once_with("192.168.77.235", "192.168.77.217")

    def test_probe_lan_source_binds_kwarg_for_ssh_and_rsync_ports(self):
        with mock.patch.object(doc_backup.socket, "create_connection",
                               return_value=mock.MagicMock()) as m:
            ok, detail = doc_backup.probe_lan_source("192.168.77.235", "192.168.77.217")
        self.assertTrue(ok)
        self.assertEqual(detail, "ssh+rsync")
        self.assertEqual(m.call_count, 2)
        first, second = m.call_args_list
        self.assertEqual(first.args[0], ("192.168.77.235", 22))
        self.assertEqual(first.kwargs.get("timeout"), 5)
        self.assertEqual(first.kwargs.get("source_address"), ("192.168.77.217", 0))
        self.assertEqual(second.args[0], ("192.168.77.235", 18730))
        self.assertEqual(second.kwargs.get("source_address"), ("192.168.77.217", 0))

    def test_probe_lan_source_accepts_pending_rsync_daemon(self):
        refused = OSError(61, "Connection refused")
        with mock.patch.object(doc_backup.socket, "create_connection",
                               side_effect=[mock.MagicMock(), refused]):
            ok, detail = doc_backup.probe_lan_source("192.168.77.235", "192.168.77.217")
        self.assertTrue(ok)
        self.assertIn("rsync daemon 尚未启动", detail)

    def test_probe_lan_source_rejects_rsync_timeout(self):
        timeout_exc = OSError(60, "Operation timed out")
        with mock.patch.object(doc_backup.socket, "create_connection",
                               side_effect=[mock.MagicMock(), timeout_exc]):
            ok, detail = doc_backup.probe_lan_source("192.168.77.235", "192.168.77.217")
        self.assertFalse(ok)
        self.assertIn("rsync 探测失败", detail)

    def test_resolve_dest_retries_same_source_then_succeeds(self):
        job = self._job()
        with mock.patch.object(doc_backup, "lan_source_candidates",
                               return_value=["192.168.77.217"]), \
             mock.patch.object(doc_backup, "probe_lan_source",
                               side_effect=[(False, "first"),
                                            (True, "ssh+rsync")]) as probe, \
             mock.patch.object(doc_backup.time, "sleep") as sl:
            eff, label = doc_backup.resolve_job_dest(job)
        self.assertEqual(eff["dest"], "192.168.77.235:/backup/alpha")
        self.assertEqual(label, "lan(192.168.77.235) src=192.168.77.217")
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(sl.call_count, 1)

    def test_resolve_dest_tries_next_source_address_on_failure(self):
        job = self._job()
        side_effect = [(False, "no route")] * 3 + [(True, "ssh+rsync")]
        with mock.patch.object(doc_backup, "lan_source_candidates",
                               return_value=["192.168.77.217", "192.168.77.2"]), \
             mock.patch.object(doc_backup, "probe_lan_source",
                               side_effect=side_effect) as probe, \
             mock.patch.object(doc_backup.time, "sleep") as sl:
            eff, label = doc_backup.resolve_job_dest(job)
        self.assertEqual(eff["dest"], "192.168.77.235:/backup/alpha")
        self.assertEqual(eff["_src_ip"], "192.168.77.2")
        self.assertEqual(label, "lan(192.168.77.235) src=192.168.77.2")
        self.assertEqual(probe.call_count, 4)
        self.assertEqual(probe.call_args_list[-1], mock.call("192.168.77.235", "192.168.77.2"))
        self.assertEqual(sl.call_count, 2)

    def test_resolve_dest_falls_back_to_tailscale_and_logs(self):
        job = self._job()
        logger = mock.MagicMock()
        with mock.patch.object(doc_backup, "lan_source_candidates",
                               return_value=["192.168.77.217", "192.168.77.2"]), \
             mock.patch.object(doc_backup, "probe_lan_source",
                               return_value=(False, "unreachable")) as probe, \
             mock.patch.object(doc_backup.time, "sleep") as sl:
            eff, label = doc_backup.resolve_job_dest(job, logger=logger)
        self.assertEqual(eff["dest"], "unit-nas-01:/backup/alpha")
        self.assertEqual(label, "tailscale(unit-nas-01)")
        self.assertIsNone(eff["_src_ip"])
        self.assertEqual(probe.call_count, 6)
        self.assertEqual(sl.call_count, 4)
        logger.log.assert_called_once_with(
            "LAN 探测失败（192.168.77.235:22）: "
            "192.168.77.217: unreachable; 192.168.77.2: unreachable，回退 tailscale")

    def test_resolve_dest_without_local_candidates_uses_unbound_probe(self):
        job = self._job()
        with mock.patch.object(doc_backup, "lan_source_candidates", return_value=[]), \
             mock.patch.object(doc_backup.socket, "create_connection",
                               return_value=mock.MagicMock()) as m:
            eff, label = doc_backup.resolve_job_dest(job)
        self.assertEqual(eff["dest"], "192.168.77.235:/backup/alpha")
        self.assertEqual(label, "lan(192.168.77.235)")
        self.assertIsNone(eff["_src_ip"])
        self.assertEqual(m.call_count, 1)
        self.assertEqual(m.call_args.args[0], ("192.168.77.235", 22))
        self.assertEqual(m.call_args.kwargs.get("timeout"), 5)

    def test_lan_source_candidates_filters_subnet_and_prefers_en12(self):
        ifaces = [
            ("en0", "192.168.47.67", "0xfffff800"),
            ("en10", "192.168.77.2", "0xffffff00"),
            ("utun0", "100.68.80.44", "0xffffffff"),
            ("en12", "192.168.77.217", "0xffffff00"),
            ("lo0", "127.0.0.1", "0xff000000"),
            ("en13", "169.254.198.80", "0xffff0000"),
        ]
        with mock.patch.object(doc_backup, "local_ipv4_interfaces", return_value=ifaces), \
             mock.patch.object(doc_backup.socket, "gethostbyname", return_value="192.168.77.235"):
            self.assertEqual(doc_backup.lan_source_candidates("192.168.77.235"),
                             ["192.168.77.217", "192.168.77.2"])

    def test_local_ipv4_interfaces_parses_ifconfig_output(self):
        sample = (
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "en12: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tinet 192.168.77.217 netmask 0xffffff00 broadcast 192.168.77.255\n"
            "\tinet6 fe80::1%en12 prefixlen 64 tentative\n"
            "en10: flags=8863<UP> mtu 1500\n"
            "\tinet 192.168.77.2 netmask 0xffffff00 broadcast 192.168.77.255\n"
        )
        proc = mock.MagicMock(returncode=0, stdout=sample)
        with mock.patch.object(doc_backup.subprocess, "run", return_value=proc):
            rows = doc_backup.local_ipv4_interfaces()
        self.assertEqual(rows, [
            ("lo0", "127.0.0.1", "0xff000000"),
            ("en12", "192.168.77.217", "0xffffff00"),
            ("en10", "192.168.77.2", "0xffffff00"),
        ])

    def test_ssh_exec_and_write_bind_source_address_when_given(self):
        proc = mock.MagicMock(returncode=0, stdout="", stderr="")
        with mock.patch.object(doc_backup.subprocess, "run", return_value=proc) as run:
            doc_backup.ssh_exec("192.168.77.235", "hostname", src_ip="192.168.77.217")
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[:5], ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"])
            self.assertIn("-b", cmd)
            self.assertEqual(cmd[cmd.index("-b") + 1], "192.168.77.217")
            self.assertEqual(cmd[-2:], ["192.168.77.235", "hostname"])
            doc_backup.ssh_write("192.168.77.235", "cat > f", "data", src_ip="192.168.77.217")
            cmd2 = run.call_args.args[0]
            self.assertEqual(cmd2[cmd2.index("-b") + 1], "192.168.77.217")
            self.assertEqual(cmd2[-2], "192.168.77.235")
        with mock.patch.object(doc_backup.subprocess, "run", return_value=proc) as run:
            doc_backup.ssh_exec("unit-nas-01", "hostname")
            self.assertNotIn("-b", run.call_args.args[0])

    def test_rsync_source_uses_address_flag_for_daemon_with_src_ip(self):
        logger = mock.MagicMock()
        proc = mock.MagicMock(returncode=0, stderr="")
        with mock.patch.object(doc_backup, "run_cmd", return_value=proc) as rc:
            ret, _ = doc_backup.rsync_source(
                Path("/src"), "Documents", "192.168.77.235", "/backup/documents",
                "20261218T000000Z", None, Path("/tmp/x.exclude"), logger, "documents",
                src_ip="192.168.77.217")
        self.assertEqual(ret, 0)
        cmd = rc.call_args.args[0]
        self.assertIn("--address=192.168.77.217", cmd)
        self.assertEqual(cmd[-1],
                         "rsync://192.168.77.235:18730/documents/snapshots/20261218T000000Z/Documents")
        with mock.patch.object(doc_backup, "run_cmd", return_value=proc) as rc2:
            doc_backup.rsync_source(
                Path("/src"), "Documents", "192.168.77.235", "/backup/documents",
                "20261218T000000Z", None, Path("/tmp/x.exclude"), logger, "documents")
        self.assertNotIn("--address", " ".join(rc2.call_args.args[0]))

    def test_rsync_hosts_allow_contains_source_ip_and_tailnet_ip(self):
        with mock.patch.object(doc_backup, "local_source_ip", return_value="192.168.77.2"):
            self.assertEqual(doc_backup.rsync_hosts_allow("192.168.77.235"),
                             ["192.168.77.2", "100.68.80.44"])
            self.assertEqual(
                doc_backup.rsync_hosts_allow("192.168.77.235", src_ip="192.168.77.217"),
                ["192.168.77.217", "192.168.77.2", "100.68.80.44"])
        with mock.patch.object(doc_backup, "local_source_ip", return_value="100.68.80.44"):
            self.assertEqual(doc_backup.rsync_hosts_allow("unit-nas-01"),
                             ["100.68.80.44"])


class SnapshotTest(unittest.TestCase):
    def test_snapshot_name_format(self):
        name = doc_backup.snapshot_name(datetime(2026, 12, 15, 4, 35, 0, tzinfo=timezone.utc))
        self.assertEqual(name, "20261215T043500Z")
        self.assertRegex(doc_backup.snapshot_name(), r"^\d{8}T\d{6}Z$")

    def test_plan_retention_keeps_latest_n(self):
        snaps = ["20260101T000000Z", "20260102T000000Z", "20260103T000000Z"]
        kept, deleted = doc_backup.plan_retention(snaps, 2)
        self.assertEqual(kept, ["20260102T000000Z", "20260103T000000Z"])
        self.assertEqual(deleted, ["20260101T000000Z"])

    def test_run_job_snapshot_count_recounts_after_prune(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "f.txt").write_text("x")
            base = Path(td) / "dest"
            snaps = base / "snapshots"
            snaps.mkdir(parents=True)
            for old in ("20260101T000001Z", "20260101T000002Z", "20260101T000003Z"):
                (snaps / old).mkdir()
            state_dir = Path(td) / "state"
            logger = doc_backup.RunLogger(state_dir)
            job = {
                "name": "alpha",
                "sources": [str(src)],
                "dest": str(base),
                "keep": 2,
                "min_age_seconds": 0,
            }
            # 模拟 prune 失败（目录实际未删除）：返回的 snapshot_count 必须按剪枝后
            # 实际目录数统计，而不是 prune 前的 len(kept)。
            with mock.patch.object(doc_backup, "remote_rm_rf") as rm_mock:
                result = doc_backup.run_job(job, state_dir, logger)
            self.assertEqual(result["status"], "ok")
            self.assertTrue(rm_mock.called)
            self.assertEqual(result["snapshot_count"], 4)
            self.assertEqual(result["snapshot_count"], len(list(snaps.iterdir())))

    def test_cmd_run_records_started_at_and_finished_at(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            token_file = tmp / "token"
            token_file.write_text("test-token\n", encoding="utf-8")
            cfg_path = _write_config(tmp, token_file)
            cfg = doc_backup.load_config(cfg_path)
            state_dir = tmp / "state"
            seen_running = {}

            def fake_run_job(job, sd, logger):
                st = json.loads((Path(sd) / "state.json").read_text(encoding="utf-8"))["jobs"]["alpha"]
                seen_running.update(st)
                finished = datetime.now(timezone.utc).isoformat()
                return {
                    "started_at": "2000-01-01T00:00:00+00:00",
                    "finished_at": finished,
                    "last_run": finished,
                    "status": "ok",
                    "snapshot": "20261218T000000Z",
                    "duration_s": 1.25,
                    "exit": 0,
                    "error": None,
                }

            with mock.patch.object(doc_backup, "resolve_job_dest",
                                   side_effect=lambda job, logger=None: (dict(job, _path_label="lan(test)"), "lan(test)")), \
                 mock.patch.object(doc_backup, "ensure_rsync_daemon", return_value=None), \
                 mock.patch.object(doc_backup, "run_job", side_effect=fake_run_job):
                rc = doc_backup.cmd_run(cfg, state_dir, "alpha")
            self.assertEqual(rc, 0)
            self.assertEqual(seen_running["status"], "running")
            self.assertTrue(seen_running["started_at"])
            self.assertIsNone(seen_running["finished_at"])
            final = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))["jobs"]["alpha"]
            self.assertEqual(final["status"], "ok")
            self.assertEqual(final["started_at"], seen_running["started_at"])
            self.assertNotEqual(final["started_at"], "2000-01-01T00:00:00+00:00")
            self.assertTrue(final["finished_at"])
            self.assertEqual(final["last_run"], final["finished_at"])
            self.assertEqual(final["snapshot"], "20261218T000000Z")
            self.assertEqual(final["duration_s"], 1.25)

    def test_cmd_run_records_finished_at_on_exception(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            token_file = tmp / "token"
            token_file.write_text("test-token\n", encoding="utf-8")
            cfg = doc_backup.load_config(_write_config(tmp, token_file))
            state_dir = tmp / "state"
            with mock.patch.object(doc_backup, "resolve_job_dest",
                                   side_effect=lambda job, logger=None: (dict(job, _path_label="lan(test)"), "lan(test)")), \
                 mock.patch.object(doc_backup, "ensure_rsync_daemon", return_value=None), \
                 mock.patch.object(doc_backup, "run_job", side_effect=RuntimeError("boom")):
                rc = doc_backup.cmd_run(cfg, state_dir, "alpha")
            self.assertEqual(rc, 1)
            final = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))["jobs"]["alpha"]
            self.assertEqual(final["status"], "error")
            self.assertEqual(final["error"], "boom")
            self.assertTrue(final["started_at"])
            self.assertTrue(final["finished_at"])
            self.assertEqual(final["last_run"], final["finished_at"])
            self.assertIsInstance(final["duration_s"], (int, float))
            self.assertGreaterEqual(final["duration_s"], 0)

    def test_plan_retention_fewer_than_keep(self):
        kept, deleted = doc_backup.plan_retention(["20260101T000000Z"], 7)
        self.assertEqual(kept, ["20260101T000000Z"])
        self.assertEqual(deleted, [])


class HealthTest(unittest.TestCase):
    def _cfg(self):
        return {"server": {"max_age_hours": 26},
                "jobs": [{"name": "alpha"}, {"name": "beta"}]}

    def _iso(self, hours_ago: float) -> str:
        return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()

    def test_all_ok_fresh_is_healthy(self):
        state = {"jobs": {
            "alpha": {"status": "ok", "last_run": self._iso(1)},
            "beta": {"status": "ok", "last_run": self._iso(2)},
        }}
        health = doc_backup.compute_health(self._cfg(), state)
        self.assertTrue(health["healthy"])
        self.assertEqual(health["failing"], [])

    def test_stale_marks_unhealthy(self):
        state = {"jobs": {
            "alpha": {"status": "ok", "last_run": self._iso(30)},
            "beta": {"status": "ok", "last_run": self._iso(1)},
        }}
        health = doc_backup.compute_health(self._cfg(), state)
        self.assertFalse(health["healthy"])
        self.assertEqual([f["job"] for f in health["failing"]], ["alpha"])

    def test_error_and_never_run_unhealthy(self):
        state = {"jobs": {"alpha": {"status": "error", "last_run": self._iso(0.1)}}}
        health = doc_backup.compute_health(self._cfg(), state)
        self.assertFalse(health["healthy"])
        self.assertEqual(sorted(f["job"] for f in health["failing"]), ["alpha", "beta"])


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.tmp = Path(self.td.name)
        self.token = "test-token-123"
        self.token_file = self.tmp / "token"
        self.token_file.write_text(self.token + "\n", encoding="utf-8")
        self.cfg_path = _write_config(self.tmp, self.token_file)
        self.cfg = doc_backup.load_config(self.cfg_path)
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()

        self._orig_spawn = doc_backup.spawn_run
        self.spawned: list[tuple] = []
        doc_backup.spawn_run = lambda config_path, state_dir, job=None: (
            self.spawned.append((config_path, state_dir, job)) or None
        )
        self.server = doc_backup.make_server(self.cfg, self.state_dir,
                                             bind="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        doc_backup.spawn_run = self._orig_spawn
        self.td.cleanup()

    def _set_state(self, jobs: dict):
        doc_backup.save_state(self.state_dir, {"jobs": jobs})

    def _now(self):
        return datetime.now(timezone.utc).isoformat()

    def test_healthz_empty_then_ok(self):
        code, body, _ = _http(self.base + "/healthz")
        self.assertEqual(code, 503)
        data = json.loads(body)
        self.assertFalse(data["ok"])
        self.assertEqual(sorted(x["job"] for x in data["failing"]), ["alpha", "beta"])

        self._set_state({
            "alpha": {"status": "ok", "last_run": self._now()},
            "beta": {"status": "ok", "last_run": self._now()},
        })
        code, body, _ = _http(self.base + "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True})

    def test_healthz_stale_is_503(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
        self._set_state({
            "alpha": {"status": "ok", "last_run": old},
            "beta": {"status": "ok", "last_run": self._now()},
        })
        code, body, _ = _http(self.base + "/healthz")
        self.assertEqual(code, 503)
        self.assertEqual([f["job"] for f in json.loads(body)["failing"]], ["alpha"])

    def test_livez_does_not_read_state_and_healthz_running_is_503(self):
        (self.state_dir / "state.json").write_text("{not valid json", encoding="utf-8")
        code, body, headers = _http(self.base + "/livez")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertIn("application/json", headers.get("Content-Type", ""))

        self._set_state({
            "alpha": {"status": "running", "started_at": self._now(),
                      "last_run": self._now(), "finished_at": None},
            "beta": {"status": "ok", "last_run": self._now()},
        })
        code, body, _ = _http(self.base + "/healthz")
        self.assertEqual(code, 503)
        self.assertEqual([f["job"] for f in json.loads(body)["failing"]], ["alpha"])
        code, body, _ = _http(self.base + "/livez")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True})

    def test_error_block_renders_request_id_and_escapes(self):
        html = doc_backup.web_mod._error_block(
            "标题", "消息", "E_CODE", "/retry", request_id='<script>"x')
        self.assertIn("E_CODE · request_id: &lt;script&gt;&quot;x", html)
        self.assertNotIn("<script>", html)
        self.assertIn('class="retry"', html)

        plain = doc_backup.web_mod._error_block("标题", "消息", "E_CODE", "/retry")
        self.assertIn("E_CODE", plain)
        self.assertNotIn("request_id", plain)

        only_id = doc_backup.web_mod._error_block("标题", "消息", request_id="rid-123")
        self.assertIn("request_id: rid-123", only_id)
        no_meta = doc_backup.web_mod._error_block("标题", "消息")
        self.assertNotIn("err-code", no_meta)

    def test_page_error_includes_handler_request_id(self):
        (self.state_dir / "archive-index.jsonl").unlink(missing_ok=True)
        code, html, headers = _http(self.base + "/archives")
        self.assertEqual(code, 200)
        rid = headers.get("X-Request-Id", "")
        self.assertTrue(rid)
        self.assertIn(f"request_id: {rid}", html)
        self.assertIn("DATA_SOURCE_UNAVAILABLE", html)

    def test_appshell_states_theme_and_keyboard_markup(self):
        code, html, _ = _http(self.base + "/")
        self.assertEqual(code, 200)
        for needle in (
            'id="themeToggle"', "fms-theme", "localStorage.getItem",
            "localStorage.setItem", "prefers-color-scheme", "data-theme",
            "Escape", "focus-visible", "drawerBackdrop", "lastTrigger.focus()",
            "skeleton", "empty-state", "error-state",
        ):
            self.assertIn(needle, html, needle)

    def test_status_and_dashboard(self):
        self._set_state({
            "alpha": {"status": "ok", "last_run": self._now(), "snapshot": "20261215T000000Z",
                      "duration_s": 3.2, "snapshot_count": 2, "log_tail": ["line1"]},
        })
        code, body, _ = _http(self.base + "/api/status")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual([j["name"] for j in data["jobs"]], ["alpha", "beta"])
        self.assertNotIn(self.token, body)
        self.assertTrue(data["healthy"] is False)  # beta 未跑

        code, html, headers = _http(self.base + "/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn("doc-backup", html)
        self.assertIn("总览", html)
        self.assertIn("归档库", html)
        self.assertIn("模型库", html)
        self.assertNotIn("立即备份", html)
        self.assertNotIn("https://cdn", html)

    def test_post_auth_401(self):
        code, _, _ = _http(self.base + "/api/v1/run", method="POST", body=b"")
        self.assertEqual(code, 401)
        code, _, _ = _http(self.base + "/api/v1/run", method="POST",
                           headers={"Authorization": "Bearer wrong"}, body=b"")
        self.assertEqual(code, 401)
        self.assertEqual(self.spawned, [])

    def test_post_unknown_job_404(self):
        code, _, _ = _http(self.base + "/api/v1/run", method="POST",
                           headers={"Authorization": f"Bearer {self.token}",
                                    "Content-Type": "application/json"},
                           body=json.dumps({"job": "nope"}).encode())
        self.assertEqual(code, 404)

    def test_post_conflict_409_when_running(self):
        self._set_state({"alpha": {"status": "running", "last_run": self._now()}})
        code, _, _ = _http(self.base + "/api/v1/run", method="POST",
                           headers={"Authorization": f"Bearer {self.token}"}, body=b"")
        self.assertEqual(code, 409)

    def test_post_conflict_409_when_lock_held(self):
        lock = doc_backup.RunLock(self.state_dir)
        self.assertTrue(lock.acquire())
        try:
            code, _, _ = _http(self.base + "/api/v1/run", method="POST",
                               headers={"Authorization": f"Bearer {self.token}"}, body=b"")
            self.assertEqual(code, 409)
        finally:
            lock.release()

    def test_post_accepted_202_all_and_specific_job(self):
        self._set_state({
            "alpha": {"status": "ok", "last_run": self._now()},
            "beta": {"status": "ok", "last_run": self._now()},
        })
        code, body, _ = _http(self.base + "/api/v1/run", method="POST",
                              headers={"Authorization": f"Bearer {self.token}"}, body=b"")
        self.assertEqual(code, 202)
        self.assertEqual(json.loads(body), {"accepted": True, "job": "all"})
        self.assertEqual(self.spawned[-1][2], None)

        code, body, _ = _http(self.base + "/api/v1/run", method="POST",
                              headers={"Authorization": f"Bearer {self.token}",
                                       "Content-Type": "application/json"},
                              body=json.dumps({"job": "alpha"}).encode())
        self.assertEqual(code, 202)
        self.assertEqual(json.loads(body), {"accepted": True, "job": "alpha"})
        self.assertEqual(self.spawned[-1][2], "alpha")
        self.assertEqual(self.spawned[-1][0], str(self.cfg_path))
        self.assertEqual(self.spawned[-1][1], self.state_dir)

    def test_post_bad_json_400(self):
        code, _, _ = _http(self.base + "/api/v1/run", method="POST",
                           headers={"Authorization": f"Bearer {self.token}"}, body=b"{not json")
        self.assertEqual(code, 400)

    # ── Phase 1/2: 归档 / 模型 / 任务 / 系统只读 API 与页面 ──────────────

    def _seed_archive(self, items=None):
        entries = items or [
            {"path": "agent-sessions-20261217/claude/abc/session.jsonl", "bytes": 1200,
             "mtime": "2026-12-17T10:00:00Z", "sha256": "a" * 64},
            {"path": "sessions-bulk-20261217/rollout-2026-12-16.jsonl.zst", "bytes": 900,
             "mtime": "2026-12-17T11:00:00Z", "sha256": "b" * 64},
            {"path": "model-fleet-20261217/workspace/projects-archived-20261217.tar", "bytes": 300,
             "mtime": "2026-12-17T12:00:00Z", "sha256": "c" * 64},
        ]
        (self.state_dir / "archive-index.jsonl").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
        (self.state_dir / "archive-index.md").write_text("# 归档索引\n\n示例 INDEX。\n", encoding="utf-8")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.state_dir / "archive-index-meta.json").write_text(json.dumps({
            "source": "/home/xiamingxing/backups/archive/index.jsonl",
            "updated_at": now, "fetched_at": now, "entry_count": len(entries),
        }), encoding="utf-8")

    def _seed_models(self):
        repo = self.tmp / "fleet-ops"
        ssot = repo / "tools" / "model_fleet" / "ssot" / "models-inventory.yaml"
        ssot.parent.mkdir(parents=True, exist_ok=True)
        ssot.write_text("""version: 1
total_unique_models: 2
generated_at: '2026-12-16T03:48:36.393669Z'

nodes:
  - mbp
  - unit-mac-03
  - unit-mac-02
  - unit-mac-04
  - unit-nas-01

models:
  - path: Duckets/Qwen4-35B-A3B-Splash-4bit
    bytes: 30421598262  # 28.33 GB
    files: 21
    hosts: [unit-mac-04,mbp,unit-mac-02,unit-nas-01]
    primary: unit-mac-04
    layer_suggestion: warm
  - path: qwen/qwen3-8b-test
    bytes: 1000
    files: 2
    hosts: [mbp]
    primary: mbp
    layer_suggestion: hot
""", encoding="utf-8")
        health = repo / "evidence" / "model-fleet" / "health-20261217T132659Z.json"
        health.parent.mkdir(parents=True, exist_ok=True)
        health.write_text("""=== 节点健康 ===
  unit-mac-04    app=0.4.31+1   llmster=llmster    port=1   models=33   OK
  unit-mac-03    app=NONE       llmster=NONE       port=0   models=?    CHECK
  unit-mac-01    app=0.4.31+1   llmster=llmster    port=1   models=14   OK
  unit-mac-02    app=NONE       llmster=NONE       port=0   models=?    CHECK
  mbp            app=0.4.31+1   llmster=           port=2   models=5    OK
=== NAS 冷备盘 ===
   /dev/sdb         13T  922G   12T   8% /mnt/@usb/sdb
  SSOT 副本: OK
  冷备完成度: SSOT应备=63 / NAS实有=63 / OK

健康节点: 3/5
""", encoding="utf-8")

    def test_api_jobs_and_snapshots(self):
        code, body, _ = _http(self.base + "/api/jobs")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual([j["name"] for j in data["jobs"]], ["alpha", "beta"])
        self.assertIsNone(data["jobs"][0]["last_run"])
        self.assertEqual(data["jobs"][0]["keep"], 2)
        self.assertEqual(data["jobs"][0]["schedule"], "04:35")
        self.assertIn("/snapshots/<ts>/", data["jobs"][0]["dest"])

        self._set_state({"alpha": {"status": "ok", "last_run": self._now(), "snapshot": "20261215T000000Z",
                                   "duration_s": 3.2, "snapshot_count": 2}})
        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual([j["name"] for j in data["jobs"]], ["alpha"])
        self.assertEqual(data["jobs"][0]["last_run"]["status"], "success")
        self.assertEqual(data["jobs"][0]["last_run"]["snapshot"], "20261215T000000Z")

        code, body, _ = _http(self.base + "/api/jobs?job=nope")
        self.assertEqual(code, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "JOB_NOT_FOUND")

        code, body, _ = _http(self.base + "/api/jobs/alpha/snapshots")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertFalse(data["history_available"])
        self.assertEqual(data["snapshots"], [])
        code, body, _ = _http(self.base + "/api/jobs/nope/snapshots")
        self.assertEqual(code, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "JOB_NOT_FOUND")

    def test_api_jobs_last_run_passes_through_new_timestamps(self):
        started = "2026-12-18T04:08:18.123456+00:00"
        finished = "2026-12-18T04:13:34.717734+00:00"
        self._set_state({"alpha": {
            "status": "ok",
            "last_run": finished,
            "started_at": started,
            "finished_at": finished,
            "duration_s": 310.7,
            "snapshot": "20261218T040821Z",
            "error": None,
        }})
        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        self.assertEqual(code, 200)
        lr = json.loads(body)["jobs"][0]["last_run"]
        self.assertEqual(lr["status"], "success")
        self.assertEqual(lr["started_at"], started)
        self.assertEqual(lr["finished_at"], finished)
        self.assertEqual(lr["snapshot"], "20261218T040821Z")
        self.assertIsNone(lr["error"])
        self.assertNotIn("started_at_derived", lr)

    def test_api_jobs_last_run_derives_started_at_for_legacy_state(self):
        completed = "2026-12-18T04:13:34.717734+00:00"
        self._set_state({"alpha": {
            "status": "ok",
            "last_run": completed,
            "duration_s": 310.7,
            "snapshot": "20261218T040821Z",
        }})
        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        self.assertEqual(code, 200)
        lr = json.loads(body)["jobs"][0]["last_run"]
        self.assertEqual(lr["status"], "success")
        self.assertEqual(lr["finished_at"], completed)
        self.assertEqual(lr["started_at"], "2026-12-18T04:08:24Z")
        self.assertNotEqual(lr["started_at"], completed)
        self.assertTrue(lr["started_at_derived"])
        self.assertEqual(lr["snapshot"], "20261218T040821Z")

    def test_api_jobs_last_run_legacy_does_not_label_completion_as_start(self):
        completed = "2026-12-18T04:13:34+00:00"
        self._set_state({"alpha": {"status": "ok", "last_run": completed, "duration_s": None}})
        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        self.assertEqual(code, 200)
        lr = json.loads(body)["jobs"][0]["last_run"]
        self.assertEqual(lr["finished_at"], completed)
        self.assertIsNone(lr["started_at"])
        self.assertNotIn("started_at_derived", lr)

    def test_api_jobs_last_run_running_state_unaffected(self):
        started = datetime.now(timezone.utc).isoformat()
        self._set_state({"alpha": {
            "status": "running",
            "started_at": started,
            "finished_at": None,
            "last_run": started,
            "duration_s": None,
        }})
        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        self.assertEqual(code, 200)
        lr = json.loads(body)["jobs"][0]["last_run"]
        self.assertEqual(lr["status"], "running")
        self.assertEqual(lr["started_at"], started)
        self.assertIsNone(lr["finished_at"])
        self.assertNotIn("started_at_derived", lr)

    def test_api_jobs_last_run_legacy_running_state_unaffected(self):
        started = datetime.now(timezone.utc).isoformat()
        self._set_state({"alpha": {"status": "running", "last_run": started}})
        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        self.assertEqual(code, 200)
        lr = json.loads(body)["jobs"][0]["last_run"]
        self.assertEqual(lr["status"], "running")
        self.assertEqual(lr["started_at"], started)
        self.assertIsNone(lr["finished_at"])

    def test_api_archives_and_errors(self):
        self._seed_archive()
        code, body, _ = _http(self.base + "/api/archives?q=no-such-keyword&limit=10")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["index"]["entry_count"], 3)
        self.assertEqual(data["total"], 0)
        code, body, _ = _http(self.base + "/api/archives?q=rollout&limit=10")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["name"], "rollout-2026-12-16.jsonl.zst")
        self.assertEqual(data["items"][0]["category"], "codex_session")
        self.assertEqual(data["items"][0]["hash_status"], "recorded")
        self.assertEqual(data["limit"], 10)
        self.assertEqual(data["offset"], 0)
        self.assertEqual(data["index"]["freshness"], "current")

        for bad in ("limit=0", "limit=abc", "offset=-1", "sort=bogus", "q=" + "x" * 201):
            code, body, _ = _http(self.base + "/api/archives?" + bad)
            self.assertEqual(code, 400, bad)
            self.assertEqual(json.loads(body)["error"]["code"], "INVALID_QUERY")

        (self.state_dir / "archive-index.jsonl").unlink()
        code, body, _ = _http(self.base + "/api/archives")
        self.assertEqual(code, 503)
        self.assertEqual(json.loads(body)["error"]["code"], "DATA_SOURCE_UNAVAILABLE")
        self.assertTrue(json.loads(body)["ok"] is False)

    def test_api_models_and_errors(self):
        self._seed_models()
        code, body, _ = _http(self.base + "/api/models?limit=10")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["summary"]["model_count"], 2)
        self.assertEqual(data["summary"]["tiers"], ["cold_nas", "warm_backup", "warm_ready", "hot_local"])
        self.assertEqual(len(data["tiers"]), 4)
        self.assertEqual(data["tiers"][0]["node"], "unit-nas-01")
        self.assertEqual(data["tiers"][0]["path"], "/mnt/@usb/sdb/model-fleet-cold")
        self.assertTrue(any(n["id"] == "unit-mac-04" for n in data["nodes"]))
        self.assertEqual(data["total"], 2)

        code, body, _ = _http(self.base + "/api/models?q=qwen3-8b-test&limit=1")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["path"], "qwen/qwen3-8b-test")

        for bad in ("limit=0", "limit=abc", "offset=-1", "sort=bogus", "q=" + "x" * 201):
            code, body, _ = _http(self.base + "/api/models?" + bad)
            self.assertEqual(code, 400, bad)
            self.assertEqual(json.loads(body)["error"]["code"], "INVALID_QUERY")

        ssot = self.tmp / "fleet-ops" / "tools" / "model_fleet" / "ssot" / "models-inventory.yaml"
        ssot.unlink()
        code, body, _ = _http(self.base + "/api/models")
        self.assertEqual(code, 503)
        self.assertEqual(json.loads(body)["error"]["code"], "DATA_SOURCE_UNAVAILABLE")

    def test_api_system_and_status_extension(self):
        self._seed_archive()
        self._seed_models()
        code, body, _ = _http(self.base + "/api/system")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        for key in ("service", "agents", "data_sources", "checks", "security"):
            self.assertIn(key, data)
        self.assertEqual(data["service"]["name"], "doc-backup")
        for check in data["checks"]:
            self.assertIn("checked_at", check)
            self.assertIn("source", check)
        self.assertTrue(data["security"]["token_configured"])
        self.assertIn(data["security"]["public_exposure"], ("unknown", True, False))
        self.assertTrue(data["security"]["assets_self_contained"])

        code, body, _ = _http(self.base + "/api/status")
        status = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual([j["name"] for j in status["jobs"]], ["alpha", "beta"])
        self.assertEqual(status["archives"]["status"], "ok")
        self.assertEqual(status["archives"]["files"], 3)
        self.assertEqual(status["models"]["status"], "ok")
        self.assertEqual(status["models"]["count"], 2)

    def test_version_reported_in_system_status_header_and_page(self):
        self.assertEqual(doc_backup.VERSION, "2.0.0")
        self.assertEqual(doc_backup.load_config(str(self.cfg_path))["server"]["version"],
                         doc_backup.VERSION)
        code, body, headers = _http(self.base + "/api/system")
        self.assertEqual(code, 200)
        sys_data = json.loads(body)
        self.assertEqual(sys_data["service"]["version"], doc_backup.VERSION)

        code, body, headers = _http(self.base + "/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["version"], doc_backup.VERSION)
        self.assertIn(f"doc-backup/{doc_backup.VERSION}", headers.get("Server", ""))

        code, html, _ = _http(self.base + "/system")
        self.assertEqual(code, 200)
        self.assertIn("2.0.0", html)
        self.assertIn("版本", html)

    def test_pages_navigation_security_and_no_external_urls(self):
        self._seed_archive()
        self._seed_models()
        expected = {"总览": "/", "备份任务": "/jobs", "归档库": "/archives",
                    "模型库": "/models", "系统": "/system"}
        for label, path in expected.items():
            code, html, headers = _http(self.base + path)
            self.assertEqual(code, 200, path)
            self.assertIn("text/html", headers.get("Content-Type", ""))
            self.assertIn("Content-Security-Policy", headers)
            self.assertIn("nosniff", headers.get("X-Content-Type-Options", ""))
            self.assertNotIn(self.token, html)
            self.assertNotIn("Bearer ", html)
            self.assertNotIn("http://", html)
            self.assertNotIn("https://", html)
            self.assertNotIn("cdn.", html)
            for nav in expected:
                self.assertIn(nav, html, path)

        code, body, headers = _http(self.base + "/archives/INDEX.md")
        self.assertEqual(code, 200)
        self.assertIn("text/markdown", headers.get("Content-Type", ""))
        self.assertIn("归档索引", body)

        # 归档索引缺失时页面仍 200 降级，不抛 500
        (self.state_dir / "archive-index.jsonl").unlink()
        code, html, _ = _http(self.base + "/archives")
        self.assertEqual(code, 200)
        self.assertIn("DATA_SOURCE_UNAVAILABLE", html)
        code, html, _ = _http(self.base + "/")
        self.assertEqual(code, 200)

    def test_html_escaping_and_get_no_side_effects(self):
        self._seed_archive([
            {"path": "agent-sessions-20261217/claude/<script>alert(1)</script>.jsonl",
             "bytes": 12, "mtime": "2026-12-17T10:00:00Z", "sha256": "d" * 64},
        ])
        self._seed_models()
        state_path = self.state_dir / "state.json"
        code, html, _ = _http(self.base + "/archives")
        self.assertEqual(code, 200)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        for path in ("/api/status", "/api/jobs", "/api/archives", "/api/models", "/api/system",
                     "/", "/jobs", "/archives", "/models", "/system"):
            code, _, _ = _http(self.base + path)
            self.assertEqual(code, 200, path)
        self.assertFalse(state_path.exists())
        self.assertEqual(self.spawned, [])


    def test_audit_post_outcomes_and_read(self):
        # 401 不写审计；读接口无记录时明确 available=false。
        code, _, _ = _http(self.base + "/api/v1/run", method="POST", body=b'{"job":"alpha"}')
        self.assertEqual(code, 401)
        code, body, _ = _http(self.base + "/api/audit")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertFalse(data["available"])
        self.assertEqual(data["items"], [])
        code, body, _ = _http(self.base + "/api/audit?limit=0")
        self.assertEqual(code, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "INVALID_QUERY")

        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                   "X-Request-Id": "req-test-1"}
        code, _, _ = _http(self.base + "/api/v1/run", method="POST", headers=headers,
                           body=b"{bad")
        self.assertEqual(code, 400)
        code, _, _ = _http(self.base + "/api/v1/run", method="POST", headers=headers,
                           body=b'{"job":"nope"}')
        self.assertEqual(code, 404)
        code, _, _ = _http(self.base + "/api/v1/run", method="POST", headers=headers,
                           body=b'{"job":"alpha"}')
        self.assertEqual(code, 202)
        self._set_state({"alpha": {"status": "running"}})
        code, _, _ = _http(self.base + "/api/v1/run", method="POST", headers=headers,
                           body=b'{"job":"alpha"}')
        self.assertEqual(code, 409)

        code, body, _ = _http(self.base + "/api/audit?limit=3")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertTrue(data["available"])
        self.assertEqual(data["total"], 4)
        self.assertEqual([x["result"] for x in data["items"]], ["conflict", "accepted", "unknown_job"])
        self.assertTrue(all("token" not in json.dumps(x) and self.token not in json.dumps(x) for x in data["items"]))
        self.assertEqual(data["items"][1]["job"], "alpha")

    def test_snapshot_state_history_written_sorted_and_paged(self):
        job = {"dest": "unit-nas-01:/tmp/backups/alpha", "keep": 2}
        for ts in ("20261215T010000Z", "20261217T010000Z", "20261216T010000Z"):
            doc_backup.record_snapshot_state(self.state_dir, "alpha", job, {
                "status": "ok", "snapshot": ts, "duration_s": 2, "error": None})
        state = doc_backup.load_state(self.state_dir)
        rows = state["jobs"]["alpha"]["snapshots"]
        self.assertEqual([r["ts"] for r in rows], ["20261217T010000Z", "20261216T010000Z", "20261215T010000Z"])
        self.assertEqual(rows[0]["path"], "/tmp/backups/alpha/snapshots/20261217T010000Z/")
        code, body, _ = _http(self.base + "/api/jobs/alpha/snapshots?limit=1&page=2")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertTrue(data["history_available"])
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["page"], 2)
        self.assertEqual(data["snapshots"][0]["ts"], "20261216T010000Z")
        code, body, _ = _http(self.base + "/jobs")
        self.assertEqual(code, 200)
        self.assertIn("快照历史", body)
        self.assertIn("20261217T010000Z", body)

    def test_archive_paging_sort_and_page_param_validation(self):
        entries = [
            {"path": "agent-sessions-20261217/a.jsonl", "bytes": 100, "mtime": "2026-12-17T10:00:00Z", "sha256": "a" * 64},
            {"path": "sessions-bulk-20261217/b.zst", "bytes": 300, "mtime": "2026-12-17T11:00:00Z", "sha256": "b" * 64},
            {"path": "model-fleet-20261217/c.tar", "bytes": 200, "mtime": "2026-12-17T12:00:00Z", "sha256": "c" * 64},
            {"path": "model-fleet-20261217/d.bin", "bytes": 50, "mtime": "2026-12-17T13:00:00Z", "sha256": "d" * 64},
        ]
        self._seed_archive(entries)
        code, body, _ = _http(self.base + "/api/archives?limit=2&page=1&sort=size:desc")
        p1 = json.loads(body)
        code, body, _ = _http(self.base + "/api/archives?limit=2&page=2&sort=size:desc")
        p2 = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(p1["page"], 1)
        self.assertEqual(p2["page"], 2)
        self.assertEqual(p1["total"], 4)
        ids = [x["id"] for x in p1["items"]] + [x["id"] for x in p2["items"]]
        self.assertEqual(len(ids), 4)
        self.assertEqual(len(set(ids)), 4)
        self.assertEqual([x["size_bytes"] for x in p1["items"]], [300, 200])
        code, body, _ = _http(self.base + "/api/archives?category=codex_session&sort=bytes&order=asc")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual([x["size_bytes"] for x in data["items"]], [300])
        for bad in ("page=0", "page=abc", "sort=bogus:dir", "order=bogus"):
            code, body, _ = _http(self.base + "/api/archives?" + bad)
            self.assertEqual(code, 400, bad)
            self.assertEqual(json.loads(body)["error"]["code"], "INVALID_QUERY")
        code, body, _ = _http(self.base + "/archives?category=model_archive&sort=size:desc&page=1&limit=1")
        self.assertEqual(code, 200)
        self.assertIn("page=2", body)
        self.assertIn("sort=size", body)

    def test_models_stale_health_tiers_capacity_and_detail(self):
        self._seed_models()
        repo = self.tmp / "fleet-ops"
        health = repo / "evidence" / "model-fleet" / "health-20261215T132659Z.json"
        health.parent.mkdir(parents=True, exist_ok=True)
        health.write_text((health.parent / "health-20261217T132659Z.json").read_text(encoding="utf-8"), encoding="utf-8")
        (health.parent / "health-20261217T132659Z.json").unlink()
        code, body, _ = _http(self.base + "/api/models?limit=1&page=2&sort=size:desc")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(data["page"], 2)
        self.assertEqual(data["summary"]["health_freshness"], "stale")
        self.assertTrue(data["tiers"])
        self.assertIn("size_bytes", data["tiers"][0])
        self.assertIn("notes", data["items"][0])
        for bad in ("page=0", "page=abc", "sort=badfield", "order=up"):
            code, body, _ = _http(self.base + "/api/models?" + bad)
            self.assertEqual(code, 400, bad)
        code, body, _ = _http(self.base + "/models?sort=name&tier=cold_nas")
        self.assertEqual(code, 200)
        self.assertIn("查看详情", body)
        self.assertIn("模型健康快照已过期", body)

    def test_models_without_health_snapshot_is_unknown(self):
        self._seed_models()
        for f in (self.tmp / "fleet-ops" / "evidence" / "model-fleet").glob("health-*.json"):
            f.unlink()
        code, body, _ = _http(self.base + "/api/models")
        data = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(data["summary"]["health_freshness"], "unknown")
        self.assertTrue(all(n["status"] == "unknown" for n in data["nodes"]))
        code, body, _ = _http(self.base + "/models")
        self.assertEqual(code, 200)
        self.assertIn("unknown", body)

    def test_system_checks_capacity_cache_and_audit_section(self):
        self._seed_archive()
        self._seed_models()
        code, body, _ = _http(self.base + "/api/system")
        data = json.loads(body)
        self.assertEqual(code, 200)
        ids = {c["id"] for c in data["checks"]}
        for required in ("service-health", "backup-freshness", "archive-index", "model-inventory", "model-health", "nas-capacity"):
            self.assertIn(required, ids)
        for c in data["checks"]:
            for key in ("id", "status", "message", "checked_at", "source"):
                self.assertIn(key, c)
        self.assertFalse(data["capacity"]["nas"]["available"])
        self.assertTrue(all(r["status"] == "unknown" for r in data["capacity"]["nas"]["roots"]))
        self.assertIn("age=", next(c["message"] for c in data["checks"] if c["id"] == "archive-index"))
        self.assertFalse(data["audit"]["available"])
        code, body, _ = _http(self.base + "/system")
        self.assertEqual(code, 200)
        self.assertIn("NAS 容量", body)
        self.assertIn("最近审计", body)

        (self.state_dir / "capacity.json").write_text(json.dumps({
            "source": "unit-nas-01", "generated_at": self._now(),
            "roots": [{"name": "archive", "path": "/home/xiamingxing/backups/archive",
                       "status": "ok", "size_bytes": 2048, "size_display": "2K"}],
        }), encoding="utf-8")
        code, body, _ = _http(self.base + "/api/system")
        data = json.loads(body)
        self.assertTrue(data["capacity"]["nas"]["available"])
        root = next(r for r in data["capacity"]["nas"]["roots"] if r["name"] == "archive")
        self.assertEqual(root["size_bytes"], 2048)
        self.assertEqual(next(r for r in data["capacity"]["nas"]["roots"] if r["name"] == "office")["status"], "unknown")

    def test_system_fixture_backup_timeout_index_missing_model_stale(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
        self._set_state({
            "alpha": {"status": "ok", "last_run": old},
            "beta": {"status": "ok", "last_run": old},
        })
        self._seed_models()
        repo = self.tmp / "fleet-ops"
        health = repo / "evidence" / "model-fleet" / "health-20261215T132659Z.json"
        health.parent.mkdir(parents=True, exist_ok=True)
        (health.parent / "health-20261217T132659Z.json").rename(health)
        code, body, _ = _http(self.base + "/api/system")
        self.assertEqual(code, 200)
        data = json.loads(body)
        checks = {c["id"]: c for c in data["checks"]}
        self.assertEqual(checks["backup-freshness"]["status"], "degraded")
        self.assertIn("需要关注", checks["backup-freshness"]["message"])
        self.assertEqual(checks["archive-index"]["status"], "unknown")
        self.assertIn("归档索引不可用", checks["archive-index"]["message"])
        self.assertEqual(checks["model-health"]["status"], "degraded")
        self.assertNotEqual(checks["backup-freshness"]["status"], "ok")
        code, body, _ = _http(self.base + "/system")
        self.assertEqual(code, 200)
        self.assertIn('data-status="degraded">降级</span>', body)
        self.assertIn('data-status="unknown">未知</span>', body)
        self.assertIn("归档索引不可用", body)

    def test_archive_verify_parse_load_and_api(self):
        arch = doc_backup.archive_mod
        lines = [
            "sessions-bulk/ok.jsonl.zst: OK",
            "sessions-bulk/bad.jsonl.zst: FAILED",
            "sessions-bulk/miss.jsonl.zst: FAILED open or read",
            "sha256sum: sessions-bulk/none.jsonl.zst: No such file or directory",
            "sha256sum: WARNING: 2 computed checksums did NOT match",
            "noise line without status",
        ]
        parsed = [arch.classify_verify_line(x) for x in lines]
        self.assertEqual(parsed, [
            ("ok", "sessions-bulk/ok.jsonl.zst"),
            ("failed", "sessions-bulk/bad.jsonl.zst"),
            ("missing", "sessions-bulk/miss.jsonl.zst"),
            ("missing", "sessions-bulk/none.jsonl.zst"),
            None, None,
        ])
        summary = arch.summarize_verify_lines(lines)
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["missing"], 2)
        self.assertEqual(len(summary["failures"]), 3)
        self.assertEqual({f["reason"] for f in summary["failures"]}, {"failed", "missing"})

        code, body, _ = _http(self.base + "/api/archives/verify")
        self.assertEqual(code, 200)
        first = json.loads(body)
        self.assertIs(first["ok"], True)
        self.assertFalse(first["available"])
        missing = arch.load_archive_verify(self.cfg, self.state_dir)
        self.assertTrue(missing["ok"])
        self.assertFalse(missing["available"])
        self.assertIn("message", missing)

        verify_file, max_age = arch.verify_path(self.cfg, self.state_dir)
        self.assertEqual(max_age, 168.0)
        verify_file.write_text("{bad json", encoding="utf-8")
        broken = arch.load_archive_verify(self.cfg, self.state_dir)
        self.assertFalse(broken["available"])
        self.assertIn("error", broken)

        row = {
            "status": "completed", "started_at": self._now(), "finished_at": self._now(),
            "duration_s": 1.2, "total": 4, "ok": 3, "failed": 1, "missing": 0,
            "ok_boolean": False, "sha256sums_sha256": "d" * 64,
            "failures": [{"path": "x", "reason": "failed"}], "error": None,
        }
        verify_file.write_text(json.dumps(row), encoding="utf-8")
        loaded = arch.load_archive_verify(self.cfg, self.state_dir)
        self.assertIs(loaded["ok"], True)
        self.assertTrue(loaded["available"])
        self.assertEqual(loaded["failed"], 1)
        self.assertEqual(loaded["ok_count"], 3)
        code, body, _ = _http(self.base + "/api/archives/verify")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["total"], 4)
        self.assertEqual(payload["ok_count"], 3)

    def test_system_archive_integrity_states_and_page(self):
        arch = doc_backup.archive_mod
        self._seed_models()
        verify_file, _ = arch.verify_path(self.cfg, self.state_dir)
        # 无记录：unknown，绝不当作 ok。
        system = json.loads(_http(self.base + "/api/system")[1])
        chk = {c["id"]: c for c in system["checks"]}["archive-integrity"]
        self.assertEqual(chk["status"], "unknown")
        self.assertEqual(chk["source"], "archive-verify.json")
        self.assertIn("尚无", chk["message"])
        code, page, _ = _http(self.base + "/system")
        self.assertEqual(code, 200)
        self.assertIn("归档一致性校验", page)
        self.assertIn("archive-integrity", page)

        def _verify(status="completed", ok=True, failed=0, missing=0, *, age_h=0.1, running=False):
            if running:
                row = {"status": "running", "started_at": self._now(), "total": 5,
                       "ok": 2, "failed": 0, "missing": 0}
            else:
                finished = (datetime.now(timezone.utc) - timedelta(hours=age_h)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")
                row = {"status": status, "started_at": finished, "finished_at": finished,
                       "duration_s": 2.0, "total": 4, "ok": 4 - failed - missing,
                       "failed": failed, "missing": missing,
                       "ok_boolean": bool(ok and failed == 0 and missing == 0),
                       "sha256sums_sha256": "e" * 64, "failures": [], "error": None}
            verify_file.write_text(json.dumps(row), encoding="utf-8")

        _verify(age_h=0.1)
        chk = {c["id"]: c for c in json.loads(_http(self.base + "/api/system")[1])["checks"]}["archive-integrity"]
        self.assertEqual(chk["status"], "ok")
        self.assertIn("age=", chk["message"])
        self.assertIn("max=", chk["message"])

        _verify(age_h=200)
        chk = {c["id"]: c for c in json.loads(_http(self.base + "/api/system")[1])["checks"]}["archive-integrity"]
        self.assertEqual(chk["status"], "unknown")
        self.assertIn("max_age", chk["message"])

        verify_file.write_text(json.dumps({
            "status": "completed", "started_at": "bad", "finished_at": "bad",
            "total": 1, "ok": 1, "failed": 0, "missing": 0, "ok_boolean": True,
        }), encoding="utf-8")
        chk = {c["id"]: c for c in json.loads(_http(self.base + "/api/system")[1])["checks"]}["archive-integrity"]
        self.assertEqual(chk["status"], "unknown")
        self.assertIn("时间不可解析", chk["message"])

        _verify(failed=1, ok=False)
        chk = {c["id"]: c for c in json.loads(_http(self.base + "/api/system")[1])["checks"]}["archive-integrity"]
        self.assertEqual(chk["status"], "fail")
        self.assertIn("failed=1", chk["message"])

        _verify(running=True)
        chk = {c["id"]: c for c in json.loads(_http(self.base + "/api/system")[1])["checks"]}["archive-integrity"]
        self.assertEqual(chk["status"], "unknown")
        self.assertIn("校验进行中", chk["message"])
        data = json.loads(_http(self.base + "/api/system")[1])
        self.assertTrue(data["archive_verify"]["available"])
        self.assertEqual(data["archive_verify"]["status"], "running")

    def test_archive_verify_streaming_interrupt_writes_partial_state(self):
        arch = doc_backup.archive_mod
        verify_file, _ = arch.verify_path(self.cfg, self.state_dir)

        class FakeStdout:
            def __init__(self):
                self._i = 0

            def __iter__(self):
                return self

            def __next__(self):
                if self._i == 0:
                    self._i += 1
                    return "sessions-bulk/part.jsonl.zst: OK\n"
                raise KeyboardInterrupt()

        class FakeProc:
            def __init__(self):
                self.stdout = FakeStdout()
                self.stderr = io.StringIO("")
                self.terminated = False

            def poll(self):
                return None if not self.terminated else 0

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

        proc = FakeProc()
        fake_hash = SimpleNamespace(
            returncode=0, stdout="a" * 64 + "  /home/xiamingxing/backups/archive/sha256sums.txt\n",
            stderr="")
        with mock.patch.object(arch.subprocess, "run", return_value=fake_hash), \
             mock.patch.object(arch.subprocess, "Popen", return_value=proc):
            row = arch.verify_archive(self.cfg, self.state_dir)
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["ok"], 1)
        self.assertEqual(row["total"], 1)
        self.assertFalse(row["ok_boolean"])
        self.assertTrue(proc.terminated)
        self.assertIn("interrupted", row["error"])
        on_disk = json.loads(verify_file.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["status"], "interrupted")
        self.assertEqual(on_disk["sha256sums_sha256"], "a" * 64)

    def test_stale_running_state_normalized_for_reads_and_post_unblocks(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self._set_state({
            "alpha": {"status": "running", "started_at": old, "last_run": old,
                      "finished_at": None, "snapshot": None, "duration_s": None, "error": None},
            "beta": {"status": "ok", "last_run": self._now()},
        })
        raw_before = (self.state_dir / "state.json").read_text(encoding="utf-8")

        code, body, _ = _http(self.base + "/api/jobs?job=alpha")
        self.assertEqual(code, 200)
        row = json.loads(body)["jobs"][0]["last_run"]
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["error"], "interrupted: run agent paused / process gone")
        self.assertEqual(row["started_at"], old)
        self.assertIsNotNone(row["finished_at"])

        code, html, _ = _http(self.base + "/jobs")
        self.assertEqual(code, 200)
        self.assertIn("已中断", html)
        code, body, _ = _http(self.base + "/healthz")
        self.assertEqual(code, 503)
        self.assertEqual([x["job"] for x in json.loads(body)["failing"]], ["alpha"])
        # GET 只做内存归一化，不改写 state.json。
        self.assertEqual((self.state_dir / "state.json").read_text(encoding="utf-8"), raw_before)

        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        code, body, _ = _http(self.base + "/api/v1/run", method="POST", headers=headers,
                              body=b'{"job":"alpha"}')
        self.assertEqual(code, 202)
        saved = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        alpha = saved["jobs"]["alpha"]
        self.assertEqual(alpha["status"], "interrupted")
        self.assertEqual(alpha["error"], "interrupted: run agent paused / process gone")
        self.assertEqual(alpha["started_at"], old)

class StaleRunningTest(unittest.TestCase):
    def _state(self, sd: Path, jobs: dict) -> None:
        (sd / "state.json").write_text(json.dumps({"jobs": jobs}, ensure_ascii=False), encoding="utf-8")

    def test_normalize_stale_running_without_lock_and_persist_reconcile(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            self._state(sd, {"ai-history": {
                "status": "running", "started_at": old, "last_run": old, "finished_at": None,
                "snapshot": "20261218T040821Z", "duration_s": None, "error": None}})
            raw_before = (sd / "state.json").read_text(encoding="utf-8")
            view = doc_backup.load_state(sd)
            row = view["jobs"]["ai-history"]
            self.assertEqual(row["status"], "interrupted")
            self.assertEqual(row["error"], "interrupted: run agent paused / process gone")
            self.assertEqual(row["started_at"], old)
            self.assertEqual(row["snapshot"], "20261218T040821Z")
            self.assertIsNotNone(row["finished_at"])
            self.assertGreaterEqual(row["duration_s"], 3599)
            self.assertEqual((sd / "state.json").read_text(encoding="utf-8"), raw_before)
            changed = doc_backup.reconcile_stale_running(sd)
            self.assertEqual(changed, ["ai-history"])
            saved = json.loads((sd / "state.json").read_text(encoding="utf-8"))["jobs"]["ai-history"]
            self.assertEqual(saved["status"], "interrupted")
            self.assertEqual(saved["error"], "interrupted: run agent paused / process gone")
            self.assertEqual(saved["snapshot"], "20261218T040821Z")

    def test_running_not_normalized_when_fresh_locked_or_unparseable(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            fresh = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
            self._state(sd, {"fresh": {"status": "running", "started_at": fresh}})
            self.assertEqual(doc_backup.load_state(sd)["jobs"]["fresh"]["status"], "running")
            self._state(sd, {"notime": {"status": "running"}})
            self.assertEqual(doc_backup.load_state(sd)["jobs"]["notime"]["status"], "running")
            old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
            self._state(sd, {"locked": {"status": "running", "started_at": old}})
            lock = doc_backup.RunLock(sd)
            self.assertTrue(lock.acquire())
            try:
                self.assertEqual(doc_backup.load_state(sd)["jobs"]["locked"]["status"], "running")
                self.assertEqual(doc_backup.reconcile_stale_running(sd), [])
            finally:
                lock.release()
            self.assertEqual(doc_backup.load_state(sd)["jobs"]["locked"]["status"], "interrupted")

    def test_plan_retention_and_remote_list_ignore_incomplete_marker(self):
        keep, drop = doc_backup.plan_retention(
            ["20260101T000000Z", "20260102T000000Z",
             "20261221T045039Z.INCOMPLETE-aborted"], 1)
        self.assertEqual(keep, ["20260102T000000Z"])
        self.assertEqual(drop, ["20260101T000000Z"])
        self.assertFalse(doc_backup.is_valid_snapshot_name("20261221T045039Z.INCOMPLETE-aborted"))
        self.assertTrue(doc_backup.is_valid_snapshot_name("20261221T045039Z"))
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            snaps = base / "snapshots"
            snaps.mkdir()
            for name in ("20261221T045039Z.INCOMPLETE-aborted", "20261218T040821Z"):
                (snaps / name).mkdir()
            self.assertEqual(doc_backup.remote_list_snapshots(None, str(base)),
                             ["20261218T040821Z"])

class DatalessRaceTest(unittest.TestCase):
    def test_parse_edeadlk_stderr_paths_with_spaces_and_quotes(self):
        stderr = (
            'rsync: [sender] read errors mapping "/tmp/a b/中文.pdf": Resource deadlock avoided (11)\n'
            'rsync: [sender] read errors mapping "/tmp/a b/"q".txt": Resource deadlock avoided (11)\n'
            'ERROR: 第2章 failed verification -- update discarded.\n'
            'rsync error: some files/attrs were not transferred (see previous errors) (code 23) at main.c(1416) [sender=3.5.2]\n'
        )
        paths = doc_backup.parse_edeadlk_stderr(stderr, 23)
        self.assertEqual(paths, ["/tmp/a b/中文.pdf", '/tmp/a b/"q".txt'])
        self.assertIsNone(doc_backup.parse_edeadlk_stderr(stderr, 10))
        # 截断行被忽略，其它完整 EDEADLK 行仍可重试
        truncated = (
            'rsync: [sender] read errors mapping "/tmp/ok": Resource deadlock avoided (11)\n'
            'rsync: [sender] read errors mapping "/tmp/trunc'
        )
        self.assertEqual(doc_backup.parse_edeadlk_stderr(truncated, 23), ["/tmp/ok"])
        self.assertIsNone(doc_backup.parse_edeadlk_stderr(
            'rsync: [sender] read errors mapping "/tmp/trunc', 23))
        # 完整的非 EDEADLK mapping 错误不得重试
        self.assertIsNone(doc_backup.parse_edeadlk_stderr(
            'rsync: [sender] read errors mapping "/tmp/x": Permission denied (13)\n', 23))

    def test_rsync_source_retries_after_adding_dataless_excludes(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "Documents"
            src.mkdir()
            excl = tmp / "Documents.exclude"
            excl.write_text(".DS_Store\n", encoding="utf-8")
            logger = doc_backup.RunLogger(tmp / "state")
            bad_path = src / "sub" / "fresh file.pdf"
            first = subprocess.CompletedProcess(
                [], 23, "",
                f'rsync: [sender] read errors mapping "{bad_path}": Resource deadlock avoided (11)\n'
                'rsync error: some files/attrs were not transferred (see previous errors) (code 23) at main.c(1338) [sender=3.5.2]\n',
            )
            ok = subprocess.CompletedProcess([], 0, "", "")
            with mock.patch.object(doc_backup, "run_cmd", side_effect=[first, ok]) as m:
                rc, race = doc_backup.rsync_source(
                    src, "Documents", None, "/backup", "20261216T000000Z",
                    "20261215T000000Z", excl, logger, "documents")
            self.assertEqual((rc, race), (0, 1))
            self.assertEqual(m.call_count, 2)
            self.assertEqual(m.call_args_list[0].args[0], m.call_args_list[1].args[0])
            self.assertTrue(any("--link-dest=/backup/snapshots/20261215T000000Z/Documents"
                                in c for c in m.call_args_list[0].args[0]))
            self.assertIn("/sub/fresh file.pdf", excl.read_text(encoding="utf-8").splitlines())
            self.assertTrue(any("rsync 遇到 dataless 竞态 1 个路径" in line
                                for line in logger.tail))

    def test_rsync_source_non_edeadlk_fails_without_retry(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "Documents"
            src.mkdir()
            excl = tmp / "Documents.exclude"
            excl.write_text(".DS_Store\n", encoding="utf-8")
            logger = doc_backup.RunLogger(tmp / "state")
            err = subprocess.CompletedProcess(
                [], 23, "",
                'rsync: [sender] read errors mapping "/tmp/x": Permission denied (13)\n'
                'rsync error: some files/attrs were not transferred (see previous errors) (code 23) at main.c(1338) [sender=3.5.2]\n',
            )
            with mock.patch.object(doc_backup, "run_cmd", return_value=err) as m:
                rc, race = doc_backup.rsync_source(
                    src, "Documents", None, "/backup", "20261216T000000Z",
                    None, excl, logger, "documents")
            self.assertEqual((rc, race), (23, 0))
            self.assertEqual(m.call_count, 1)
            self.assertEqual(excl.read_text(encoding="utf-8"), ".DS_Store\n")
            self.assertTrue(any("rsync 失败" in line for line in logger.tail))


class StateTest(unittest.TestCase):
    def test_update_job_state_atomic_merge(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            doc_backup.update_job_state(sd, "a", {"status": "running", "exit": None})
            doc_backup.update_job_state(sd, "a", {"status": "ok", "exit": 0})
            state = doc_backup.load_state(sd)
            self.assertEqual(state["jobs"]["a"], {"status": "ok", "exit": 0})




class FailedSnapshotCleanupTest(unittest.TestCase):
    def test_failed_run_job_removes_incomplete_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "src"
            src.mkdir()
            (src / "a.txt").write_text("x", encoding="utf-8")
            base = tmp / "dest"
            state_dir = tmp / "state"
            job = {
                "name": "documents",
                "sources": [str(src)],
                "dest": str(base),
                "keep": 2,
                "min_age_seconds": 0,
            }
            logger = doc_backup.RunLogger(state_dir / "run.log")
            with mock.patch.object(doc_backup, "rsync_source", return_value=(10, 0)):
                result = doc_backup.run_job(job, state_dir, logger)
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["exit"], 10)
            snaps = base / "snapshots"
            self.assertFalse(snaps.exists() and any(p.is_dir() for p in snaps.iterdir()))

    def test_transient_rsync_failure_retries_once(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "src"; src.mkdir(); (src / "a.txt").write_text("x", encoding="utf-8")
            base = tmp / "dest"; state_dir = tmp / "state"
            job = {"name": "documents", "sources": [str(src)], "dest": str(base), "keep": 2, "min_age_seconds": 0}
            logger = doc_backup.RunLogger(state_dir / "run.log")
            with mock.patch.object(doc_backup, "rsync_source", side_effect=[(10, 0), (0, 0)]) as m, \
                 mock.patch.object(doc_backup.time, "sleep"):
                result = doc_backup.run_job(job, state_dir, logger)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(m.call_count, 2)

if __name__ == "__main__":
    unittest.main()
