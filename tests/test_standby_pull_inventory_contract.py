"""备用机清单拉取器（scripts/standby_pull_inventory.sh）的契约测试。

锁住的是 2026-12-22 实测得出的几条硬约束：

  A. 静态契约
     ① 脚本存在、可执行、bash 语法正确；
     ② ssh 必须显式 -i 私钥 + IdentitiesOnly=yes + BatchMode=yes
        —— ssh 默认只试 id_rsa/id_ecdsa/id_ed25519，**非标准文件名**
        （id_ed25519_standby）不会被自动提供 ⇒ 实测表现为 "Permission denied (publickey)"；
     ③ ssh 必须带 -n（不吃 stdin）—— 否则会吞掉脚本自身的输入；
     ④ 默认走「备用机 → 中枢」的拉取方向（tag:hub → tag:ops tcp:22 已放行，零 ACL 变更）；
     ⑤ 远端**只读**：命令里只允许 stat/cat，不许出现写操作；
     ⑥ 替换必须走「同目录临时文件 + mv」（原子）且带 JSON 校验；
     ⑦ 拉取集合**不得**包含本地写文件（access-counts / alerts / maintenance）。

  B. 功能契约（用假 ssh 模拟远端，脚本本体不改一行）
     ① 远端更新 ⇒ 本地被更新为远端内容，且 mtime 取远端 mtime；
     ② 远端不比本地新 ⇒ 跳过，本地文件逐字节不动；
     ③ SSH 失败 ⇒ 本地文件不动，脚本 exit 0（备用机不能因上游故障自己报警）；
     ④ 远端副本 JSON 坏 ⇒ 本地文件不动（坏数据不污染现网）。
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "standby_pull_inventory.sh"

# 假 ssh：把远端目录里的同名文件当作远端内容返回，mtime 走 stderr。
FAKE_SSH = r"""#!/usr/bin/env python3
import os, re, sys
args = sys.argv[1:]
cmd = args[-1]
paths = re.findall(r"'([^']+)'", cmd)
if not paths:
    sys.stderr.write("fake-ssh: no path in command\\n"); sys.exit(2)
rec = os.environ.get("FAKE_SSH_RECORD")
if rec:
    with open(rec, "a", encoding="utf-8") as fh:
        fh.write(cmd + "\n")
if os.environ.get("FAKE_SSH_FAIL"):
    sys.stderr.write("fake-ssh: forced failure\n"); sys.exit(255)
base = os.path.basename(paths[0])
remote = os.path.join(os.environ["FAKE_REMOTE"], base)
try:
    st = os.stat(remote)
except OSError:
    sys.stderr.write("fake-ssh: no such file\n"); sys.exit(1)
sys.stderr.write(str(int(st.st_mtime)) + "\n")
with open(remote, "r", encoding="utf-8") as fh:
    sys.stdout.write(fh.read())
