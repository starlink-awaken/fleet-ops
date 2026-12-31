"""restore-linux-tailscaled-cp-proxy.sh 预检、跨窗口验收与自动回滚测试（PATH stub 模拟时钟）。"""
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "restore-linux-tailscaled-cp-proxy.sh"


class RestoreTsCpProxyTest(unittest.TestCase):
    def setup_env(self, root, proxy_fail=False, fail_window=None):
        root.mkdir(parents=True, exist_ok=True)
        bindir = root / "bin"
        bindir.mkdir()
        clock = root / "clock"
        clock.write_text("0")
        dd = root / "dropins"
        dd.mkdir()
        direct = '[Service]\nEnvironment="HTTP_PROXY=" "HTTPS_PROXY=" "http_proxy=" "https_proxy="\n'
        (dd / "90-direct-clean.conf").write_text(direct)
        (dd / "10-keep-me.conf").write_text("[Service]\nEnvironment=KEEP_ME=1\n")
        bak_root = root / "backups"
        bak_root.mkdir()

        (bindir / "sleep").write_text(
            "#!/bin/sh\n"
            f'c=$(cat "{clock}"); c=$((c + $1)); echo "$c" > "{clock}"\n'
        )
        (bindir / "systemctl").write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "restart" ]; then echo 0 > "' + str(clock) + '"; fi\n'
            'exit 0\n'
        )
        curl_exit_body = "502" if proxy_fail else "200"
        (bindir / "curl").write_text(f"#!/bin/sh\nprintf '%s' '{curl_exit_body}'\nexit 0\n")
        # fail_window: (start, end, with_health_bool) 在该时钟区间返回 Online=false
        fw_start, fw_end, fw_health = (str(fail_window[0]), str(fail_window[1]), fail_window[2]) if fail_window else ("", "", "0")
        (bindir / "tailscale").write_text(
            "#!/bin/sh\n"
            f'c=$(cat "{clock}")\n'
            'if [ "' + fw_start + '" != "" ] && [ "$c" -ge ' + (fw_start or "0") + ' ] && [ "$c" -lt ' + (fw_end or "0") + ' ]; then\n'
            f'  echo \'{{"BackendState":"Running","Self":{{"Online":false}},"Health":' + ('["map timeout"]' if fw_health == "1" else '[]') + '}}\'\n'
            'else\n'
            '  echo \'{"BackendState":"Running","Self":{"Online":true},"Health":[]}\'\n'
            'fi\n'
        )
        for f in ("sleep", "systemctl", "curl", "tailscale"):
            (bindir / f).chmod(0o755)
        env = dict(os.environ, PATH=str(bindir) + ":" + os.environ.get("PATH", ""),
                   MOCK_PROXY_FAIL="1" if proxy_fail else "")
        return env, dd, bak_root, direct

    def run_script(self, args, env):
        return subprocess.run(
            ["bash", str(SCRIPT), *args], capture_output=True, text=True,
            timeout=20, stdin=subprocess.DEVNULL, env=env,
        )

    def test_happy_path_crosses_window_and_rollback_restores(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("RESULT: PASS", r.stdout)
            self.assertIn("t=155s OK", r.stdout)
            self.assertFalse((dd / "90-direct-clean.conf").exists())
            conf = (dd / "40-http-controlplane-proxy.conf").read_text()
            self.assertIn("http://192.168.77.10:17890", conf)
            self.assertEqual((dd / "10-keep-me.conf").read_text(), "[Service]\nEnvironment=KEEP_ME=1\n")

            baks = list(bak_root.glob("tailscale-cp-proxy-*"))
            self.assertEqual(len(baks), 1)
            r2 = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                  "--rollback", str(baks[0])], env)
            self.assertEqual(r2.returncode, 0, msg=r2.stderr)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)
            self.assertFalse((dd / "40-http-controlplane-proxy.conf").exists())

    def test_proxy_unreachable_refuses_without_touching_files(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td), proxy_fail=True)
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)
            self.assertFalse((dd / "40-http-controlplane-proxy.conf").exists())
            self.assertEqual(list(bak_root.glob("tailscale-cp-proxy-*")), [])

    def test_persistent_online_blip_at_end_auto_rolls_back(self):
        with TemporaryDirectory() as td:
            # 120 之后持续 Online=false：125s 与 155s 连续软抖动且末点未恢复 → 回滚
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(120, 999, "0"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("t=155s SOFT_ONLINE_BLIP", r.stdout)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)
            self.assertFalse((dd / "40-http-controlplane-proxy.conf").exists())

    def test_single_isolated_online_blip_recovers_and_passes(self):
        with TemporaryDirectory() as td:
            # 120~130 之间一次孤立 Online=false(Health=[])，60s 后 155s 已恢复 → 通过
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(120, 130, "0"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("RESULT: PASS", r.stdout)
            self.assertTrue((dd / "40-http-controlplane-proxy.conf").exists())

    def test_health_warning_triggers_immediate_rollback(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(55, 999, "1"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("HARD_FAIL", r.stderr)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)

    def test_dry_run_makes_no_changes(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td))
            r = self.run_script(["--dry-run", "--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)
            self.assertEqual(list(bak_root.glob("tailscale-cp-proxy-*")), [])


if __name__ == "__main__":
    unittest.main()
