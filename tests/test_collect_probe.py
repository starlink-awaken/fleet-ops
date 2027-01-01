"""冷握手的 Tailscale 连接在同一轮采集里重试一次。"""
import subprocess
import sys
import os
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import collect


def lab_host():
    return {
        "id": "285h-01",
        "zone": "lab",
        "os": "linux",
        "status": "active",
        "ssh_alias": "285h-01",
        "aliases": [],
    }


def mobile_mac_host():
    return {
        "id": "infer-01",
        "zone": "mobile",
        "os": "macos",
        "status": "active",
        "ssh_alias": "mbp-ts",
        "role": "workstation",
        "aliases": ["mbp-ts"],
    }


def completed(rc, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["ssh"], returncode=rc, stdout=stdout, stderr=stderr)


TIMEOUT_ERR = "ssh: connect to host 100.101.117.120 port 22: Operation timed out\n"
LAN_ERR = "ssh: connect to host 192.168.77.10 port 22: No route to host\n"
PROXY_EOF = "kex_exchange_identification: Connection closed by remote host\nConnection closed by UNKNOWN port 65535\n"
OK_OUT = "os=linux\ncores=4\nload1=0.1\n"


class ProbeRetryTest(unittest.TestCase):
    def setUp(self):
        self.prepare = patch.object(collect, "prepare_lan_connect").start()
        self.dial = patch.object(collect, "direct_lab_dial", return_value=None).start()
        self.sleep = patch.object(collect.time, "sleep").start()
        self.ensure = patch.object(collect, "ensure_lab_connect",
                                   return_value=Path("/tmp/lab_connect.py")).start()
        self.addCleanup(patch.stopall)

    def test_timeout_then_success_is_up_in_the_same_cycle(self):
        with patch.object(collect, "pick_ssh_name", return_value="285h-01"), \
             patch.object(collect, "warm_tailscale_path") as warm, \
             patch.object(collect.subprocess, "run", side_effect=[
                 completed(255, stderr=TIMEOUT_ERR),
                 completed(0, stdout=OK_OUT),
             ]) as run:
            res = collect.probe_host(lab_host(), "control-01", False)
        self.assertEqual(res["state"], "up")
        self.assertEqual(res["os"], "linux")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(warm.call_count, 1)
        self.assertIn("100.101.117.120", warm.call_args.args[0])
        self.assertIn("ConnectTimeout=8", run.call_args_list[0].args[0])
        self.assertEqual(run.call_args_list[0].args[0], run.call_args_list[1].args[0])

    def test_warm_pings_tailscale_address_only(self):
        import tailscale_runtime  # type: ignore[import-not-found]
        with patch.object(tailscale_runtime, "resolve_tailscale_bin",
                          return_value="/opt/homebrew/bin/tailscale"), \
             patch.object(collect.subprocess, "run") as run:
            collect.warm_tailscale_path(TIMEOUT_ERR)
        run.assert_called_once()
        # 2026-12-22 §0.91: 必须用绝对路径(裸 "tailscale" 在 cron 的 PATH 里找不到 ⇒
        # FileNotFoundError 被静默吞掉, 预热从未生效); `--c 1` 是有效标志, 保留。
        args = run.call_args.args[0]
        self.assertEqual(args[0], "/opt/homebrew/bin/tailscale")
        self.assertIn("ping", args)
        self.assertIn("--c", args)
        self.assertIn("1", args)
        self.assertEqual(args[-1], "100.101.117.120")

    def test_warm_survives_missing_tailscale_binary(self):
        # 没有 tailscale ⇒ 静默返回, 不影响 SSH 主流程。
        import tailscale_runtime  # type: ignore[import-not-found]
        with patch.object(tailscale_runtime, "resolve_tailscale_bin", return_value=None), \
             patch.object(collect.subprocess, "run") as run:
            collect.warm_tailscale_path(TIMEOUT_ERR)
        run.assert_not_called()
        # stderr 里没有 100.x 地址时也不该发起 ping。
        with patch.object(collect.subprocess, "run") as run:
            collect.warm_tailscale_path("ssh: connect to host 192.168.31.180 port 22: timed out\n")
        run.assert_not_called()
        run.reset_mock()
        collect.warm_tailscale_path(
            "ssh: connect to host 192.168.31.180 port 22: Operation timed out\n")
        run.assert_not_called()

    def test_connection_refused_is_not_retried(self):
        refused = "ssh: connect to host 100.67.160.30 port 22: Connection refused\n"
        with patch.object(collect, "pick_ssh_name", return_value="mbp-5-rex"), \
             patch.object(collect.subprocess, "run", return_value=completed(255, stderr=refused)) as run:
            res = collect.probe_host(lab_host(), "control-01", False)
        self.assertEqual(res["state"], "noaccess")
        self.assertEqual(run.call_count, 1)

    def test_non_lab_no_route_gets_one_native_retry(self):
        err = "ssh: connect to host 192.168.31.180 port 22: No route to host\n"
        with patch.object(collect, "pick_ssh_name", return_value="nas"), \
             patch.object(collect.subprocess, "run", return_value=completed(255, stderr=err)) as run:
            res = collect.probe_host(lab_host(), "control-01", False)
        self.assertEqual(res["state"], "down")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0], run.call_args_list[1].args[0])
        self.ensure.assert_not_called()

    def test_lab_uses_native_ssh_on_the_first_success(self):
        self.dial.return_value = ("192.168.77.10", 22)
        res, commands = self.probe([completed(0, stdout=OK_OUT)])
        self.assertEqual(res["state"], "up")
        self.assertEqual(len(commands), 1)
        self.assertFalse(any(arg.startswith("ProxyCommand=") for arg in commands[0]))
        self.ensure.assert_not_called()
        self.prepare.assert_not_called()

    def test_lab_uses_existing_helper_only_on_second_attempt(self):
        self.dial.return_value = ("192.168.77.10", 22)
        for failure in (LAN_ERR, LAN_ERR.replace("No route to host", "Operation timed out")):
            with self.subTest(failure=failure):
                res, commands = self.probe([completed(255, stderr=failure),
                                            completed(0, stdout=OK_OUT)])
                self.assertEqual(res["state"], "up")
                self.assertEqual(len(commands), 2)
                self.assertEqual([arg for arg in commands[1] if arg not in commands[0]],
                                 ["ProxyCommand=/usr/bin/python3 /tmp/lab_connect.py %h %p"])
                self.assertFalse(any(arg.startswith("ProxyCommand=") for arg in commands[0]))

    def test_native_proxy_errno_is_retried_without_overriding_native_options(self):
        first = completed(255, stderr="lab-connect errno=65\n" + PROXY_EOF)
        second = completed(255, stderr="lab-connect errno=51\n" + PROXY_EOF)
        res, commands = self.probe([first, second])
        self.assertEqual(res["reason"], "285h-01: lab-connect errno=51")
        self.assertEqual(len(commands), 2)
        self.assertEqual(*commands)
        self.ensure.assert_not_called()

    def test_native_banner_timeouts_keep_retry_and_warm_reported_endpoint(self):
        for error, endpoint in (
            ("Connection timed out during banner exchange", None),
            ("Connection to 100.101.117.120 port 22 timed out", "100.101.117.120"),
            ("Connection to node.unit.internal port 2222 timed out", "node.unit.internal"),
        ):
            with self.subTest(error=error), \
                 patch.object(collect, "pick_ssh_name", return_value="285h-01"), \
                 patch.object(collect, "warm_tailscale_path") as warm, \
                 patch.object(collect.subprocess, "run", side_effect=[
                     completed(255, stderr=error + "\n" + PROXY_EOF),
                     completed(0, stdout=OK_OUT),
                 ]) as run:
                result = collect.probe_host(lab_host(), "control-01", False)
                self.assertEqual(result["state"], "up")
                self.assertEqual(run.call_count, 2)
                if endpoint:
                    warm.assert_called_once_with(endpoint)
                else:
                    warm.assert_not_called()

    def test_opaque_or_unapproved_errors_never_retry_or_echo_raw_stderr(self):
        self.dial.return_value = ("192.168.77.10", 22)
        for stderr, state in (
            (PROXY_EOF, "down"), ("lab-connect errno=650\n" + PROXY_EOF, "down"),
            ("opaque secret=unprintable-token", "down"),
            ("Unexpected token=secret reports timed out\n" + PROXY_EOF, "down"),
            ("lab-connect errno=65\nuser@host: Permission denied (publickey).\n" + PROXY_EOF, "noaccess"),
            ("Host key verification failed.\n" + PROXY_EOF, "noaccess"),
            ("Host key verification failed.\nConnection to 100.101.117.120 port 22 timed out\n", "noaccess"),
        ):
            with self.subTest(stderr=stderr):
                res, commands = self.probe([completed(255, stderr=stderr)])
                self.assertEqual(res["state"], state)
                self.assertEqual(len(commands), 1)
                self.assertNotIn("secret", res["reason"])
        self.ensure.assert_not_called()

    def probe(self, replies):
        with patch.object(collect, "pick_ssh_name", return_value="285h-01"), \
             patch.object(collect, "warm_tailscale_path"), \
             patch.object(collect.subprocess, "run", side_effect=replies) as run:
            result = collect.probe_host(lab_host(), "control-01", False)
        return result, [invocation.args[0] for invocation in run.call_args_list]

    def test_two_timeouts_stay_down(self):
        # ⚠ §0.91: SSH 两次超时后, probe_host 会补一次 tailnet 判活(tailnet_alive)。
        #   这里它必须返回 False, 否则真实 tailscale ping 会让用例依赖网络。
        with patch.object(collect, "pick_ssh_name", return_value="285h-01"), \
             patch.object(collect, "warm_tailscale_path") as warm, \
             patch.object(collect, "tailnet_alive", return_value=False) as alive, \
             patch.object(collect.subprocess, "run", side_effect=[
                 completed(255, stderr=TIMEOUT_ERR),
                 completed(255, stderr=TIMEOUT_ERR),
             ]) as run:
            res = collect.probe_host(lab_host(), "control-01", False)
        self.assertEqual(res["state"], "down")
        self.assertIn("Operation timed out", res["reason"])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(warm.call_count, 1)
        self.assertEqual(alive.call_count, 1)

    def test_timeout_then_tailnet_alive_becomes_noaccess_not_down(self):
        # ⚠ §0.91 回归: control-01 的入站 TCP 被 macOS 防火墙 stealth 丢弃, SSH 必超时,
        #   但 tailscale ping 3/3 通(BackendState=Running)⇒ 判 down 是假告警(连续 890 次)。
        #   现在: SSH 不通 + tailnet ping 通 ⇒ noaccess(不可达类), 不是 down(宕机)。
        with patch.object(collect, "pick_ssh_name", return_value="mini-ts"), \
             patch.object(collect, "warm_tailscale_path"), \
             patch.object(collect, "tailnet_alive", return_value=True) as alive, \
             patch.object(collect.subprocess, "run", side_effect=[
                 completed(255, stderr=TIMEOUT_ERR),
                 completed(255, stderr=TIMEOUT_ERR),
             ]):
            res = collect.probe_host(lab_host(), "control-01", False)
        self.assertEqual(res["state"], "noaccess")
        self.assertNotEqual(res["state"], "down")
        self.assertIn("tailscale ping 通", res["reason"])
        self.assertEqual(alive.call_count, 1)

    def test_hung_remote_script_is_not_retried(self):
        with patch.object(collect, "pick_ssh_name", return_value="285h-01"), \
             patch.object(collect.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 40)) as run:
            res = collect.probe_host(lab_host(), "control-01", False)
        self.assertEqual(res["state"], "down")
        self.assertEqual(res["observation_result"], "timeout")
        self.assertEqual(run.call_count, 1)

    def test_mobile_macos_probe_skips_the_blocking_top_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            sentinel = Path(tmp) / "top-was-called"
            fake_uname = bin_dir / "uname"
            fake_uname.write_text("#!/bin/sh\nprintf '%s\\n' Darwin\\n")
            fake_uname.chmod(0o755)
            fake_top = bin_dir / "top"
            fake_top.write_text(f"#!/bin/sh\nprintf called > {sentinel}\nprintf 'CPU usage: 1% user, 2% sys, 97% idle\\n'\n")
            fake_top.chmod(0o755)
            script = collect.PROBE.replace("/usr/bin/top", str(fake_top))
            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}

            result = subprocess.run(
                ["/bin/sh", "-s", "--", "skip_cpu_sample"],
                input=script,
                text=True,
                capture_output=True,
                env=env,
                # 2026-12-17: 全套测试在 load>25 的宿主上 5s 硬超时 flaky（脚本实际在跑，
                # 输出 load1=22 后未及完成）；单独重跑 3/3 通过。放宽至 15s 消除负载敏感，
                # 不影响"skip_cpu_sample 不执行 top"的断言语义。
                timeout=15,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(sentinel.exists(), "mobile probe executed the blocking top command")
        self.assertIn("os=Darwin", result.stdout)
        self.assertIn("cpu_pct=\n", result.stdout)
        self.assertIn("swap_pct=", result.stdout)
        self.assertIn("net_rx_bytes=", result.stdout)

    def test_mobile_macos_probe_passes_skip_flag_to_remote_shell(self):
        with patch.object(collect, "pick_ssh_name", return_value="mbp-ts"), \
             patch.object(collect.subprocess, "run", return_value=completed(
                 0, stdout="os=Darwin\nload1=1.0\nmem_free_pct=50\n")) as run:
            result = collect.probe_host(mobile_mac_host(), "unit-mac-03", False)

        self.assertEqual(result["state"], "up")
        command = run.call_args.args[0]
        self.assertEqual(command[-2:], ["--", "skip_cpu_sample"])

    def test_local_probe_runs_once(self):
        me = lab_host()
        me["id"] = "control-01"
        with patch.object(collect.subprocess, "run", return_value=completed(0, stdout=OK_OUT)) as run:
            res = collect.probe_host(me, "control-01", False)
        self.assertEqual(res["state"], "up")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][0], "sh")


class EffectiveRouteTest(unittest.TestCase):
    def test_explicit_proxy_or_jump_is_not_direct_lab_dial(self):
        for option in ("proxycommand /usr/bin/nc %h %p", "proxyjump work-agent-pve-vm-jump"):
            output = f"hostname 192.168.77.10\nport 22\n{option}\n"
            with self.subTest(option=option), \
                 patch.object(collect.subprocess, "run", return_value=completed(0, stdout=output)):
                self.assertIsNone(collect.direct_lab_dial("um870"))


if __name__ == "__main__":
    unittest.main()
