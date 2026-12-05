"""probes.d/ssh_auth_guard.sh 的口径契约。

背景: 2026-12-05 unit-mac-04 的带外/采集通道就是这样断的 —— 两把公钥都在
~/.ssh/authorized_keys 且没有 from= 限制, sshd 仍然 Permission denied:
sshd 会**静默忽略**权限/属主不合规的 authorized_keys(StrictModes),
症状只有一句 "Permission denied"。⇒ 把权限/属主变成可采集指标。
"""
import os
import pathlib
import subprocess
import tempfile
import unittest

PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "ssh_auth_guard.sh"


class SshAuthGuardProbeTests(unittest.TestCase):
    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def _run_with_home(self, home):
        env = dict(os.environ)
        env["HOME"] = str(home)
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                              env=env, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return {line.split("=", 1)[0]: line.split("=", 1)[1]
                for line in proc.stdout.splitlines() if "=" in line}

    def test_compliant_permissions_report_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir.chmod(0o700)
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "0")
        self.assertEqual(out.get("sshkey_mode"), "600")
        self.assertEqual(out.get("sshdir_mode"), "700")

    def test_group_or_world_writable_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o666)          # 其他可写 ⇒ sshd StrictModes 拒绝
            ssh_dir.chmod(0o700)
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "1")

    def test_missing_authorized_keys_emits_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self._run_with_home(tmp)
        self.assertNotIn("sshkey_perm_bad", out)
