import pathlib
import plistlib
import subprocess
import tempfile
import unittest

TOOLS_DIR = pathlib.Path(__file__).resolve().parent.parent / "tools"


class MacosHardeningScriptsTests(unittest.TestCase):
    def test_shell_scripts_syntax_ok(self) -> None:
        scripts = [
            "fix-unit-mac-01-omlx-plist.sh",
            "install-unit-mac-01-splash-daemons.sh",
            "install-unit-mac-02-splash-daemons.sh",
            "enable-macos-tailscale-proxy.sh",
            "enable-unit-tailscale-proxy.sh",
            "enable-macmini-power-on-ac.sh",
            "deploy-unit-nas-tailscale.sh",
            "onboard-unit-linux.sh",
        ]
        for name in scripts:
            path = TOOLS_DIR / name
            self.assertTrue(path.is_file(), f"missing script: {path}")
            proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
            self.assertEqual(
                proc.returncode,
                0,
                f"bash -n failed for {name}: {proc.stderr or proc.stdout}",
            )

    def test_enable_macos_tailscale_proxy_apply_plist_only_brew_and_custom(self) -> None:
        script = TOOLS_DIR / "enable-macos-tailscale-proxy.sh"
        proxy_url = "http://192.168.77.10:17890"
        expected_no_proxy = (
            "localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,"
            ".local,.ts.net"
        )

        fixtures = {
            "sh.brew.tailscale.plist": {
                "KeepAlive": True,
                "Label": "sh.brew.tailscale",
                "LimitLoadToSessionType": ["Aqua", "Background", "LoginWindow", "StandardIO", "System"],
                "ProgramArguments": ["/opt/homebrew/opt/tailscale/bin/tailscaled"],
                "RunAtLoad": True,
                "EnvironmentVariables": {"EXISTING_KEY": "keep-me"},
            },
            "com.tailscale.tailscaled.plist": {
                "KeepAlive": True,
                "Label": "com.tailscale.tailscaled",
                "ProgramArguments": [
                    "/opt/homebrew/bin/tailscaled",
                    "--state=/var/lib/tailscale/tailscaled.state",
                    "--socket=/var/run/tailscale.brew.sock",
                    "--port",
                    "41642",
                ],
                "RunAtLoad": True,
                "ProcessType": "Background",
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            for filename, payload in fixtures.items():
                plist_path = pathlib.Path(tmpdir) / filename
                with plist_path.open("wb") as fh:
                    plistlib.dump(payload, fh, fmt=plistlib.FMT_XML)

                proc = subprocess.run(
                    ["bash", str(script), "--apply-plist-only", str(plist_path), proxy_url],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

                with plist_path.open("rb") as fh:
                    updated = plistlib.load(fh)

                self.assertEqual(updated["Label"], payload["Label"])
                self.assertEqual(updated["ProgramArguments"], payload["ProgramArguments"])
                self.assertEqual(updated["KeepAlive"], True)

                env = updated["EnvironmentVariables"]
                for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
                    self.assertEqual(env[key], proxy_url)
                self.assertEqual(env["NO_PROXY"], expected_no_proxy)
                self.assertEqual(env["no_proxy"], expected_no_proxy)
                # ⚠⚠⚥ 自建 DERP 端点**不许**出现在 NO_PROXY 里(2026-12-10 实测, 台账 §0.61):
                #   站点 WAN 断 ⇒⇒ 直连必败 ⇒⇒ 写了就会绕过救援代理去直连
                #   ⇒⇒ 站点退回公共 DERP ⇒⇒ 与对端不同中继 ⇒⇒ 数据面不通
                #   ⇒⇒ 也就是把 §0.60 刚修好的「站点用回自己的中国中继」打回原形。
                for derp_endpoint in ("derp.fshwjw.top", "derp-bj2.fshwjw.top",
                                      "120.48.23.127", "derp-bj.fshwjw.top",
                                      "derp-light.fshwjw.top"):
                    self.assertNotIn(derp_endpoint, env["NO_PROXY"],
                                     f"{derp_endpoint} 不许进 NO_PROXY ⇒⇒ 会绕过救援代理直连")
                if "EnvironmentVariables" in payload:
                    self.assertEqual(env["EXISTING_KEY"], "keep-me")

    def test_fix_unit_mac_01_omlx_plist_apply_only(self) -> None:
        script = TOOLS_DIR / "fix-unit-mac-01-omlx-plist.sh"
        fixture = {
            "Label": "com.local.work-agent.studio-omlx",
            "KeepAlive": {"SuccessfulExit": False},
            "RunAtLoad": False,
            "ProgramArguments": [
                "/Users/xiamingxing/Applications/oMLX.app/Contents/MacOS/omlx-cli",
                "serve",
                "--port",
                "8000",
            ],
            "EnvironmentVariables": {
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HUB_DISABLE_XET": "1",
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "NO_PROXY": "localhost,127.0.0.1,::1,.local,.ts.net",
                "TOKENIZERS_PARALLELISM": "false",
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            plist_path = pathlib.Path(tmpdir) / "com.local.work-agent.studio-omlx.plist"
            with plist_path.open("wb") as fh:
                plistlib.dump(fixture, fh, fmt=plistlib.FMT_XML)

            proc = subprocess.run(
                ["bash", str(script), "--apply-plist-only", str(plist_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

            with plist_path.open("rb") as fh:
                updated = plistlib.load(fh)

            self.assertIs(updated["KeepAlive"], True)
            self.assertIs(updated["RunAtLoad"], True)
            self.assertEqual(updated["ProgramArguments"], fixture["ProgramArguments"])

            env = updated["EnvironmentVariables"]
            for removed in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NODE_USE_ENV_PROXY"):
                self.assertNotIn(removed, env)
            self.assertEqual(env["HF_HUB_DISABLE_TELEMETRY"], "1")
            self.assertEqual(env["HF_HUB_DISABLE_XET"], "1")
            self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1,::1,.local,.ts.net")
            self.assertEqual(env["TOKENIZERS_PARALLELISM"], "false")

    def test_deploy_unit_nas_tailscale_stage_only(self) -> None:
        script = TOOLS_DIR / "deploy-unit-nas-tailscale.sh"
        with tempfile.TemporaryDirectory() as tmpdir:
            base_dir = pathlib.Path(tmpdir) / "ts-nas"
            proc = subprocess.run(
                ["bash", str(script), "--stage-only", "--base-dir", str(base_dir), "http://192.168.77.10:17890"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            compose_path = base_dir / "docker-compose.yml"
            self.assertTrue(compose_path.is_file())
            self.assertTrue((base_dir / "state").is_dir())
            text = compose_path.read_text()
            self.assertIn("image: ghcr.io/tailscale/tailscale:stable", text)
            self.assertIn('TS_USERSPACE: "false"', text)
            self.assertIn("unit-nas-01-tailscale", text)
            self.assertIn("HTTP_PROXY: http://192.168.77.10:17890", text)
            self.assertIn("derp-light.fshwjw.top", text)
            fw_script = base_dir / "ensure-tailscale-ssh-fw.sh"
            self.assertTrue(fw_script.is_file())
            self.assertEqual(fw_script.stat().st_mode & 0o111, 0o111)
            fw_syntax = subprocess.run(["bash", "-n", str(fw_script)], capture_output=True, text=True)
            self.assertEqual(fw_syntax.returncode, 0, fw_syntax.stderr)
            fw_text = fw_script.read_text()
            self.assertIn("UG_SSH_INPUT", fw_text)
            self.assertIn("-i tailscale0 -s 100.64.0.0/10 -p tcp --dport 22 -j ACCEPT", fw_text)
            self.assertIn("fd7a:115c:a1e0::/48", fw_text)
            script_text = script.read_text()
            self.assertIn("ensure_docker_daemon", script_text)
            self.assertIn("install_tailscale_ssh_firewall", script_text)
            self.assertIn("unit-nas-tailscale-ssh-fw.timer", script_text)
            self.assertIn("systemctl reset-failed", script_text)
            self.assertIn("systemctl start containerd.service docker.socket docker.service", script_text)
            self.assertIn("journalctl -u docker.service", script_text)
            self.assertIn('state == "NeedsLogin" and auth', script_text)
            self.assertNotIn("systemctl enable docker", script_text)

    def test_onboard_unit_linux_dry_run(self) -> None:
        script = TOOLS_DIR / "onboard-unit-linux.sh"
        proc = subprocess.run(
            [
                "bash",
                str(script),
                "--hostname",
                "unit-bot-09",
                "--ip",
                "192.168.77.29/24",
                "--macmini-power-on-ac",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("DRY_RUN_OK:", proc.stdout)
        self.assertIn("hostname: unit-bot-09", proc.stdout)
        self.assertIn("static_ip: 192.168.77.29/24", proc.stdout)
        self.assertIn("gateway: 192.168.77.1", proc.stdout)
        self.assertIn("macmini_power_on_ac: 1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
