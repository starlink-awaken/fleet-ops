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

2026-12-05 scoped re-review M-2 订正(目录链也跟随软链):
  · OpenSSH 的 safe_path() 先 realpath() 规范化路径(解掉软链), 再 stat 规范化后的
    每一级分量 ⇒ **目录链检查的也是软链目标**;safe_path_fd() 对 fd 做 fstat()
    ⇒ **文件检查的也是软链目标**。⇒ 探针三处统一 `stat -L`。
    ⇒ test_symlinked_ssh_dir_to_group_writable_target_is_flagged(回归保护)
    ⇒ test_symlinked_ssh_dir_to_compliant_target_is_allowed(对照组)
    ⇒ test_broken_symlinked_ssh_dir_emits_no_perm_flag(断链 ⇒ 读不到, 不判合规)
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "ssh_auth_guard.sh"

# 假 stat 的模板 —— 探针里的 stat 是走 PATH 查找的(不是绝对路径),
# 所以可以在 PATH 最前面放一个影子目录把它替换掉。
# 只认探针实际传的两种格式: %Lp / %a(权限位) 与 %u(属主 uid)。
# ⚠ 参数解析要认得 -L(跟随软链): 探针给 authorized_keys 传的是 `stat -L -f '%Lp'` ——
#   -L 夹在方言标志与格式串之间, 不能被当成格式。
_FAKE_STAT = """#!/bin/sh
fmt=""
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    -f|-c) fmt="pending"; shift ;;
    -L) shift ;;
    -*) shift ;;
    *)
      if [ "$fmt" = "pending" ]; then fmt="$1"; else path="$1"; fi
      shift
      ;;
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

    # ── 评审轮 2(A2-2 / A2-5)补的断言 ─────────────────────────────────

    def test_root_owner_is_allowed(self):
        """属主是 root(uid 0)⇒ 放行。

        OpenSSH 的 safe_path() 允许属主是登录用户**或 root** —— root 拥有
        authorized_keys 是正常运维做法(集中下发的公钥文件)。
        没有 root 权限不能 chown ⇒ 用 PATH 影子造假 stat 把属主报成 0。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir.chmod(0o700)
            bin_dir = self._fake_bin(tmp, uid="0")
            out = self._run_with_home(tmp, path_prefix=str(bin_dir))
        self.assertEqual(out.get("sshkey_perm_bad"), "0",
                         "属主是 root 时必须放行")

    def test_symlinked_authorized_keys_follows_target_permissions(self):
        """软链指向"组可写文件"的 authorized_keys ⇒ 判不合规。

        sshd 是 open() 之后对 fd 做 fstat()(safe_path_fd)⇒ 被检查的是软链
        **指向的那个文件**。
        ⇒ 探针对 authorized_keys 必须用跟随软链的 stat(-L);
          目录链($HOME / $HOME/.ssh)同样跟随软链(safe_path() 先 realpath 规范化,
          再 stat 规范化后的分量 ⇒ 检查的也是软链目标)—— 三处口径统一。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            target = pathlib.Path(tmp) / "central_authorized_keys"
            target.write_text("ssh-ed25519 AAAA test\n")
            target.chmod(0o660)          # 组可写 ⇒ sshd StrictModes 会拒绝
            ak = ssh_dir / "authorized_keys"
            ak.symlink_to(target)
            ssh_dir.chmod(0o700)
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "1",
                         "指向组可写文件的 authorized_keys 软链必须判不合规")

    def test_symlinked_authorized_keys_with_compliant_target_is_allowed(self):
        """软链指向合规文件(0600)⇒ 放行(不能因为"是软链"就一律判不合规)。

        反向也成立: 软链自身在 Linux 上是 777, 若探针不跟随软链, 这一条会误报不合规。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            target = pathlib.Path(tmp) / "central_authorized_keys"
            target.write_text("ssh-ed25519 AAAA test\n")
            target.chmod(0o600)          # 合规
            ak = ssh_dir / "authorized_keys"
            ak.symlink_to(target)
            ssh_dir.chmod(0o700)
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "0",
                         "指向合规文件的 authorized_keys 软链必须放行")

    # ── 2026-12-05 scoped re-review M-2: 目录链也要跟随软链 ────────────
    #
    # OpenSSH 的 safe_path()(misc.c)先 realpath() 把路径规范化(解掉软链), 再对
    # **规范化后**的每一级分量做 stat() ⇒ 目录链检查的是**软链目标**。
    # ⇒ 探针若用不跟随软链的 stat: macOS 上软链自身恒为 lrwxr-xr-x(0755)⇒ 判"合规",
    #    而 sshd 量的是目标(目标组可写 ⇒ sshd 拒)⇒ **探针漏报**。

    def test_symlinked_ssh_dir_to_group_writable_target_is_flagged(self):
        """~/.ssh 是指向"组可写目录"的软链 ⇒ 必须判不合规。

        这条在探针用不跟随软链的 stat 时会**漏判**(macOS 上软链自身 0755 看着合规),
        是本次订正(M-2)的回归保护。
        """
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "ssh_target"
            target.mkdir()
            target.chmod(0o770)          # 组可写 ⇒ sshd StrictModes 会拒绝
            ak = target / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.symlink_to(target)   # ~/.ssh 本身是软链
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "1",
                         "~/.ssh 指向组可写目录时必须判不合规(不能量软链自身)")
        self.assertEqual(out.get("sshdir_mode"), "770",
                         "sshdir_mode 必须是软链【目标】的权限位")

    def test_symlinked_ssh_dir_to_compliant_target_is_allowed(self):
        """~/.ssh 是指向"合规目录"的软链 ⇒ 判合规(对照组)。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "ssh_target"
            target.mkdir()
            target.chmod(0o700)           # 合规
            ak = target / "authorized_keys"
            ak.write_text("ssh-ed25519 AAAA test\n")
            ak.chmod(0o600)
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.symlink_to(target)
            out = self._run_with_home(tmp)
        self.assertEqual(out.get("sshkey_perm_bad"), "0",
                         "~/.ssh 指向合规目录时应放行")
        self.assertEqual(out.get("sshdir_mode"), "700")

    def test_broken_symlinked_ssh_dir_emits_no_perm_flag(self):
        """~/.ssh 是**断链**(指向不存在的目标)⇒ 读不到 ⇒ 不出结论。

        ⚠ 绝不能把"读不到"判成"合规" —— 那会让 sshd 拒登的现场在面板上看着没事。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.symlink_to(pathlib.Path(tmp) / "no_such_dir")
            out = self._run_with_home(tmp)
        self.assertNotIn("sshkey_perm_bad", out,
                         "断链 ⇒ 读不到 ⇒ 不得输出 sshkey_perm_bad")
        self.assertNotIn("sshdir_mode", out,
                         "断链 ⇒ 读不到 ⇒ 不得输出 sshdir_mode")

    def test_broken_symlinked_authorized_keys_emits_no_perm_flag(self):
        """authorized_keys 是断链 ⇒ 读不到 ⇒ 不出结论(不判合规)。"""
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = pathlib.Path(tmp) / ".ssh"
            ssh_dir.mkdir()
            ak = ssh_dir / "authorized_keys"
            ak.symlink_to(pathlib.Path(tmp) / "no_such_file")
            ssh_dir.chmod(0o700)
            out = self._run_with_home(tmp)
        self.assertNotIn("sshkey_perm_bad", out,
                         "authorized_keys 断链 ⇒ 读不到 ⇒ 不得输出 sshkey_perm_bad")
        self.assertNotIn("sshkey_mode", out)

