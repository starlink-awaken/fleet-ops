import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parent.parent
MODULE_PATH = ROOT / "tools" / "derp_entrypoint_check.py"
spec = importlib.util.spec_from_file_location("derp_entrypoint_check", MODULE_PATH)
entrypoint = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(entrypoint)


class DerpEntrypointCheckTests(unittest.TestCase):
    def test_current_runtime_is_ok_with_live_config(self):
        result = entrypoint.inspect_runtime(ROOT / "config" / "derp_map.toml")
        self.assertEqual(result["verdict"], "OK")
        self.assertTrue(result["python"]["ok"])
        self.assertTrue(result["tomllib_available"])
        self.assertTrue(result["config"]["parseable"])

    def test_old_interpreter_is_explicitly_rejected(self):
        with mock.patch.object(entrypoint.sys, "version_info", (3, 9, 6)):
            result = entrypoint.inspect_runtime(ROOT / "config" / "derp_map.toml")
        self.assertEqual(result["verdict"], "UNSUPPORTED_INTERPRETER")
        self.assertFalse(result["python"]["ok"])

    def test_missing_config_is_not_reported_as_network_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            result = entrypoint.inspect_runtime(pathlib.Path(directory) / "missing.toml")
        self.assertEqual(result["verdict"], "CONFIG_UNJUDGEABLE")
        self.assertEqual(result["config"]["error"], "config_missing")

    def test_invalid_toml_is_reported_as_config_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "bad.toml"
            path.write_text("region_id = = 1\n", encoding="utf-8")
            result = entrypoint.inspect_runtime(path)
        self.assertEqual(result["verdict"], "CONFIG_UNJUDGEABLE")
        self.assertTrue(result["config"]["error"].startswith("TOMLDecodeError:"))

    def test_json_cli_output_is_machine_readable(self):
        with mock.patch.object(entrypoint, "inspect_runtime", return_value={"verdict": "OK"}):
            with mock.patch("builtins.print") as printer:
                self.assertEqual(entrypoint.main(["--json"]), 0)
                payload = json.loads(printer.call_args.args[0])
        self.assertEqual(payload["verdict"], "OK")


if __name__ == "__main__":
    unittest.main()
