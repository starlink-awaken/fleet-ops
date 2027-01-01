"""lxc_obs_backup_to_nas.py 端到端 hermetic 测试（真实 tar/sha256 流，假 ssh 本地执行）。"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "lxc_obs_backup_to_nas.py"

# 假 ssh：区分 PVE 目标与 NAS 目标，把远端命令映射到本机临时目录执行。
# PVE 侧剥掉 `pct exec 100 --` 前缀，并把 LXC 源路径映射到 FAKE_LXC_SRC；
# NAS 侧把 NAS 目标目录映射到 FAKE_NAS_DIR，用本机真实 tar / sha256sum（macOS 用 shim）执行。
class LxcObsBackupToNasTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.d = Path(self.td.name)
        self.src = self.d / "lxc_src"
        self.nas = self.d / "nas_dst"
        (self.src / "20261231-033004").mkdir(parents=True)
        self.nas.mkdir()
        # 造 3 个真实的内层 tar.gz 文件
        inner = self.d / "inner"
        inner.mkdir()
        (inner / "a.txt").write_text("hello world " * 200)
        for name in ("prometheus-snapshot.tar.gz", "grafana.tar.gz", "configs.tar.gz",
                     "alertmanager.tar.gz", "alerts-log.tar.gz", "loki-data.tar.gz"):
            subprocess.run(["tar", "-czf", str(self.src / "20261231-033004" / name), "-C", str(inner), "a.txt"],
                           check=True, timeout=15)
        (self.src / "backup.log").write_text('{"stamp": "20261231-033004", "ok": true}\n')
        (self.src / "20261230-030000").mkdir()  # 干扰项非目录匹配? 用非标准名
        (self.src / "README.txt").write_text("not a backup dir")

        fake_ssh_clean = '''#!/usr/bin/env python3
import os, subprocess, sys
cmd = sys.argv[-1]
src_dir = os.environ["FAKE_LXC_SRC"]
nas_dir = os.environ["FAKE_NAS_DIR"]
mode = os.environ.get("FAKE_MODE", "ok")
if "pct exec" in cmd:
    inner = cmd.split("pct exec 100 --", 1)[1].strip()
    if "backup.log" in inner:
        ok_val = "true" if mode == "ok" else "false"
        sys.stdout.write('{"stamp": "20261231-033004", "ok": ' + ok_val + '}\\n')
        sys.exit(0)
    inner = inner.replace("/opt/genesis/monitoring/backups", src_dir)
    sys.exit(subprocess.run(["/bin/bash", "-c", inner], env=dict(os.environ, PATH=os.environ["FAKE_PATH"])).returncode)
else:
    mapped = cmd.replace("/home/xiamingxing/backups/lxc-obs-monitoring", nas_dir)
    if mapped.strip().startswith("cat >"):
        marker = os.environ.get("FAKE_FLAKY_MARKER", "")
        if marker and not os.path.exists(marker):
            open(marker, "w").write("1")
            sys.exit(255)
        if os.environ.get("FAKE_FAIL_CAT") == "1":
            sys.exit(255)
    sys.exit(subprocess.run(["/bin/bash", "-c", mapped], stdin=sys.stdin, env=dict(os.environ, PATH=os.environ["FAKE_PATH"])).returncode)
'''
        self.fake_ssh = self.d / "fake-ssh"
        self.fake_ssh.write_text(fake_ssh_clean, encoding="utf-8")
        self.fake_ssh.chmod(0o755)

        shim = self.d / "shim"
        shim.mkdir()
        # macOS 无 sha256sum 时提供 shim（Linux CI 若已有真 sha256sum 亦兼容）
        sa = shim / "sha256sum"
        sa.write_text('#!/bin/sh\nif command -v /usr/bin/shasum >/dev/null 2>&1; then exec /usr/bin/shasum -a 256 "$@"; else exec /usr/bin/sha256sum "$@"; fi\n')
        sa.chmod(0o755)
        self.shim = shim

    def run_bk(self, mode="ok", extra_env=None):
        env = dict(os.environ, LXC_BK_SSH_BIN=str(self.fake_ssh), FAKE_LXC_SRC=str(self.src),
                   FAKE_NAS_DIR=str(self.nas), FAKE_MODE=mode, FAKE_PATH=str(self.shim) + ":/usr/bin:/bin",
                   LXC_BK_STATE_DIR=str(self.d / "state"), LXC_BK_RETRIES="0", LXC_BK_RETRY_BACKOFF_SEC="0",
                   PATH="/usr/bin:/bin")
        # 隔离父环境残留，避免本机真实 LXC_BK_* 环境变量干扰测试
        env.pop("FAKE_FLAKY_MARKER", None)
        env.pop("FAKE_FAIL_CAT", None)
        if extra_env:
            env.update(extra_env)
        r = _run_guard.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True,
                           timeout=60)
        lines = (self.d / "state" / "lxc-obs-nas-backup.jsonl").read_text().splitlines()
        import json
        last = json.loads(lines[-1])
        return r.returncode, last

    def test_real_stream_sha256_and_members_verified_and_idempotent(self):
        rc, rec = self.run_bk()
        self.assertEqual(rc, 0, rec)
        self.assertEqual(rec["status"], "ok")
        self.assertTrue(rec["nas_verified"])
        tgz = self.nas / "20261231-033004.tgz"
        self.assertTrue(tgz.exists() and tgz.stat().st_size > 0)
        self.assertTrue((self.nas / "20261231-033004.tgz.sha256").exists())

        # 第二次跑应命中幂等 already-verified，不重复传输
        rc2, rec2 = self.run_bk()
        self.assertEqual(rc2, 0)
        self.assertEqual(rec2["status"], "already-verified")

    def test_dry_run_does_not_write_production_receipt(self):
        import json as _json
        state_dir = self.d / "state"
        state_dir.mkdir(exist_ok=True)
        receipt = state_dir / "lxc-obs-nas-backup.jsonl"
        receipt.write_text('{"status":"ok","stamp":"old"}\n', encoding="utf-8")
        env = dict(os.environ, LXC_BK_SSH_BIN=str(self.fake_ssh), FAKE_LXC_SRC=str(self.src),
                   FAKE_NAS_DIR=str(self.nas), FAKE_MODE="ok", FAKE_PATH=str(self.shim) + ":/usr/bin:/bin",
                   LXC_BK_STATE_DIR=str(state_dir), PATH="/usr/bin:/bin")
        r = _run_guard.run([sys.executable, str(SCRIPT), "--dry-run"], env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        out = _json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["status"], "dry-run-ok")
        self.assertTrue(out["dry_run"])
        self.assertEqual(receipt.read_text(encoding="utf-8"), '{"status":"ok","stamp":"old"}\n',
                         "--dry-run 不得改写生产回执文件")

    def test_receipts_carry_boolean_ok_field(self):
        rc, rec = self.run_bk()
        self.assertEqual(rc, 0, rec)
        self.assertIs(rec.get("ok"), True)
        rc_bad, rec_bad = self.run_bk(mode="bad_src")
        self.assertNotEqual(rc_bad, 0)
        self.assertEqual(rec_bad["status"], "failed")
        self.assertIs(rec_bad.get("ok"), False)

    def test_failed_source_backup_log_is_refused(self):
        rc, rec = self.run_bk(mode="bad_src")
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(list(self.nas.glob("*.tgz")), [], "源备份未通过时不得写入任何 NAS 归档")



    def test_corrupt_inner_member_rejected_and_bad_archive_removed(self):
        # 内层包内容损坏（不是合法 gzip tar），外层 tar/sha256 仍合法 —— 必须被内层校验抓出并清除 NAS 坏包
        bad = self.src / "20261231-033004" / "prometheus-snapshot.tar.gz"
        bad.write_bytes(b"CORRUPT_NOT_GZIP" * 100)
        rc, rec = self.run_bk(mode="ok")
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(list(self.nas.glob("*.tgz")), [], "内层复核失败后不得把坏包留在 NAS 上")
        self.assertEqual(list(self.nas.glob("*.tgz.sha256")), [])


    def test_transient_stream_failure_recovers_on_retry_single_receipt(self):
        marker = str(self.d / "flaked-once.flag")
        rc, rec = self.run_bk(extra_env={
            "FAKE_FLAKY_MARKER": marker,
            "LXC_BK_RETRIES": "2",
            "LXC_BK_RETRY_BACKOFF_SEC": "0",
        })
        self.assertEqual(rc, 0, rec)
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["attempts"], 2)
        self.assertTrue(os.path.exists(marker))
        lines = (self.d / "state" / "lxc-obs-nas-backup.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1, "第一次瞬断不应落 failed 回执，全程只写最终一条 ok")
        self.assertTrue((self.nas / "20261231-033004.tgz").exists())

    def test_persistent_stream_failure_exhausts_retries_and_single_failed_receipt(self):
        rc, rec = self.run_bk(extra_env={
            "FAKE_FAIL_CAT": "1",
            "LXC_BK_RETRIES": "2",
            "LXC_BK_RETRY_BACKOFF_SEC": "0",
        })
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec["status"], "failed")
        self.assertIs(rec.get("ok"), False)
        self.assertIn("3", rec.get("error", ""))
        lines = (self.d / "state" / "lxc-obs-nas-backup.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1, "重试耗尽只写一条 failed 回执，避免失败计数放大")
        self.assertEqual(list(self.nas.glob("*.tgz")), [])
        self.assertEqual(list(self.nas.glob("*.part")) + list(self.nas.glob(".*.part")), [])

    def test_hard_source_validation_never_retried(self):
        rc, rec = self.run_bk(mode="bad_src", extra_env={
            "LXC_BK_RETRIES": "3",
            "LXC_BK_RETRY_BACKOFF_SEC": "0",
        })
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec["status"], "failed")
        self.assertNotIn("共尝试", rec.get("error", ""), "源备份未验收属硬拒绝，不得进入重试循环")
        self.assertEqual(list(self.nas.glob("*.tgz")), [])


if __name__ == "__main__":
    unittest.main()


class PveTransportFallbackTest(unittest.TestCase):
    def test_fallback_tailnet_target_used_when_primary_unreachable(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("lxc_bk_fb", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def fake_run_cap(cmd, timeout=30):
            target = cmd[-2]
            if target.endswith("@192.168.77.33"):
                return subprocess.CompletedProcess(cmd, 255, b"", b"Connection timed out")
            return subprocess.CompletedProcess(cmd, 0, b"ok\n", b"")

        mod._PVE_SSH_CACHE = None
        from unittest import mock
        with mock.patch.dict(os.environ, {"LXC_BK_PVE_HOST": "192.168.77.33",
                                          "LXC_BK_PVE_FALLBACK_HOSTS": "100.101.117.120"}), \
             mock.patch.object(mod, "run_cap", side_effect=fake_run_cap):
            args1 = mod.pve_ssh_args()
            args2 = mod.pve_ssh_args()
        self.assertTrue(args1[-1].endswith("@100.101.117.120"), args1)
        self.assertEqual(args1, args2, "缓存后第二次不应切换目标")
        self.assertEqual(mod._PVE_TARGET_USED, "root@100.101.117.120")
