import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
OBSERVER_DIR = REPO / "hosts" / "vps-observer"
READ_SECURITY = OBSERVER_DIR / "read-security"
PROBE = OBSERVER_DIR / "fleet-vps-probe-v1"
SYNC = REPO / "scripts" / "sync_vps_observer.sh"


class VpsObserverScriptTests(unittest.TestCase):
    """云端 VPS 固定观察器脚本的仓内副本必须存在、可执行、且口径自洽。

    背景: 这两份脚本此前只活在 8 台 VPS 的 /usr/local/libexec/work-agent-vps-observer/ 里,
    仓库里没有副本 ⇒ 改口径只能 8 台手改, 且没有记录能证明改全了没。
    """

    def test_scripts_exist_and_executable(self):
        for path in (READ_SECURITY, PROBE, SYNC):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), f"{path} 不在仓库里")
                self.assertTrue(os.access(path, os.X_OK), f"{path} 不可执行")

    def test_read_security_is_valid_posix_sh(self):
        if shutil.which("sh") is None:
            self.skipTest("本机没有 sh")
        proc = subprocess.run(["sh", "-n", str(READ_SECURITY)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"语法错: {proc.stderr}")

    def test_read_security_emits_both_counters(self):
        body = READ_SECURITY.read_text()
        self.assertIn("sshbrute_today=", body, "今日累计计数必须在")
        self.assertIn("sshbrute_10m=", body, "近 10 分钟窗口计数必须在")
        self.assertRegex(body, r"""lastb -a -s ['"]-10 minutes['"]""",
                         "10 分钟窗口必须用 lastb 的相对时间窗")

    def test_read_security_uses_connection_test_spec(self):
        """带 "Match User" 段的 sshd 配置下, sshd -T 不带 -C 会直接报错
        (实测 aly: 'Match User' in configuration but 'user' not in connection
        test specification)⇒ 读不到 passwordauthentication ⇒ pwauth 整行不输出。"""
        body = READ_SECURITY.read_text()
        self.assertRegex(body, r"sshd -T -C user=root",
                         "sshd -T 必须带 -C 连接测试参数")

    def test_probe_invokes_read_security(self):
        body = PROBE.read_text()
        self.assertIn("read-security", body, "汇总脚本必须调用 read-security")

    def test_metric_name_is_ssot_consistent(self):
        """观察者产出的字段名必须与指标表/阈值表里的名字一致, 否则采集器不认。"""
        body = READ_SECURITY.read_text()
        metrics = REPO / "config" / "metrics.toml"
        thresholds = REPO / "config" / "thresholds.toml"
        self.assertIn("[metrics.sshbrute_10m]", metrics.read_text(),
                      "metrics.toml 必须登记 sshbrute_10m")
        self.assertIn("[sshbrute_10m]", thresholds.read_text(),
                      "thresholds.toml 必须有 sshbrute_10m 阈值组")
        match = re.search(r"printf 'sshbrute_10m=%s", body)
        self.assertIsNotNone(match, "read-security 必须按 sshbrute_10m=<n> 输出")
        # 窗口内 0 次也必须输出: 字段消失会让中枢的 breaches() 少一项,
        # notify.resolve() 遍历不到 ⇒ 旧告警永远停在 firing(口径切换后的残影)。
        block = body[body.index("sshbrute_10m"):]
        self.assertNotIn('-gt 0 ]; then printf \'sshbrute_10m', block,
                         "sshbrute_10m 不得只在 >0 时输出")

    def test_sync_script_uses_inventory_as_host_list(self):
        body = SYNC.read_text()
        self.assertIn("inventory/hosts.toml", body,
                      "主机清单必须来自 inventory/hosts.toml, 不在脚本里另抄一份")
        self.assertIn("--check", body, "必须有只读漂移检查模式")


if __name__ == "__main__":
    unittest.main()
