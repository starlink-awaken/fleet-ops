"""deploy/monitoring-scripts/ 现役告警/备份脚本快照的完整性契约测试。"""
import ast
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "deploy" / "monitoring-scripts"


class MonitoringScriptsSnapshotTests(unittest.TestCase):
    def test_manifest_hashes_and_syntax_match_snapshots(self):
        manifest = json.loads((DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("schema"), 1)
        items = manifest.get("scripts") or []
        self.assertGreaterEqual(len(items), 6)
        names = [x["file"] for x in items]
        self.assertEqual(len(names), len(set(names)))
        for item in items:
            p = DIR / item["file"]
            self.assertTrue(p.is_file(), f"缺少快照文件 {item['file']}")
            raw = p.read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), item["sha256"], item["file"])
            if p.suffix == ".py":
                ast.parse(raw.decode("utf-8"))
            elif p.suffix == ".sh":
                r = subprocess.run(["bash", "-n"], input=raw, capture_output=True,
                                   timeout=10, check=False)
                self.assertEqual(r.returncode, 0, f"{item['file']} bash -n 失败")


if __name__ == "__main__":
    unittest.main()
