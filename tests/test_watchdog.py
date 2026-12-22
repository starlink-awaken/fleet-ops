"""Fleet 外部看门狗母本合同测试。"""
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent.parent
WATCHDOG = ROOT / "tools" / "watchdog.sh"


class WatchdogSourceContractTests(unittest.TestCase):
    def setUp(self):
        self.source = WATCHDOG.read_text(encoding="utf-8")

    def test_shell_syntax(self):
        result = subprocess.run(
            ["sh", "-n", str(WATCHDOG)], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_preserves_production_fleet_heartbeat(self):
        self.assertIn('FLEET_HB="${FLEET_HB:-/var/lib/work-agent-fleet-heartbeat/state.json}"', self.source)
        self.assertIn('for f in "$HB"/*.json "$FLEET_HB"; do', self.source)
        self.assertIn('name=fleet-collect', self.source)

    def test_derp_probe_is_optional_and_reuses_existing_schedule(self):
        self.assertIn('DERP_OBSERVER="${DERP_OBSERVER:-${BASE}/derp-external-watchdog.py}"', self.source)
        self.assertIn('if [ -x "$DERP_OBSERVER" ]; then', self.source)
        self.assertIn('--state "$DERP_STATE"', self.source)
        self.assertIn('--push-url "$URLFILE"', self.source)
        self.assertIn('DERP906 external probe failed', self.source)
        self.assertIn('不另建 cron', self.source)

    def test_probe_failure_does_not_abort_heartbeat_flow(self):
        probe_block = self.source.split('if [ -x "$DERP_OBSERVER" ]; then', 1)[1]
        self.assertIn('if ! "$DERP_PYTHON" "$DERP_OBSERVER"', probe_block)
        self.assertIn('>> "${BASE}/derp-external-watchdog.log" 2>&1; then', probe_block)
        self.assertNotIn('exit 1', probe_block)

    def test_runtime_paths_do_not_embed_push_secret(self):
        self.assertIn('URLFILE="${BASE}/push-url"', self.source)
        self.assertNotIn('https://ntfy.sh/', self.source)
        self.assertNotIn('tskey-', self.source)


if __name__ == "__main__":
    unittest.main()
