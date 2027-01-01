import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WATCHDOG = ROOT / "deploy" / "net01" / "tailscaled-health-watchdog.sh"
SERVICE = ROOT / "deploy" / "net01" / "tailscaled-health-watchdog.service"
TIMER = ROOT / "deploy" / "net01" / "tailscaled-health-watchdog.timer"
INSTALLER = ROOT / "deploy" / "net01" / "install-tailscaled-health-watchdog.sh"


class TailscaledHealthWatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = root / "bin"
        self.fake.mkdir()
        self.state = root / "state"
        self.systemctl_log = root / "systemctl.log"
        self.restart_marker = root / "restart.marker"

        (self.fake / "hostname").write_text("#!/bin/sh\nprintf '%s\\n' unit-net-01\n")
        (self.fake / "hostname").chmod(0o755)
        (self.fake / "logger").write_text("#!/bin/sh\nexit 0\n")
        (self.fake / "logger").chmod(0o755)
        (self.fake / "systemctl").write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> \"$SYSTEMCTL_LOG\"\n"
            "case \"$1\" in\n"
            "  is-active) exit 0 ;;\n"
            "  restart) : > \"$RESTART_MARKER\"; exit 0 ;;\n"
            "  *) exit 0 ;;\n"
            "esac\n"
        )
        (self.fake / "systemctl").chmod(0o755)
        (self.fake / "tailscale").write_text(
            "#!/bin/sh\n"
            "if [ \"${FAKE_TAILSCALE_RC:-0}\" -ne 0 ]; then exit \"$FAKE_TAILSCALE_RC\"; fi\n"
            "printf '%s\\n' \"$FAKE_STATUS\"\n"
        )
        (self.fake / "tailscale").chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, status, *, rc=0, threshold=3, cooldown=900, pin_host=None):
        env = os.environ.copy()
        env.update(
            {
                "TAILSCALED_WATCHDOG_ALLOW_NONROOT": "1",
                "TAILSCALED_WATCHDOG_STATE_DIR": str(self.state),
                "TAILSCALED_WATCHDOG_FAILURE_THRESHOLD": str(threshold),
                "TAILSCALED_WATCHDOG_COOLDOWN_SEC": str(cooldown),
                "TAILSCALED_WATCHDOG_STATUS_TIMEOUT": "10",
                "TAILSCALE_BIN": str(self.fake / "tailscale"),
                "SYSTEMCTL_BIN": str(self.fake / "systemctl"),
                "PYTHON_BIN": shutil.which("python3") or "/usr/bin/python3",
                "TIMEOUT_BIN": "",
                "LOGGER_BIN": str(self.fake / "logger"),
                "FLOCK_BIN": shutil.which("flock") or "",
                "SYSTEMCTL_LOG": str(self.systemctl_log),
                "RESTART_MARKER": str(self.restart_marker),
                "FAKE_STATUS": json.dumps(status),
                "FAKE_TAILSCALE_RC": str(rc),
                "PATH": f"{self.fake}:{env.get('PATH', '')}",
            }
        )
        if pin_host is None:
            env.pop("TAILSCALED_WATCHDOG_HOST", None)
        else:
            env["TAILSCALED_WATCHDOG_HOST"] = pin_host
        return subprocess.run(
            [str(WATCHDOG)], env=env, text=True, capture_output=True, check=False,
            stdin=subprocess.DEVNULL, timeout=30,
        )

    @staticmethod
    def _healthy():
        return {
            "BackendState": "Running",
            "Self": {"Online": True, "InNetworkMap": True},
            "Health": [],
        }

    @staticmethod
    def _stale():
        return {
            "BackendState": "Running",
            "Self": {"Online": False, "InNetworkMap": True},
            "Health": ["coordination stale"],
        }

    def test_healthy_state_does_not_restart(self):
        result = self._run(self._healthy())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.restart_marker.exists())

    def test_three_stale_samples_restart_once(self):
        for _ in range(2):
            self.assertEqual(self._run(self._stale()).returncode, 0)
            self.assertFalse(self.restart_marker.exists())
        self.assertEqual(self._run(self._stale()).returncode, 0)
        self.assertTrue(self.restart_marker.exists())
        self.assertEqual(self.systemctl_log.read_text().splitlines().count("restart tailscaled"), 1)

    def test_restart_cooldown_blocks_second_restart(self):
        for _ in range(3):
            self._run(self._stale())
        self.restart_marker.unlink()
        for _ in range(3):
            self._run(self._stale())
        self.assertFalse(self.restart_marker.exists())
        self.assertEqual(self.systemctl_log.read_text().splitlines().count("restart tailscaled"), 1)

    def test_recovery_clears_restart_cooldown(self):
        """2026-12-23: 重启恢复后必须清掉 last-restart。

        实测 infra-ops-01: 重启后仅恢复约 4min 又 stale, 但 900s 冷却仍按上一次
        重启计时 ⇒ 被压住 11min 无法二次重启(可用率 ~27%)。冷却只应防"重启无效
        时的风暴"; 重启既然恢复过, 下一次 stale 就该重新计数。
        """
        for _ in range(3):
            self._run(self._stale())
        self.assertTrue(self.restart_marker.exists())
        self.restart_marker.unlink()

        # 恢复一次 ⇒ 冷却必须被清除
        self._run(self._healthy())

        # 再次 stale 满阈值 ⇒ 应能立即二次重启(不受旧冷却阻塞)
        for _ in range(3):
            self._run(self._stale())
        self.assertTrue(self.restart_marker.exists(), "恢复后冷却未清, 二次重启被错误阻塞")
        self.assertEqual(self.systemctl_log.read_text().splitlines().count("restart tailscaled"), 2)

    def test_unavailable_status_does_not_restart(self):
        result = self._run({}, rc=1)
        self.assertEqual(result.returncode, 0)
        self.assertFalse(self.restart_marker.exists())

    def test_runs_on_any_host_when_not_pinned(self):
        """2026-12-23: 默认不钉主机名 ⇒ 可在任意 T0 节点部署。"""
        for _ in range(3):
            self.assertEqual(self._run(self._stale(), pin_host=None).returncode, 0)
        self.assertTrue(self.restart_marker.exists())

    def test_pinned_host_mismatch_is_a_noop(self):
        """钉了别的主机名 ⇒ 必须静默退出, 不得重启。"""
        for _ in range(5):
            result = self._run(self._stale(), pin_host="some-other-host")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.restart_marker.exists())

    def test_pinned_host_match_still_works(self):
        for _ in range(3):
            self.assertEqual(self._run(self._stale(), pin_host="unit-net-01").returncode, 0)
        self.assertTrue(self.restart_marker.exists())

    def test_service_timer_and_installer_policy(self):
        service = SERVICE.read_text()
        timer = TIMER.read_text()
        installer = INSTALLER.read_text()
        self.assertIn("ExecStart=/usr/local/sbin/tailscaled-health-watchdog", service)
        self.assertIn("OnUnitActiveSec=60s", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("backup_if_present", installer)
        self.assertIn("systemctl daemon-reload", installer)
        self.assertIn("systemctl enable --now tailscaled-health-watchdog.timer", installer)

    def test_shell_syntax(self):
        for path in (WATCHDOG, INSTALLER):
            result = subprocess.run(
                ["bash", "-n", str(path)], capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=30,
            )
            self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")


class TailscaledHealthWatchdogLaunchdTests(unittest.TestCase):
    """launchd 后端（macOS）。2026-12-23 补：mac 节点此前无自动恢复。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = root / "bin"
        self.fake.mkdir()
        self.state = root / "state"
        self.launchctl_log = root / "launchctl.log"
        self.restart_marker = root / "restart.marker"

        (self.fake / "hostname").write_text("#!/bin/sh\nprintf '%s\\n' unit-mac-04\n")
        (self.fake / "hostname").chmod(0o755)
        (self.fake / "logger").write_text("#!/bin/sh\nexit 0\n")
        (self.fake / "logger").chmod(0o755)
        # launchctl 假实现: print 输出 "state = running"; kickstart -k 落 marker
        (self.fake / "launchctl").write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> \"$LAUNCHCTL_LOG\"\n"
            "case \"$1\" in\n"
            "  print) printf 'state = running\\n'; exit 0 ;;\n"
            "  kickstart) : > \"$RESTART_MARKER\"; exit 0 ;;\n"
            "  *) exit 0 ;;\n"
            "esac\n"
        )
        (self.fake / "launchctl").chmod(0o755)
        (self.fake / "tailscale").write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$FAKE_STATUS\"\n"
        )
        (self.fake / "tailscale").chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, status, *, threshold=3, cooldown=900):
        env = os.environ.copy()
        env.update(
            {
                "TAILSCALED_WATCHDOG_ALLOW_NONROOT": "1",
                "TAILSCALED_WATCHDOG_STATE_DIR": str(self.state),
                "TAILSCALED_WATCHDOG_FAILURE_THRESHOLD": str(threshold),
                "TAILSCALED_WATCHDOG_COOLDOWN_SEC": str(cooldown),
                "TAILSCALED_WATCHDOG_STATUS_TIMEOUT": "10",
                "TAILSCALED_WATCHDOG_BACKEND": "launchd",
                "TAILSCALE_BIN": str(self.fake / "tailscale"),
                "LAUNCHCTL_BIN": str(self.fake / "launchctl"),
                "PYTHON_BIN": shutil.which("python3") or "/usr/bin/python3",
                "TIMEOUT_BIN": "",
                "LOGGER_BIN": str(self.fake / "logger"),
                "FLOCK_BIN": shutil.which("flock") or "",
                "LAUNCHCTL_LOG": str(self.launchctl_log),
                "RESTART_MARKER": str(self.restart_marker),
                "FAKE_STATUS": json.dumps(status),
                "PATH": f"{self.fake}:{env.get('PATH', '')}",
            }
        )
        return subprocess.run(
            [str(WATCHDOG)], env=env, text=True, capture_output=True, check=False,
            stdin=subprocess.DEVNULL, timeout=30,
        )

    @staticmethod
    def _healthy():
        return {
            "BackendState": "Running",
            "Self": {"Online": True, "InNetworkMap": True},
            "Health": [],
        }

    @staticmethod
    def _stale():
        return {
            "BackendState": "Running",
            "Self": {"Online": False, "InNetworkMap": True},
            "Health": ["coordination stale"],
        }

    def test_launchd_backend_restarts_on_consecutive_stale(self):
        for _ in range(2):
            self._run(self._stale())
        self.assertFalse(self.restart_marker.exists())
        self._run(self._stale())
        self.assertTrue(self.restart_marker.exists())
        log = self.launchctl_log.read_text()
        self.assertIn("kickstart -k system/com.tailscale.tailscaled", log)

    def test_launchd_backend_healthy_is_noop(self):
        result = self._run(self._healthy())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.restart_marker.exists())

    def test_launchd_backend_auto_detects_label(self):
        """未显式给 label ⇒ 按 com.tailscale.tailscaled 优先。"""
        for _ in range(3):
            self._run(self._stale())
        self.assertIn("print system/com.tailscale.tailscaled", self.launchctl_log.read_text())


if __name__ == "__main__":
    unittest.main()
