import gzip
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import rotate_logs  # noqa: E402


class RotateTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def test_small_file_untouched(self):
        f = self.d / "a.log"
        f.write_text("x" * 10)
        self.assertFalse(rotate_logs.rotate(f, 100, 3))
        self.assertEqual(f.read_text(), "x" * 10)

    def test_rotation_preserves_content_and_truncates_in_place(self):
        f = self.d / "a.log"
        f.write_text("hello\n" * 100)
        inode = f.stat().st_ino
        self.assertTrue(rotate_logs.rotate(f, 100, 3))
        self.assertEqual(f.stat().st_size, 0)
        self.assertEqual(f.stat().st_ino, inode)  # copytruncate:同一个文件
        self.assertEqual(gzip.open(self.d / "a.log.1.gz").read().decode(), "hello\n" * 100)

    def test_keep_limit_drops_oldest(self):
        f = self.d / "a.log"
        for n in range(5):
            f.write_text(f"gen{n}\n" * 50)
            rotate_logs.rotate(f, 10, 3)
        names = sorted(p.name for p in self.d.glob("a.log.*"))
        self.assertEqual(names, ["a.log.1.gz", "a.log.2.gz", "a.log.3.gz"])
        self.assertIn("gen4", gzip.open(self.d / "a.log.1.gz").read().decode())
        self.assertIn("gen2", gzip.open(self.d / "a.log.3.gz").read().decode())

    def test_targets_filters_host_and_skips_archives(self):
        (self.d / "x.log").write_text("1")
        (self.d / "x.log.1.gz").write_text("1")
        entries = [{"host": "me", "paths": [f"{self.d}/*.log*"]}, {"host": "other", "paths": [f"{self.d}/*"]}]
        got = [p.name for p in rotate_logs.targets(entries, "me")]
        self.assertEqual(got, ["x.log"])

    def test_target_specs_honors_per_entry_limits(self):
        (self.d / "large.log").write_text("x" * 2048)
        entries = [
            {"host": "me", "paths": [f"{self.d}/*.log"], "max_mb": 50, "keep": 7},
            {"host": "me", "paths": [f"{self.d}/*.log"], "max_mb": 1, "keep": 2},
        ]
        specs = rotate_logs.target_specs(entries, "me", {"max_mb": 5, "keep": 3})
        self.assertEqual([(p.name, limit, keep) for p, limit, keep in specs], [
            ("large.log", 50 * 1024 * 1024, 7),
            ("large.log", 1024 * 1024, 2),
        ])

    def test_target_specs_rejects_invalid_keep(self):
        entries = [{"host": "me", "paths": [f"{self.d}/*.log"], "keep": 0}]
        with self.assertRaises(ValueError):
            rotate_logs.target_specs(entries, "me")



    def test_unit_mac03_declares_state_and_log_rotation(self):
        import tomllib
        root = Path(__file__).resolve().parent.parent
        cfg = tomllib.loads((root / "config" / "logs.toml").read_text(encoding="utf-8"))
        entries = [e for e in cfg["log"] if e.get("host") == "unit-mac-03" and "paths" in e]
        all_paths = [pat for e in entries for pat in e["paths"]]
        for required in [
            "~/.local/state/fleet-ops/events.jsonl",
            "~/.local/state/fleet-ops/history.jsonl",
            "~/.local/state/fleet-ops/jobs.jsonl",
            "~/.local/state/fleet-ops/jobs-all.jsonl",
            "~/Library/Logs/fleet-ops/*.log",
            "~/Library/Logs/omlxc/daemon-error.log",
            "~/Library/Logs/ollama-launchd.log",
        ]:
            self.assertIn(required, all_paths)
        for e in entries:
            self.assertLessEqual(float(e.get("max_mb", 5)), 20.0)

    def test_logrotate_runner_is_executable_for_cron_and_launchd(self):
        import os
        runner = Path(__file__).resolve().parent.parent / "tools" / "run-rotate-logs.sh"
        self.assertTrue(os.access(runner, os.X_OK), "run-rotate-logs.sh 必须带可执行位(100755)，cron/plist 直接执行它")

if __name__ == "__main__":
    unittest.main()


class RotateConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def test_tmp_files_cleaned_after_rotations(self):
        f = self.d / "big.log"
        f.write_text("abc\n" * 100)
        self.assertTrue(rotate_logs.rotate(f, 10, 2))
        self.assertEqual(list(self.d.glob("*.tmp")), [], "成功轮转后不得残留 .tmp 文件")

    def test_locked_second_instance_skips_cleanly_without_running(self):
        import fcntl
        from unittest import mock
        lock_file = self.d / "rotate.lock"
        with mock.patch.dict("os.environ", {"FLEET_ROTATE_LOCK": str(lock_file)}), \
                mock.patch.object(rotate_logs, "_run", return_value=0) as run_mock:
            with open(lock_file, "w") as holder:
                fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
                with mock.patch("sys.argv", ["rotate_logs.py"]):
                    rc_busy = rotate_logs.main()
                self.assertEqual(rc_busy, 0, "有实例持锁时并发触发应返回 0 安全跳过而非报错")
                self.assertFalse(run_mock.called, "持锁时不得执行 _run")
            # 锁释放后再次调用应真正执行
            with mock.patch("sys.argv", ["rotate_logs.py"]):
                rc_free = rotate_logs.main()
            self.assertEqual(rc_free, 0)
            self.assertTrue(run_mock.called)
