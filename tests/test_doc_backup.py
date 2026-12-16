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
    def test_resolve_dest_prefers_reachable_lan(self):
        job = {
            "name": "alpha",
            "dest": "unit-nas-01:/backup/alpha",
            "dest_lan": "192.168.77.235:/backup/alpha",
        }
        with mock.patch.object(doc_backup.socket, "create_connection",
                               return_value=mock.MagicMock()) as m:
            eff, label = doc_backup.resolve_job_dest(job)
        self.assertEqual(eff["dest"], "192.168.77.235:/backup/alpha")
        self.assertEqual(label, "lan(192.168.77.235)")
        self.assertEqual(job["dest"], "unit-nas-01:/backup/alpha")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(m.call_args.kwargs.get("timeout"), 5)

    def test_resolve_dest_retries_lan_probe_then_succeeds(self):
        job = {
            "name": "alpha",
            "dest": "unit-nas-01:/backup/alpha",
            "dest_lan": "192.168.77.235:/backup/alpha",
        }
        with mock.patch.object(doc_backup.socket, "create_connection",
                               side_effect=[OSError("first"), mock.MagicMock()]) as m, \
             mock.patch.object(doc_backup.time, "sleep") as sl:
            eff, label = doc_backup.resolve_job_dest(job)
        self.assertEqual(eff["dest"], "192.168.77.235:/backup/alpha")
        self.assertEqual(label, "lan(192.168.77.235)")
        self.assertEqual(m.call_count, 2)
        self.assertEqual(sl.call_count, 1)

    def test_resolve_dest_falls_back_to_tailscale_and_logs(self):
        job = {
            "name": "alpha",
            "dest": "unit-nas-01:/backup/alpha",
            "dest_lan": "192.168.77.235:/backup/alpha",
        }
        logger = mock.MagicMock()
        with mock.patch.object(doc_backup.socket, "create_connection",
                               side_effect=OSError("unreachable")) as m, \
             mock.patch.object(doc_backup.time, "sleep") as sl:
            eff, label = doc_backup.resolve_job_dest(job, logger=logger)
        self.assertEqual(eff["dest"], "unit-nas-01:/backup/alpha")
        self.assertEqual(label, "tailscale(unit-nas-01)")
        self.assertEqual(m.call_count, 3)
        self.assertTrue(all(c.kwargs.get("timeout") == 5 for c in m.call_args_list))
        self.assertEqual(sl.call_count, 2)
        logger.log.assert_called_once_with(
            "LAN 探测失败（192.168.77.235:22）: unreachable，回退 tailscale")

    def test_rsync_hosts_allow_contains_source_ip_and_tailnet_ip(self):
        with mock.patch.object(doc_backup, "local_source_ip", return_value="192.168.77.2"):
            self.assertEqual(doc_backup.rsync_hosts_allow("192.168.77.235"),
                             ["192.168.77.2", "100.68.80.44"])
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
        self.assertIn("立即备份", html)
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


if __name__ == "__main__":
    unittest.main()
