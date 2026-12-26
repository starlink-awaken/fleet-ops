"""fleet-ops 根 ssot-contract.json 的 CI 自包含回归门禁（无跨仓依赖）。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "ssot-contract.json"


class FleetSsotContractTests(unittest.TestCase):
    def test_contract_declared_canonical_paths_exist(self):
        c = json.loads(CONTRACT.read_text(encoding="utf-8"))
        for rel in c.get("canonical_paths", []):
            self.assertTrue((ROOT / rel).exists(), f"canonical path missing: {rel}")

    def test_required_pointers_and_forbidden_patterns(self):
        c = json.loads(CONTRACT.read_text(encoding="utf-8"))
        for rp in c.get("required_pointers", []):
            text = (ROOT / rp["path"]).read_text(encoding="utf-8")
            self.assertRegex(text, re.compile(rp["contains_regex"]),
                             f"{rp['path']} missing pointer ({rp.get('reason', '')})")
        for fp in c.get("forbidden_patterns", []):
            rx = re.compile(fp["regex"])
            for g in fp.get("globs", []):
                for p in ROOT.glob(g):
                    if not p.is_file():
                        continue
                    if any(p.match(ex) or str(p.relative_to(ROOT)).startswith(ex) for ex in fp.get("exclude_globs", [])):
                        continue
                    self.assertIsNone(rx.search(p.read_text(encoding="utf-8")),
                                      f"{p} matched forbidden pattern ({fp.get('reason', '')})")


if __name__ == "__main__":
    unittest.main()
