import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

TOOLS_DIR = pathlib.Path(__file__).resolve().parent.parent / "tools"
SCRIPT = TOOLS_DIR / "watch_tailnet_recovery.sh"


class WatchTailnetRecoveryTests(unittest.TestCase):
    """tailnet 恢复守候器的契约: 离线超时退出 2 / 上线后自动验收退出 0 / 参数错误退出 3。

    背景(2026-12-19 09:47 单位站集体脱网): 站点恢复后需要一条可重复的验收口径,
    而不是人工一轮轮手敲 ping/ssh ⇒ 本脚本把"守候 + 验收"固化成可跑的检查器。

    2026-12-20 两次订正:
    ① 存活门禁改为 "ping 或 SSH 任一可达"。
       依据: 2026-12-20 02:33 复验窗口出现过 "SSH 通但 tailscale ping 超时"
       (数据面已通、disco 层没回 pong); 只拿 ping 当唯一门禁会把已恢复误判成未恢复。
    ② 增加 --streak 连续稳定判据。
       依据: 单位站恢复后实测是"间歇可达"(ping 12/27、SSH 10/27 成功),
       单轮成功不能当恢复 ⇒ 未达连续稳定时应判"间歇可达(抖动)"而不是恢复。
    """

    def _fakes(self, tmpdir: pathlib.Path, tailscale_rc: int, ssh_rc: int) -> dict:
        bindir = tmpdir / "bin"
        bindir.mkdir()
        ts = bindir / "tailscale"
        ts.write_text(
            "#!/bin/bash\n"
            f"exit {tailscale_rc}\n"
        )
        ssh = bindir / "ssh"
        ssh.write_text(
            "#!/bin/bash\n"
            f"exit {ssh_rc}\n"
        )
        for item in (ts, ssh):
            item.chmod(0o755)
        return {"bindir": bindir, "ts": ts, "ssh": ssh}

    def _flaky_fakes(self, tmpdir: pathlib.Path, fail_every: int) -> dict:
        """造一个每 fail_every 次 ping 探针失败一���的假 peer。

        tailscale 每次调用把共享计数器 +1 并在计数为 fail_every 的倍数时失败;
        ssh 只读计数器不递增 ⇒ 两路在同一轮里同时失败, 能测"抖动"路径。
        """
        bindir = tmpdir / "bin"
        bindir.mkdir()
        counter = tmpdir / "counter"
        counter.write_text("0\n")
        ts = bindir / "tailscale"
        ts.write_text(
            "#!/bin/bash\n"
            f"CTR='{counter}'\n"
            "n=$(cat \"$CTR\" 2>/dev/null || echo 0)\n"
            "n=$((n+1))\n"
            "echo \"$n\" > \"$CTR\"\n"
            f"if [ $((n % {fail_every})) -eq 0 ]; then exit 1; fi\n"
            "exit 0\n"
        )
        ssh = bindir / "ssh"
        ssh.write_text(
            "#!/bin/bash\n"
            f"CTR='{counter}'\n"
            "n=$(cat \"$CTR\" 2>/dev/null || echo 0)\n"
            f"if [ $((n % {fail_every})) -eq 0 ]; then exit 1; fi\n"
            "exit 0\n"
        )
        for item in (ts, ssh):
            item.chmod(0o755)
        return {"bindir": bindir, "ts": ts, "ssh": ssh}

    def _run(self, fakes, tmpdir, extra=None):
        env = os.environ.copy()
        env["PATH"] = str(fakes["bindir"]) + ":" + env.get("PATH", "")
        env["TS_BIN"] = str(fakes["ts"])
        state = tmpdir / "state.log"
        cmd = [
            "bash",
            str(SCRIPT),
            "--peer",
            "100.124.50.75",
            "--state-file",
            str(state),
            "--timeout-min",
            "0",
            "--interval-sec",
            "0",
        ]
        if extra:
            cmd.extend(extra)
        # ⚠ 必须带 timeout + 断 stdin（台账 §0.53）
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False,
                              timeout=120, stdin=subprocess.DEVNULL)
        return proc, state

    def test_script_syntax_ok(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"missing script: {SCRIPT}")
        proc = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_peer_offline_times_out_with_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=1, ssh_rc=0)
            proc, state = self._run(fakes, tmpdir)
            self.assertEqual(proc.returncode, 2, proc.stdout or proc.stderr)
            self.assertIn("未恢复可达", state.read_text())

    def test_peer_online_runs_ping_and_ssh_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=0, ssh_rc=0)
            proc, state = self._run(fakes, tmpdir, extra=["--ssh-host", "unit-mac-02"])
            self.assertEqual(proc.returncode, 0, proc.stdout or proc.stderr)
            body = state.read_text()
            self.assertIn("tailscale ping 成功 3/3", body)
            self.assertIn("SSH 成功 2/2", body)
            self.assertIn("承载通道=ping+ssh", body)

    def test_missing_peer_is_usage_error(self) -> None:
        proc = subprocess.run(
            ["bash", str(SCRIPT)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(proc.returncode, 3, proc.stdout or proc.stderr)
        self.assertIn("--peer", proc.stderr)

    def test_ssh_only_recovery_is_accepted(self) -> None:
        """ping 坏但 SSH 通 ⇒ 判定为已恢复(退出 0), 不再是假阴性。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=1, ssh_rc=0)
            proc, state = self._run(fakes, tmpdir, extra=["--ssh-host", "unit-mac-02"])
            self.assertEqual(proc.returncode, 0, proc.stdout or proc.stderr)
            body = state.read_text()
            self.assertIn("tailscale ping 成功 0/3", body)
            self.assertIn("SSH 成功 2/2", body)
            self.assertIn("承载通道=ssh", body)
            self.assertIn("仅 SSH 通道可达", body)

    def test_require_both_rejects_ssh_only_recovery(self) -> None:
        """显式要求双通道时, 只有 SSH 通不算通过。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=1, ssh_rc=0)
            proc, state = self._run(
                fakes,
                tmpdir,
                extra=["--ssh-host", "unit-mac-02", "--require", "both", "--streak", "0"],
            )
            self.assertEqual(proc.returncode, 2, proc.stdout or proc.stderr)
            self.assertIn("--require both", state.read_text())

    def test_both_channels_down_still_times_out(self) -> None:
        """ping 与 SSH 双通道都不可达 ⇒ 仍然判离线(退出 2)。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=1, ssh_rc=1)
            proc, state = self._run(fakes, tmpdir, extra=["--ssh-host", "unit-mac-02"])
            self.assertEqual(proc.returncode, 2, proc.stdout or proc.stderr)
            self.assertIn("未恢复可达", state.read_text())

    def test_invalid_require_value_is_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=0, ssh_rc=0)
            proc, _ = self._run(fakes, tmpdir, extra=["--require", "bogus"])
            self.assertEqual(proc.returncode, 3, proc.stdout or proc.stderr)
            self.assertIn("--require", proc.stderr)

    def test_invalid_streak_value_is_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._fakes(tmpdir, tailscale_rc=0, ssh_rc=0)
            proc, _ = self._run(fakes, tmpdir, extra=["--streak", "abc"])
            self.assertEqual(proc.returncode, 3, proc.stdout or proc.stderr)
            self.assertIn("--streak", proc.stderr)

    def test_streak_not_met_reports_intermittent_and_exits_2(self) -> None:
        """连续稳定轮次未达标 ⇒ 判"间歇可达(抖动)", 不得判为恢复。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._flaky_fakes(tmpdir, fail_every=3)
            proc, state = self._run(
                fakes, tmpdir, extra=["--ssh-host", "unit-mac-02", "--streak", "2"]
            )
            self.assertEqual(proc.returncode, 2, proc.stdout or proc.stderr)
            body = state.read_text()
            self.assertIn("未达成连续稳定", body)
            self.assertIn("间歇可达(抖动)", body)

    def test_streak_met_accepts_recovery(self) -> None:
        """连续稳定轮次达标 ⇒ 判为已恢复(退出 0)。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._flaky_fakes(tmpdir, fail_every=4)
            proc, state = self._run(
                fakes, tmpdir, extra=["--ssh-host", "unit-mac-02", "--streak", "2"]
            )
            self.assertEqual(proc.returncode, 0, proc.stdout or proc.stderr)
            body = state.read_text()
            self.assertIn("稳定性达标: 连续 2 轮通过", body)
