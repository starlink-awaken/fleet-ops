"""audit-tailscaled-health.sh --fleet 并行延时复测的耗时与判定一致性测试。"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
AUDIT = REPO / "tools" / "audit-tailscaled-health.sh"


class FleetParallelRecheckTest(unittest.TestCase):
    def make_ssh_stub(self, root, recheck_ok_nodes):
        bindir = root / "bin"
        bindir.mkdir()
        state_dir = root / "calls"
        state_dir.mkdir()
        stub = bindir / "ssh"
        ok_set = " ".join(recheck_ok_nodes)
        stub.write_text(
            "#!/bin/bash\n"
            'node=""\n'
            'for a in "$@"; do case "$a" in t_ok|t_rec1|t_rec2|t_fail|t_unk|t_fail2) node="$a" ;; esac; done\n'
            '[ -n "$node" ] || { echo "unknown target" >&2; exit 255; }\n'
            f'cnt=$(cat "{state_dir}/$node" 2>/dev/null || echo 0); cnt=$((cnt+1)); echo "$cnt" > "{state_dir}/$node"\n'
            'if [ "$node" = "t_unk" ]; then\n'
            '  echo "ssh: connect to host t_unk: Operation timed out"\n'
            '  exit 255\n'
            'fi\n'
            'if [ "$node" = "t_ok" ]; then\n'
            '  echo "  BackendState      : Running"; echo "  Online            : True"; echo "  local audit rc    : 0"\n'
            '  exit 0\n'
            'fi\n'
            'if [ "$cnt" -ge 2 ]; then\n'
            f'  for n in {ok_set}; do if [ "$n" = "$node" ]; then\n'
            '    echo "  BackendState      : Running"; echo "  Online            : True"; echo "  local audit rc    : 0"; exit 0\n'
            '  fi; done\n'
            'fi\n'
            'echo "  BackendState      : Running"; echo "  Online            : False"; echo "  local audit rc    : 1"\n'
            'exit 1\n'
        )
        stub.chmod(0o755)
        env = dict(
            os.environ,
            PATH=str(bindir) + ":" + os.environ.get("PATH", ""),
            FLEETOPS_TAILSCALE_T0_NODES="t_ok t_rec1 t_rec2 t_fail t_unk t_fail2",
            FLEETOPS_TAILSCALE_RECHECK_SLEEP="3",
        )
        return env

    def test_rechecks_run_in_parallel_and_preserve_verdicts(self):
        with TemporaryDirectory() as td:
            env = self.make_ssh_stub(Path(td), ["t_rec1", "t_rec2"])
            r = subprocess.run(
                ["bash", str(AUDIT), "--fleet"],
                capture_output=True, text=True, timeout=25, stdin=subprocess.DEVNULL, env=env,
            )
            self.assertEqual(r.returncode, 1, msg=r.stdout + r.stderr)
            self.assertIn("t_rec1] audit result: TRANSIENT", r.stdout)
            self.assertIn("t_rec2] audit result: TRANSIENT", r.stdout)
            self.assertIn("t_fail] audit result: FAILED", r.stdout)
            self.assertIn("t_fail2] audit result: FAILED", r.stdout)
            self.assertIn("audit result: UNKNOWN", r.stdout)
            self.assertNotIn("观测面失效", r.stdout)
            # 输出顺序仍按名单顺序（不被并行预跑打乱）
            idx_ok = r.stdout.index("=== fleet node: t_ok ===")
            idx_fail = r.stdout.index("=== fleet node: t_fail ===")
            idx_fail2 = r.stdout.index("=== fleet node: t_fail2 ===")
            self.assertLess(idx_ok, idx_fail)
            self.assertLess(idx_fail, idx_fail2)

    def test_parallel_wall_time_beats_sequential_sleeps(self):
        import time
        with TemporaryDirectory() as td:
            # 4 个节点全部命中瞬态签名并进入复测：串行 sleep 3×4=12s 起，并行应远小于 12s
            env = self.make_ssh_stub(Path(td), [])
            t0 = time.monotonic()
            r = subprocess.run(
                ["bash", str(AUDIT), "--fleet"],
                capture_output=True, text=True, timeout=25, stdin=subprocess.DEVNULL, env=env,
            )
            dt = time.monotonic() - t0
            self.assertEqual(r.returncode, 1, msg=r.stdout + r.stderr)
            self.assertLess(dt, 8.5, f"复测疑似串行执行（4×3s 应 ≥12s，实测 {dt:.2f}s）")

    def test_all_transient_recovered_returns_zero(self):
        with TemporaryDirectory() as td:
            sub = Path(td) / "s2"
            sub.mkdir()
            env2 = self.make_ssh_stub(sub, ["t_rec1", "t_rec2"])
            env2["FLEETOPS_TAILSCALE_T0_NODES"] = "t_ok t_rec1 t_rec2"
            r = subprocess.run(
                ["bash", str(AUDIT), "--fleet"],
                capture_output=True, text=True, timeout=25, stdin=subprocess.DEVNULL, env=env2,
            )
            self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
            self.assertEqual(r.stdout.count("audit result: TRANSIENT"), 2)

if __name__ == "__main__":
    unittest.main()
