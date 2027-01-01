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
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

# 直接经 argv[0] 执行的仓内脚本：
# 1) LaunchAgent ProgramArguments[0]（MBP 用户域实测清单）
# 2) notify.py channels.toml 的 argv[0]（实测 push_dual.sh 在 index 100644 时 mac-03 每次推送 OSError(EACCES)
#    被判 push-error，15 次 critical 推送全部静默失败）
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
    "tools/push_dual.sh",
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
