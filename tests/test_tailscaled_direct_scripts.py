"""fix-mac-tailscaled-plist.sh 与 fix-linux-tailscaled-direct.sh 的安全契约测试。"""
import os
import plistlib
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
MAC_SCRIPT = REPO / "tools" / "fix-mac-tailscaled-plist.sh"
LINUX_SCRIPT = REPO / "tools" / "fix-linux-tailscaled-direct.sh"

SAMPLE_PLIST = {
    "Label": "com.tailscale.tailscaled",
    "ProgramArguments": ["/opt/homebrew/bin/tailscaled", "--socket=/var/run/tailscale.brew.sock"],
    "RunAtLoad": True,
    "KeepAlive": True,
    "EnvironmentVariables": {
        "http_proxy": "http://192.168.77.10:17890",
        "HTTP_PROXY": "http://192.168.77.10:17890",
        "https_proxy": "http://192.168.77.10:17890",
        "ALL_PROXY": "http://192.168.77.10:17890",
        "NO_PROXY": "localhost,127.0.0.1",
        "KEEP_ME": "unchanged-value",
    },
}


def run_script(args):
    return subprocess.run(
        ["bash", str(MAC_SCRIPT), *args],
        capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
    )


class MacTailscaledPlistScriptTest(unittest.TestCase):
    def test_dry_run_removes_only_proxy_keys_and_rollback_is_byte_exact(self):
        with TemporaryDirectory() as td:
            t = Path(td)
            p = t / "test.plist"
            bak = t / "bak1"
            p.write_bytes(plistlib.dumps(SAMPLE_PLIST))
            orig_bytes = p.read_bytes()

            r = run_script(["--dry-run", "--plist", str(p), "--backup-dir", str(bak)])
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            after = plistlib.loads(p.read_bytes())
            env = after.get("EnvironmentVariables", {})
            self.assertNotIn("http_proxy", env)
            self.assertNotIn("HTTP_PROXY", env)
            self.assertNotIn("ALL_PROXY", env)
            self.assertNotIn("NO_PROXY", env)
            self.assertEqual(env.get("KEEP_ME"), "unchanged-value", "非代理环境键不得丢失")
            self.assertEqual(after["ProgramArguments"], SAMPLE_PLIST["ProgramArguments"])
            self.assertTrue(after["KeepAlive"])
            # 若 EnvironmentVariables 全部清空则移除空 dict，不报错

            r2 = run_script(["--dry-run", "--rollback", str(bak), "--plist", str(p)])
            self.assertEqual(r2.returncode, 0, msg=r2.stderr)
            self.assertEqual(p.read_bytes(), orig_bytes, "回滚后必须逐字节恢复原 plist")

    def test_empty_remaining_env_dict_removed(self):
        doc = dict(SAMPLE_PLIST)
        doc["EnvironmentVariables"] = {"http_proxy": "http://x:1"}
        with TemporaryDirectory() as td:
            p = Path(td) / "p.plist"
            p.write_bytes(plistlib.dumps(doc))
            r = run_script(["--dry-run", "--plist", str(p), "--backup-dir", str(Path(td) / "bak")])
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertNotIn("EnvironmentVariables", plistlib.loads(p.read_bytes()))

    def test_non_dry_run_as_non_root_refused_before_touching_file(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root 用户下跳过非 root 拒绝检查")
        with TemporaryDirectory() as td:
            p = Path(td) / "p.plist"
            p.write_bytes(plistlib.dumps(SAMPLE_PLIST))
            orig = p.read_bytes()
            r = run_script(["--plist", str(p), "--backup-dir", str(Path(td) / "bak")])
            self.assertEqual(r.returncode, 2, msg=r.stdout + r.stderr)
            self.assertEqual(p.read_bytes(), orig)


class LinuxDirectScriptSyntaxTest(unittest.TestCase):
    def test_bash_n_passes(self):
        for s in (MAC_SCRIPT, LINUX_SCRIPT):
            r = subprocess.run(["bash", "-n", str(s)], capture_output=True, text=True,
                               timeout=10, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, msg=r.stderr)


if __name__ == "__main__":
    unittest.main()
