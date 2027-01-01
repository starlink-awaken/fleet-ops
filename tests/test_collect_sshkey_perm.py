"""sshkey_perm 告警的文案与分级订正(2026-12-10, 台账 §0.34)。

事实基础(全部实测, 台账 §0.34):
  · 真正不合规的是**家目录** 0777; `~/.ssh`=700 与 authorized_keys=600 **都合规**
    ⇒ ⇒ 旧文案「~/.ssh 权限/属主不合规」**指错了对象**;
  · 旧文案声称的后果「带外与采集通道将断」**被实测证伪**(两条独立路径的公钥认证都通);
  · 探针判据**与 OpenSSH 上游 safe_path() 一致** ⇒ ⇒ 判据不动, 只改文案与分级。

⇒ ⇒ 新口径: 逐处点名 + 按后果分级 ——
  · `~/.ssh` / `authorized_keys` 不合规 ⇒ ⇒ crit(那才是 sshd 一定会忽略的那一处);
  · 仅**家目录**不合规 ⇒ ⇒ warn(上游会忽略, 但实测该机仍接受 ⇒ ⇒ 不作断言)。

⚠ 八进制位陷阱: 探针输出 '777' 这样的**数字串**, metrics.toml 按 int 收 ⇒ ⇒ int('777')
  == 777(十进制)⇒ ⇒ 判「组/他可写」必须取十进制表示的末两位**字符**, 不能 format(mode,'o')。
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import collect  # noqa: E402


def verdict(metrics):
    return collect.breaches(metrics, {})


class ModeBits(unittest.TestCase):
    def test_group_or_other_writable(self):
        cases = {777: True, 700: False, 755: False, 750: False, 770: True,
                 766: True, 722: True, 600: False, 640: False, 1777: True, 600: False}
        for mode, expected in cases.items():
            self.assertEqual(collect._mode_group_or_other_writable(mode), expected,
                             f"mode {mode} 判错")

    def test_non_int_is_not_writable(self):
        for value in (None, "777", True, 3.5):
            self.assertFalse(collect._mode_group_or_other_writable(value))


class SshkeyPermVerdict(unittest.TestCase):
    def test_home_only_is_warn_and_names_home(self):
        out = verdict({"sshkey_perm_bad": 1, "sshhome_mode": 777,
                       "sshdir_mode": 700, "sshkey_mode": 600})
        sev, msg = out["sshkey_perm"]
        self.assertEqual(sev, "warn")
        self.assertIn("家目录 777", msg)
        self.assertNotIn("~/.ssh 777", msg)
        # ⚠ 旧文案的后果断言与对象都要消失
        self.assertNotIn("通道将断", msg)
        self.assertNotIn("~/.ssh 权限/属主不合规", msg)

    def test_ssh_dir_is_crit(self):
        out = verdict({"sshkey_perm_bad": 1, "sshhome_mode": 700,
                       "sshdir_mode": 777, "sshkey_mode": 600})
        sev, msg = out["sshkey_perm"]
        self.assertEqual(sev, "crit")
        self.assertIn("~/.ssh 777", msg)
        self.assertIn("通道会断", msg)

    def test_authorized_keys_is_crit(self):
        out = verdict({"sshkey_perm_bad": 1, "sshhome_mode": 700,
                       "sshdir_mode": 700, "sshkey_mode": 666})
        sev, msg = out["sshkey_perm"]
        self.assertEqual(sev, "crit")
        self.assertIn("authorized_keys 666", msg)

    def test_compliant_is_none(self):
        out = verdict({"sshkey_perm_bad": 0, "sshhome_mode": 700,
                       "sshdir_mode": 700, "sshkey_mode": 600})
        self.assertIsNone(out["sshkey_perm"])

    def test_missing_modes_still_alerts(self):
        """模式读不到时仍要报警(只是文案说「之一」)⇒ ⇒ 不许当成合规。"""
        out = verdict({"sshkey_perm_bad": 1})
        sev, msg = out["sshkey_perm"]
        self.assertIn(sev, ("warn", "crit"))
        self.assertIn("之一", msg)


if __name__ == "__main__":
    unittest.main()
