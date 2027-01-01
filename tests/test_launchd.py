import plistlib
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

LAUNCHD = Path(__file__).resolve().parent.parent / "launchd"


class Templates(unittest.TestCase):
    # 模板占位符全集。渲染时统一替换为可解析的假值, 保证 plist 仍可被 plistlib 解析。
    PLACEHOLDERS = {
        "{{REPO}}": "/r",
        "{{HOME}}": "/h",
        "{{GENESIS_ROOT}}": "/g",
        "{{TAILSCALE_HOST}}": "node.example.ts.net",
    }

    def render(self, p: Path) -> dict:
        text = p.read_text()
        for token, value in self.PLACEHOLDERS.items():
            text = text.replace(token, value)
        return plistlib.loads(text.encode())

    def test_templates_parse_and_have_label_matching_filename(self):
        files = sorted(LAUNCHD.glob("*.plist.tmpl"))
        self.assertTrue(files)
        for f in files:
            d = self.render(f)
            self.assertEqual(d["Label"] + ".plist.tmpl", f.name)
            self.assertTrue(d["RunAtLoad"])

    def test_no_session_type_restriction(self):
        # rb-001:LimitLoadToSessionType=Background 会让 agent 在图形登录后永远不加载
        for f in LAUNCHD.glob("*.plist.tmpl"):
            self.assertNotIn("LimitLoadToSessionType", f.read_text(), f.name)

    def test_all_placeholders_are_known(self):
        known = {token.strip("{}") for token in self.PLACEHOLDERS}
        for f in LAUNCHD.glob("*.plist.tmpl"):
            found = set(re.findall(r"\{\{(\w+)\}\}", f.read_text()))
            self.assertEqual(found - known, set(), f.name)


if __name__ == "__main__":
    unittest.main()
