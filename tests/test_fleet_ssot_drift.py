"""SSOT 双副本漂移防护测试（阶段2漏回写 51 条后加，2026-12-17）。

运行：python3 tools/.../fleet.py ssot-check 或 health 会调用 ssot_drift()。
本测试只测纯函数，不触碰真实 SSOT 文件、不发 SSH。
"""
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "model_fleet"))

import fleet  # noqa: E402

SAMPLE = """schema: 1
models:
  - path: org/model-a
    bytes: 100
    files: 3
    hosts: [unit-mac-02,unit-nas-01]
    primary: unit-mac-02
  - path: org/model-b
    bytes: 200
    files: 5
    hosts: [unit-mac-04]
    primary: unit-mac-04
"""


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


class SsotDriftTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.local = self.dir / "local.yaml"
        self.wg = self.dir / "wg.yaml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_identical_copies_ok(self):
        write(self.local, SAMPLE)
        write(self.wg, SAMPLE)
        status, diffs = fleet.ssot_drift(self.local, self.wg)
        self.assertEqual(status, "OK", diffs)
        self.assertEqual(diffs, [])

    def test_hosts_drift_detected(self):
        # 阶段2真实场景：权威副本 hosts 少了 unit-nas-01
        drifted = SAMPLE.replace(
            "hosts: [unit-mac-02,unit-nas-01]", "hosts: [unit-mac-02]")
        write(self.local, SAMPLE)
        write(self.wg, drifted)
        status, diffs = fleet.ssot_drift(self.local, self.wg)
        self.assertEqual(status, "DRIFT")
        self.assertTrue(any("hosts" in d for d in diffs), diffs)
        self.assertIn("unit-nas-01", " ".join(diffs))

    def test_bytes_drift_detected(self):
        write(self.local, SAMPLE)
        write(self.wg, SAMPLE.replace("bytes: 100", "bytes: 999"))
        status, diffs = fleet.ssot_drift(self.local, self.wg)
        self.assertEqual(status, "DRIFT")
        self.assertTrue(any("bytes" in d for d in diffs), diffs)

    def test_missing_model_detected(self):
        write(self.local, SAMPLE)
        write(self.wg, SAMPLE.replace("  - path: org/model-b\n    bytes: 200\n    files: 5\n    hosts: [unit-mac-04]\n    primary: unit-mac-04\n", ""))
        status, diffs = fleet.ssot_drift(self.local, self.wg)
        self.assertEqual(status, "DRIFT")
        self.assertTrue(any("org/model-b" in d for d in diffs), diffs)

    def test_hosts_order_insensitive(self):
        # hosts 是集合语义，顺序不同不应误报
        write(self.local, SAMPLE)
        write(self.wg, SAMPLE.replace(
            "hosts: [unit-mac-02,unit-nas-01]", "hosts: [unit-nas-01,unit-mac-02]"))
        status, diffs = fleet.ssot_drift(self.local, self.wg)
        self.assertEqual(status, "OK", diffs)

    def test_single_copy_skip(self):
        write(self.local, SAMPLE)
        status, diffs = fleet.ssot_drift(self.local, self.dir / "absent.yaml")
        self.assertEqual(status, "SKIP")
        self.assertTrue(diffs)

    def test_real_copies_currently_consistent(self):
        # 真实两副本（若都存在）应一致——防回归断言
        status, diffs = fleet.ssot_drift()
        self.assertIn(status, ("OK", "SKIP"), diffs)


if __name__ == "__main__":
    unittest.main()
