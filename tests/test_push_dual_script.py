"""push_dual.sh 推送预算、URL 编码与脱敏诊断日志契约测试（PATH stub curl）。"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "push_dual.sh"


class PushDualScriptTest(unittest.TestCase):
    def make_env(self, root, bark_body='{"code":200}', bark_http=200, bark_exit=0):
        stubs = root / "bin"
        stubs.mkdir()
        home = root / "home"
        (home / ".config" / "fleet-ops").mkdir(parents=True)
        key_file = home / ".config" / "fleet-ops" / "bark.key"
        key_file.write_text("SECRET_BARK_KEY_123456\n")
        log_file = home / "state" / "push_dual.log"
        args_dir = root / "curl_calls"
        args_dir.mkdir()
        counter = root / "counter"
        counter.write_text("0")
        stub = stubs / "curl"
        stub.write_text(
            "#!/bin/bash\n"
            f'n=$(cat "{counter}"); n=$((n+1)); echo "$n" > "{counter}"\n'
            f'printf "%s\\n" "$@" > "{args_dir}/call_$n.txt"\n'
            'is_ntfy=0\n'
            'for a in "$@"; do case "$a" in *"/fleet-crit-"*) is_ntfy=1 ;; esac; done\n'
            'if [ "$is_ntfy" -eq 1 ]; then\n'
            "  printf '%s\\n200\\n' '{\"id\":\"abc\"}'\n"
            "  exit 0\n"
            "fi\n"
            f"printf '%s\\n{bark_http}\\n' '{bark_body}'\n"
            f"exit {bark_exit}\n"
        )
        stub.chmod(0o755)
        env = dict(os.environ, PATH=str(stubs) + ":" + os.environ.get("PATH", ""), HOME=str(home),
                   PUSH_DUAL_LOG_FILE=str(log_file))
        return env, log_file, args_dir

    def run_push(self, env, title, body):
        return subprocess.run(
            ["bash", str(SCRIPT), title, body],
            capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL, env=env,
        )

    def test_success_and_budget_and_noproxy(self):
        with TemporaryDirectory() as td:
            env, log_file, args_dir = self.make_env(Path(td))
            r = self.run_push(env, "[CRIT] host/check", "v=1 次/2m")
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("BARK_ACCEPTED", r.stdout)
            files = sorted(args_dir.glob("call_*.txt"), key=lambda p: int(p.stem.split("_")[1]))
            self.assertEqual(len(files), 2)
            for f in files:
                args = f.read_text().splitlines()
                self.assertIn("--noproxy", args)
                self.assertIn("*", args)
            a1 = (args_dir / "call_1.txt").read_text().splitlines()
            a2 = (args_dir / "call_2.txt").read_text().splitlines()
            self.assertIn("5", [a1[i + 1] for i, x in enumerate(a1[:-1]) if x == "-m"])
            self.assertIn("12", [a2[i + 1] for i, x in enumerate(a2[:-1]) if x == "-m"])
            # 总串行超时预算必须严格小于 notify.py timeout=20
            self.assertLess(5 + 12, 20)
            log_text = log_file.read_text()
            row = json.loads(log_text.strip())
            self.assertEqual(row["rc"], 0)
            self.assertEqual(row["bark"], "accepted")
            self.assertNotIn("SECRET_BARK_KEY", log_text)
            self.assertNotIn("次/2m", log_text)

    def test_bark_non200_logs_http_code_and_no_secrets(self):
        with TemporaryDirectory() as td:
            env, log_file, args_dir = self.make_env(Path(td), bark_body='{"code":400,"message":"bad"}', bark_http=400)
            r = self.run_push(env, "[CRIT] studio-01/tb_ip_acio", "tb_ip_acio_fw_2m=93次/2m (>= 40)")
            self.assertEqual(r.returncode, 1)
            self.assertIn("BARK_FAIL(http_400)", r.stdout)
            self.assertNotIn("BARK_ACCEPTED", r.stdout)
            log_text = log_file.read_text()
            row = json.loads(log_text.strip())
            self.assertEqual(row, {**row, "rc": 1, "bark": "http_400"})
            self.assertNotIn("SECRET_BARK_KEY_123456", log_text)
            self.assertNotIn("tb_ip_acio_fw_2m=93", log_text)
            # URL 中的 '/' 必须编码为 %2F
            b_args = (args_dir / "call_2.txt").read_text()
            self.assertIn("api.day.app", b_args)
            self.assertIn("%2F", b_args)


if __name__ == "__main__":
    unittest.main()
