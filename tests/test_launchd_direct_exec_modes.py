"""直接由 LaunchAgent 执行的脚本必须在 git index 中记录执行位（100755）。

## 为什么
2026-12-31 实测事故：launchd 直执行 `.sh`（ProgramArguments[0] 直接是脚本路径）时，
只做了本地 `chmod +x` 而 git index 仍是 `100644` ⇒ 一旦从干净 worktree / `git pull`
复制或覆盖，执行位变 644 ⇒ launchd `access(X_OK)` errno 13 ⇒ `exit(78) EX_CONFIG`、
`job state = spawn failed` 卡死，且 `launchctl kickstart` 因 "launch already in progress" 挂住，
守护静默停摆（须 chmod 后 bootout + bootstrap 恢复）。

本测试用 git index 的 mode 断言，避免「测试机本地 chmod 过、仓库里却是 644」的假绿。
"""
from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# LaunchAgent ProgramArguments[0] 直接指向的仓内脚本（当前 MBP 用户域实测清单）
LAUNCHD_DIRECT_SCRIPTS = [
    "tools/run-rotate-logs.sh",
    "tools/fleet-backup-verify.sh",
    "tools/fleet-config-snapshot.sh",
    "tools/fleet-config-sync.sh",
    "tools/fleet-monitor-heal.sh",
    "tools/fleet-offsite-verify.sh",
    "tools/fleet-guard-watchdog.sh",
    "tools/fleet-net-heal.sh",
    "tools/fleet-tailscale-guard.sh",
    "tools/fleet-task-audit.sh",
]


class LaunchdDirectScriptExecModeTest(unittest.TestCase):
    def test_git_index_records_exec_bit(self):
        r = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "-s", "--", *LAUNCHD_DIRECT_SCRIPTS],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        modes = {}
        for line in r.stdout.splitlines():
            meta, path = line.split("\t", 1)
            modes[path] = meta.split()[0]
        for script in LAUNCHD_DIRECT_SCRIPTS:
            with self.subTest(script=script):
                self.assertEqual(
                    modes.get(script), "100755",
                    f"{script} 在 git index 中必须是 100755（不能靠本地 chmod），否则 git 同步后会丢执行位",
                )


if __name__ == "__main__":
    unittest.main()
