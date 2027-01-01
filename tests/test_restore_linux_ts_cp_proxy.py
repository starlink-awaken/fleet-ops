"""restore-linux-tailscaled-cp-proxy.sh 预检、跨窗口验收与自动回滚测试（PATH stub 模拟时钟）。"""
import json
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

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

        (bindir / "sleep").write_text(f'#!/bin/sh\nc=$(cat "{clock}"); echo $((c + $1)) > "{clock}"\n')
        (bindir / "systemctl").write_text(f'#!/bin/sh\nif [ "$1" = "restart" ]; then echo 0 > "{clock}"; fi\nexit 0\n')
        body = "502" if proxy_fail else "200"
        (bindir / "curl").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{root / "curl_args.log"}"\nprintf "%s" "{body}"\nexit 0\n')

        mode = fail_window[2] if fail_window else "0"
        if mode == "starting":
            bad_json = json.dumps({"BackendState": "Starting", "Self": {"Online": False},
                                   "Health": ["Tailscale is starting. Please wait."]})
        elif mode == "needslogin":
            bad_json = json.dumps({"BackendState": "NeedsLogin", "Self": {"Online": False}, "Health": []})
        else:
            has_health = mode == "1"
            bad_json = json.dumps({"BackendState": "Running", "Self": {"Online": False},
                                   "Health": ["map timeout"] if has_health else []})
        good_json = json.dumps({"BackendState": "Running", "Self": {"Online": True}, "Health": []})
        fw_s, fw_e = (str(fail_window[0]), str(fail_window[1])) if fail_window else ("", "0")
        lines = [
            "#!/bin/sh",
            f'c=$(cat "{clock}")',
            f'if [ -n "{fw_s}" ] && [ "$c" -ge {fw_s or "0"} ] && [ "$c" -lt {fw_e} ]; then',
            f"  echo {shlex.quote(bad_json)}",
            "else",
            f"  echo {shlex.quote(good_json)}",
            "fi",
            "",
        ]
        (bindir / "tailscale").write_text("\n".join(lines))
        for name in ("sleep", "systemctl", "curl", "tailscale"):
            (bindir / name).chmod(0o755)
        env = dict(os.environ, PATH=str(bindir) + ":" + os.environ.get("PATH", ""))
        return env, dd, bak_root, direct

    def run_script(self, args, env):
        return _run_guard.run(
            ["bash", str(SCRIPT), *args], capture_output=True, text=True,
            timeout=20, env=env,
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
            self.assertIn("http://192.168.77.10:17890", (dd / "40-http-controlplane-proxy.conf").read_text())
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
            # 125/155 稳态段连续软抖动 → 稳态段未全 OK → 回滚
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(120, 999, "0"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("t=155s SOFT_ONLINE_BLIP", r.stdout)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)
            self.assertFalse((dd / "40-http-controlplane-proxy.conf").exists())

    def test_initial_convergence_blips_but_tail3_ok_passes(self):
        with TemporaryDirectory() as td:
            # 复刻 i9 实测曲线：20s/60s 初始收敛软抖动，125/155 及以后全 OK → 通过
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(10, 65, "0"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)
            self.assertIn("RESULT: PASS", r.stdout)
            self.assertTrue((dd / "40-http-controlplane-proxy.conf").exists())

    def test_initial_window_blip_recovers_and_passes(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(40, 70, "0"))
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

    def test_starting_state_is_soft_not_hard_fail(self):
        with TemporaryDirectory() as td:
            # 重启后前 20s 处于 Starting 且带 warming-up Health，60s 后全恢复 → 通过不回滚
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(1, 25, "starting"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)
            self.assertIn("t=20s SOFT_STARTING", r.stdout)
            self.assertIn("RESULT: PASS", r.stdout)
            self.assertTrue((dd / "40-http-controlplane-proxy.conf").exists())

    def test_needs_login_is_hard_fail_immediate_rollback(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td), fail_window=(1, 999, "needslogin"))
            r = self.run_script(["--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("t=20s HARD_FAIL", r.stderr)
            self.assertNotIn("t=60s", r.stdout, "NeedsLogin 应立即中止并回滚，不等后续采样")
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)

    def test_dry_run_makes_no_changes(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, direct = self.setup_env(Path(td))
            r = self.run_script(["--dry-run", "--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual((dd / "90-direct-clean.conf").read_text(), direct)
            self.assertEqual(list(bak_root.glob("tailscale-cp-proxy-*")), [])


    def test_precheck_curl_never_passes_noproxy_star(self):
        with TemporaryDirectory() as td:
            env, dd, bak_root, _ = self.setup_env(Path(td))
            r = self.run_script(["--dry-run", "--mock-dir", str(Path(td)), "--dropin-dir", str(dd),
                                 "--backup-root", str(bak_root)], env)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            args = (Path(td) / "curl_args.log").read_text().splitlines()
            np_vals = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--noproxy"]
            self.assertNotIn("*", np_vals)
            self.assertIn("", np_vals)
            self.assertIn("-x", args)

if __name__ == "__main__":
    unittest.main()
