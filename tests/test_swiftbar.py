import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "swiftbar" / "fleet.1m.py"


def load_plugin(host: str, hub: str):
    cfg = tempfile.mkdtemp()
    Path(cfg, "host").write_text(host)
    if hub:
        Path(cfg, "hub").write_text(hub)
    os.environ["FLEET_OPS_CONFIG"] = cfg
    os.environ.pop("FLEET_OPS_HOST", None)
    spec = importlib.util.spec_from_file_location("fleet_plugin", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PluginActions(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("FLEET_OPS_CONFIG", None)

    def test_non_hub_runs_actions_on_hub_over_ssh(self):
        line = load_plugin("studio-01", "mini-ts").action("静音", "notify.py", "silence", "a/b", "--for", "1h")
        self.assertIn("bash=/usr/bin/ssh", line)
        self.assertIn("mini-ts", line)
        self.assertIn("tools/notify.py silence a/b --for 1h", line)

    def test_hub_runs_actions_locally(self):
        line = load_plugin("control-01", "control-01").action("采集", "collect.py", "--notify")
        self.assertNotIn("/usr/bin/ssh", line)
        self.assertIn("collect.py", line)

    def test_no_hub_configured_runs_locally(self):
        line = load_plugin("studio-01", "").action("采集", "collect.py")
        self.assertNotIn("/usr/bin/ssh", line)

    def test_remote_args_are_shell_quoted(self):
        line = load_plugin("studio-01", "mini-ts").action("x", "notify.py", "silence", "a b; rm -rf /")
        self.assertIn("'a b; rm -rf /'", line.replace('"', "'"))


if __name__ == "__main__":
    unittest.main()
