import plistlib
import re
import unittest
from pathlib import Path

LAUNCHD = Path(__file__).resolve().parent.parent / "launchd"


class Templates(unittest.TestCase):
    def render(self, p: Path) -> dict:
        text = p.read_text().replace("{{REPO}}", "/r").replace("{{HOME}}", "/h")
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
        for f in LAUNCHD.glob("*.plist.tmpl"):
            self.assertEqual(set(re.findall(r"\{\{(\w+)\}\}", f.read_text())) - {"REPO", "HOME"}, set(), f.name)


if __name__ == "__main__":
    unittest.main()
