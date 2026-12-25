import gzip
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
