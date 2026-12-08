"""ts_proxy_watchdog 单元测试: 端到端代理探测、自愈阈值与 curl 退出码取值口径。

背景 (2026-12-08 实测事故):
    代理进程未重启、三条 SOCKS5 上行全部健康, 但代理的请求处理链路在 10:22-10:29
    完全静默 (日志在 10:00:03 之后到 10:29:29 之间无任何条目), 导致 unit-mac-01..04
    同时无法访问 Tailscale 控制面并掉出 tailnet。
    旧版 watchdog 只探测各条 SOCKS 上行与代理进程存活, 无法发现该故障面;
    本测试锁定新增的端到端探测行为。
"""
import re
import unittest
from pathlib import Path

WATCHDOG = Path(__file__).resolve().parent.parent / "tools" / "ts_proxy_watchdog.sh"


def _read_watchdog() -> str:
    return WATCHDOG.read_text(encoding="utf-8")


class WatchdogSourceContractTests(unittest.TestCase):
    """静态结构断言: 保证端到端探测与自愈逻辑不会被静默删除。"""

    def setUp(self):
        self.src = _read_watchdog()

    def test_watchdog_file_exists_and_is_bash(self):
        self.assertTrue(WATCHDOG.exists(), "tools/ts_proxy_watchdog.sh 必须存在")
        self.assertTrue(self.src.startswith("#!/usr/bin/env bash"))

    def test_has_end_to_end_probe_through_proxy_itself(self):
        """必须经代理自身(--proxy)发真实请求, 而非只测 SOCKS 上行。"""
        self.assertIn("--proxy", self.src, "watchdog 必须含 --proxy 端到端探测")
        self.assertRegex(
            self.src,
            r"--proxy\s+\"?\$\{?PROXY_PROBE_URL",
            "端到端探测必须走 PROXY_PROBE_URL 指向的代理入口",
        )

    def test_end_to_end_probe_targets_controlplane(self):
        """端到端探测的目标必须是控制面域名(与 PROBE_URL 同源)。"""
        self.assertRegex(self.src, r'PROBE_URL="https://controlplane\.tailscale\.com/"')

    def test_proxy_probe_uses_separate_failure_state_file(self):
        """代理的失败计数必须与各隧道分开, 否则互相干扰。"""
        self.assertIn("PROXY_FAIL_FILE", self.src)
        self.assertRegex(self.src, r'PROXY_FAIL_FILE="\$\{STATE_DIR\}/[^"]*proxy[^"]*"')

    def test_end_to_end_failure_triggers_proxy_restart(self):
        """连续失败达阈值必须重启代理进程(这是本次事故缺失的自愈动作)。"""
        self.assertIn("HEAL restarting ts-controlplane-proxy.service", self.src)
        self.assertIn("systemctl restart ts-controlplane-proxy.service", self.src)

    def test_health_codes_cover_redirects(self):
        """健康判定必须接受 3xx 重定向(控制面根路径实测返回 302)。"""
        for code in ("200", "301", "302", "307", "308"):
            self.assertIn(f'"{code}"', self.src, f"健康码 {code} 必须在判定集合内")

    def test_failure_counter_is_not_reset_on_first_failure(self):
        """首次失败只累加计数, 不得立刻重启(与隧道探测保持同样的防抖口径)。"""
        block = self.src.split("PROXY_FAIL_FILE", 1)[-1]
        self.assertIn("consecutive_failures", block)
        self.assertIn("curr=$((prev + 1))", block)
        self.assertIn("curr >= FAIL_THRESHOLD", block)

    def test_curl_failure_yields_exactly_000_not_concatenated_code(self):
        """curl 失败时 -w 已输出 '000', 再 || echo 000 会得到 '000000'。

        旧写法 `|| echo 000` 与 `-w '%{http_code}'` 叠加会产生 '000000';
        本测试锁定规范写法: 用 `|| code=000` 覆盖而非追加。
        """
        self.assertNotRegex(
            self.src,
            r"-w\s+'%\{http_code\}'[^\n]*\|\|\s*echo\s+000",
            "curl 失败处理不得用 `|| echo 000`(会与 -w 输出叠加成 000000)",
        )
        self.assertRegex(self.src, r"\|\|\s*code=000", "SOCKS 探测失败应写成 || code=000")
        self.assertRegex(self.src, r"\|\|\s*proxy_code=000", "端到端探测失败应写成 || proxy_code=000")

    def test_script_passes_strict_mode(self):
        self.assertIn("set -euo pipefail", self.src)


