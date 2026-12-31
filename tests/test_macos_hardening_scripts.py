import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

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
            proc = _run_guard.run(
                ["bash", "-n", str(path)], capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=30,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"bash -n failed for {name}: {proc.stderr or proc.stdout}",
            )

    def test_enable_macos_tailscale_proxy_apply_plist_only_brew_and_custom(self) -> None:
        script = TOOLS_DIR / "enable-macos-tailscale-proxy.sh"
        proxy_url = "http://192.168.77.10:17890"
        # ⚠ 2026-12-21 口径变更: 控制面/登录域**加入** NO_PROXY(直连, 不走救援代理)。
        #   依据(2026-12-21 11:4x 在 unit-mac-02 实测):
        #     · 站点 DNS 已修好 ⇒ dscacheutil 能解析 controlplane.tailscale.com
        #       => 192.200.0.116 / .103 / .109(此前是坏的);
        #     · 直连(绕代理) https://controlplane.tailscale.com/ = HTTP 302 / 0.55s;
        #     · 经代理 http://192.168.77.10:17890 = HTTP 302 / 4.74s
        #       => 直连快约 9 倍, 且绕开 tailscaled 的 proxy DialPlan 怪癖
        #       (实测症状: proxyconnect tcp: failed to resolve 192.168.77.10 ...);
        #     · **自建 DERP 仍然走代理**(下面另有断言钉住) => 站点 WAN 断时的救援路径不受影响。
        #   ⚠ 回退条件: 若站点 DNS 再坏(解析不出 controlplane/login),
        #     必须把这两个域从 NO_PROXY 去掉, 否则 tailscaled 会因解析失败掉出 tailnet。
        expected_no_proxy = (
            "localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,"
            ".local,.ts.net,controlplane.tailscale.com,login.tailscale.com"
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

                proc = _run_guard.run(
                    ["bash", str(script), "--apply-plist-only", str(plist_path), proxy_url],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=30,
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

            proc = _run_guard.run(
                ["bash", str(script), "--apply-plist-only", str(plist_path)],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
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
            proc = _run_guard.run(
                ["bash", str(script), "--stage-only", "--base-dir", str(base_dir), "http://192.168.77.10:17890"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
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
            for derp_endpoint in (
                "derp.fshwjw.top",
                "derp-bj.fshwjw.top",
                "derp-bj2.fshwjw.top",
                "derp-light.fshwjw.top",
                "120.48.23.127",
            ):
                self.assertNotIn(
                    derp_endpoint,
                    text,
                    f"生成的 NAS compose 不得把 {derp_endpoint} 放进 NO_PROXY",
                )
            fw_script = base_dir / "ensure-tailscale-ssh-fw.sh"
            self.assertTrue(fw_script.is_file())
            self.assertEqual(fw_script.stat().st_mode & 0o111, 0o111)
            fw_syntax = _run_guard.run(
                ["bash", "-n", str(fw_script)], capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=30,
            )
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
        proc = _run_guard.run(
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
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("DRY_RUN_OK:", proc.stdout)
        self.assertIn("hostname: unit-bot-09", proc.stdout)
        self.assertIn("static_ip: 192.168.77.29/24", proc.stdout)
        self.assertIn("gateway: 192.168.77.1", proc.stdout)
        self.assertIn("macmini_power_on_ac: 1", proc.stdout)



class EnableMacosTailscaleProxyBootstrapRetryTests(unittest.TestCase):
    """launchctl bootstrap 的 EIO 5 重试与失败回滚契约。

    背景(control-01 实测取证): launchd 对已 bootout 的作业有 5 秒清理窗口
    ("scheduling cleanup in 5 sec after sending Terminated"), 窗口内同名
    bootstrap 返回 EIO 5; 同名作业被 throttle 30 秒时也会在 43ms 内 exit(1)
    并被推迟 30 秒重投。EIO 5 定位停在"罕见瞬态(竞态)"——两次受控复现均未
    触发, 未完全归因, 因此按有界重试处理; 重试耗尽必须回滚到注入前备份,
    避免 tailscaled 停在"已 bootout 但没起来"的失联态。
    """

    PROXY_URL = "http://192.168.77.10:17890"

    def _write_fakes(self, tmpdir, rc_sequence):
        bindir = tmpdir / "bin"
        bindir.mkdir()
        log = tmpdir / "launchctl.log"
        seq = tmpdir / "rc-seq.txt"
        seq.write_text("\n".join(str(rc) for rc in rc_sequence) + "\n")
        count = tmpdir / "bootstrap-count.txt"

        (bindir / "sudo").write_text(
            "#!/bin/bash\n"
            'if [ "$1" = "-v" ]; then exit 0; fi\n'
            'if [ "$1" = "cp" ]; then shift; if [ "$1" = "-a" ]; then set -- -Rp "$2" "$3"; fi; exec /bin/cp "$@"; fi\n'
            'exec "$@"\n'
        )
        (bindir / "launchctl").write_text(
            "#!/bin/bash\n"
            'echo "launchctl $*" >> "$FLEETOPS_TEST_LOG"\n'
            'if [ "$1" = "bootstrap" ]; then\n'
            '  n=$(cat "$FLEETOPS_TEST_COUNT" 2>/dev/null || echo 0)\n'
            '  n=$((n+1))\n'
            '  printf "%s" "$n" > "$FLEETOPS_TEST_COUNT"\n'
            '  rc=$(sed -n "$n"p "$FLEETOPS_TEST_RC_SEQ" 2>/dev/null)\n'
            '  [ -z "$rc" ] && rc=0\n'
            '  echo "bootstrap_attempt=$n rc=$rc" >> "$FLEETOPS_TEST_LOG"\n'
            '  exit "$rc"\n'
            'fi\n'
            'exit 0\n'
        )
        (bindir / "curl").write_text('#!/bin/bash\nprintf "302"\n')
        (bindir / "plutil").write_text("#!/bin/bash\nexit 0\n")
        ts_json = '{"Self":{"Online":true,"Relay":"shanghai"},"Health":[]}'
        (bindir / "tailscale").write_text(
            "#!/bin/bash\ncat <<'JSONEOF'\n" + ts_json + "\nJSONEOF\n"
        )
        for item in bindir.iterdir():
            item.chmod(0o755)
        return {"bindir": bindir, "log": log, "count": count, "seq": seq}

    def _env(self, fakes, tmpdir):
        env = os.environ.copy()
        env["PATH"] = str(fakes["bindir"]) + ":/usr/bin:/bin"
        env["FLEETOPS_BACKUP_DIR"] = str(tmpdir / "backups")
        env["FLEETOPS_TAILSCALE_BIN"] = str(fakes["bindir"] / "tailscale")
        env["FLEETOPS_BOOTSTRAP_SETTLE_SECONDS"] = "0"
        env["FLEETOPS_BOOTSTRAP_RETRY_DELAY_SECONDS"] = "0"
        env["FLEETOPS_TEST_LOG"] = str(fakes["log"])
        env["FLEETOPS_TEST_RC_SEQ"] = str(fakes["seq"])
        env["FLEETOPS_TEST_COUNT"] = str(fakes["count"])
        return env

    def _fixture_plist(self, tmpdir):
        plist_path = tmpdir / "com.tailscale.tailscaled.plist"
        with plist_path.open("wb") as fh:
            plistlib.dump(
                {
                    "Label": "com.tailscale.tailscaled",
                    "KeepAlive": True,
                    "RunAtLoad": True,
                    "ProgramArguments": [
                        "/opt/homebrew/bin/tailscaled",
                        "--state=/var/lib/tailscale/tailscaled.state",
                        "--socket=/var/run/tailscale.brew.sock",
                        "--port",
                        "41641",
                    ],
                },
                fh,
                fmt=plistlib.FMT_XML,
            )
        return plist_path

    def test_bootstrap_eio5_is_retried_then_succeeds(self) -> None:
        script = TOOLS_DIR / "enable-macos-tailscale-proxy.sh"
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._write_fakes(tmpdir, [5, 5, 0])
            plist_path = self._fixture_plist(tmpdir)

            proc = _run_guard.run(
                ["bash", str(script), "--plist", str(plist_path), self.PROXY_URL],
                check=False,
                capture_output=True,
                text=True,
                env=self._env(fakes, tmpdir),
                stdin=subprocess.DEVNULL,
                timeout=60,
            )

            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertIn("bootstrap OK (attempt 3)", proc.stdout)
            self.assertIn("bootstrap attempt 1 failed rc=5", proc.stdout)
            self.assertIn("bootstrap attempt 2 failed rc=5", proc.stdout)

            log = fakes["log"].read_text()
            self.assertIn("bootstrap_attempt=3 rc=0", log)
            self.assertEqual(fakes["count"].read_text().strip(), "3")

            with plist_path.open("rb") as fh:
                updated = plistlib.load(fh)
            self.assertEqual(updated["EnvironmentVariables"]["HTTP_PROXY"], self.PROXY_URL)

    def test_bootstrap_failure_rolls_back_to_backup_and_exits_nonzero(self) -> None:
        script = TOOLS_DIR / "enable-macos-tailscale-proxy.sh"
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            fakes = self._write_fakes(tmpdir, [5, 5, 5, 5, 5, 6])
            plist_path = self._fixture_plist(tmpdir)

            proc = _run_guard.run(
                ["bash", str(script), "--plist", str(plist_path), self.PROXY_URL],
                check=False,
                capture_output=True,
                text=True,
                env=self._env(fakes, tmpdir),
                stdin=subprocess.DEVNULL,
                timeout=60,
            )

            self.assertEqual(proc.returncode, 1, proc.stderr or proc.stdout)
            self.assertIn("bootstrap", proc.stderr)
            self.assertIn("回滚", proc.stderr)

            log = fakes["log"].read_text()
            self.assertIn("bootstrap_attempt=4 rc=5", log)

            backups = list((tmpdir / "backups").glob("com.tailscale.tailscaled.plist.bak-*"))
            self.assertEqual(len(backups), 1)
            with plist_path.open("rb") as fh:
                restored = plistlib.load(fh)
            self.assertNotIn("EnvironmentVariables", restored)
            self.assertEqual(restored["Label"], "com.tailscale.tailscaled")


if __name__ == "__main__":
    unittest.main()
