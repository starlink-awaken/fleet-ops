"""probes.d/ssh_auth_guard.sh 的口径契约。

背景: 2026-12-05 unit-mac-04 的带外/采集通道就是这样断的 —— 两把公钥都在
~/.ssh/authorized_keys 且没有 from= 限制, sshd 仍然 Permission denied:
sshd 会**静默忽略**权限/属主不合规的 authorized_keys(StrictModes),
症状只有一句 "Permission denied"。⇒ 把权限/属主变成可采集指标。

评审轮 1 补的口径(每个维度都要能单独红):
  · 家目录也要查(OpenSSH 的 safe_path() 逐级向上、遍历到家目录才停)
    ⇒ test_home_world_writable_is_flagged
  · 仅组可写(0660, 他位不可写)也要判不合规
    ⇒ test_group_writable_only_is_flagged
  · 属主不是登录用户/root(按 uid 比)
    ⇒ test_foreign_owner_is_flagged(没有 root 不能 chown ⇒ 用 PATH 影子造假 stat)
  · 读不到权限/属主 ⇒ 不出结论(不谎报不合规)、那一项也不输出
    ⇒ test_unreadable_stat_emits_no_perm_flag
"""
import os
import pathlib
import subprocess
import tempfile
import unittest

PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "ssh_auth_guard.sh"

# 假 stat 的模板 —— 探针里的 stat 是走 PATH 查找的(不是绝对路径),
# 所以可以在 PATH 最前面放一个影子目录把它替换掉。
# 只认探针实际传的两种格式: %Lp / %a(权限位) 与 %u(属主 uid)。
_FAKE_STAT = """#!/bin/sh
fmt=""
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    -f|-c) fmt="$2"; shift 2 ;;
    -*) shift ;;
    *) path="$1"; shift ;;
  esac
done
case "$fmt" in
  *u*) printf '%s\\n' "{uid}" ;;
  *a*|*p*)
    case "$path" in
      */authorized_keys) printf '%s\\n' "{key_mode}" ;;
      *) printf '%s\\n' "{dir_mode}" ;;
    esac
    ;;
esac
"""

# 读不到权限/属主的假 stat: 只报错不输出(探针侧看到的是空值)
_FAKE_STAT_BROKEN = """#!/bin/sh
printf '' >&2
exit 1
"""


class SshAuthGuardProbeTests(unittest.TestCase):
    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def _run_with_home(self, home, path_prefix=None):
        env = dict(os.environ)
        env["HOME"] = str(home)
        if path_prefix:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env.get('PATH', '')}"
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                              env=env, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return {line.split("=", 1)[0]: line.split("=", 1)[1]
                for line in proc.stdout.splitlines() if "=" in line}

    def _fake_bin(self, root, uid="", key_mode="600", dir_mode="700", broken=False):
        """造 PATH 影子目录: 里面放一个假 stat。"""
        bin_dir = pathlib.Path(root) / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "stat"
        if broken:
            script.write_text(_FAKE_STAT_BROKEN)
        else:
            script.write_text(_FAKE_STAT.format(uid=uid, key_mode=key_mode,
                                                dir_mode=dir_mode))
        script.chmod(0o755)
        return bin_dir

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
        self.assertEqual(out.get("sshhome_mode"), "700")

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

    # ── 评审轮 1 新增 ─────────────────────────────────────────────

    def test_home_world_writable_is_flagged(self):
        """家目录被组/其他写开 ⇒ sshd 一样静默忽略 authorized_keys。

        OpenSSH 的 safe_path() 逐级向上遍历规范化路径、**检查到家目录才停下**,
        所以家目录这一层也必须在守卫口径里(macOS 外接 FAT/NTFS 卷常见 0777)。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir.chmod(0o700)
            os.chmod(tmp, 0o777)     # 家目录组/其他可写 ⇒ 只有这一处坏
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "1")
        self.assertEqual(out.get("sshhome_mode"), "777")

    def test_group_writable_only_is_flagged(self):
        """仅组可写(0660,他位不可写)也算不合规 —— 组位 6 落在 2/3/6/7。"""
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o660)          # 组可写
            ssh_dir.chmod(0o700)
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "1")
        self.assertEqual(out.get("sshkey_mode"), "660")

    def test_foreign_owner_is_flagged(self):
        """属主不是登录用户(也不是 root)⇒ 不合规。

        没有 root 权限不能 chown ⇒ 用 PATH 影子造假 stat: 属主 uid 回一个
        既不是登录用户 uid、也不是 0 的值, 其余(权限位)保持合规,
        这样"属主"这个维度被单独打红。
        """
        foreign_uid = os.getuid() + 1     # 必定 ≠ 登录用户 uid, 也 ≠ 0
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir.chmod(0o700)
            bin_dir = self._fake_bin(tmp, uid=str(foreign_uid))
            out = self._run_with_home(tmp, path_prefix=str(bin_dir))
        self.assertEqual(out.get("sshkey_perm_bad"), "1")

    def test_unreadable_stat_emits_no_perm_flag(self):
        """读不到权限/属主 ⇒ 不出结论(不谎报不合规), 那一项也不输出。"""
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir.chmod(0o700)
            bin_dir = self._fake_bin(tmp, broken=True)
            out = self._run_with_home(tmp, path_prefix=str(bin_dir))
        self.assertNotIn("sshkey_perm_bad", out)
        self.assertNotIn("sshkey_mode", out)
        self.assertNotIn("sshdir_mode", out)
        self.assertNotIn("sshhome_mode", out)