class WatchdogBehaviorTests(unittest.TestCase):
    """行为级断言: 用假 systemctl/curl 驱动脚本, 验证自愈真的发生。"""

    def _run_with_fakes(self, tmpdir: Path, fake_bin: Path) -> str:
        import os
        import subprocess

        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}:{env['PATH']}"
        # 覆盖 STATE_DIR 指向临时目录, 避免污染真实 /run
        src = _read_watchdog().replace(
            'STATE_DIR="/run/ts-proxy-watchdog"', f'STATE_DIR="{tmpdir}"'
        )
        script = tmpdir / "watchdog_under_test.sh"
        script.write_text(src, encoding="utf-8")
        script.chmod(0o755)

        result = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        return result.stdout + result.stderr

    def _make_fakes(self, fake_bin: Path, *, proxy_code: str, socks_code: str = "200") -> Path:
        fake_bin.mkdir(parents=True, exist_ok=True)
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            "#!/usr/bin/env bash\n"
            'echo "systemctl $*" >> "${FAKE_LOG}"\n'
            'if [[ "$1" == "is-active" ]]; then exit 0; fi\n'
            "exit 0\n",
            encoding="utf-8",
        )
        systemctl.chmod(0o755)

        curl = fake_bin / "curl"
        curl.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ "$*" == *"--proxy"* ]]; then\n'
            f'  printf "%s" "{proxy_code}"\n'
            "  exit 0\n"
            "fi\n"
            f'printf "%s" "{socks_code}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        curl.chmod(0o755)
        return fake_bin

    def test_healthy_proxy_is_not_restarted(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = self._make_fakes(root / "bin", proxy_code="302")
            log = root / "calls.log"
            import os

            os.environ["FAKE_LOG"] = str(log)
            out = self._run_with_fakes(root, fake_bin)

            self.assertNotIn(
                "HEAL restarting ts-controlplane-proxy.service",
                out,
                "端到端探测健康时不得重启代理",
            )
            calls = log.read_text(encoding="utf-8") if log.exists() else ""
            self.assertNotIn(
                "restart ts-controlplane-proxy.service",
                calls,
                "健康时不得对代理执行 systemctl restart",
            )

    def test_proxy_restart_triggered_after_threshold(self):
        """端到端探测连续失败达阈值 => 必须重启代理(本次事故缺失的动作)。"""
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = self._make_fakes(root / "bin", proxy_code="000")
            log = root / "calls.log"
            os.environ["FAKE_LOG"] = str(log)

            # 第一次: 计数到 1, 不重启
            out1 = self._run_with_fakes(root, fake_bin)
            self.assertIn("WARN ts-controlplane-proxy.service", out1)
            self.assertNotIn("HEAL restarting ts-controlplane-proxy.service", out1)
            calls1 = log.read_text(encoding="utf-8") if log.exists() else ""
            self.assertNotIn("restart ts-controlplane-proxy.service", calls1)

            # 第二次: 计数达阈值 => 重启
            out2 = self._run_with_fakes(root, fake_bin)
            self.assertIn("HEAL restarting ts-controlplane-proxy.service", out2)
            calls2 = log.read_text(encoding="utf-8") if log.exists() else ""
            self.assertIn("restart ts-controlplane-proxy.service", calls2)

    def test_failure_counter_resets_after_recovery(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = root / "bin"
            fake_bin.mkdir(parents=True, exist_ok=True)
            # 先造一次失败(计数=1), 再造健康(应清零并报 RECOVERED)
            self._make_fakes(fake_bin, proxy_code="000")
            os.environ["FAKE_LOG"] = str(root / "calls.log")
            self._run_with_fakes(root, fake_bin)

            # 换成健康版本
            self._make_fakes(fake_bin, proxy_code="200")
            out = self._run_with_fakes(root, fake_bin)
            self.assertIn("RECOVERED ts-controlplane-proxy.service", out)

    def test_never_uses_batch_unload_or_wildcard_restart(self):
        """守护脚本不得做批量停服类动作(只允许重启自己管的那一个 unit)。"""
        src = _read_watchdog()
        restarts = re.findall(r"systemctl restart \"?([^\s\"']+)", src)
        for target in restarts:
            self.assertIn(
                target,
                {
                    "ts-controlplane-proxy.service",
                    "$unit",
                    "wg-quick@wg-tsproxy.service",
                },
                f"出现未预期的重启目标: {target}",
            )


if __name__ == "__main__":
    unittest.main()