"""


class StandbyPullContract(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="standby-pull-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        fake = self.bin / "ssh"
        fake.write_text(FAKE_SSH, encoding="utf-8")
        fake.chmod(0o755)
        self.remote = self.tmp / "remote"
        self.remote.mkdir()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.key = self.tmp / "id_ed25519_standby"
        self.key.write_text("fake-private-key\n", encoding="utf-8")
        self.key.chmod(0o600)
        self.record = self.tmp / "ssh-cmd.log"

    def _env(self, **extra):
        env = dict(os.environ)
        env.update({
            "PATH": f"{self.bin}:{env['PATH']}",
            "FAKE_REMOTE": str(self.remote),
            "FAKE_SSH_RECORD": str(self.record),
            "PRIMARY_HOST": "100.111.221.105",
            "PRIMARY_USER": "ops",
            "KEY": str(self.key),
            "STATE_DIR": str(self.state),
            "LOG_DIR": str(self.state / "standby-pull"),
            "REMOTE_DIR": ".local/state/fleet-ops",
        })
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def _run(self, *args, **envkw):
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=self._env(**envkw), capture_output=True, text=True, timeout=60,
        )

    def _put_remote(self, name, payload, mtime):
        p = self.remote / name
        p.write_text(payload, encoding="utf-8")
        os.utime(p, (mtime, mtime))

    def _log(self):
        log = self.state / "standby-pull" / "pull.log"
        return log.read_text(encoding="utf-8") if log.exists() else ""

    # ---------- A. 静态契约 ----------

    def test_script_exists_executable_and_parses(self):
        self.assertTrue(SCRIPT.exists(), f"缺少 {SCRIPT}")
        self.assertTrue(os.access(SCRIPT, os.X_OK), "脚本不可执行")
        r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"bash -n 失败: {r.stderr}")

    def test_ssh_invariants(self):
        body = SCRIPT.read_text(encoding="utf-8")
        for needle, why in [
            ("IdentitiesOnly=yes", "必须显式只用指定私钥"),
            ("BatchMode=yes", "必须免交互（cron 无人值守）"),
            ("id_ed25519_standby", "默认键必须是中枢已授权的那把 standby key"),
            ("-n ", "ssh 必须 -n（不吃 stdin）"),
        ]:
            self.assertIn(needle, body, f"缺少 {needle}：{why}")

    def test_no_bare_var_before_non_ascii(self):
        """变量引用后紧跟中文/全角符号时必须写成 ${VAR} 形式。

        真机踩过的坑（2026-12-22，mac-04）：bash 3.2 在该机的 locale 下会把紧随
        "$f" 的全角冒号当成变量名的一部分 ⇒ set -u 下报
        "bash: f?: unbound variable" ⇒ **整条脚本挂掉**（本机 bash 不复现，
        只有静态检查能挡住这一类）。
        """
        body = SCRIPT.read_text(encoding="utf-8")
        bad = re.findall(r"\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7f])", body)
        self.assertEqual(bad, [], f"裸 $VAR 紧跟非 ASCII 字符会踩 bash 3.2 的多字节坑: {bad}")

    def test_runs_under_utf8_locale(self):
        self._put_remote("service-inventory.json", '{"rows":[]}', 1_700_000_000)
        self._put_remote("state.json", '{"hosts":[]}', 1_700_000_000)
        self._put_remote("task-inventory.json", '{"tasks":[]}', 1_700_000_000)
        r = self._run(LC_ALL="en_US.UTF-8", LANG="en_US.UTF-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("unbound variable", r.stderr)

    def test_remote_is_read_only(self):
        body = SCRIPT.read_text(encoding="utf-8")
        # 远端命令串（同时含 stat 与 cat 的那行）只允许读操作
        cmd_lines = [ln for ln in body.splitlines()
                     if "stat -c %Y" in ln and "cat " in ln]
        self.assertTrue(cmd_lines, "找不到远端只读命令")
        for line in cmd_lines:
            remote_cmd = line.split("cat ")[0]
            for forbidden in (">>", "tee ", "rm ", "mv ", "install ", "sed -i"):
                self.assertNotIn(forbidden, remote_cmd.replace(">&2", ""),
                                 f"远端命令出现写操作: {forbidden}")

    def test_atomic_replace_and_json_validation(self):
        body = SCRIPT.read_text(encoding="utf-8")
        self.assertIn(".pull-tmp-", body, "必须先写同目录临时文件")
        self.assertIn("mv ", body, "必须用 mv 做原子替换")
        self.assertIn("json.load", body, "替换前必须校验 JSON")
        self.assertIn("touch -m -t", body, "必须保留远端 mtime")

    def test_pull_set_excludes_locally_written_files(self):
        body = SCRIPT.read_text(encoding="utf-8")
        line = [ln for ln in body.splitlines() if ln.startswith("FILES=")][0]
        for forbidden in ("access-counts", "alerts.json", "maintenance"):
            self.assertNotIn(forbidden, line, f"不该拉本地写文件: {forbidden}")
        for needed in ("service-inventory.json", "state.json", "task-inventory.json"):
            self.assertIn(needed, line, f"该拉的没拉: {needed}")

    # ---------- B. 功能契约 ----------

    def test_fresh_remote_replaces_local_and_keeps_mtime(self):
        self._put_remote("service-inventory.json", '{"rows":[{"name":"a"}]}', 1_700_000_000)
        self._put_remote("state.json", '{"hosts":[]}', 1_700_000_000)
        self._put_remote("task-inventory.json", '{"tasks":[]}', 1_700_000_000)
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads((self.state / "service-inventory.json").read_text(encoding="utf-8"))
        self.assertEqual(got["rows"][0]["name"], "a")
        self.assertEqual(int((self.state / "state.json").stat().st_mtime), 1_700_000_000)
        self.assertIn("[ok] service-inventory.json", self._log())

    def test_older_remote_does_not_clobber_local(self):
        local = self.state / "service-inventory.json"
        local.write_text('{"rows":[{"name":"local-newer"}]}', encoding="utf-8")
        os.utime(local, (1_800_000_000, 1_800_000_000))
        self._put_remote("service-inventory.json", '{"rows":[{"name":"remote-older"}]}', 1_700_000_000)
        self._put_remote("state.json", '{"hosts":[]}', 1_700_000_000)
        self._put_remote("task-inventory.json", '{"tasks":[]}', 1_700_000_000)
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("local-newer", local.read_text(encoding="utf-8"))
        self.assertIn("远端不比本地新", self._log())

    def test_ssh_failure_leaves_local_untouched_and_exits_zero(self):
        local = self.state / "service-inventory.json"
        local.write_text('{"rows":[{"name":"keep"}]}', encoding="utf-8")
        before = local.read_bytes()
        r = self._run(FAKE_SSH_FAIL="1")
        self.assertEqual(r.returncode, 0, "上游不可达时必须静默退出 0")
        self.assertEqual(local.read_bytes(), before)
        self.assertIn("SSH 失败", self._log())

    def test_broken_remote_payload_keeps_local(self):
        local = self.state / "service-inventory.json"
        local.write_text('{"rows":[{"name":"keep"}]}', encoding="utf-8")
        # 本地 mtime 置旧 ⇒ 远端「更新」⇒ 才会走到 JSON 校验分支
        os.utime(local, (1_600_000_000, 1_600_000_000))
        before = local.read_bytes()
        self._put_remote("service-inventory.json", "{not json", 1_700_000_000)
        self._put_remote("state.json", '{"hosts":[]}', 1_700_000_000)
        self._put_remote("task-inventory.json", '{"tasks":[]}', 1_700_000_000)
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(local.read_bytes(), before, "坏数据不得污染现网")
        self.assertIn("JSON 解析失败", self._log())

    def test_remote_command_is_read_only(self):
        self._put_remote("state.json", '{"hosts":[]}', 1_700_000_000)
        self._run()
        cmds = self.record.read_text(encoding="utf-8") if self.record.exists() else ""
        self.assertTrue(cmds.strip(), "假 ssh 没被调用")
        for cmd in cmds.strip().splitlines():
            self.assertNotIn("rm ", cmd)
            self.assertNotIn("mv ", cmd)
            self.assertNotIn("tee ", cmd)
            self.assertNotIn(">>", cmd.replace(">&2", ""))


if __name__ == "__main__":
    unittest.main()
