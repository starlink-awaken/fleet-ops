"""fix-studio-01-thunderbolt-bridge-panic.sh 的安全契约测试（离线 mock，跨平台 CI 可跑）。"""
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fix-studio-01-thunderbolt-bridge-panic.sh"


def run_script(args):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
    )


class Studio01TBBridgeScriptTest(unittest.TestCase):
    def make_fixture(self, root, enabled="on", default_iface="en0", bridge_up="1", conns=""):
        mock = root / "mock"
        mock.mkdir()
        (mock / "enabled").write_text(f"{enabled}\n")
        (mock / "default_iface").write_text(f"{default_iface}\n")
        (mock / "bridge_up").write_text(f"{bridge_up}\n")
        (mock / "active_conns.txt").write_text(conns)
        bak_root = root / "backups"
        bak_root.mkdir()
        return mock, bak_root

    def test_no_unbraced_var_adjacent_to_non_ascii(self):
        # UTF-8 locale 的 bash 会把紧邻 $VAR 的非 ASCII 字节并入变量名，set -u 下报 unbound variable；
        # 在 unit-mac-04 实测 $estab（ 崩溃 rc=127、回滚路径 $prev（ 同样会崩。一律写 ${VAR}（。
        import re
        text = SCRIPT.read_text(encoding="utf-8")
        bad = []
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in re.finditer(r"\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7F])", line):
                bad.append(f"L{lineno}: {m.group(0)}")
        self.assertEqual(bad, [], f"未加花括号且紧邻非 ASCII 的变量展开: {bad}")

    def test_bash_syntax_ok(self):
        r = subprocess.run(
            ["bash", "-n", str(SCRIPT)],
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(r.returncode, 0, msg=r.stderr)

    def test_apply_disables_service_and_rollback_restores(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            mock, bak_root = self.make_fixture(root)
            r = run_script(["--mock-dir", str(mock), "--backup-root", str(bak_root)])
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("RESULT: PASS", r.stdout)
            self.assertEqual((mock / "enabled").read_text().strip(), "off")
            baks = list(bak_root.glob("studio01-tb-bridge-*"))
            self.assertEqual(len(baks), 1)
            bak = baks[0]
            self.assertEqual((bak / "service-enabled.before").read_text().strip(), "on")

            r2 = run_script(["--mock-dir", str(mock), "--rollback", str(bak)])
            self.assertEqual(r2.returncode, 0, msg=r2.stderr)
            self.assertEqual((mock / "enabled").read_text().strip(), "on")

    def test_refuses_when_default_route_on_bridge0(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            mock, bak_root = self.make_fixture(root, default_iface="bridge0")
            r = run_script(["--mock-dir", str(mock), "--backup-root", str(bak_root)])
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual((mock / "enabled").read_text().strip(), "on")

    def test_refuses_on_active_tcp_unless_force(self):
        conn = "tcp4       0      0  10.251.247.1.50000   10.251.247.2.8000     ESTABLISHED\n"
        with TemporaryDirectory() as td:
            root = Path(td)
            mock, bak_root = self.make_fixture(root, conns=conn)
            r = run_script(["--mock-dir", str(mock), "--backup-root", str(bak_root)])
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual((mock / "enabled").read_text().strip(), "on")

            r2 = run_script(["--mock-dir", str(mock), "--backup-root", str(bak_root), "--force"])
            self.assertEqual(r2.returncode, 0, msg=r2.stderr)
            self.assertEqual((mock / "enabled").read_text().strip(), "off")

    def test_macos_enabled_string_normalized(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            mock, bak_root = self.make_fixture(root, enabled="Enabled")
            r = run_script(["--dry-run", "--mock-dir", str(mock), "--backup-root", str(bak_root)])
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("enabled=on", r.stdout)

    def test_dry_run_does_not_change_state(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            mock, bak_root = self.make_fixture(root)
            r = run_script(["--dry-run", "--mock-dir", str(mock), "--backup-root", str(bak_root)])
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual((mock / "enabled").read_text().strip(), "on")
            self.assertEqual(list(bak_root.glob("studio01-tb-bridge-*")), [])


if __name__ == "__main__":
    unittest.main()
