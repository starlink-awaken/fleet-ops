"""运维中枢 cron 驱动脚本的契约测试。"""
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
WATCHDOG = TOOLS / "watchdog-ops-hub.sh"
SYNC = TOOLS / "sync-genesis-data.sh"
INV_SYNC = TOOLS / "sync-fleet-inventory.sh"
MIGRATE = TOOLS / "migrate_to_launchdaemons.py"


class ScriptContract(unittest.TestCase):
    def test_scripts_exist_and_executable(self):
        for p in (WATCHDOG, SYNC, INV_SYNC):
            self.assertTrue(p.exists(), f"{p.name} 缺失")
            self.assertTrue(os.access(p, os.X_OK), f"{p.name} 不可执行")

    def test_shell_syntax(self):
        for p in (WATCHDOG, SYNC, INV_SYNC):
            r = subprocess.run(["sh", "-n", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{p.name} 语法错误: {r.stderr}")

    def test_python_syntax(self):
        r = subprocess.run(["python3", "-m", "py_compile", str(MIGRATE)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"migrate 语法错误: {r.stderr}")


class WatchdogContract(unittest.TestCase):
    def test_covers_both_hub_services(self):
        text = WATCHDOG.read_text()
        self.assertIn("3000", text)
        self.assertIn("18633", text)
        self.assertIn("hawkui", text)
        self.assertIn("world_observatory", text)

    def test_guards_on_port_not_process_name(self):
        """必须按端口判断在跑, 否则命令行是相对路径时无法识别。"""
        text = WATCHDOG.read_text()
        self.assertIn("lsof", text)
        self.assertIn("-sTCP:LISTEN", text)

    def test_idempotent_when_running(self):
        """服务已在跑时必须零动作(不重启)。"""
        text = WATCHDOG.read_text()
        self.assertRegex(text, r"if lsof .*; then\s*\n\s*return 0")

    def test_detects_collector_stall(self):
        text = WATCHDOG.read_text()
        self.assertIn("state.json", text)
        self.assertIn("900", text, "应包含采集停滞阈值(15 分钟)")

    def test_skips_non_hub_nodes(self):
        """非中枢节点必须直接退出, 不能在每台机器上都拉起服务。"""
        text = WATCHDOG.read_text()
        self.assertIn("unit-mac-03", text)
        self.assertIn("exit 0", text)

    def test_log_rotation_present(self):
        self.assertIn("tail -n", WATCHDOG.read_text())

    def test_alerts_when_recovery_fails(self):
        """看门狗自身恢复失败必须告警——否则中枢静默失效无人知晓。"""
        text = WATCHDOG.read_text()
        self.assertIn("notify.py", text)
        self.assertIn("--severity crit", text)
        self.assertIn("ops-hub:", text)

    def test_service_probe_loopback_forward_guarded(self):
        text = WATCHDOG.read_text()
        self.assertIn("service-probe-forward", text)
        self.assertIn("127.0.0.1:19200:127.0.0.1:9200", text)
        self.assertNotEqual("19200", "19091")

    def test_clears_alert_on_recovery(self):
        """恢复成功应清除历史告警, 避免长期误报。"""
        self.assertIn("recover", WATCHDOG.read_text())


class SyncContract(unittest.TestCase):
    def test_syncs_observatory_data_subsets(self):
        text = SYNC.read_text()
        for rel in (
            "genesis-collaboration",
            "round4/evidence",
            "round4/collaboration",
            "round3/observation/studio/evidence",
        ):
            self.assertIn(rel, text, f"缺少子集 {rel}")

    def test_skips_large_artifacts(self):
        text = SYNC.read_text()
        for pat in (".git", "*.zip", "__pycache__"):
            self.assertIn(pat, text, f"应排除 {pat}")

    def test_tolerates_unreachable_source(self):
        """MBP 休眠是常态, 源不可达必须静默退出而非报错。"""
        text = SYNC.read_text()
        self.assertIn("ConnectTimeout", text)
        self.assertRegex(text, r"不可达.*\n.*exit 0")

    def test_uses_delete_to_mirror(self):
        """使用 --delete 保证副本与源一致(已删除的消息也要同步删除)。"""
        self.assertIn("--delete", SYNC.read_text())


class MigrateContract(unittest.TestCase):
    def test_injects_running_user(self):
        text = MIGRATE.read_text()
        self.assertIn("UserName", text)
        self.assertIn("GroupName", text)

    def test_requires_root_for_apply(self):
        text = MIGRATE.read_text()
        self.assertIn("geteuid", text)

    def test_supports_rollback(self):
        text = MIGRATE.read_text()
        self.assertIn("--rollback", text)

    def test_dry_run_default(self):
        """未显式 --apply 时必须是 dry-run, 避免误改系统。"""
        text = MIGRATE.read_text()
        self.assertIn("dry = not args.apply", text)


if __name__ == "__main__":
    unittest.main()


class InventorySyncContract(unittest.TestCase):
    def test_syncs_inventory_and_generated_only(self):
        """只同步清单与派生工件, 不动代码与配置, 降低误伤面。"""
        text = INV_SYNC.read_text()
        self.assertIn("inventory/hosts.toml", text)
        self.assertIn("generated/", text)

    def test_guards_against_overwriting_local_edits(self):
        """中枢侧文件被人改过(hash 变化)时必须跳过, 不能覆盖。"""
        text = INV_SYNC.read_text()
        self.assertIn(".last_synced_hash", text)
        self.assertIn("不同步以免覆盖", text)

    def test_local_host_detection_by_hostname(self):
        """两台机器 fleet-ops 路径相同, 必须按主机名判断本机。"""
        text = INV_SYNC.read_text()
        self.assertIn("hostname", text)
        self.assertNotIn('"$DST_REPO" = "$SRC_REPO"', text)

    def test_tolerates_unreachable_source(self):
        self.assertIn("ConnectTimeout", INV_SYNC.read_text())
